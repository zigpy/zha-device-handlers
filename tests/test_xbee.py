"""Test XBee device."""

import asyncio
from collections.abc import Callable, Iterator
from unittest import mock

import pytest
from zha.zigbee.endpoint import Endpoint
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import AnalogOutput, Basic, LevelControl, OnOff

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.const import ENDPOINTS, PROFILE_ID
from zhaquirks.xbee import (
    XBEE_AT_ENDPOINT,
    XBEE_AT_REQUEST_CLUSTER,
    XBEE_AT_RESPONSE_CLUSTER,
    XBEE_DATA_CLUSTER,
    XBEE_DATA_ENDPOINT,
    XBEE_IO_CLUSTER,
    XBEE_PROFILE_ID,
    XBeeCommon,
)
from zhaquirks.xbee.xbee3_io import XBee3Sensor
from zhaquirks.xbee.xbee_io import XBeeSensor

zhaquirks.setup()


@pytest.fixture(
    params=[
        pytest.param(XBeeSensor, id="xbee2"),
        pytest.param(XBee3Sensor, id="xbee3"),
    ]
)
def xbee_device(
    request: pytest.FixtureRequest,
    zigpy_device_from_quirk: Callable[[type[XBeeCommon]], XBeeCommon],
) -> XBeeCommon:
    """Create an XBee device with the requested quirk."""
    return zigpy_device_from_quirk(request.param)


@pytest.fixture
def zha_event_listener(xbee_device: XBeeCommon) -> Iterator[mock.Mock]:
    """Listen for quirk events forwarded through a real ZHA endpoint."""
    device = mock.Mock(unique_id=str(xbee_device.ieee))
    endpoint = Endpoint.new(xbee_device.endpoints[XBEE_DATA_ENDPOINT], device)
    yield device.emit_zha_event
    endpoint.on_remove()


def test_endpoint_profiles(xbee_device: XBeeCommon) -> None:
    """Expose the event relay as ZHA while preserving the XBee wire signatures."""
    assert (
        xbee_device.signature[ENDPOINTS][XBEE_DATA_ENDPOINT][PROFILE_ID]
        == XBEE_PROFILE_ID
    )
    assert (
        xbee_device.signature[ENDPOINTS][XBEE_AT_ENDPOINT][PROFILE_ID]
        == XBEE_PROFILE_ID
    )
    assert xbee_device.endpoints[XBEE_DATA_ENDPOINT].profile_id == zha.PROFILE_ID
    assert xbee_device.endpoints[XBEE_AT_ENDPOINT].profile_id == XBEE_PROFILE_ID


async def test_basic_cluster(zigpy_device_from_quirk):
    """Test Basic cluster."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)
    assert xbee3_device.model == "XBee3"

    basic_cluster = xbee3_device.endpoints[XBEE_DATA_ENDPOINT].in_clusters[
        Basic.cluster_id
    ]

    # Check mandatory attributes
    succ, fail = await basic_cluster.read_attributes(("zcl_version", "power_source"))
    assert succ["zcl_version"] == 2
    assert succ["power_source"] == Basic.PowerSource.Unknown


async def test_digital_output(zigpy_device_from_quirk):
    """Test XBeeOnOff cluster."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)
    onoff_cluster = xbee3_device.endpoints[0xD0].in_clusters[OnOff.cluster_id]

    with mock.patch.object(
        xbee3_device.application,
        "remote_at_command",
        create=True,
        new_callable=mock.AsyncMock,
    ) as m1:
        # Turn the switch on
        _, status = await onoff_cluster.command(1)

        m1.assert_awaited_once()
        assert m1.await_args[0][1] == "D0"
        assert m1.await_args[0][2] == 5

        succ, fail = await onoff_cluster.read_attributes(("on_off",))
        assert succ["on_off"] == 1
        m1.reset_mock()

        # Turn the switch off
        _, status = await onoff_cluster.command(0)

        m1.assert_awaited_once()
        assert m1.await_args[0][1] == "D0"
        assert m1.await_args[0][2] == 4
        m1.reset_mock()

        succ, fail = await onoff_cluster.read_attributes(("on_off",))
        assert succ["on_off"] == 0

        # Toggle it on and off again
        rsp = await onoff_cluster.toggle()

        assert rsp.status == foundation.Status.SUCCESS
        assert rsp.command_id == OnOff.ServerCommandDefs.toggle.id
        m1.assert_awaited_once()
        assert m1.await_args[0][1] == "D0"
        assert m1.await_args[0][2] == 5
        assert onoff_cluster.get("on_off") == 1
        m1.reset_mock()

        await onoff_cluster.toggle()

        m1.assert_awaited_once()
        assert m1.await_args[0][2] == 4
        assert onoff_cluster.get("on_off") == 0
        m1.reset_mock()

        # Toggling a pin with an unknown state turns it on
        other_cluster = xbee3_device.endpoints[0xD1].in_clusters[OnOff.cluster_id]
        assert other_cluster.get("on_off") is None
        await other_cluster.toggle()

        m1.assert_awaited_once()
        assert m1.await_args[0][1] == "D1"
        assert m1.await_args[0][2] == 5
        assert other_cluster.get("on_off") == 1
        m1.reset_mock()

        # Other commands aren't supported and send nothing
        with mock.patch.object(onoff_cluster, "request") as request:
            rsp = await onoff_cluster.on_with_timed_off(
                on_off_control=0, on_time=10, off_wait_time=0
            )

        assert rsp.status == foundation.Status.UNSUP_CLUSTER_COMMAND
        request.assert_not_called()
        m1.assert_not_awaited()

    # Commands sent before the previous AT command is answered wait for it
    other_cluster = xbee3_device.endpoints[0xD2].in_clusters[OnOff.cluster_id]
    pending = []

    async def remote_at_command(*args, **kwargs):
        future = asyncio.get_running_loop().create_future()
        pending.append(future)
        await future

    with mock.patch.object(
        xbee3_device.application,
        "remote_at_command",
        create=True,
        new_callable=mock.AsyncMock,
        side_effect=remote_at_command,
    ) as m1:
        tasks = [
            asyncio.create_task(other_cluster.on()),
            asyncio.create_task(other_cluster.toggle()),
            asyncio.create_task(other_cluster.toggle()),
        ]

        for _ in tasks:
            for _ in range(10):
                await asyncio.sleep(0)
            assert len(pending) == 1
            pending.pop().set_result(None)

        await asyncio.gather(*tasks)

    assert [call[0][2] for call in m1.call_args_list] == [5, 4, 5]
    assert other_cluster.get("on_off") == 1


async def test_analog_output(zigpy_device_from_quirk):
    """Test XBeePWM cluster."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)
    pwm_cluster = xbee3_device.endpoints[0xDA].in_clusters[AnalogOutput.cluster_id]

    # Check mandatory attributes
    succ, fail = await pwm_cluster.read_attributes(
        (
            "max_present_value",
            "min_present_value",
            "out_of_service",
            "resolution",
            "status_flags",
        )
    )
    assert succ["max_present_value"] == 1023.0
    assert succ["min_present_value"] == 0.0
    assert succ["out_of_service"] == 0
    assert succ["resolution"] == 1.0
    assert succ["status_flags"] == 0

    with mock.patch.object(
        xbee3_device.application,
        "remote_at_command",
        create=True,
        new_callable=mock.AsyncMock,
    ) as m1:
        # Write value
        (status,) = await pwm_cluster.write_attributes({"present_value": 122.9})

        assert m1.await_count == 2
        assert m1.await_args_list[0][0][1] == "M0"
        assert m1.await_args_list[0][0][2] == 123
        assert m1.await_args_list[1][0][1] == "P0"
        assert m1.await_args_list[1][0][2] == 2
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]
        m1.reset_mock()

        # Write value with numeric attribute id
        (status,) = await pwm_cluster.write_attributes({0x0055: 234})

        assert m1.await_count == 2
        assert m1.await_args_list[0][0][1] == "M0"
        assert m1.await_args_list[0][0][2] == 234
        assert m1.await_args_list[1][0][1] == "P0"
        assert m1.await_args_list[1][0][2] == 2
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]
        m1.reset_mock()

        # Read value
        m1.configure_mock(return_value=345)

        succ, fail = await pwm_cluster.read_attributes(("present_value",))

        assert succ["present_value"] == 345.0
        m1.assert_awaited_once()
        assert m1.await_args[0][1] == "M0"
        assert len(m1.await_args[0]) == 2
        m1.reset_mock()


async def test_send_serial_data(xbee_device: XBeeCommon) -> None:
    """Test sending serial data to XBee device."""

    xbee_device.application.request.reset_mock()

    # Send serial data
    _, status = (
        await xbee_device.endpoints[XBEE_DATA_ENDPOINT]
        .out_clusters[XBEE_DATA_CLUSTER]
        .command(0, "Test UART data")
    )

    xbee_device.application.request.assert_awaited_once_with(
        xbee_device,
        XBEE_PROFILE_ID,
        XBEE_DATA_CLUSTER,
        XBEE_DATA_ENDPOINT,
        XBEE_DATA_ENDPOINT,
        1,
        b"Test UART data",
        expect_reply=False,
    )
    assert status == foundation.Status.SUCCESS


async def test_receive_serial_data(
    xbee_device: XBeeCommon, zha_event_listener: mock.Mock
) -> None:
    """Test receiving serial data to XBee device."""

    listener = mock.MagicMock()
    xbee_device.endpoints[XBEE_DATA_ENDPOINT].out_clusters[
        LevelControl.cluster_id
    ].add_listener(listener)

    # Receive serial data
    xbee_device.packet_received(
        t.ZigbeePacket(
            profile_id=XBEE_PROFILE_ID,
            cluster_id=XBEE_DATA_CLUSTER,
            src_ep=XBEE_DATA_ENDPOINT,
            dst_ep=XBEE_DATA_ENDPOINT,
            data=t.SerializableBytes(b"Test UART data"),
        )
    )

    listener.zha_send_event.assert_called_once_with(
        "receive_data", {"data": "Test UART data"}
    )

    zha_event_listener.assert_called_once_with(
        {
            "unique_id": f"{xbee_device.ieee}:232:0x0008_CLIENT",
            "endpoint_id": XBEE_DATA_ENDPOINT,
            "cluster_id": LevelControl.cluster_id,
            "command": "receive_data",
            "args": {"data": "Test UART data"},
            "params": {},
        }
    )


@pytest.mark.parametrize(
    "command_id, request_value, request_data, response_data, response_command, response_value",
    (
        # Read positive int16_t argument
        (
            67,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeTP",
            b"\x01TP\x00\x00\x18",
            "tp_command_response",
            24,
        ),
        # Read negative int16_t argument
        (
            67,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeTP",
            b"\x01TP\x00\xff\xfc",
            "tp_command_response",
            -4,
        ),
        # Read string argument
        (
            8,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeNI",
            b"\x01NI\x00My Test XBee Device",
            "ni_command_response",
            b"My Test XBee Device",
        ),
        # Write string argument
        (
            8,
            b"My Test XBee Device",  # TODO: Check how hass sends strings in zha.issue_zigbee_cluster_command
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeNIMy Test XBee Device",
            b"\x01NI\x00",
            "ni_command_response",
            None,
        ),
        # Read uint64_t argument
        (
            15,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeOP",
            b"\x01OP\x00\xff\xee\xdd\xcc\xbb\xaa\x99\x88",
            "op_command_response",
            0xFFEEDDCCBBAA9988,
        ),
        # Write uint64_t argument
        (
            15,
            0xFEDCBA9876543210,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeOP\xfe\xdc\xba\x98\x76\x54\x32\x10",
            b"\x01OP\x00",
            "op_command_response",
            None,
        ),
        # Read uint32_t argument
        (
            1,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeDH",
            b"\x01DH\x00\xff\xee\xdd\xcc",
            "dh_command_response",
            0xFFEEDDCC,
        ),
        # Write uint32_t argument
        (
            2,
            0,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeDL\x00\x00\x00\x00",
            b"\x01DL\x00",
            "dl_command_response",
            None,
        ),
        # Read uint16_t argument
        (
            65,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfe%V",
            b"\x01%V\x00\x0c\xe4",
            "percentv_command_response",
            3300,
        ),
        # Write uint16_t argument
        (
            66,
            2700,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeV+\x0a\x8c",
            b"\x01V+\x00",
            "vplus_command_response",
            None,
        ),
        # Read uint8_t argument
        (
            54,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeP0",
            b"\x01P0\x00\x00",
            "p0_command_response",
            0,
        ),
        # Write uint8_t argument
        (
            46,
            5,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeD0\x05",
            b"\x01D0\x00",
            "d0_command_response",
            None,
        ),
        # Read bool argument
        (
            31,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfePM",
            b"\x01PM\x00\x00",
            "pm_command_response",
            False,
        ),
        # Write bool argument
        (
            31,
            True,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfePM\x01",
            b"\x01PM\x00",
            "pm_command_response",
            None,
        ),
        # Command with no arguments
        (
            93,
            None,
            b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeAS",
            b"\x01AS\x00",
            "as_command_response",
            None,
        ),
    ),
)
async def test_remote_at_non_native(
    xbee_device: XBeeCommon,
    zha_event_listener: mock.Mock,
    command_id: int,
    request_value: int | bytes | None,
    request_data: bytes,
    response_data: bytes,
    response_command: str,
    response_value: int | bytes | None,
) -> None:
    """Test remote AT commands with non-XBee coordinator."""

    listener = mock.MagicMock()
    xbee_device.endpoints[XBEE_DATA_ENDPOINT].out_clusters[
        LevelControl.cluster_id
    ].add_listener(listener)

    def mock_at_response(*args: object, **kwargs: object) -> object:
        """Simulate remote AT command response from device."""
        xbee_device.packet_received(
            t.ZigbeePacket(
                profile_id=XBEE_PROFILE_ID,
                cluster_id=XBEE_AT_RESPONSE_CLUSTER,
                src_ep=XBEE_AT_ENDPOINT,
                dst_ep=XBEE_AT_ENDPOINT,
                data=t.SerializableBytes(response_data),
            )
        )
        return mock.DEFAULT

    xbee_device.application.request.reset_mock()
    xbee_device.application.request.configure_mock(side_effect=mock_at_response)

    # Send remote AT command request
    _, status = (
        await xbee_device.endpoints[XBEE_AT_ENDPOINT]
        .out_clusters[XBEE_AT_REQUEST_CLUSTER]
        .command(command_id, request_value)
    )

    xbee_device.application.request.configure_mock(side_effect=None)

    xbee_device.application.request.assert_awaited_once_with(
        xbee_device,
        XBEE_PROFILE_ID,
        XBEE_AT_REQUEST_CLUSTER,
        XBEE_AT_ENDPOINT,
        XBEE_AT_ENDPOINT,
        1,
        request_data,
        expect_reply=False,
    )
    assert status == foundation.Status.SUCCESS
    listener.zha_send_event.assert_called_once_with(
        response_command, {"response": response_value}
    )

    zha_event_listener.assert_called_once_with(
        {
            "unique_id": f"{xbee_device.ieee}:232:0x0008_CLIENT",
            "endpoint_id": XBEE_DATA_ENDPOINT,
            "cluster_id": LevelControl.cluster_id,
            "command": response_command,
            "args": {"response": response_value},
            "params": {},
        }
    )


@pytest.fixture
def xbee_at_requests(
    xbee_device: XBeeCommon,
) -> Iterator[asyncio.Queue[tuple[XBeeCommon, bytes]]]:
    """Capture outgoing AT requests without completing their responses."""
    requests: asyncio.Queue[tuple[XBeeCommon, bytes]] = asyncio.Queue()

    async def send_request(
        device: XBeeCommon,
        profile: int,
        cluster: int,
        source_endpoint: int,
        destination_endpoint: int,
        sequence: int,
        data: bytes,
        **kwargs: object,
    ) -> None:
        requests.put_nowait((device, data))

    with mock.patch.object(
        xbee_device.application, "request", side_effect=send_request
    ):
        yield requests


def _receive_at_response(device: XBeeCommon, data: bytes) -> None:
    """Deliver a raw XBee AT response through the quirk's packet decoder."""
    device.packet_received(
        t.ZigbeePacket(
            profile_id=XBEE_PROFILE_ID,
            cluster_id=XBEE_AT_RESPONSE_CLUSTER,
            src_ep=XBEE_AT_ENDPOINT,
            dst_ep=XBEE_AT_ENDPOINT,
            data=t.SerializableBytes(data),
        )
    )


@pytest.mark.parametrize(
    "reply_order",
    [
        pytest.param((0, 1), id="first-device-first"),
        pytest.param((1, 0), id="second-device-first"),
    ],
)
async def test_remote_at_concurrent_devices(
    xbee_device: XBeeCommon,
    zigpy_device_from_quirk: Callable[..., XBeeCommon],
    xbee_at_requests: asyncio.Queue[tuple[XBeeCommon, bytes]],
    reply_order: tuple[int, int],
) -> None:
    """Devices using the same frame ID receive only their own AT responses."""
    second_device = zigpy_device_from_quirk(
        type(xbee_device),
        ieee=t.EUI64.convert("00:13:a2:00:41:98:23:f9"),
        nwk=t.NWK(0x5678),
    )
    first_request = asyncio.create_task(xbee_device.remote_at("M0"))
    _, first_data = await xbee_at_requests.get()
    second_request = asyncio.create_task(second_device.remote_at("M1"))
    _, second_data = await xbee_at_requests.get()
    try:
        assert first_data[3] == second_data[3] == 1
        replies = (
            (xbee_device, b"\x01M0\x00\x00\x7b"),
            (second_device, b"\x01M1\x00\x03\x15"),
        )
        for index in reply_order:
            _receive_at_response(*replies[index])
        first_result, second_result = await asyncio.gather(
            first_request, second_request
        )
        assert (first_result, second_result) == (123, 789)
    finally:
        first_request.cancel()
        second_request.cancel()
        await asyncio.gather(first_request, second_request, return_exceptions=True)


async def test_remote_at_unmatched_response(xbee_device: XBeeCommon) -> None:
    """An unsolicited AT response is ignored."""
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x00")


async def test_remote_at_duplicate_response(
    xbee_device: XBeeCommon,
    xbee_at_requests: asyncio.Queue[tuple[XBeeCommon, bytes]],
) -> None:
    """Duplicate responses are harmless before and after request cleanup."""
    request = asyncio.create_task(xbee_device.remote_at("M0"))
    await xbee_at_requests.get()
    try:
        _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")
        _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")
        assert await request == 123
        _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")
    finally:
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)


@pytest.mark.usefixtures("xbee_at_requests")
async def test_remote_at_timeout_cleanup(xbee_device: XBeeCommon) -> None:
    """A timed-out request releases its frame ID and ignores a late response."""
    with (
        mock.patch("zhaquirks.xbee.REMOTE_AT_COMMAND_TIMEOUT", 0),
        pytest.raises(TimeoutError),
    ):
        await xbee_device.remote_at("M0")

    assert (
        not xbee_device.endpoints[XBEE_AT_ENDPOINT]
        .in_clusters[XBEE_AT_RESPONSE_CLUSTER]
        ._awaiting
    )
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


async def test_remote_at_cancellation_cleanup(
    xbee_device: XBeeCommon,
    xbee_at_requests: asyncio.Queue[tuple[XBeeCommon, bytes]],
) -> None:
    """Cancelling a request awaiting its response releases its frame ID."""
    request = asyncio.create_task(xbee_device.remote_at("M0"))
    await xbee_at_requests.get()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert (
        not xbee_device.endpoints[XBEE_AT_ENDPOINT]
        .in_clusters[XBEE_AT_RESPONSE_CLUSTER]
        ._awaiting
    )
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


@pytest.mark.parametrize(
    "responses",
    [
        pytest.param((), id="no-response"),
        pytest.param((b"\x01M0\x00\x00\x7b",), id="success-response"),
        pytest.param((b"\x01M0\x04",), id="error-response"),
    ],
)
async def test_remote_at_cancellation_during_send(
    xbee_device: XBeeCommon, responses: tuple[bytes, ...]
) -> None:
    """Cancellation during transmission clears pending state, even after a response."""
    send_started = asyncio.Event()
    send_pending = asyncio.Event()

    async def send_request(*args: object, **kwargs: object) -> None:
        for response_data in responses:
            _receive_at_response(xbee_device, response_data)
        send_started.set()
        await send_pending.wait()

    with mock.patch.object(
        xbee_device.application, "request", side_effect=send_request
    ):
        request = asyncio.create_task(xbee_device.remote_at("M0"))
        await send_started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    assert (
        not xbee_device.endpoints[XBEE_AT_ENDPOINT]
        .in_clusters[XBEE_AT_RESPONSE_CLUSTER]
        ._awaiting
    )
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


@pytest.mark.parametrize(
    "responses",
    [
        pytest.param((), id="no-response"),
        pytest.param((b"\x01M0\x00\x00\x7b",), id="success-response"),
        pytest.param((b"\x01M0\x04",), id="error-response"),
    ],
)
async def test_remote_at_send_failure_cleanup(
    xbee_device: XBeeCommon, responses: tuple[bytes, ...]
) -> None:
    """A send failure is propagated even when a response arrived first."""

    async def send_request(*args: object, **kwargs: object) -> None:
        for response_data in responses:
            _receive_at_response(xbee_device, response_data)
        raise RuntimeError("Transmission failed")

    with (
        mock.patch.object(xbee_device.application, "request", side_effect=send_request),
        pytest.raises(RuntimeError, match="^Transmission failed$"),
    ):
        await xbee_device.remote_at("M0")

    assert (
        not xbee_device.endpoints[XBEE_AT_ENDPOINT]
        .in_clusters[XBEE_AT_RESPONSE_CLUSTER]
        ._awaiting
    )
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


@pytest.mark.parametrize(
    "command_id, command, request_value, response_value",
    (
        # Read positive int16_t argument
        (67, "TP", None, 24),
        # Read negative int16_t argument
        (67, "TP", None, -4),
        # Read string argument
        (8, "NI", None, "My Test XBee Device"),
        # Write string argument
        (8, "NI", "My Test XBee Device", None),
        # Read uint64_t argument
        (15, "OP", None, 0xFFEEDDCCBBAA9988),
        # Write uint64_t argument
        (15, "OP", 0xFEDCBA9876543210, None),
        # Read uint32_t argument
        (1, "DH", None, 0xFFEEDDCC),
        # Write uint32_t argument
        (2, "DL", 0, None),
        # Read uint16_t argument
        (65, "%V", None, 3300),
        # Write uint16_t argument
        (66, "V+", 2700, None),
        # Read uint8_t argument
        (54, "P0", None, 0),
        # Write uint8_t argument
        (46, "D0", 5, None),
        # Read bool argument
        (31, "PM", None, False),
        # Write bool argument
        (31, "PM", True, None),
        # Command with no arguments
        (93, "AS", None, None),
    ),
)
async def test_remote_at_native(
    zigpy_device_from_quirk, command_id, command, request_value, response_value
):
    """Test remote AT commands with XBee coordinator."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)

    listener = mock.MagicMock()
    xbee3_device.endpoints[XBEE_DATA_ENDPOINT].out_clusters[
        LevelControl.cluster_id
    ].add_listener(listener)

    with mock.patch.object(
        xbee3_device.application,
        "remote_at_command",
        create=True,
        new_callable=mock.AsyncMock,
    ) as m1:
        m1.configure_mock(return_value=response_value)

        # Send remote AT command request
        _, status = (
            await xbee3_device.endpoints[XBEE_AT_ENDPOINT]
            .out_clusters[XBEE_AT_REQUEST_CLUSTER]
            .command(command_id, request_value)
        )

        if request_value is None:
            m1.assert_awaited_once_with(
                0x1234, command, apply_changes=True, encryption=False
            )
        else:
            m1.assert_awaited_once_with(
                0x1234, command, request_value, apply_changes=True, encryption=False
            )
        assert status == foundation.Status.SUCCESS
        listener.zha_send_event.assert_called_once_with(
            command.replace("%V", "PercentV").replace("V+", "VPlus").lower()
            + "_command_response",
            {"response": response_value},
        )


async def test_remote_at_tx_failure(zigpy_device_from_quirk):
    """Test remote AT commands with non-XBee coordinator with tx failure."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)

    listener = mock.MagicMock()
    xbee3_device.endpoints[XBEE_DATA_ENDPOINT].out_clusters[
        LevelControl.cluster_id
    ].add_listener(listener)

    def mock_at_response(*args, **kwargs):
        """Simulate remote AT command response from device."""
        xbee3_device.packet_received(
            t.ZigbeePacket(
                profile_id=XBEE_PROFILE_ID,
                cluster_id=XBEE_AT_RESPONSE_CLUSTER,
                src_ep=XBEE_AT_ENDPOINT,
                dst_ep=XBEE_AT_ENDPOINT,
                data=t.SerializableBytes(b"\x01TP\x04"),
            )
        )
        return mock.DEFAULT

    xbee3_device.application.request.reset_mock()
    xbee3_device.application.request.configure_mock(side_effect=mock_at_response)

    # Send remote AT command request
    with pytest.raises(RuntimeError) as excinfo:
        _, status = (
            await xbee3_device.endpoints[XBEE_AT_ENDPOINT]
            .out_clusters[XBEE_AT_REQUEST_CLUSTER]
            .command(67)
        )

    assert str(excinfo.value) == "AT Command response: TX_FAILURE"
    xbee3_device.application.request.configure_mock(side_effect=None)


async def test_io_sample_report(zigpy_device_from_quirk):
    """Test DigitalIOCluster cluster."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)

    digital_listeners = [
        ClusterListener(xbee3_device.endpoints[e].on_off) for e in range(0xD0, 0xDF)
    ]
    analog_listeners = [
        ClusterListener(xbee3_device.endpoints[e if e != 0xD4 else 0xD7].analog_input)
        for e in range(0xD0, 0xD5)
    ]

    #   {'digital_samples': [1, None, 0, None, 1, None, 0, None, 1, None, 0, None, 1, None, 0], 'analog_samples': [341, None, 682, None, None, None, None, 3305]}
    xbee3_device.packet_received(
        t.ZigbeePacket(
            profile_id=XBEE_PROFILE_ID,
            cluster_id=XBEE_IO_CLUSTER,
            src_ep=XBEE_DATA_ENDPOINT,
            dst_ep=XBEE_DATA_ENDPOINT,
            data=t.SerializableBytes(
                b"\x01\x55\x55\x85\x11\x11\x01\x55\x02\xaa\x0c\xe9"
            ),
        )
    )

    for i in range(len(digital_listeners)):
        assert len(digital_listeners[i].cluster_commands) == 0
        assert len(digital_listeners[i].attribute_updates) == (i + 1) % 2
        if (i + 1) % 2:
            assert digital_listeners[i].attribute_updates[0] == (
                0x0000,
                (i / 2 + 1) % 2,
            )

    for i in range(len(analog_listeners)):
        assert len(analog_listeners[i].cluster_commands) == 0
        assert len(analog_listeners[i].attribute_updates) == (i + 1) % 2
        if (i + 1) % 2:
            assert analog_listeners[i].attribute_updates[0][0] == 0x0055

    assert 33.33333 < analog_listeners[0].attribute_updates[0][1] < 33.33334
    assert 66.66666 < analog_listeners[2].attribute_updates[0][1] < 66.66667
    assert analog_listeners[4].attribute_updates[0] == (0x0055, 3.305)


async def test_io_sample_report_on_at_response(zigpy_device_from_quirk):
    """Test update samples on non-native IS command response."""

    xbee_device = zigpy_device_from_quirk(XBeeSensor)
    assert xbee_device.model == "XBee2"

    digital_listeners = [
        ClusterListener(xbee_device.endpoints[e].on_off) for e in range(0xD0, 0xDF)
    ]
    analog_listeners = [
        ClusterListener(xbee_device.endpoints[e if e != 0xD4 else 0xD7].analog_input)
        for e in range(0xD0, 0xD5)
    ]

    listener = mock.MagicMock()
    xbee_device.endpoints[XBEE_DATA_ENDPOINT].out_clusters[
        LevelControl.cluster_id
    ].add_listener(listener)

    def mock_at_response(*args, **kwargs):
        """Simulate remote AT command response from device."""
        xbee_device.packet_received(
            t.ZigbeePacket(
                profile_id=XBEE_PROFILE_ID,
                cluster_id=XBEE_AT_RESPONSE_CLUSTER,
                src_ep=XBEE_AT_ENDPOINT,
                dst_ep=XBEE_AT_ENDPOINT,
                data=t.SerializableBytes(
                    b"\x01IS\x00\x01\x55\x55\x85\x11\x11\x01\x55\x02\xaa\x0c\xe9"
                ),
            )
        )
        return mock.DEFAULT

    xbee_device.application.request.reset_mock()
    xbee_device.application.request.configure_mock(side_effect=mock_at_response)

    # Send remote AT command request
    _, status = (
        await xbee_device.endpoints[XBEE_AT_ENDPOINT]
        .out_clusters[XBEE_AT_REQUEST_CLUSTER]
        .command(92)
    )

    xbee_device.application.request.configure_mock(side_effect=None)

    xbee_device.application.request.assert_awaited_once_with(
        xbee_device,
        XBEE_PROFILE_ID,
        XBEE_AT_REQUEST_CLUSTER,
        XBEE_AT_ENDPOINT,
        XBEE_AT_ENDPOINT,
        1,
        b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfeIS",
        expect_reply=False,
    )
    assert status == foundation.Status.SUCCESS
    listener.zha_send_event.assert_called_once_with(
        "is_command_response",
        {
            "response": {
                "digital_samples": [
                    1,
                    None,
                    0,
                    None,
                    1,
                    None,
                    0,
                    None,
                    1,
                    None,
                    0,
                    None,
                    1,
                    None,
                    0,
                ],
                "analog_samples": [341, None, 682, None, None, None, None, 3305],
            }
        },
    )

    for i in range(len(digital_listeners)):
        assert len(digital_listeners[i].cluster_commands) == 0
        assert len(digital_listeners[i].attribute_updates) == (i + 1) % 2
        if (i + 1) % 2:
            assert digital_listeners[i].attribute_updates[0] == (
                0x0000,
                (i / 2 + 1) % 2,
            )

    for i in range(len(analog_listeners)):
        assert len(analog_listeners[i].cluster_commands) == 0
        assert len(analog_listeners[i].attribute_updates) == (i + 1) % 2
        if (i + 1) % 2:
            assert analog_listeners[i].attribute_updates[0][0] == 0x0055

    assert 33.33333 < analog_listeners[0].attribute_updates[0][1] < 33.33334
    assert 66.66666 < analog_listeners[2].attribute_updates[0][1] < 66.66667
    assert analog_listeners[4].attribute_updates[0] == (0x0055, 3.305)


async def test_zdo(zigpy_device_from_quirk):
    """Test receiving ZDO data from XBee device."""

    xbee3_device = zigpy_device_from_quirk(XBee3Sensor)

    # Receive ZDOCmd.IEEE_addr_req
    with mock.patch("zigpy.zdo.ZDO.handle_ieee_addr_req") as handle_mgmt_lqi_resp:
        xbee3_device.packet_received(
            t.ZigbeePacket(
                profile_id=0,
                cluster_id=0x01,
                src_ep=0,
                dst_ep=0,
                data=t.SerializableBytes(b"\x07\x34\x12\x00\x00"),
            )
        )

    assert handle_mgmt_lqi_resp.call_count == 1
    assert len(handle_mgmt_lqi_resp.call_args_list[0][0]) == 4
    assert handle_mgmt_lqi_resp.call_args_list[0][0][0].tsn == 0x07
    assert handle_mgmt_lqi_resp.call_args_list[0][0][0].command_id == 0x0001
    assert handle_mgmt_lqi_resp.call_args_list[0][0][1] == 0x1234
    assert handle_mgmt_lqi_resp.call_args_list[0][0][2] == 0
    assert handle_mgmt_lqi_resp.call_args_list[0][0][3] == 0
