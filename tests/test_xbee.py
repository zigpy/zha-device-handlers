"""Tests for XBee modules."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import probatio as vol
import pytest
from zha.application import Platform
from zha.application.const import ZHA_EVENT
from zha.quirks import DEVICE_REGISTRY
from zha.zigbee.device import ZHAEvent
from zigpy.application import ControllerApplication
from zigpy.device import Device
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import AnalogInput, AnalogOutput, Basic, OnOff
from zigpy.zcl.helpers import AttributeCacheRow, AttributeCacheRowChange
import zigpy.zdo.types as zdo_t

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
from zhaquirks.xbee import (
    ANALOG_SAMPLES,
    DIGI_MANUFACTURER_CODE,
    DIGITAL_PIN_STATES,
    PWM_DUTY_CYCLES,
    XBEE_PROFILE_ID,
    XBeeCluster,
    XBeeDevice,
    XBeeEndpoint,
    is_xbee_device,
)
from zhaquirks.xbee.at_commands import ATCommands
from zhaquirks.xbee.types import ATString, IOSample, NetworkReset, PinMode
import zhaquirks.xbee.xbee3_io  # noqa: F401
import zhaquirks.xbee.xbee_io  # noqa: F401

IEEE = "ab:cd:ef:12:e9:3f:91:6d"

# IO sample with digital pins 0, 2, ..., 14 and analog samples 0, 2 and 7
IO_SAMPLE = b"\x01\x55\x55\x85\x11\x11\x01\x55\x02\xaa\x0c\xe9"


def _xbee_module(app: ControllerApplication, device_type: int) -> Device:
    """Create an XBee module, as it is after joining."""
    device = app.add_device(t.EUI64.convert("00:13:a2:00:41:98:23:f8"), t.NWK(0x1234))
    device.node_desc = zdo_t.NodeDescriptor(manufacturer_code=DIGI_MANUFACTURER_CODE)

    for endpoint_id in (XBeeEndpoint.AT, XBeeEndpoint.DATA):
        endpoint = device.add_endpoint(endpoint_id)
        endpoint.profile_id = XBEE_PROFILE_ID
        endpoint.device_type = device_type

    return device


@pytest.mark.parametrize(
    "change, matches_xbee2, matches_xbee3",
    [
        (lambda device: None, True, False),
        (
            lambda device: setattr(
                device,
                "node_desc",
                zdo_t.NodeDescriptor(manufacturer_code=0x1234),
            ),
            False,
            False,
        ),
        (
            lambda device: setattr(
                device.endpoints[XBeeEndpoint.AT],
                "device_type",
                zha.DeviceType.LEVEL_CONTROL_SWITCH,
            ),
            False,
            False,
        ),
        (
            lambda device: setattr(
                device.endpoints[XBeeEndpoint.DATA], "profile_id", zha.PROFILE_ID
            ),
            False,
            False,
        ),
        (lambda device: device.add_endpoint(1), False, False),
    ],
)
def test_is_xbee_device(
    MockAppController: ControllerApplication,
    change: Callable[[Device], Any],
    matches_xbee2: bool,
    matches_xbee3: bool,
) -> None:
    """Test matching XBee modules by manufacturer code and endpoints."""
    device = _xbee_module(MockAppController, zha.DeviceType.ON_OFF_SWITCH)
    change(device)

    assert is_xbee_device(zha.DeviceType.ON_OFF_SWITCH)(device) is matches_xbee2
    assert is_xbee_device(zha.DeviceType.LEVEL_CONTROL_SWITCH)(device) is matches_xbee3


@pytest.fixture(
    params=[
        pytest.param(zha.DeviceType.ON_OFF_SWITCH, id="xbee2"),
        pytest.param(zha.DeviceType.LEVEL_CONTROL_SWITCH, id="xbee3"),
    ]
)
def xbee_device(
    request: pytest.FixtureRequest, MockAppController: ControllerApplication
) -> XBeeDevice:
    """Create an XBee module, quirked as it is after joining."""
    device = _xbee_module(MockAppController, request.param)

    quirked = DEVICE_REGISTRY.resolve(device)
    assert isinstance(quirked, XBeeDevice)
    MockAppController.devices[quirked.ieee] = quirked

    return quirked


@pytest.fixture
def app_request(xbee_device: XBeeDevice) -> Iterator[mock.AsyncMock]:
    """Mock the requests the application sends."""
    with mock.patch.object(
        xbee_device.application, "request", mock.AsyncMock()
    ) as request:
        yield request


@pytest.fixture
def xbee_at_requests(
    xbee_device: XBeeDevice,
) -> Iterator[asyncio.Queue[tuple[XBeeDevice, bytes]]]:
    """Capture outgoing AT requests without completing their responses."""
    requests: asyncio.Queue[tuple[XBeeDevice, bytes]] = asyncio.Queue()

    async def send_request(*, device: XBeeDevice, data: bytes, **kwargs: Any) -> None:
        requests.put_nowait((device, data))

    with mock.patch.object(
        xbee_device.application, "request", side_effect=send_request
    ):
        yield requests


def _receive(device: XBeeDevice, src_ep: int, cluster_id: int, data: bytes) -> None:
    """Deliver an XBee packet to the device."""
    device.packet_received(
        t.ZigbeePacket(
            profile_id=XBEE_PROFILE_ID,
            cluster_id=cluster_id,
            src_ep=src_ep,
            dst_ep=src_ep,
            data=t.SerializableBytes(data),
        )
    )


def _receive_at_response(device: XBeeDevice, data: bytes) -> None:
    """Deliver a raw AT response to the device."""
    _receive(device, XBeeEndpoint.AT, XBeeCluster.AT_RESPONSE, data)


def _assert_io_sample_stored(device: XBeeDevice) -> None:
    """Assert that the values of `IO_SAMPLE` are stored."""
    for pin, decl in enumerate(DIGITAL_PIN_STATES):
        if pin % 2:
            assert decl not in device.store
        else:
            assert device.store[decl] is (pin % 4 == 0)

    assert [device.store.get(decl) for decl in ANALOG_SAMPLES] == [
        341,
        None,
        682,
        None,
        None,
        None,
        None,
        3305,
    ]


REQUEST_HEADER = b"2\x00\x02\x01\xff\xff\xff\xff\xff\xff\xff\xff\xff\xfe"


@pytest.mark.parametrize(
    "run, request_data, response_data, response_value",
    (
        # Read a positive int16_t value
        (
            lambda device: device.read_at(ATCommands.TP),
            REQUEST_HEADER + b"TP",
            b"\x01TP\x00\x00\x18",
            t.int16s_be(24),
        ),
        # Read a negative int16_t value
        (
            lambda device: device.read_at(ATCommands.TP),
            REQUEST_HEADER + b"TP",
            b"\x01TP\x00\xff\xfc",
            t.int16s_be(-4),
        ),
        # Read a string
        (
            lambda device: device.read_at(ATCommands.NI),
            REQUEST_HEADER + b"NI",
            b"\x01NI\x00My Test XBee Device",
            ATString("My Test XBee Device"),
        ),
        # Write a string
        (
            lambda device: device.write_at(ATCommands.NI, "My Test XBee Device"),
            REQUEST_HEADER + b"NIMy Test XBee Device",
            b"\x01NI\x00",
            None,
        ),
        # Read a uint64_t value
        (
            lambda device: device.read_at(ATCommands.OP),
            REQUEST_HEADER + b"OP",
            b"\x01OP\x00\xff\xee\xdd\xcc\xbb\xaa\x99\x88",
            t.uint64_t_be(0xFFEEDDCCBBAA9988),
        ),
        # Write a uint64_t value
        (
            lambda device: device.write_at(ATCommands.DD, 0xFEDCBA98),
            REQUEST_HEADER + b"DD\xfe\xdc\xba\x98",
            b"\x01DD\x00",
            None,
        ),
        # Read a uint8_t value
        (
            lambda device: device.read_at(ATCommands.NC),
            REQUEST_HEADER + b"NC",
            b"\x01NC\x00\x14",
            t.uint8_t(20),
        ),
        # Read a uint16_t value
        (
            lambda device: device.read_at(ATCommands.PERCENT_V),
            REQUEST_HEADER + b"%V",
            b"\x01%V\x00\x0c\xe4",
            t.uint16_t_be(3300),
        ),
        # Write a pin mode
        (
            lambda device: device.write_at(ATCommands.D0, PinMode.DigitalOutputHigh),
            REQUEST_HEADER + b"D0\x05",
            b"\x01D0\x00",
            None,
        ),
        # Read a pin mode
        (
            lambda device: device.read_at(ATCommands.P0),
            REQUEST_HEADER + b"P0",
            b"\x01P0\x00\x02",
            PinMode.Analog,
        ),
        # Read a bool
        (
            lambda device: device.read_at(ATCommands.PM),
            REQUEST_HEADER + b"PM",
            b"\x01PM\x00\x00",
            t.Bool.false,
        ),
        # Write a bool
        (
            lambda device: device.write_at(ATCommands.PM, t.Bool.true),
            REQUEST_HEADER + b"PM\x01",
            b"\x01PM\x00",
            None,
        ),
        # Run an action with a parameter
        (
            lambda device: device.run_at(ATCommands.NR, NetworkReset.Network),
            REQUEST_HEADER + b"NR\x01",
            b"\x01NR\x00",
            None,
        ),
        # Run an action without a response
        (
            lambda device: device.run_at(ATCommands.AS),
            REQUEST_HEADER + b"AS",
            b"\x01AS\x00",
            None,
        ),
    ),
)
async def test_remote_at_non_native(
    xbee_device: XBeeDevice,
    app_request: mock.AsyncMock,
    run: Callable[[XBeeDevice], Awaitable[Any]],
    request_data: bytes,
    response_data: bytes,
    response_value: Any,
) -> None:
    """Test remote AT commands with a coordinator that is not an XBee."""

    async def respond(**kwargs: Any) -> None:
        _receive_at_response(xbee_device, response_data)

    app_request.side_effect = respond

    value = await run(xbee_device)
    assert value == response_value
    assert type(value) is type(response_value)

    assert len(app_request.mock_calls) == 1
    kwargs = app_request.mock_calls[0].kwargs
    assert kwargs["device"] is xbee_device
    assert kwargs["profile"] == XBEE_PROFILE_ID
    assert kwargs["cluster"] == XBeeCluster.AT_REQUEST
    assert kwargs["src_ep"] == XBeeEndpoint.AT
    assert kwargs["dst_ep"] == XBeeEndpoint.AT
    assert kwargs["data"] == request_data
    assert kwargs["expect_reply"] is False


async def test_remote_at_response_for_other_command(
    xbee_device: XBeeDevice, app_request: mock.AsyncMock
) -> None:
    """Test a response with the frame ID of a request, but another command."""

    async def respond(**kwargs: Any) -> None:
        _receive_at_response(xbee_device, b"\x01TP\x00\x00\x18")

    app_request.side_effect = respond

    with pytest.raises(RuntimeError, match="is for b'TP', not M0"):
        await xbee_device.read_at(ATCommands.M0)


async def test_remote_at_native(xbee_device: XBeeDevice) -> None:
    """Test remote AT commands with an XBee coordinator."""
    with mock.patch.object(
        xbee_device.application,
        "remote_at_command",
        mock.AsyncMock(side_effect=[t.uint16_t_be(0xFFFC), None, None]),
        create=True,
    ) as remote_at_command:
        # zigpy-xbee decodes TP as unsigned
        assert await xbee_device.read_at(ATCommands.TP) == -4
        await xbee_device.write_at(ATCommands.D0, PinMode.DigitalOutputHigh)
        assert await xbee_device.run_at(ATCommands.IS) is None

    assert remote_at_command.mock_calls == [
        mock.call(0x1234, "TP", apply_changes=True, encryption=False),
        mock.call(0x1234, "D0", 5, apply_changes=True, encryption=False),
        mock.call(0x1234, "IS", apply_changes=True, encryption=False),
    ]
    assert type(remote_at_command.mock_calls[1].args[2]) is t.uint8_t


async def test_remote_at_tx_failure(
    xbee_device: XBeeDevice, app_request: mock.AsyncMock
) -> None:
    """Test a failed remote AT command."""

    async def respond(**kwargs: Any) -> None:
        _receive_at_response(xbee_device, b"\x01TP\x04")

    app_request.side_effect = respond

    with pytest.raises(RuntimeError, match="^AT Command response: TX_FAILURE$"):
        await xbee_device.read_at(ATCommands.TP)


@pytest.mark.parametrize(
    "reply_order",
    [
        pytest.param((0, 1), id="first-device-first"),
        pytest.param((1, 0), id="second-device-first"),
    ],
)
async def test_remote_at_concurrent_devices(
    xbee_device: XBeeDevice,
    xbee_at_requests: asyncio.Queue[tuple[XBeeDevice, bytes]],
    reply_order: tuple[int, int],
) -> None:
    """Devices using the same frame ID receive only their own AT responses."""
    second_device = XBeeDevice(
        xbee_device.application,
        t.EUI64.convert("00:13:a2:00:41:98:23:f9"),
        t.NWK(0x5678),
        xbee_device,
    )

    first_request = asyncio.create_task(xbee_device.read_at(ATCommands.M0))
    _, first_data = await xbee_at_requests.get()
    second_request = asyncio.create_task(second_device.read_at(ATCommands.M1))
    _, second_data = await xbee_at_requests.get()

    assert first_data[3] == second_data[3] == 1

    replies = (
        (xbee_device, b"\x01M0\x00\x00\x7b"),
        (second_device, b"\x01M1\x00\x03\x15"),
    )
    for index in reply_order:
        _receive_at_response(*replies[index])

    first_result, second_result = await asyncio.gather(first_request, second_request)
    assert (first_result, second_result) == (123, 789)


async def test_remote_at_unmatched_response(xbee_device: XBeeDevice) -> None:
    """An unsolicited AT response is ignored."""
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x00")


async def test_remote_at_duplicate_response(
    xbee_device: XBeeDevice,
    xbee_at_requests: asyncio.Queue[tuple[XBeeDevice, bytes]],
) -> None:
    """Duplicate responses are ignored, before and after the request completes."""
    request = asyncio.create_task(xbee_device.read_at(ATCommands.M0))
    await xbee_at_requests.get()

    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7c")
    assert await request == 123
    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7d")


@pytest.mark.usefixtures("xbee_at_requests")
async def test_remote_at_timeout(xbee_device: XBeeDevice) -> None:
    """A timed-out request ignores a late response."""
    with (
        mock.patch("zhaquirks.xbee.REMOTE_AT_COMMAND_TIMEOUT", 0),
        pytest.raises(TimeoutError),
    ):
        await xbee_device.read_at(ATCommands.M0)

    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


async def test_remote_at_cancellation(
    xbee_device: XBeeDevice,
    xbee_at_requests: asyncio.Queue[tuple[XBeeDevice, bytes]],
) -> None:
    """A cancelled request ignores a late response."""
    request = asyncio.create_task(xbee_device.read_at(ATCommands.M0))
    await xbee_at_requests.get()
    request.cancel()

    with pytest.raises(asyncio.CancelledError):
        await request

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
    xbee_device: XBeeDevice, responses: tuple[bytes, ...]
) -> None:
    """A request cancelled while it is sent ignores responses."""
    send_started = asyncio.Event()

    async def send_request(**kwargs: Any) -> None:
        for response_data in responses:
            _receive_at_response(xbee_device, response_data)

        send_started.set()
        await asyncio.Event().wait()

    with mock.patch.object(
        xbee_device.application, "request", side_effect=send_request
    ):
        request = asyncio.create_task(xbee_device.read_at(ATCommands.M0))
        await send_started.wait()
        request.cancel()

        with pytest.raises(asyncio.CancelledError):
            await request

    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


@pytest.mark.parametrize(
    "responses",
    [
        pytest.param((), id="no-response"),
        pytest.param((b"\x01M0\x00\x00\x7b",), id="success-response"),
        pytest.param((b"\x01M0\x04",), id="error-response"),
    ],
)
async def test_remote_at_send_failure(
    xbee_device: XBeeDevice, responses: tuple[bytes, ...]
) -> None:
    """A send failure is raised, even if a response arrived first."""

    async def send_request(**kwargs: Any) -> None:
        for response_data in responses:
            _receive_at_response(xbee_device, response_data)

        raise RuntimeError("Transmission failed")

    with (
        mock.patch.object(xbee_device.application, "request", side_effect=send_request),
        mock.patch("zigpy.device.DEFAULT_REQUEST_RETRY_DELAY", 0),
        pytest.raises(RuntimeError, match="^Transmission failed$"),
    ):
        await xbee_device.read_at(ATCommands.M0)

    _receive_at_response(xbee_device, b"\x01M0\x00\x00\x7b")


async def test_io_sample_report(xbee_device: XBeeDevice) -> None:
    """Test storing the values of an IO sample report."""
    _receive(xbee_device, XBeeEndpoint.DATA, XBeeCluster.IO_SAMPLE, IO_SAMPLE)

    _assert_io_sample_stored(xbee_device)


async def test_io_sample_on_at_response(
    xbee_device: XBeeDevice, app_request: mock.AsyncMock
) -> None:
    """Test storing the values of an IS command response."""

    async def respond(**kwargs: Any) -> None:
        _receive_at_response(xbee_device, b"\x01IS\x00" + IO_SAMPLE)

    app_request.side_effect = respond

    assert await xbee_device.run_at(ATCommands.IS) == IOSample(
        digital_samples=(True, None, False, None) * 3 + (True, None, False),
        analog_samples=(341, None, 682, None, None, None, None, 3305),
    )

    _assert_io_sample_stored(xbee_device)


async def test_receive_serial_data(xbee_device: XBeeDevice) -> None:
    """Test receiving serial data."""
    listener = mock.Mock()
    xbee_device.on_event(ZHA_EVENT, listener)

    _receive(xbee_device, XBeeEndpoint.DATA, XBeeCluster.SERIAL_DATA, b"Test UART data")

    assert listener.mock_calls == [
        mock.call(
            ZHAEvent(
                device_ieee=xbee_device.ieee,
                unique_id=str(xbee_device.ieee),
                data={
                    "unique_id": f"{xbee_device.ieee}:232:0x0008_CLIENT",
                    "endpoint_id": XBeeEndpoint.DATA,
                    "cluster_id": 0x0008,
                    "command": "receive_data",
                    "args": {"data": "Test UART data"},
                    "params": {},
                },
            )
        )
    ]


async def test_send_serial_data(
    xbee_device: XBeeDevice, app_request: mock.AsyncMock
) -> None:
    """Test sending serial data."""
    await xbee_device.send_serial_data("Test UART data")

    assert len(app_request.mock_calls) == 1
    kwargs = app_request.mock_calls[0].kwargs
    assert kwargs["profile"] == XBEE_PROFILE_ID
    assert kwargs["cluster"] == XBeeCluster.SERIAL_DATA
    assert kwargs["src_ep"] == XBeeEndpoint.DATA
    assert kwargs["dst_ep"] == XBeeEndpoint.DATA
    assert kwargs["data"] == b"Test UART data"
    assert kwargs["expect_reply"] is False


def _cache_row(
    xbee_device: XBeeDevice,
    endpoint_id: int,
    cluster_id: int,
    attr_id: int,
    value: Any,
    data_type: foundation.DataTypeId | None = None,
) -> AttributeCacheRow:
    """Return an attribute cache row of the device."""
    return AttributeCacheRow(
        ieee=xbee_device.ieee,
        endpoint_id=endpoint_id,
        cluster_type=0,
        cluster_id=cluster_id,
        attr_id=attr_id,
        manufacturer_code=None,
        status=foundation.Status.SUCCESS,
        value=value,
        data_type=data_type,
        last_updated=1700000000.0,
    )


async def test_attribute_cache_migration(xbee_device: XBeeDevice) -> None:
    """Test moving the cached state of the legacy pin endpoints to the store."""
    present_value = AnalogInput.AttributeDefs.present_value.id
    rows = [
        _cache_row(xbee_device, 0xD0, OnOff.cluster_id, 0x0000, True),
        _cache_row(
            xbee_device,
            0xD1,
            OnOff.cluster_id,
            0x0000,
            b"\x01",
            foundation.DataTypeId.bool_,
        ),
        _cache_row(xbee_device, 0xD0, AnalogInput.cluster_id, present_value, 50.0),
        _cache_row(xbee_device, 0xD7, AnalogInput.cluster_id, present_value, 3.3),
        _cache_row(xbee_device, 0xDA, AnalogOutput.cluster_id, present_value, 123.0),
        _cache_row(xbee_device, 0xDA, AnalogOutput.cluster_id, 0x0041, 1023.0),
        _cache_row(xbee_device, XBeeEndpoint.DATA, Basic.cluster_id, 0x0000, 2),
    ]

    # A newer value in the store is kept
    xbee_device.store[DIGITAL_PIN_STATES[2]] = True
    rows.append(_cache_row(xbee_device, 0xD2, OnOff.cluster_id, 0x0000, False))

    result = xbee_device.load_attribute_cache(rows, migrate=True)

    assert xbee_device.store[DIGITAL_PIN_STATES[0]] is True
    assert xbee_device.store[DIGITAL_PIN_STATES[1]] is True
    assert xbee_device.store[DIGITAL_PIN_STATES[2]] is True
    assert xbee_device.store[ANALOG_SAMPLES[0]] == 512
    assert xbee_device.store[ANALOG_SAMPLES[7]] == 3300
    assert xbee_device.store[PWM_DUTY_CYCLES[0]] == 123
    assert xbee_device.store.last_updated(ANALOG_SAMPLES[0]) == datetime.fromtimestamp(
        1700000000.0, UTC
    )

    # The rows of the legacy pin endpoints are deleted
    assert result.changes == [
        AttributeCacheRowChange(old=row, new=None)
        for row in rows
        if row.endpoint_id != XBeeEndpoint.DATA
    ]


async def test_attribute_cache_without_migration(xbee_device: XBeeDevice) -> None:
    """Test that the cache is only moved to the store when migrating."""
    rows = [_cache_row(xbee_device, 0xD0, OnOff.cluster_id, 0x0000, True)]

    result = xbee_device.load_attribute_cache(rows)

    assert DIGITAL_PIN_STATES[0] not in xbee_device.store
    assert result.changes == []


def _mock_remote_at(device: XBeeDevice, return_value: Any = None) -> Any:
    """Mock the remote AT commands of an XBee coordinator."""
    return mock.patch.object(
        device.application,
        "remote_at_command",
        mock.AsyncMock(return_value=return_value),
        create=True,
    )


async def test_digital_pin_switch() -> None:
    """Test switching a digital pin."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )
        entity = device.get_platform_entity(Platform.SWITCH, f"{IEEE}-209-6")
        listener = mock.Mock()
        entity.on_event("state_changed", listener)

        states = [entity.is_on]

        with _mock_remote_at(device.device) as remote_at_command:
            await entity.async_turn_on()
            states.append(entity.is_on)

            await entity.async_turn_off()
            states.append(entity.is_on)

        assert states == [False, True, False]

        assert remote_at_command.mock_calls == [
            mock.call(device.nwk, "D1", 5, apply_changes=True, encryption=False),
            mock.call(device.nwk, "D1", 4, apply_changes=True, encryption=False),
        ]

        # IO samples update the state
        _receive(device.device, XBeeEndpoint.DATA, XBeeCluster.IO_SAMPLE, IO_SAMPLE)
        assert (
            device.get_platform_entity(Platform.SWITCH, f"{IEEE}-208-6").is_on is True
        )
        assert len(listener.mock_calls) == 2


async def test_analog_input_sensors() -> None:
    """Test the analog input and supply voltage sensors."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )
        analog_input = device.get_platform_entity(Platform.SENSOR, f"{IEEE}-208-12")
        supply_voltage = device.get_platform_entity(Platform.SENSOR, f"{IEEE}-215-12")

        assert analog_input.native_value is None
        assert supply_voltage.native_value is None

        _receive(device.device, XBeeEndpoint.DATA, XBeeCluster.IO_SAMPLE, IO_SAMPLE)

        assert analog_input.native_value == pytest.approx(33.3333, abs=1e-4)
        assert supply_voltage.native_value == 3.305


async def test_pwm_number() -> None:
    """Test setting and reading the duty cycle of a PWM output."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )
        entity = device.get_platform_entity(Platform.NUMBER, f"{IEEE}-219-13")

        values = [entity.native_value]

        with _mock_remote_at(device.device) as remote_at_command:
            await entity.async_set_native_value(122.9)

        values.append(entity.native_value)
        assert remote_at_command.mock_calls == [
            mock.call(device.nwk, "M1", 123, apply_changes=True, encryption=False),
            mock.call(device.nwk, "P1", 2, apply_changes=True, encryption=False),
        ]

        with _mock_remote_at(device.device, t.uint16_t_be(345)) as remote_at_command:
            await entity.async_update()

        values.append(entity.native_value)
        assert values == [None, 123, 345]
        assert remote_at_command.mock_calls == [
            mock.call(device.nwk, "M1", apply_changes=True, encryption=False)
        ]


@pytest.mark.parametrize(
    "command, params, args, xbee_value, value, legacy_command",
    [
        ("TP", {}, (), t.uint16_t_be(24), 24, "tp_command_response"),
        ("%V", {}, (), t.uint16_t_be(3300), 3300, "percentv_command_response"),
        ("V+", {"param": "2700"}, (2700,), None, None, "vplus_command_response"),
        ("PM", {"param": "on"}, (t.Bool.true,), None, None, "pm_command_response"),
        ("D7", {"param": 6}, (6,), None, None, "d7_command_response"),
        ("NR", {"param": 1}, (1,), None, None, "nr_command_response"),
        ("DN", {"param": "My XBee"}, (b"My XBee",), None, None, "dn_command_response"),
        ("AC", {}, (), None, None, "ac_command_response"),
    ],
)
async def test_at_device_commands(
    command: str,
    params: dict[str, Any],
    args: tuple,
    xbee_value: Any,
    value: Any,
    legacy_command: str,
) -> None:
    """Test running AT commands as device commands."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )
        listener = mock.Mock()
        device.on_event(ZHA_EVENT, listener)

        with _mock_remote_at(device.device, xbee_value) as remote_at_command:
            assert await device.async_issue_device_command(command, params) == value

        assert remote_at_command.mock_calls == [
            mock.call(device.nwk, command, *args, apply_changes=True, encryption=False)
        ]
        assert [c.args[0].data for c in listener.mock_calls] == [
            {
                "unique_id": f"{IEEE}:232:0x0008_CLIENT",
                "endpoint_id": XBeeEndpoint.DATA,
                "cluster_id": 0x0008,
                "command": legacy_command,
                "args": {"response": value},
                "params": {},
            }
        ]


@pytest.mark.parametrize(
    "command, params",
    [
        ("TP", {"param": 1}),
        ("AC", {"param": 1}),
        ("D0", {"param": 0x100}),
        ("NR", {"param": "network"}),
    ],
)
async def test_at_device_command_invalid_params(
    command: str, params: dict[str, Any]
) -> None:
    """Test that read-only settings and actions without a parameter take no params."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )

        with pytest.raises(vol.Invalid):
            await device.async_issue_device_command(command, params)


async def test_is_device_command_event() -> None:
    """Test the legacy event of an IS device command."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )
        listener = mock.Mock()
        device.on_event(ZHA_EVENT, listener)

        async def respond(*args: Any, **kwargs: Any) -> None:
            _receive_at_response(device.device, b"\x01IS\x00" + IO_SAMPLE)

        with mock.patch.object(device.device, "request", side_effect=respond):
            sample = await device.async_issue_device_command("IS", {})

        assert isinstance(sample, IOSample)
        assert [c.args[0].data["args"] for c in listener.mock_calls] == [
            {
                "response": {
                    "digital_samples": [1, None, 0, None] * 3 + [1, None, 0],
                    "analog_samples": [341, None, 682, None, None, None, None, 3305],
                }
            }
        ]


async def test_at_device_command_legacy_zcl_commands() -> None:
    """Test that the AT device commands keep the legacy cluster command IDs."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )
        legacy_zcl_commands = {
            name: command.legacy_zcl_command
            for name, command in device.device_commands.items()
        }

        assert legacy_zcl_commands["DH"].command_id == 1
        assert legacy_zcl_commands["TP"].command_id == 67
        assert legacy_zcl_commands["IS"].command_id == 92
        assert legacy_zcl_commands["AS"].command_id == 93
        assert legacy_zcl_commands["TP"].endpoint_id == XBeeEndpoint.AT
        assert legacy_zcl_commands["TP"].cluster_id == XBeeCluster.AT_REQUEST
        assert legacy_zcl_commands["send_data"].endpoint_id == XBeeEndpoint.DATA
        assert legacy_zcl_commands["send_data"].cluster_id == XBeeCluster.SERIAL_DATA


async def test_send_data_device_command() -> None:
    """Test sending serial data as a device command."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "digi-xbee3.json", DEVICE_REGISTRY
        )

        with mock.patch.object(
            device.device, "send_serial_data", mock.AsyncMock()
        ) as send_serial_data:
            await device.async_issue_device_command("send_data", {"data": "Hello"})

        assert send_serial_data.mock_calls == [mock.call("Hello")]
