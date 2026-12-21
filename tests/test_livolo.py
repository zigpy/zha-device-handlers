"""Tests for the Livolo TI0001 quirk and its custom code.

Only the parts that cannot be expressed declaratively are covered here: the
proprietary frame parser, the manufacturer cluster, the packet interception,
the raw transport used for the state poll and the startup hook of the ZHA
device.  Entity creation and quirk matching are covered by ZHA's diagnostics
snapshots, as for every other quirk.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
import zigpy.types as t
import zigpy.zcl
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import (
    Basic,
    Identify,
    LevelControl,
    OnOff,
    PowerConfiguration,
)
import zigpy_znp.types as znp_types

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.clusters import CustomCluster
from zhaquirks.livolo import (
    ATTR_DEVICE_TYPE,
    ATTR_LEFT,
    ATTR_RIGHT,
    FrameKind,
    LivoloDeviceType,
    parse_frame,
    read_response_frame,
)
from zhaquirks.livolo.cluster import LivoloPowerConfiguration
from zhaquirks.livolo.device import _packet_data
from zhaquirks.livolo.zha_device import LivoloZhaDevice

zhaquirks.setup()

IEEE = t.EUI64.convert("00:11:22:33:44:55:66:77")
DEFAULT_NWK = t.NWK(0x1234)

SIGNATURE_CLUSTERS = {
    6: {
        Basic.cluster_id: ClusterType.Server,
        PowerConfiguration.cluster_id: ClusterType.Server,
        Identify.cluster_id: ClusterType.Server,
        OnOff.cluster_id: ClusterType.Server,
        LevelControl.cluster_id: ClusterType.Server,
    }
}

FRAME_IEEE = bytes(IEEE)[::-1]


# ---------------------------------------------------------------------------
# Raw frame parsing
# ---------------------------------------------------------------------------


def state_frame(payload: list[int]) -> bytes:
    """Build a ``7a d1`` state frame."""
    return bytes([0x7A, 0xD1]) + FRAME_IEEE + bytes(payload)


def info_frame(device_type: int) -> bytes:
    """Build a ``7c d2 15 d8 80`` information frame."""
    return (
        bytes([0x7C, 0xD2, 0x15, 0xD8, 0x80])
        + FRAME_IEEE
        + bytes([0x13, device_type, 0x00])
    )


def test_parse_switch_state() -> None:
    """Bit 0/1 are the left/right gangs."""
    frame = parse_frame(state_frame([7, 1, 6, 1, 0x03, 11]))
    assert frame is not None
    assert frame.kind is FrameKind.STATE
    assert frame.dp == 7
    assert frame.attributes == {ATTR_LEFT: True, ATTR_RIGHT: True}


def test_parse_dp13_state() -> None:
    """A dp 13 frame carries the same bitfield in a different byte."""
    frame = parse_frame(state_frame([13, 1, 6, 0x02, 0, 11]))
    assert frame is not None
    assert frame.attributes == {ATTR_LEFT: False, ATTR_RIGHT: True}


def test_unknown_data_point_has_no_state() -> None:
    """Data points that do not carry a gang bitfield are ignored."""
    frame = parse_frame(state_frame([5, 1, 6, 1, 0x01, 11]))
    assert frame is not None
    assert frame.attributes == {}


def test_parse_info_frame() -> None:
    """The information frame reports the device type at index 14."""
    frame = parse_frame(info_frame(2))
    assert frame is not None
    assert frame.kind is FrameKind.INFO
    assert frame.device_type is LivoloDeviceType.SWITCH_2GANG
    assert frame.attributes == {ATTR_DEVICE_TYPE: 2}


def test_parse_info_frame_unknown_type() -> None:
    """An unknown device type is still reported but not mapped."""
    frame = parse_frame(info_frame(99))
    assert frame is not None
    assert frame.kind is FrameKind.INFO
    assert frame.device_type is None
    assert frame.attributes == {}


def test_parse_old_info_frame_has_no_device_type() -> None:
    """Old firmwares send ``12 00 e0``: no type marker, no gang state."""
    data = (
        bytes([0x7C, 0xD2, 0x15, 0xD8, 0x80])
        + bytes([0xF5, 0x41, 0x98, 0x1D, 0x00, 0x4B, 0x12, 0x00])
        + bytes([0x12, 0x00, 0xE0])
    )
    frame = parse_frame(data)
    assert frame is not None
    assert frame.kind is FrameKind.INFO
    assert frame.device_type is None
    assert frame.info_type is None
    assert frame.attributes == {}


def test_parse_legacy_state() -> None:
    """Legacy frames carry the bitfield in the last byte."""
    data = bytes([0x7C, 0xD2, 0x15, 0xD8, 0x00]) + FRAME_IEEE + bytes([0, 0, 0x03])
    frame = parse_frame(data)
    assert frame is not None
    assert frame.kind is FrameKind.LEGACY_STATE
    assert frame.attributes[ATTR_LEFT] is True
    assert frame.attributes[ATTR_RIGHT] is True


def test_unknown_frame() -> None:
    """Anything else is ignored."""
    assert parse_frame(b"\x00" * 16) is None
    assert parse_frame(b"\x7a\xd1") is None


def test_read_response_frame() -> None:
    """The keep-alive response mirrors the Zigbee2MQTT payload."""
    assert read_response_frame() == bytes.fromhex("7cd21ae9010220000e00")


# ---------------------------------------------------------------------------
# Manufacturer cluster: state, attribute cache and commands
# ---------------------------------------------------------------------------


class FakeDevice:
    """Record the raw requests sent by the cluster."""

    ieee = IEEE
    nwk = DEFAULT_NWK

    def __init__(self) -> None:
        """Initialize the request list."""
        self.calls: list[dict[str, Any]] = []
        #: Fake OnOff cluster that answers the raw state reads, if any.
        self.onoff: FakeOnOff | None = None
        #: Fake zigpy application, if the test needs one.
        self.application: FakeApp | None = None

    def get_sequence(self) -> int:
        """Return a fixed transaction sequence number."""
        return 0x42

    async def request(self, **kwargs: Any) -> None:
        """Record a request and answer raw OnOff reads like the device does."""
        self.calls.append(kwargs)

        onoff = self.onoff
        if (
            onoff is not None
            and kwargs.get("cluster") == 0x0006
            and _is_onoff_read(kwargs.get("data", b""))
        ):
            await onoff.answer_read()


def _is_onoff_read(data: bytes) -> bool:
    """Whether a raw frame is a ZCL Read Attributes of attribute 0x0000."""
    data = bytes(data)
    return len(data) == 5 and data[0] == 0x00 and data[2] == 0x00


class FakeZNP:
    """Stand-in for the zigpy-znp API used by the raw transport."""

    def __init__(self, status: Any = None) -> None:
        """Store the status the radio answers the requests with."""
        self.requests: list[Any] = []
        self.status = status

    async def request(self, request: Any) -> Any:
        """Record the AF request and return its confirmation."""
        self.requests.append(request)
        return SimpleNamespace(
            Status=znp_types.Status.SUCCESS if self.status is None else self.status
        )


class FakeApp:
    """Minimal ControllerApplication exposing endpoint registration."""

    def __init__(self) -> None:
        """Initialize the descriptor list."""
        self.descriptors: list[Any] = []
        self._znp: FakeZNP | None = None
        self.devices: dict[Any, Any] = {}

    async def add_endpoint(self, descriptor: Any) -> None:
        """Record the registered endpoint."""
        self.descriptors.append(descriptor)

    def get_device(self, ieee: Any) -> Any:
        """Return a device, or raise ``KeyError`` when it is gone."""
        return self.devices[ieee]


class DuplicateEndpointError(Exception):
    """Mirror of the ZNP error raised when endpoint 8 already exists."""

    def __init__(self) -> None:
        """Attach the AF.Register response, like zigpy-znp does."""
        super().__init__("duplicate endpoint")
        self.response = SimpleNamespace(Status=0xB8)


class FakeEndpoint:
    """Minimal endpoint exposing a device."""

    endpoint_id = 6

    def __init__(self, device: FakeDevice) -> None:
        """Store the fake device."""
        self.device = device


def make_cluster() -> tuple[LivoloPowerConfiguration, FakeDevice]:
    """Build a cluster backed by a fake device."""
    device = FakeDevice()
    return LivoloPowerConfiguration(FakeEndpoint(device)), device


def frames(device: FakeDevice) -> list[bytes]:
    """Return the raw payloads sent so far."""
    return [bytes(call["data"]) for call in device.calls]


def test_defaults_are_cached() -> None:
    """Every virtual attribute is initialized so entities can be created."""
    cluster, _ = make_cluster()

    assert cluster.get("left") is False
    assert cluster.get("right") is False
    assert cluster.get("device_type") == int(LivoloDeviceType.UNKNOWN)


async def test_write_left_switch() -> None:
    """Writing the left gang sends toggle, level move and the vendor write."""
    cluster, device = make_cluster()

    result = await cluster.write_attributes({"left": True})

    assert len(result) == 1
    assert all(record.status is foundation.Status.SUCCESS for record in result[0])
    assert frames(device) == [
        bytes.fromhex("010002"),
        bytes.fromhex("0142046c010000"),
        bytes.fromhex("7cd21ae9020100010100000000000000"),
    ]
    assert {call["src_ep"] for call in device.calls} == {1}
    assert {call["ask_for_ack"] for call in device.calls} == {False}
    assert cluster.get(ATTR_LEFT) is True


async def test_write_right_switch_off() -> None:
    """Right gang uses transition 2 and does not set the bit when off."""
    cluster, device = make_cluster()

    await cluster.write_attributes({"right": False})

    assert frames(device) == [
        bytes.fromhex("010002"),
        bytes.fromhex("01420401020000"),
        bytes.fromhex("7cd21ae9020100020000000000000000"),
    ]
    assert cluster.get(ATTR_RIGHT) is False


async def test_poll() -> None:
    """Polling sends the toggle frame from endpoint 8."""
    cluster, device = make_cluster()

    await cluster.poll()

    assert frames(device) == [bytes.fromhex("010002")]
    assert device.calls[0]["src_ep"] == 8
    assert device.calls[0]["cluster"] == 0x0006
    assert device.calls[0]["ask_for_ack"] is False


class FakeOnOff:
    """Stand-in for the standard OnOff cluster."""

    def __init__(self, value: int | None = 0, error: Exception | None = None) -> None:
        """Store the value returned by the read and the error to raise."""
        self.value = value
        self.error = error
        self.reads: list[list[int]] = []
        self.reporting: list[tuple] = []
        #: Cluster the fake reply is applied to.
        self.cluster: LivoloPowerConfiguration | None = None

    async def answer_read(self) -> None:
        """Simulate the device's reply to a raw OnOff read."""
        self.reads.append([0x0000])
        if self.error is not None:
            raise self.error
        if self.value is not None and self.cluster is not None:
            self.cluster.apply_onoff_bits(self.value, from_read=True)

    async def configure_reporting(self, attribute_id, **kwargs):
        """Record the reporting configuration."""
        self.reporting.append((attribute_id, kwargs))


class FakeZDO:
    """Stand-in for the device ZDO."""

    def __init__(self) -> None:
        """Initialize the binding list."""
        self.bindings: list[Any] = []

    async def bind(self, cluster) -> None:
        """Record the binding."""
        self.bindings.append(cluster)


def with_onoff(cluster: LivoloPowerConfiguration, onoff: FakeOnOff) -> FakeOnOff:
    """Attach a fake OnOff cluster to the fake endpoint."""
    cluster.endpoint.in_clusters = {0x0006: onoff}
    cluster.endpoint.device.onoff = onoff
    onoff.cluster = cluster
    return onoff


async def test_poll_queries_the_state_from_endpoint_8() -> None:
    """The first poll is the Zigbee2MQTT toggle, from endpoint 8, and no read."""
    cluster, device = make_cluster()
    onoff = with_onoff(cluster, FakeOnOff(0x03))
    znp = FakeZNP()
    with_application(cluster, znp=znp)

    await cluster.poll()

    assert device.calls == []
    assert onoff.reads == []
    assert znp.requests[0].SrcEndpoint == 8
    assert znp.requests[0].ClusterId == 0x0006
    assert bytes(znp.requests[0].Data) == bytes.fromhex("010002")


async def test_poll_reads_when_no_state_frame_arrives() -> None:
    """A device that never pushes a frame is polled with a standard read."""
    cluster, device = make_cluster()
    onoff = with_onoff(cluster, FakeOnOff(0x03))
    znp = FakeZNP()
    with_application(cluster, znp=znp)

    await cluster.poll()
    await cluster.poll()

    assert len(znp.requests) == 2
    assert frames(device) == [bytes.fromhex("0042000000")]
    assert onoff.reads == [[0x0000]]
    assert device.calls[0]["src_ep"] == 1
    assert cluster.get("left") is True
    assert cluster.get("right") is True


async def test_poll_skips_the_read_when_state_frames_arrive() -> None:
    """Once the device answers the toggle, no read is needed."""
    cluster, _ = make_cluster()
    onoff = with_onoff(cluster, FakeOnOff(0x03))
    znp = FakeZNP()
    with_application(cluster, znp=znp)
    cluster._last_query = time.monotonic() - 60
    cluster._last_state_frame = time.monotonic() - 30

    await cluster.poll()

    assert onoff.reads == []
    assert len(znp.requests) == 1


async def test_poll_applies_a_changed_bitfield() -> None:
    """A read reply carries the real gang state and is applied."""
    cluster, _ = make_cluster()
    onoff = with_onoff(cluster, FakeOnOff(0x07))

    await cluster.poll()
    assert cluster.get("left") is True
    assert cluster.get("right") is True

    onoff.value = 0x01
    await cluster.poll()

    assert cluster.get("left") is True
    assert cluster.get("right") is False


async def test_read_right_after_a_command_is_ignored() -> None:
    """A read in flight when the command was sent describes the old state."""
    cluster, _ = make_cluster()

    await cluster.write_attributes({"left": False})
    assert cluster.get("left") is False

    assert cluster.apply_onoff_bits(0x01, from_read=True) is False
    assert cluster.get("left") is False

    # Once the settle window has passed the reply is trusted again.
    cluster._last_gang_write = time.monotonic() - 60
    assert cluster.apply_onoff_bits(0x01, from_read=True) is True
    assert cluster.get("left") is True


async def test_unknown_onoff_bits_are_not_a_gang_state() -> None:
    """The 2 gang firmware answers the read with 0xe0, which is not a state."""
    cluster, _ = make_cluster()
    cluster.apply_onoff_bits(0x01)

    assert cluster.apply_onoff_bits(0xE0, from_read=True) is False
    assert cluster.get("left") is True
    assert cluster.get("right") is False

    # The waiter of the read is still resolved, so poll() does not time out.
    waiter = asyncio.get_running_loop().create_future()
    cluster._state_waiters.append(waiter)
    assert cluster.apply_onoff_bits(0xE0, from_read=True) is False
    assert waiter.result() == 0xE0


async def test_reports_are_always_applied() -> None:
    """Reports are not reads: they always describe the current state."""
    cluster, _ = make_cluster()

    await cluster.write_attributes({"left": False})
    cluster.apply_onoff_bits(0x01)

    assert cluster.get("left") is True


async def test_standard_reporting_is_configured() -> None:
    """The quirk binds genOnOff and asks for change reports."""
    cluster, _ = make_cluster()
    onoff = with_onoff(cluster, FakeOnOff())
    zdo = FakeZDO()
    cluster.endpoint.device.zdo = zdo

    await cluster.configure_standard_reporting()

    assert zdo.bindings == [onoff]
    assert onoff.reporting == [
        (0x0000, {"min_interval": 0, "max_interval": 900, "reportable_change": 1})
    ]


async def test_standard_reporting_without_onoff_is_a_noop() -> None:
    """Devices without the standard cluster skip the reporting setup."""
    cluster, device = make_cluster()

    await cluster.configure_standard_reporting()

    assert device.calls == []


async def test_read_attributes_served_from_cache() -> None:
    """Virtual attributes never reach the device."""
    cluster, device = make_cluster()

    success, failure = await cluster.read_attributes(["left", "right", "device_type"])

    assert success == {"left": False, "right": False, "device_type": 0}
    assert failure == {}
    assert device.calls == []


def test_standard_attributes_are_kept() -> None:
    """The standard PowerConfiguration attributes stay available."""
    cluster, _ = make_cluster()

    assert cluster.find_attribute("battery_voltage").id == 0x0020
    assert cluster.find_attribute("battery_percentage_remaining").id == 0x0021
    assert cluster.get("battery_voltage") is None


def test_handle_info_frame_sets_type() -> None:
    """The information frame reveals the device type."""
    cluster, _ = make_cluster()

    handled = cluster.handle_livolo_frame(info_frame(2))

    assert handled is True
    assert cluster.device_type is LivoloDeviceType.SWITCH_2GANG
    assert cluster.get("device_type") == 2


def test_handle_state_frame() -> None:
    """State frames update the virtual attributes."""
    cluster, _ = make_cluster()
    cluster._device_type = LivoloDeviceType.SWITCH

    assert cluster.handle_livolo_frame(state_frame([7, 1, 6, 1, 0x03, 11])) is True
    assert cluster.get("left") is True
    assert cluster.get("right") is True


def test_state_frame_during_a_command_is_ignored() -> None:
    """The reply to the wake-up toggle describes the state before the command."""
    cluster, _ = make_cluster()
    cluster._device_type = LivoloDeviceType.SWITCH
    cluster._set_attribute("left", False)

    cluster._commands_in_flight = 1
    data = state_frame([7, 1, 6, 1, 0x01, 11])

    assert cluster.handle_livolo_frame(data) is True
    assert cluster.get("left") is False
    assert cluster._last_state_frame is None

    # The frame the device sends after applying the command is applied.
    cluster._commands_in_flight = 0
    assert cluster.handle_livolo_frame(data) is True
    assert cluster.get("left") is True
    assert cluster._last_state_frame is not None


def test_legacy_state_frame_counts_as_a_poll_answer() -> None:
    """Old firmwares answer with the ``7c d2 15 d8 00`` header."""
    cluster, _ = make_cluster()
    cluster._last_query = time.monotonic() - 60

    data = (
        bytes([0x7C, 0xD2, 0x15, 0xD8, 0x00])
        + bytes([0xF5, 0x41, 0x98, 0x1D, 0x00, 0x4B, 0x12, 0x00])
        + bytes([0x12, 0x00, 0x02])
    )

    assert cluster.handle_livolo_frame(data) is True
    assert cluster.get("right") is True
    assert cluster._last_state_frame is not None
    assert cluster._query_was_answered(cluster._last_query) is True


def test_legacy_state_frame_during_a_command_is_ignored() -> None:
    """The legacy reply to the wake-up toggle describes the previous state."""
    cluster, _ = make_cluster()
    cluster._commands_in_flight = 1

    data = (
        bytes([0x7C, 0xD2, 0x15, 0xD8, 0x00])
        + bytes([0xF5, 0x41, 0x98, 0x1D, 0x00, 0x4B, 0x12, 0x00])
        + bytes([0x12, 0x00, 0x01])
    )

    assert cluster.handle_livolo_frame(data) is True
    assert cluster.get("left") is False
    assert cluster._last_state_frame is None


def test_info_frame_counts_as_a_poll_answer() -> None:
    """The 2 gang firmware answers the toggle with an information frame."""
    cluster, _ = make_cluster()
    cluster._last_query = time.monotonic() - 60

    data = (
        bytes([0x7C, 0xD2, 0x15, 0xD8, 0x80])
        + bytes([0xF5, 0x41, 0x98, 0x1D, 0x00, 0x4B, 0x12, 0x00])
        + bytes([0x12, 0x00, 0xE0])
    )

    assert cluster.handle_livolo_frame(data) is True
    # No usable type, and 0xe0 is not applied as a gang state.
    assert cluster.device_type is None
    assert cluster.get("left") is False
    assert cluster._query_was_answered(cluster._last_query) is True


def test_unknown_frame_is_rejected() -> None:
    """Frames that are not Livolo frames are left to zigpy."""
    cluster, _ = make_cluster()

    assert cluster.handle_livolo_frame(b"\x00" * 16) is False


# ---------------------------------------------------------------------------
# Pairing handshake ("prevent disconnect")
# ---------------------------------------------------------------------------


async def test_prevent_disconnect_dp1_switch() -> None:
    """Switches answer data point 1 with a one byte 0x2002 read response."""
    cluster, device = make_cluster()
    frame = parse_frame(state_frame([1, 1, 6, 1, 0, 11]))
    assert frame is not None

    await cluster._prevent_disconnect(frame)

    assert frames(device) == [bytes.fromhex("7cd21ae9010220000e00")]
    assert device.calls[0]["src_ep"] == 1
    assert device.calls[0]["dst_ep"] == 6
    assert device.calls[0]["cluster"] == 0x0001


async def test_send_keepalive_switch() -> None:
    """The proactive keep-alive matches the dp 1 response."""
    cluster, device = make_cluster()

    await cluster.send_keepalive()

    assert frames(device) == [bytes.fromhex("7cd21ae9010220000e00")]
    assert device.calls[0]["src_ep"] == 1


async def test_apply_custom_configuration_handshakes_then_polls() -> None:
    """Configuration re-sends the handshake before polling once."""
    cluster, device = make_cluster()

    await cluster.apply_custom_configuration()

    try:
        assert len(device.calls) == 2
        assert bytes(device.calls[0]["data"]) == bytes.fromhex("7cd21ae9010220000e00")
        assert device.calls[0]["src_ep"] == 1
        assert bytes(device.calls[1]["data"]) == bytes.fromhex("010002")
        assert device.calls[1]["src_ep"] == 8
    finally:
        await cluster.stop_polling()


async def test_configuration_starts_a_single_poll_task() -> None:
    """Configuration starts the periodic poll, once."""
    cluster, _ = make_cluster()

    await cluster.apply_custom_configuration()
    task = cluster._poll_task
    try:
        assert task is not None
        assert not task.done()

        await cluster.apply_custom_configuration()

        assert cluster._poll_task is task
    finally:
        await cluster.stop_polling()

    assert task.cancelled() or task.done()


async def test_periodic_poll_sends_the_toggle(monkeypatch) -> None:
    """The periodic poll asks the device for its state like Zigbee2MQTT."""
    monkeypatch.setattr("zhaquirks.livolo.cluster.LIVOLO_POLL_INTERVAL", 0)

    cluster, device = make_cluster()
    cluster.start_polling()
    try:
        for _ in range(5):
            await asyncio.sleep(0)
    finally:
        await cluster.stop_polling()

    polls = [frame for frame in frames(device) if frame == bytes.fromhex("010002")]
    assert polls
    assert {call["src_ep"] for call in device.calls} == {8}


# ---------------------------------------------------------------------------
# Coordinator endpoint 8 (the source Zigbee2MQTT uses)
# ---------------------------------------------------------------------------


def with_application(
    cluster: LivoloPowerConfiguration, *, znp: FakeZNP | None = None
) -> FakeApp:
    """Attach a fake application (and radio) to the cluster's device."""
    application = FakeApp()
    application._znp = znp
    cluster.endpoint.device.application = application
    return application


async def test_ensure_source_endpoint_registers_endpoint_8() -> None:
    """The poll endpoint is registered once, with the ZHA profile."""
    cluster, _ = make_cluster()
    application = with_application(cluster)

    assert await cluster.ensure_source_endpoint() is True
    assert await cluster.ensure_source_endpoint() is True

    assert len(application.descriptors) == 1
    descriptor = application.descriptors[0]
    assert descriptor.endpoint == 8
    assert descriptor.profile == 0x0104
    assert 0x0006 in descriptor.input_clusters


async def test_ensure_source_endpoint_accepts_a_duplicate_registration() -> None:
    """The endpoint lives on the radio, so a second device finds it registered."""
    cluster, _ = make_cluster()
    application = with_application(cluster)

    async def add_endpoint(descriptor: Any) -> None:
        raise DuplicateEndpointError

    application.add_endpoint = add_endpoint

    assert await cluster.ensure_source_endpoint() is True


async def test_ensure_source_endpoint_without_registration_support() -> None:
    """Radios without ``add_endpoint`` keep using the generic transport."""
    cluster, _ = make_cluster()

    assert await cluster.ensure_source_endpoint() is False


async def test_poll_sends_the_toggle_through_the_radio() -> None:
    """With a ZNP radio the toggle leaves from the real endpoint 8."""
    cluster, device = make_cluster()
    znp = FakeZNP()
    with_application(cluster, znp=znp)

    await cluster.poll()

    assert device.calls == []
    request = znp.requests[0]
    assert request.SrcEndpoint == 8
    assert request.DstEndpoint == 6
    assert request.ClusterId == 0x0006
    assert bytes(request.Data) == bytes.fromhex("010002")


async def test_endpoint_8_falls_back_when_the_radio_rejects_it() -> None:
    """A rejected raw send still goes out through zigpy."""
    cluster, device = make_cluster()
    with_application(cluster, znp=FakeZNP(status=znp_types.Status.INVALID_PARAMETER))

    await cluster.poll()

    assert frames(device)[0] == bytes.fromhex("010002")
    assert device.calls[0]["src_ep"] == 8


# ---------------------------------------------------------------------------
# Packet interception in the custom zigpy device
# ---------------------------------------------------------------------------


def make_packet(
    data: bytes,
    *,
    cluster_id: int = 0x0001,
    src_ep: t.uint8_t = 6,
    dst_ep: t.uint8_t = 1,
) -> t.ZigbeePacket:
    """Build a packet as the radio stack would deliver it."""
    return t.ZigbeePacket(
        src=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=DEFAULT_NWK),
        src_ep=src_ep,
        dst=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=t.NWK(0x0000)),
        dst_ep=dst_ep,
        profile_id=0x0104,
        cluster_id=cluster_id,
        data=t.SerializableBytes(data),
        lqi=200,
        rssi=-60,
    )


def livolo_device(zigpy_device_from_v2_quirk):
    """Return a quirked generic TI0001 device."""
    return zigpy_device_from_v2_quirk(
        "LIVOLO",
        "TI0001" + " " * 10,
        endpoint_ids=[6],
        cluster_ids=SIGNATURE_CLUSTERS,
        ieee=IEEE,
        nwk=DEFAULT_NWK,
    )


async def test_onoff_read_response_resolves_the_pending_read(
    zigpy_device_from_v2_quirk,
) -> None:
    """The standard read poll gets its response (the frame is not swallowed)."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]
    onoff = device.endpoints[6].in_clusters[0x0006]

    sent: list[dict[str, Any]] = []

    async def fake_request(**kwargs) -> tuple[foundation.Status, None]:
        sent.append(kwargs)
        return foundation.Status.SUCCESS, None

    device.application.request = fake_request

    task = asyncio.create_task(onoff.read_attributes([0x0000]))
    try:
        for _ in range(10):
            await asyncio.sleep(0)
            if sent:
                break
        assert sent, "the read request was not sent"

        tsn = sent[0]["sequence"]
        payload = bytes([0x18, tsn, 0x01]) + bytes.fromhex("0000001001")
        device.packet_received(make_packet(payload, cluster_id=0x0006))

        success, failure = await asyncio.wait_for(task, 1)
        assert failure == {}
        assert bool(success[0x0000]) is True
        assert cluster.get("left") is True
        assert cluster.get("right") is False
    finally:
        await cluster.stop_polling()


async def test_packet_starts_the_state_poll(zigpy_device_from_v2_quirk) -> None:
    """Any traffic from the device starts the poll (also after an HA restart)."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0001, 11])))

    try:
        poll_task = cluster._poll_task
        assert poll_task is not None
        assert not poll_task.done()
    finally:
        await cluster.stop_polling()


def test_info_frame_sets_device_type_on_real_packet(
    zigpy_device_from_v2_quirk,
) -> None:
    """The information frame is consumed from a real packet."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(make_packet(info_frame(int(LivoloDeviceType.SWITCH_2GANG))))

    assert cluster.device_type is LivoloDeviceType.SWITCH_2GANG
    assert cluster.get("device_type") == int(LivoloDeviceType.SWITCH_2GANG)


def test_physical_press_updates_switches(zigpy_device_from_v2_quirk) -> None:
    """A physical press is decoded into the gang attributes and emits events."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    events: list[tuple[str | None, object]] = []
    cluster.on_event(
        zigpy.zcl.AttributeUpdatedEvent.event_type,
        lambda event: events.append((event.attribute_name, event.value)),
    )

    device.packet_received(make_packet(info_frame(int(LivoloDeviceType.SWITCH))))
    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0001, 11])))

    assert cluster.get("left") is True
    assert cluster.get("right") is False
    assert ("left", True) in events

    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0000, 11])))

    assert cluster.get("left") is False
    assert ("left", False) in events


def test_physical_press_updates_two_gangs(zigpy_device_from_v2_quirk) -> None:
    """Both gangs follow the status bits."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(make_packet(info_frame(int(LivoloDeviceType.SWITCH_2GANG))))
    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0010, 11])))

    assert cluster.get("left") is False
    assert cluster.get("right") is True


def test_packet_updates_last_seen(zigpy_device_from_v2_quirk) -> None:
    """Consumed frames still refresh the link metrics of the device."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    packet = make_packet(state_frame([7, 1, 6, 1, 0b0001, 11]))

    device.packet_received(packet)

    assert device.last_seen == packet.timestamp.timestamp()
    assert device.lqi == 200
    assert device.rssi == -60


def test_frame_to_coordinator_endpoint_is_handled(
    zigpy_device_from_v2_quirk,
) -> None:
    """Frames addressed to coordinator endpoint 1 are handled as well."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0001, 11]), dst_ep=1))

    assert cluster.get("left") is True


def test_state_frame_to_endpoint_8_is_handled(zigpy_device_from_v2_quirk) -> None:
    """The device pushes its state frames to coordinator endpoint 8."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0010, 11]), dst_ep=8))

    assert cluster.get("left") is False
    assert cluster.get("right") is True


def test_state_frame_marks_the_device_as_reporting(
    zigpy_device_from_v2_quirk,
) -> None:
    """A frame with the gang state answers the previous query."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    cluster._last_query = 1.0
    assert cluster._query_was_answered(cluster._last_query) is False

    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0001, 11]), dst_ep=8))

    assert cluster._last_state_frame is not None
    assert cluster._query_was_answered(cluster._last_query) is True


def test_source_endpoint_does_not_matter(zigpy_device_from_v2_quirk) -> None:
    """The device sometimes answers from another endpoint; accept it anyway."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(make_packet(state_frame([7, 1, 6, 1, 0b0001, 11]), src_ep=1))

    assert cluster.get("left") is True


def test_standard_onoff_report_is_decoded(zigpy_device_from_v2_quirk) -> None:
    """Some firmwares report the gang bitfield on the standard OnOff cluster."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    # ZCL header (fc=0x10, tsn, Report Attributes) + attr 0x0000, data8, 0x01
    payload = bytes.fromhex("10420a00000801")
    device.packet_received(make_packet(payload, cluster_id=0x0006))

    assert cluster.get("left") is True
    assert cluster.get("right") is False


def test_raw_frame_on_onoff_cluster_is_handled(
    zigpy_device_from_v2_quirk,
) -> None:
    """Some firmwares send the proprietary frame on cluster 0x0006."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    device.packet_received(
        make_packet(state_frame([7, 1, 6, 1, 0b0001, 11]), cluster_id=0x0006)
    )

    assert cluster.get("left") is True


def test_onoff_report_uint16_is_decoded(zigpy_device_from_v2_quirk) -> None:
    """The bitfield is accepted whatever the one or two byte ZCL type is."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    # attr 0x0000, type 0x21 (uint16), value 0x0002
    payload = bytes.fromhex("18420a0000210200")
    device.packet_received(make_packet(payload, cluster_id=0x0006))

    assert cluster.get("right") is True
    assert cluster.get("left") is False


def test_onoff_report_with_extra_attribute_is_decoded(
    zigpy_device_from_v2_quirk,
) -> None:
    """A preceding unrelated attribute does not hide the on/off value."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    # attr 0x4000 (bool, 0x01) then attr 0x0000 (bool, 0x01)
    payload = bytes.fromhex("18420a0040100100001001")
    device.packet_received(make_packet(payload, cluster_id=0x0006))

    assert cluster.get("left") is True


# ---------------------------------------------------------------------------
# ZHA device startup hook
# ---------------------------------------------------------------------------


def test_start_poll_uses_the_livolo_cluster(zigpy_device_from_v2_quirk) -> None:
    """The poll starts on the Livolo cluster, not on the standard ones."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]
    cluster.start_polling = MagicMock()

    zha_device = MagicMock()
    # The real mapping includes endpoint 0 (the ZDO), which must be skipped.
    zha_device.device.endpoints = device.endpoints

    LivoloZhaDevice._start_livolo_poll(zha_device)

    cluster.start_polling.assert_called_once_with(poll_now=True)


async def test_async_initialize_starts_the_poll(monkeypatch) -> None:
    """ZHA initializes every device on startup: poll right away."""
    started: list[bool] = []
    monkeypatch.setattr("zha.zigbee.device.ZigbeeDevice.async_initialize", AsyncMock())
    monkeypatch.setattr(
        LivoloZhaDevice, "_start_livolo_poll", lambda self: started.append(True)
    )

    await LivoloZhaDevice.async_initialize(object.__new__(LivoloZhaDevice))

    assert started == [True]


# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------


def test_parse_info_frame_unknown_device_type() -> None:
    """Device type 0 means unknown and must not be exposed as a state."""
    frame = parse_frame(info_frame(int(LivoloDeviceType.UNKNOWN)))
    assert frame is not None
    assert frame.kind is FrameKind.INFO
    assert frame.device_type is None
    assert frame.attributes == {}


async def test_handle_state_frame_dp1_sends_the_keepalive() -> None:
    """A dp 1 state frame schedules the pairing handshake."""
    cluster, device = make_cluster()

    assert cluster.handle_livolo_frame(state_frame([1, 1, 6, 1, 0, 11])) is True

    for _ in range(10):
        await asyncio.sleep(0)
        if frames(device):
            break

    assert frames(device) == [read_response_frame()]


async def test_prevent_disconnect_ignores_other_data_points() -> None:
    """Only data point 1 needs the keep-alive response."""
    cluster, device = make_cluster()
    frame = parse_frame(state_frame([2, 1, 6, 1, 0, 11]))
    assert frame is not None

    await cluster._prevent_disconnect(frame)

    assert frames(device) == []


async def test_read_attributes_mixes_virtual_and_passthrough(monkeypatch) -> None:
    """Unknown and non-virtual attributes are forwarded to zigpy."""
    cluster, _ = make_cluster()
    forwarded: list[list[Any]] = []

    async def super_read(self, attributes, **kwargs):
        forwarded.append(attributes)
        return {0x9999: 7}, {0x9998: "unsupported"}

    monkeypatch.setattr(CustomCluster, "read_attributes", super_read)

    success, failure = await cluster.read_attributes(
        ["left", 0x9999, "battery_voltage"]
    )

    assert success["left"] is False
    assert success[0x9999] == 7
    assert failure == {0x9998: "unsupported"}
    assert forwarded == [[0x9999, "battery_voltage"]]


async def test_write_attributes_mixes_virtual_and_passthrough(monkeypatch) -> None:
    """A mixed write keeps the vendor frames and forwards the rest."""
    cluster, device = make_cluster()
    forwarded: list[dict[Any, Any]] = []

    async def super_write(self, attributes, **kwargs):
        forwarded.append(attributes)
        return [
            [
                foundation.WriteAttributesStatusRecord(
                    status=foundation.Status.SUCCESS, attrid=attr
                )
                for attr in attributes
            ]
        ]

    monkeypatch.setattr(CustomCluster, "write_attributes", super_write)

    result = await cluster.write_attributes(
        {
            "left": True,
            0x9999: 1,
            PowerConfiguration.AttributeDefs.battery_voltage.id: 30,
        }
    )

    assert frames(device) == [
        bytes.fromhex("010002"),
        bytes.fromhex("0142046c010000"),
        bytes.fromhex("7cd21ae9020100010100000000000000"),
    ]
    assert forwarded == [
        {
            0x9999: 1,
            PowerConfiguration.AttributeDefs.battery_voltage.id: 30,
        }
    ]
    assert cluster.get("left") is True
    assert {record.attrid for record in result[0]} == {
        ATTR_LEFT,
        0x9999,
        PowerConfiguration.AttributeDefs.battery_voltage.id,
    }


async def test_apply_custom_configuration_tolerates_failures(monkeypatch) -> None:
    """A failed handshake, poll or reporting setup must not break the setup."""
    cluster, _ = make_cluster()
    monkeypatch.setattr(cluster, "send_keepalive", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(cluster, "poll", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(
        cluster,
        "configure_standard_reporting",
        AsyncMock(side_effect=RuntimeError),
    )

    try:
        await cluster.apply_custom_configuration()
    finally:
        await cluster.stop_polling()

    cluster.send_keepalive.assert_awaited_once()
    cluster.poll.assert_awaited_once()
    cluster.configure_standard_reporting.assert_awaited_once()


async def test_configure_standard_reporting_ignores_failures() -> None:
    """Binding and reporting are optional and their errors are swallowed."""

    async def failing_bind(cluster):
        raise RuntimeError("bind failed")

    cluster, _ = make_cluster()
    onoff = with_onoff(cluster, FakeOnOff())
    cluster.endpoint.device.zdo = SimpleNamespace(bind=failing_bind)
    onoff.configure_reporting = AsyncMock(side_effect=RuntimeError("report failed"))

    await cluster.configure_standard_reporting()

    onoff.configure_reporting.assert_awaited_once()


async def test_stop_polling_ignores_a_finished_task() -> None:
    """Stopping a poll that already exited is a no-op."""
    cluster, _ = make_cluster()
    task = asyncio.get_running_loop().create_task(asyncio.sleep(0))
    await task
    cluster._poll_task = task

    await cluster.stop_polling()

    assert cluster._poll_task is None


async def test_poll_loop_stops_when_the_device_is_gone(monkeypatch) -> None:
    """The periodic poll exits when the device was removed."""
    monkeypatch.setattr("zhaquirks.livolo.cluster.LIVOLO_POLL_INTERVAL", 0)
    cluster, _ = make_cluster()
    monkeypatch.setattr(cluster, "_is_attached", lambda: False)

    cluster.start_polling()
    task = cluster._poll_task
    for _ in range(5):
        await asyncio.sleep(0)

    assert task is not None
    assert task.done()


async def test_poll_loop_keeps_running_after_an_error(monkeypatch) -> None:
    """A failed poll is logged and the next interval is scheduled."""
    monkeypatch.setattr("zhaquirks.livolo.cluster.LIVOLO_POLL_INTERVAL", 0)
    cluster, _ = make_cluster()
    monkeypatch.setattr(cluster, "poll", AsyncMock(side_effect=RuntimeError))

    cluster.start_polling()
    task = cluster._poll_task
    try:
        for _ in range(10):
            await asyncio.sleep(0)
        assert task is not None
        assert not task.done()
    finally:
        await cluster.stop_polling()


async def test_is_attached_checks_the_application() -> None:
    """A device that is no longer in the application is detached."""
    cluster, device = make_cluster()
    application = with_application(cluster)

    assert cluster._is_attached() is False

    application.devices[device.ieee] = device
    assert cluster._is_attached() is True


async def test_read_onoff_state_survives_a_failed_request() -> None:
    """A transport error during the fallback read is not fatal."""
    cluster, _ = make_cluster()
    with_onoff(cluster, FakeOnOff(error=RuntimeError("no reply")))

    assert await cluster.read_onoff_state() is False


async def test_write_device_type_only_updates_the_cache() -> None:
    """The read-only device type is never sent to the device."""
    cluster, device = make_cluster()

    result = await cluster.write_attributes({"device_type": 2})

    assert frames(device) == []
    assert cluster.get("device_type") == 2
    assert result[0][0].status is foundation.Status.SUCCESS


async def test_refresh_polls_the_device() -> None:
    """The Refresh button sends the same toggle as the periodic poll."""
    cluster, device = make_cluster()

    await cluster.refresh()

    assert frames(device) == [bytes.fromhex("010002")]


async def test_send_uses_a_sequence_when_none_is_given() -> None:
    """Raw frames always carry a transaction sequence number."""
    cluster, device = make_cluster()

    await cluster._send(0x0006, bytes.fromhex("010002"))

    assert device.calls[0]["sequence"] == 0x42


async def test_ensure_source_endpoint_handles_a_registration_error() -> None:
    """A radio that refuses endpoint 8 keeps using the generic transport."""
    cluster, _ = make_cluster()
    application = with_application(cluster)

    async def add_endpoint(descriptor):
        raise RuntimeError("cannot register")

    application.add_endpoint = add_endpoint

    assert await cluster.ensure_source_endpoint() is False


async def test_endpoint_8_falls_back_when_the_raw_send_fails() -> None:
    """An exception in the raw transport still sends the frame via zigpy."""

    class FailingZNP:
        async def request(self, request):
            raise RuntimeError("raw send failed")

    cluster, device = make_cluster()
    with_application(cluster, znp=FailingZNP())

    await cluster.poll()

    assert frames(device)[0] == bytes.fromhex("010002")
    assert device.calls[0]["src_ep"] == 8


def test_onoff_frame_that_is_not_zcl(zigpy_device_from_v2_quirk) -> None:
    """A non-ZCL frame on the OnOff cluster is ignored."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(b"\x00\x00") is False


def test_onoff_frame_with_an_unknown_command(
    zigpy_device_from_v2_quirk,
) -> None:
    """Only report and read-response commands carry the bitfield."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("180000")) is False


def test_onoff_report_with_a_truncated_value(
    zigpy_device_from_v2_quirk,
) -> None:
    """A value that does not fit in the payload is ignored."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("18200a000010")) is False


def test_onoff_report_with_an_unsupported_type(zigpy_device_from_v2_quirk) -> None:
    """An unknown ZCL type cannot be decoded and is ignored."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("18200a000000")) is False


def test_onoff_report_without_the_onoff_attribute(
    zigpy_device_from_v2_quirk,
) -> None:
    """A report without attribute 0x0000 has no gang state."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("18200a01001001")) is False


def test_onoff_read_response_skips_failed_attributes(
    zigpy_device_from_v2_quirk,
) -> None:
    """Unsupported attributes in a read response are skipped."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    # attr 0x0001 fails, then attr 0x0000 (bool, true) succeeds.
    payload = bytes.fromhex("1820010100010000001001")
    assert device._handle_onoff_frame(payload) is True
    assert cluster.get("left") is True


def test_onoff_read_response_truncated(zigpy_device_from_v2_quirk) -> None:
    """A truncated read response is ignored."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("182001000000")) is False


def test_onoff_read_response_unsupported_type(
    zigpy_device_from_v2_quirk,
) -> None:
    """A read response with an unknown type is ignored."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("182001000000FF01")) is False


def test_onoff_read_response_with_a_preceding_attribute(
    zigpy_device_from_v2_quirk,
) -> None:
    """A successful unrelated attribute does not hide the on/off value."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[6].in_clusters[0x0001]

    payload = bytes.fromhex("18200101000010010000001001")
    assert device._handle_onoff_frame(payload) is True
    assert cluster.get("left") is True


def test_onoff_read_response_without_the_onoff_attribute(
    zigpy_device_from_v2_quirk,
) -> None:
    """A read response with other attributes only has no gang state."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_onoff_frame(bytes.fromhex("1820010100001001")) is False


def test_onoff_frame_without_livolo_cluster(zigpy_device_from_v2_quirk) -> None:
    """The OnOff bitfield is ignored when the Livolo cluster is absent."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    device.endpoints.pop(6)

    assert device._handle_onoff_frame(bytes.fromhex("18200a00001001")) is False


def test_raw_frame_without_livolo_cluster(zigpy_device_from_v2_quirk) -> None:
    """A raw frame is ignored when the Livolo cluster is absent."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    device.endpoints.pop(6)

    assert device._handle_raw_frame(bytes.fromhex("7ad1") + b"\x00" * 14) is False


def test_unhandled_raw_frame(zigpy_device_from_v2_quirk) -> None:
    """A frame with a Livolo prefix but no known header is left to zigpy."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert device._handle_raw_frame(bytes.fromhex("7a00") + b"\x00" * 14) is False


def test_non_onoff_cluster_packet_is_not_consumed(
    zigpy_device_from_v2_quirk,
) -> None:
    """Packets on unrelated clusters keep the normal zigpy handling."""
    device = livolo_device(zigpy_device_from_v2_quirk)

    assert (
        device._handle_livolo_packet(make_packet(b"\x00" * 16, cluster_id=0x0000))
        is False
    )


def test_livolo_cluster_missing(zigpy_device_from_v2_quirk) -> None:
    """The lookup returns None when the endpoint is gone."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    device.endpoints.pop(6)

    assert device._livolo_cluster() is None


async def test_packet_processing_errors_fall_back_to_zigpy(
    zigpy_device_from_v2_quirk, monkeypatch
) -> None:
    """An exception in the Livolo parser never breaks packet processing."""
    device = livolo_device(zigpy_device_from_v2_quirk)
    monkeypatch.setattr(device, "_start_polling", lambda: None)
    monkeypatch.setattr(
        device, "_handle_livolo_packet", MagicMock(side_effect=RuntimeError)
    )

    device.packet_received(make_packet(b"\x00" * 16))


def test_packet_data_accepts_raw_bytes() -> None:
    """The packet payload can be a plain bytes object."""
    assert _packet_data(SimpleNamespace(data=b"\x01\x02")) == b"\x01\x02"


# ---------------------------------------------------------------------------
# Real device diagnostics
# ---------------------------------------------------------------------------


async def test_diagnostics_device_decodes_a_state_frame():
    """The quirk-loaded device decodes the proprietary state from a real frame."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "livolo-ti0001-0x00000000.json", DEVICE_REGISTRY
        )
        zigpy_device = device.device
        cluster = zigpy_device.endpoints[6].in_clusters[0x0001]

        try:
            zigpy_device.packet_received(
                make_packet(state_frame([7, 1, 6, 1, 0b0010, 11]), dst_ep=8)
            )
            await gateway.async_block_till_done()

            left = device.get_platform_entity(
                Platform.SWITCH,
                unique_id="00:12:4b:00:18:03:8d:d6-6-left",
            )
            right = device.get_platform_entity(
                Platform.SWITCH,
                unique_id="00:12:4b:00:18:03:8d:d6-6-right",
            )

            assert left.is_on is False
            assert right.is_on is True
        finally:
            await cluster.stop_polling()
