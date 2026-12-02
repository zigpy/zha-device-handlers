"""Digi XBee modules as remote sensors and switches.

See xbee.md for additional information.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
import enum
import logging
from typing import Any

import probatio as vol
from zha.application.const import ZHA_EVENT
from zha.application.platforms import PlatformEntity
from zha.application.platforms.number import BaseNumber
from zha.application.platforms.sensor import BaseSensor, LQISensor, RSSISensor
from zha.application.platforms.switch import BaseSwitch
from zha.zigbee.device import ZHAEvent
import zigpy.device
from zigpy.store import StoredValue, StoreValueUpdatedEvent
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import (
    AnalogInput,
    AnalogOutput,
    Basic,
    LevelControl,
    OnOff,
)
from zigpy.zcl.helpers import (
    AttributeCacheLoadResult,
    AttributeCacheRow,
    AttributeCacheRowChange,
)

from zhaquirks.builder import (
    PERCENTAGE,
    QuirkBuilder,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfElectricPotential,
)
from zhaquirks.builder.device import LegacyZCLCommand, QuirkV2Device
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.xbee.at_commands import (
    AT_COMMANDS,
    ZIGPY_XBEE_PARAMETER_TYPES,
    ATActionDef,
    ATCommandDef,
    ATCommands,
    ATSettingDef,
)
from zhaquirks.xbee.types import (
    ANALOG_SAMPLE_COUNT,
    ATCommandName,
    ATCommandStatus,
    ATString,
    IOSample,
    PinMode,
    RemoteATCommandOptions,
    RemoteATCommandRequest,
    RemoteATCommandResponse,
)

_LOGGER = logging.getLogger(__name__)

DIGI_MANUFACTURER_CODE = 0x101E
XBEE_PROFILE_ID = 0xC105


class XBeeEndpoint(enum.IntEnum):
    """Endpoints of XBee modules, on the XBee profile."""

    AT = 0xE6
    DATA = 0xE8


class XBeeCluster(enum.IntEnum):
    """Clusters of XBee modules, on the XBee profile."""

    SERIAL_DATA = 0x0011
    AT_REQUEST = 0x0021
    IO_SAMPLE = 0x0092
    AT_RESPONSE = 0x00A1


REMOTE_AT_COMMAND_TIMEOUT = 30
REMOTE_AT_COMMAND_FRAME_TYPE = 0x32

# The analog sample of this index is the supply voltage, in mV
SUPPLY_VOLTAGE_SAMPLE = 7

# The AT command that configures each digital I/O pin
PIN_COMMANDS: tuple[ATSettingDef[PinMode], ...] = (
    ATCommands.D0,  # AD0/DIO0/Commissioning
    ATCommands.D1,  # AD1/DIO1/SPI_nATTN
    ATCommands.D2,  # AD2/DIO2/SPI_CLK
    ATCommands.D3,  # AD3/DIO3
    ATCommands.D4,  # DIO4/SPI_MOSI
    ATCommands.D5,  # DIO5/Assoc
    ATCommands.D6,  # DIO6/RTS
    ATCommands.D7,  # DIO7/CTS
    ATCommands.D8,  # DIO8
    ATCommands.D9,  # DIO9
    ATCommands.P0,  # DIO10/PWM0
    ATCommands.P1,  # DIO11/PWM1
    ATCommands.P2,  # DIO12/SPI_MISO
    ATCommands.P3,  # DIO13/DOUT
    ATCommands.P4,  # DIO14/DIN
)
ANALOG_PINS = (0, 1, 2, 3)

# The AT command of each PWM output, and the pin it is on
PWM_COMMANDS: tuple[ATSettingDef[t.uint16_t_be], ...] = (ATCommands.M0, ATCommands.M1)
PWM_PINS = (10, 11)

# Entities and events were exposed on a fake endpoint per pin, starting at 0xD0
LEGACY_PIN_ENDPOINT = 0xD0

DIGITAL_PIN_STATES = tuple(
    StoredValue(namespace="xbee", key=f"digital_{pin}", type=bool)
    for pin in range(len(PIN_COMMANDS))
)
ANALOG_SAMPLES = tuple(
    StoredValue(namespace="xbee", key=f"analog_{index}", type=int)
    for index in range(ANALOG_SAMPLE_COUNT)
)
PWM_DUTY_CYCLES = tuple(
    StoredValue(namespace="xbee", key=f"pwm_{output}", type=int)
    for output in range(len(PWM_COMMANDS))
)


def legacy_event_data(ieee: t.EUI64, command: str, args: dict[str, Any]) -> dict:
    """Return the `zha_event` data of the cluster that relayed XBee events before."""
    return {
        "unique_id": f"{ieee}:{XBeeEndpoint.DATA}:0x{LevelControl.cluster_id:04x}_CLIENT",
        "endpoint_id": XBeeEndpoint.DATA,
        "cluster_id": LevelControl.cluster_id,
        "command": command,
        "args": args,
        "params": {},
    }


def _legacy_attribute_rows() -> dict[
    tuple[int, int, int], tuple[StoredValue, Callable]
]:
    """Return the store values of the cached attributes of the legacy pin endpoints."""
    rows: dict[tuple[int, int, int], tuple[StoredValue, Callable]] = {}

    for pin, decl in enumerate(DIGITAL_PIN_STATES):
        rows[
            (
                LEGACY_PIN_ENDPOINT + pin,
                OnOff.cluster_id,
                OnOff.AttributeDefs.on_off.id,
            )
        ] = (decl, bool)

    for index, decl in enumerate(ANALOG_SAMPLES):
        scale = 1000 if index == SUPPLY_VOLTAGE_SAMPLE else 10.23
        rows[
            (
                LEGACY_PIN_ENDPOINT + index,
                AnalogInput.cluster_id,
                AnalogInput.AttributeDefs.present_value.id,
            )
        ] = (decl, lambda value, scale=scale: round(value * scale))

    for pin, decl in zip(PWM_PINS, PWM_DUTY_CYCLES, strict=True):
        rows[
            (
                LEGACY_PIN_ENDPOINT + pin,
                AnalogOutput.cluster_id,
                AnalogOutput.AttributeDefs.present_value.id,
            )
        ] = (decl, round)

    return rows


LEGACY_ATTRIBUTE_ROWS = _legacy_attribute_rows()


class XBeeDevice(CustomZigpyDevice):
    """XBee module, controlled with remote AT commands."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the device."""
        super().__init__(*args, **kwargs)
        self._at_frame_id = 0
        self._pending_at_commands: dict[int, asyncio.Future] = {}

    async def read_at[T](self, command: ATSettingDef[T]) -> T:
        """Read a setting of the module."""
        value, _ = command.type.deserialize(await self._remote_at(command, b""))
        return value

    async def write_at[T](self, command: ATSettingDef[T], value: T) -> None:
        """Write a setting of the module."""
        await self._remote_at(command, command.type(value).serialize())

    async def run_at[P, R](
        self, command: ATActionDef[P, R], parameter: P | None = None
    ) -> R | None:
        """Run an action on the module and return its response, if it has one."""
        if parameter is None:
            data = b""
        else:
            data = command.parameter(parameter).serialize()

        value = await self._remote_at(command, data)

        if command.response is None or not value:
            return None

        response, _ = command.response.deserialize(value)

        if command is ATCommands.IS:
            self._handle_io_sample(response)

        return response

    async def _remote_at(self, command: ATCommandDef, parameter: bytes) -> bytes:
        """Run an AT command on the module and return the value of its response."""
        if hasattr(self.application, "remote_at_command"):
            return await self._remote_at_from_xbee_coordinator(command, parameter)

        self._at_frame_id = self._at_frame_id % 255 + 1
        frame_id = self._at_frame_id

        request = RemoteATCommandRequest(
            frame_type=REMOTE_AT_COMMAND_FRAME_TYPE,
            reserved=0x00,
            options=RemoteATCommandOptions.ApplyChanges,
            frame_id=frame_id,
            src_ieee=self.application.state.node_info.ieee,
            src_nwk=self.application.state.node_info.nwk,
            command=ATCommandName(command.name.encode("ascii")),
            parameter=t.Bytes(parameter),
        )

        future: asyncio.Future[RemoteATCommandResponse] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending_at_commands[frame_id] = future

        try:
            await self.request(
                profile=XBEE_PROFILE_ID,
                cluster=XBeeCluster.AT_REQUEST,
                src_ep=XBeeEndpoint.AT,
                dst_ep=XBeeEndpoint.AT,
                sequence=self.get_sequence(),
                data=request.serialize(),
                expect_reply=False,
            )

            async with asyncio.timeout(REMOTE_AT_COMMAND_TIMEOUT):
                response = await future
        finally:
            del self._pending_at_commands[frame_id]

        if response.status != ATCommandStatus.OK:
            raise RuntimeError(f"AT Command response: {response.status.name}")

        if response.command != request.command:
            raise RuntimeError(
                f"AT Command response is for {response.command!r}, not {command.name}"
            )

        return response.value

    async def _remote_at_from_xbee_coordinator(
        self, command: ATCommandDef, parameter: bytes
    ) -> bytes:
        """Run an AT command through an XBee coordinator.

        zigpy-xbee converts the parameter with its own type, so the parameter is passed
        as a value of that type. Its response value serializes the same as the one of
        the AT command definition.
        """
        xbee_type = ZIGPY_XBEE_PARAMETER_TYPES[command.name]
        args = (xbee_type.deserialize(parameter)[0],) if parameter else ()

        value = await self.application.remote_at_command(
            self.nwk, command.name, *args, apply_changes=True, encryption=False
        )

        if value is None:
            return b""

        return value.serialize()

    async def send_serial_data(self, data: str) -> None:
        """Send data to the serial port of the module."""
        await self.request(
            profile=XBEE_PROFILE_ID,
            cluster=XBeeCluster.SERIAL_DATA,
            src_ep=XBeeEndpoint.DATA,
            dst_ep=XBeeEndpoint.DATA,
            sequence=self.get_sequence(),
            data=data.encode("latin1"),
            expect_reply=False,
        )

    def custom_profile_packet_received(self, packet: t.ZigbeePacket) -> None:
        """Handle the AT responses, IO samples and serial data of the module."""
        if packet.profile_id != XBEE_PROFILE_ID:
            super().custom_profile_packet_received(packet)
            return

        data = packet.data.serialize()

        match (packet.src_ep, packet.cluster_id):
            case (XBeeEndpoint.AT, XBeeCluster.AT_RESPONSE):
                response, _ = RemoteATCommandResponse.deserialize(data)
                self._handle_at_response(response)
            case (XBeeEndpoint.DATA, XBeeCluster.IO_SAMPLE):
                sample, _ = IOSample.deserialize(data)
                self._handle_io_sample(sample)
            case (XBeeEndpoint.DATA, XBeeCluster.SERIAL_DATA):
                self.emit(
                    ZHA_EVENT,
                    ZHAEvent(
                        device_ieee=self.ieee,
                        unique_id=str(self.ieee),
                        data=legacy_event_data(
                            self.ieee, "receive_data", {"data": data.decode("latin1")}
                        ),
                    ),
                )
            case _:
                super().custom_profile_packet_received(packet)

    def _handle_at_response(self, response: RemoteATCommandResponse) -> None:
        """Pass an AT response to the request it answers."""
        _LOGGER.debug("Remote AT command response: %s", response)

        future = self._pending_at_commands.get(response.frame_id)

        if future is None or future.done():
            _LOGGER.debug("Ignoring unexpected AT response: %s", response)
            return

        future.set_result(response)

    def _handle_io_sample(self, sample: IOSample) -> None:
        """Store the pin states and analog samples of an IO sample."""
        for decl, state in zip(DIGITAL_PIN_STATES, sample.digital_samples, strict=True):
            if state is not None:
                self.store[decl] = state

        for decl, value in zip(ANALOG_SAMPLES, sample.analog_samples, strict=True):
            if value is not None:
                self.store[decl] = value

    def load_attribute_cache(
        self, rows: list[AttributeCacheRow], *, migrate: bool = False
    ) -> AttributeCacheLoadResult:
        """Move the cached state of the legacy pin endpoints to the store."""
        result = super().load_attribute_cache(rows, migrate=migrate)

        if not migrate:
            return result

        for row in rows:
            if row.endpoint_id not in range(
                LEGACY_PIN_ENDPOINT, LEGACY_PIN_ENDPOINT + len(PIN_COMMANDS)
            ):
                continue

            key = (row.endpoint_id, row.cluster_id, row.attr_id)

            if (
                key in LEGACY_ATTRIBUTE_ROWS
                and row.status == foundation.Status.SUCCESS
                and LEGACY_ATTRIBUTE_ROWS[key][0] not in self.store
            ):
                decl, convert = LEGACY_ATTRIBUTE_ROWS[key]

                if row.data_type is None:
                    value = row.value
                else:
                    type_value, _ = foundation.TypeValue.deserialize(
                        bytes([row.data_type]) + row.value
                    )
                    value = type_value.value

                self.store.set(
                    decl,
                    convert(value),
                    last_updated=datetime.fromtimestamp(row.last_updated, UTC),
                )

            result.changes.append(AttributeCacheRowChange(old=row, new=None))

        return result


class _XBeeStoreEntity(PlatformEntity):
    """Entity whose state is a value in the store of the XBee device."""

    _stored_value: StoredValue

    @property
    def _xbee(self) -> XBeeDevice:
        return self.device.device

    def on_add(self) -> None:
        """Update the state when the stored value changes."""
        super().on_add()
        self._on_remove_callbacks.append(
            self._xbee.store.on_change(self._stored_value, self._handle_store_change)
        )

    def _handle_store_change(self, event: StoreValueUpdatedEvent) -> None:
        self.maybe_emit_state_changed_event()


class XBeeDigitalPin(_XBeeStoreEntity, BaseSwitch):
    """Digital I/O pin, switched as a high or low output."""

    def __init__(self, *args: Any, pin: int, **kwargs: Any) -> None:
        """Initialize the switch."""
        self._pin = pin
        self._stored_value = DIGITAL_PIN_STATES[pin]
        super().__init__(*args, **kwargs)

    @property
    def is_on(self) -> bool:
        """Return if the pin is high."""
        return self._xbee.store.get(self._stored_value, False)

    async def async_turn_on(self) -> None:
        """Set the pin high."""
        await self._xbee.write_at(PIN_COMMANDS[self._pin], PinMode.DigitalOutputHigh)
        self._xbee.store[self._stored_value] = True

    async def async_turn_off(self) -> None:
        """Set the pin low."""
        await self._xbee.write_at(PIN_COMMANDS[self._pin], PinMode.DigitalOutputLow)
        self._xbee.store[self._stored_value] = False


class XBeeAnalogInput(_XBeeStoreEntity, BaseSensor):
    """Analog input pin, in percent of the analog reference voltage."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1
    _divisor = 10.23

    def __init__(self, *args: Any, sample: int, **kwargs: Any) -> None:
        """Initialize the sensor."""
        self._stored_value = ANALOG_SAMPLES[sample]
        super().__init__(*args, **kwargs)

    @property
    def native_value(self) -> float | None:
        """Return the last sampled value."""
        if self._stored_value not in self._xbee.store:
            return None

        return self._xbee.store[self._stored_value] / self._divisor


class XBeeSupplyVoltage(XBeeAnalogInput):
    """Supply voltage of the module."""

    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_suggested_display_precision = 2
    _divisor = 1000


class XBeePWM(_XBeeStoreEntity, BaseNumber):
    """PWM output, as its duty cycle."""

    _attr_native_min_value = 0
    _attr_native_max_value = 0x03FF
    _attr_native_step = 1

    def __init__(self, *args: Any, output: int, **kwargs: Any) -> None:
        """Initialize the number."""
        self._output = output
        self._stored_value = PWM_DUTY_CYCLES[output]
        super().__init__(*args, **kwargs)

    @property
    def native_value(self) -> float | None:
        """Return the duty cycle."""
        if self._stored_value not in self._xbee.store:
            return None

        return self._xbee.store[self._stored_value]

    async def async_set_native_value(self, value: float) -> None:
        """Set the duty cycle, and the pin to PWM output."""
        duty_cycle = round(value)
        await self._xbee.write_at(PWM_COMMANDS[self._output], duty_cycle)
        await self._xbee.write_at(PIN_COMMANDS[PWM_PINS[self._output]], PinMode.Analog)
        self._xbee.store[self._stored_value] = duty_cycle

    async def async_update(self) -> None:
        """Read the duty cycle."""
        self._xbee.store[self._stored_value] = await self._xbee.read_at(
            PWM_COMMANDS[self._output]
        )


def _value_validator(value_type: type) -> Any:
    """Return the validator of a value of an AT command."""
    if value_type is t.Bool:
        return vol.All(vol.Boolean(), vol.Coerce(t.Bool))

    if issubclass(value_type, ATString):
        return vol.All(str, vol.Coerce(value_type))

    if issubclass(value_type, enum.Enum):
        return vol.All(vol.Coerce(int), vol.Coerce(value_type))

    return vol.All(
        vol.Coerce(int),
        vol.Range(min=value_type.min_value, max=value_type.max_value),
    )


def _emit_legacy_response_event(
    device: QuirkV2Device, command: ATCommandDef, value: Any
) -> None:
    """Emit the `zha_event` the quirk emitted for AT command responses before."""
    legacy_name = command.name.replace("%", "Percent").replace("+", "Plus").lower()

    if isinstance(value, IOSample):
        value = value.as_legacy_dict()

    device.emit_zha_event(
        legacy_event_data(
            device.ieee, f"{legacy_name}_command_response", {"response": value}
        )
    )


def _setting_command(command: ATSettingDef) -> Callable:
    """Return the device command that reads a setting, or writes it with `param`."""

    async def run(device: QuirkV2Device, param: Any = None) -> Any:
        if param is None:
            value = await device.device.read_at(command)
        else:
            await device.device.write_at(command, param)
            value = None

        _emit_legacy_response_event(device, command, value)
        return value

    return run


def _action_command(command: ATActionDef) -> Callable:
    """Return the device command that runs an action, with an optional `param`."""

    async def run(device: QuirkV2Device, param: Any = None) -> Any:
        value = await device.device.run_at(command, param)

        _emit_legacy_response_event(device, command, value)
        return value

    return run


def _at_device_command_schema(command: ATCommandDef) -> vol.Schema:
    """Return the schema of the params of the device command of an AT command."""
    if isinstance(command, ATSettingDef) and command.writable:
        return vol.Schema({vol.Optional("param"): _value_validator(command.type)})

    if isinstance(command, ATActionDef) and command.parameter is not None:
        return vol.Schema({vol.Optional("param"): _value_validator(command.parameter)})

    return vol.Schema({})


async def _send_data(device: QuirkV2Device, data: str) -> None:
    await device.device.send_serial_data(data)


def is_xbee_device(device_type: int) -> Callable[[zigpy.device.Device], bool]:
    """Return a filter matching XBee modules whose endpoints have `device_type`."""

    def matches(device: zigpy.device.Device) -> bool:
        endpoints = {XBeeEndpoint.AT, XBeeEndpoint.DATA}

        return (
            device.node_desc.manufacturer_code == DIGI_MANUFACTURER_CODE
            and set(device.endpoints) - {0} == endpoints
            and all(
                device.endpoints[endpoint_id].profile_id == XBEE_PROFILE_ID
                and device.endpoints[endpoint_id].device_type == device_type
                for endpoint_id in endpoints
            )
        )

    return matches


def xbee_quirk(
    device_filter: Callable[[zigpy.device.Device], bool], *, model: str
) -> QuirkBuilder:
    """Return the quirk builder with the entities and commands of all XBee modules.

    The unique IDs of the entities are the ones of the entities of the fake ZCL
    endpoints and clusters that the quirk exposed the module with before.
    """
    builder = (
        QuirkBuilder()
        .filter(device_filter)
        .friendly_name(manufacturer="Digi", model=model)
        .zigpy_device_class(XBeeDevice)
        .adds_entity(
            RSSISensor,
            unique_id_suffix=f"{XBeeEndpoint.DATA}-{Basic.cluster_id}-rssi",
        )
        .adds_entity(
            LQISensor,
            unique_id_suffix=f"{XBeeEndpoint.DATA}-{Basic.cluster_id}-lqi",
        )
    )

    for pin in range(len(PIN_COMMANDS)):
        builder.adds_entity(
            XBeeDigitalPin,
            pin=pin,
            unique_id_suffix=f"{LEGACY_PIN_ENDPOINT + pin}-{OnOff.cluster_id}",
            translation_key="digital_io_pin",
            translation_placeholders={"number": str(pin)},
            fallback_name=f"Digital I/O {pin}",
        )

    for pin in ANALOG_PINS:
        builder.adds_entity(
            XBeeAnalogInput,
            sample=pin,
            unique_id_suffix=f"{LEGACY_PIN_ENDPOINT + pin}-{AnalogInput.cluster_id}",
            translation_key="analog_input_pin",
            translation_placeholders={"number": str(pin)},
            fallback_name=f"Analog input {pin}",
        )

    builder.adds_entity(
        XBeeSupplyVoltage,
        sample=SUPPLY_VOLTAGE_SAMPLE,
        unique_id_suffix=(
            f"{LEGACY_PIN_ENDPOINT + SUPPLY_VOLTAGE_SAMPLE}-{AnalogInput.cluster_id}"
        ),
        translation_key="supply_voltage",
        fallback_name="Supply voltage",
    )

    for command in AT_COMMANDS:
        builder.device_command(
            name=command.name,
            handler=(
                _setting_command(command)
                if isinstance(command, ATSettingDef)
                else _action_command(command)
            ),
            schema=_at_device_command_schema(command),
            legacy_zcl_command=LegacyZCLCommand(
                endpoint_id=XBeeEndpoint.AT,
                cluster_id=XBeeCluster.AT_REQUEST,
                cluster_type=ClusterType.Client,
                command_type=ClusterType.Server,
                command_id=command.compat_zcl_command_id,
            ),
        )

    builder.device_command(
        name="send_data",
        handler=_send_data,
        schema=vol.Schema({vol.Required("data"): str}),
        legacy_zcl_command=LegacyZCLCommand(
            endpoint_id=XBeeEndpoint.DATA,
            cluster_id=XBeeCluster.SERIAL_DATA,
            cluster_type=ClusterType.Server,
            command_type=ClusterType.Server,
            command_id=0x00,
        ),
    )

    return builder
