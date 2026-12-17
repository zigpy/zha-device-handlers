"""Quirk for the Tuya TZE204_zxkwaztm thermostat."""

from dataclasses import dataclass
from typing import Any, Final

from zha.application.platforms.sensor import Sensor, SensorState
from zigpy.types import t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import (
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    AttributeWrittenEvent,
    foundation,
)
from zigpy.zcl.clusters.hvac import RunningState, Thermostat
from zigpy.zcl.foundation import ZCLAttributeDef

from zhaquirks.builder import EntityType, NumberDeviceClass, UnitOfTemperature
from zhaquirks.tuya import TUYA_MCU_COMMAND
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import TuyaAttributesCluster, TuyaClusterData, TuyaMCUCluster
from zhaquirks.tuya.tuya_thermostat import TuyaThermostat

SCHEDULE_ATTRIBUTE_ACCESS = (
    foundation.ZCLAttributeAccess.Read | foundation.ZCLAttributeAccess.Write
)


class PresetModeV05(t.enum8):
    """Preset modes used by the TZE204_zxkwaztm thermostat."""

    Auto = 0x00
    Manual = 0x01


class WorkingDayV03(t.enum8):
    """Working-day modes used by the TZE204_zxkwaztm thermostat."""

    Five_Two = 0x00
    Six_One = 0x01
    Seven = 0x02


class TuyaScheduleClusterData(TuyaClusterData):
    """Tuya cluster data carrying a complete schedule byte array."""

    attr_value: t.CharacterString


class TuyaThermostatSchedule(TuyaThermostat):
    """Tuya thermostat cluster with schedule configuration attributes."""

    WORKDAY_SEQUENCE_MASK = 0x3E
    WEEKEND_SEQUENCE_MASK = 0x41

    class AttributeDefs(Thermostat.AttributeDefs):
        """Schedule attributes."""

        schedule_payload: Final = ZCLAttributeDef(
            id=0xFC00,
            type=t.CharacterString,
            access=SCHEDULE_ATTRIBUTE_ACCESS,
            manufacturer_code=None,
        )

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Send a full schedule payload as one Tuya datapoint."""
        schedule_attribute = self.AttributeDefs.schedule_payload
        schedule_key = next(
            (
                key
                for key in attributes
                if key
                in (
                    schedule_attribute.name,
                    schedule_attribute.id,
                    schedule_attribute,
                )
            ),
            None,
        )
        if schedule_key is None:
            return await super().write_attributes(
                attributes, manufacturer=manufacturer, **kwargs
            )
        if len(attributes) != 1:
            raise ValueError("schedule_payload must be written by itself")

        payload = t.CharacterString(_schedule_data(attributes[schedule_key]).hex())
        result = await super(TuyaAttributesCluster, self).write_attributes(
            {schedule_attribute.id: payload},
            manufacturer=manufacturer,
            **kwargs,
        )
        cluster_data = TuyaScheduleClusterData(
            endpoint_id=self.endpoint.endpoint_id,
            cluster_name=self.ep_attribute,
            cluster_attr=schedule_attribute.name,
            attr_value=payload,
            expect_reply=False,
            manufacturer=manufacturer,
        )
        self.endpoint.device.command_bus.listener_event(TUYA_MCU_COMMAND, cluster_data)
        return result

    async def command(
        self,
        command_id: foundation.GeneralCommand | int | t.uint8_t,
        *args: Any,
        manufacturer: int | t.uint16_t | UndefinedType | None = UNDEFINED,
        expect_reply: bool = True,
        tsn: int | t.uint8_t | None = None,
        **kwargs: Any,
    ) -> Any:
        """Translate SetWeeklySchedule into a Tuya DP 67 update."""
        command_def = self.ServerCommandDefs.set_weekly_schedule
        if command_id != command_def.id:
            return await super().command(
                command_id,
                *args,
                manufacturer=manufacturer,
                expect_reply=expect_reply,
                tsn=tsn,
                **kwargs,
            )

        response_schema = foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema

        def response(status: foundation.Status) -> Any:
            return response_schema(command_id=command_id, status=status)

        try:
            params = command_def.schema(*args, **kwargs)
        except (TypeError, ValueError, OverflowError):
            return response(foundation.Status.INVALID_FIELD)

        if (
            params.day_of_week_for_sequence is None
            or params.mode_for_sequence is None
            or params.num_transitions_for_sequence is None
            or params.values is None
        ):
            return response(foundation.Status.INVALID_FIELD)

        day_mask = int(params.day_of_week_for_sequence)
        if day_mask == self.WORKDAY_SEQUENCE_MASK:
            slot_offset = 0
            slot_count = WEEKDAY_SCHEDULE_SLOT_COUNT
        elif day_mask == self.WEEKEND_SEQUENCE_MASK:
            slot_offset = WEEKDAY_SCHEDULE_SLOT_COUNT * SCHEDULE_SLOT_SIZE
            slot_count = WEEKEND_SCHEDULE_SLOT_COUNT
        else:
            return response(foundation.Status.INVALID_FIELD)

        values = params.values
        transition_count = int(params.num_transitions_for_sequence)
        if (
            int(params.mode_for_sequence) != int(Thermostat.SeqMode.Heat)
            or not 1 <= transition_count <= slot_count
            or len(values) != transition_count * 2
        ):
            return response(foundation.Status.INVALID_FIELD)

        schedule_attribute = self.AttributeDefs.schedule_payload
        cached_schedule = self.get(schedule_attribute.name)
        if cached_schedule is None:
            return response(foundation.Status.FAILURE)

        try:
            schedule = bytearray(_schedule_data(cached_schedule))
            for index in range(transition_count):
                raw_time = values[index * 2]
                raw_temperature = values[index * 2 + 1]
                if (
                    isinstance(raw_time, bool)
                    or not isinstance(raw_time, (int, str))
                    or isinstance(raw_temperature, bool)
                    or not isinstance(raw_temperature, (int, str))
                ):
                    return response(foundation.Status.INVALID_FIELD)

                time_of_day = int(raw_time)
                temperature = int(raw_temperature)
                if (
                    not 0 <= time_of_day < 24 * 60
                    or not 0 <= temperature <= 5000
                    or temperature % 10
                ):
                    return response(foundation.Status.INVALID_FIELD)

                offset = slot_offset + index * SCHEDULE_SLOT_SIZE
                schedule[offset : offset + SCHEDULE_SLOT_SIZE] = bytes(
                    (
                        time_of_day // 60,
                        time_of_day % 60,
                    )
                ) + (temperature // 10).to_bytes(2, "big")

            payload = _schedule_to_dp(schedule).hex()
        except ValueError:
            return response(foundation.Status.INVALID_FIELD)

        write_result = await self.write_attributes(
            {schedule_attribute.name: payload},
            manufacturer=manufacturer,
        )
        try:
            status = write_result[0][0].status
        except (IndexError, TypeError):
            status = foundation.Status.FAILURE

        return response(status)


WEEKDAY_SCHEDULE_SLOT_COUNT = 6
WEEKEND_SCHEDULE_SLOT_COUNT = 2
SCHEDULE_SLOT_SIZE = 4
SCHEDULE_PAYLOAD_SIZE = 32


def _schedule_data(value: str | bytes | t.LVBytes) -> bytes:
    """Validate and return the raw schedule payload."""
    if isinstance(value, str):
        data = bytes.fromhex(value.removeprefix("0x").removeprefix("0X"))
    else:
        data = bytes(value)
    if len(data) != SCHEDULE_PAYLOAD_SIZE:
        raise ValueError(
            f"Expected {SCHEDULE_PAYLOAD_SIZE}-byte schedule, received {len(data)}"
        )
    return data


def _schedule_from_dp(value: bytes | t.LVBytes) -> t.CharacterString:
    """Store incoming DP 67 as a hex string, including incomplete reports."""
    return t.CharacterString(bytes(value).hex())


def _schedule_to_dp(value: str | bytes | t.LVBytes) -> t.Bytes:
    """Validate a packed schedule payload for DP 67."""
    data = _schedule_data(value)
    for offset in range(0, len(data), SCHEDULE_SLOT_SIZE):
        hour, minute = data[offset : offset + 2]
        temperature = int.from_bytes(data[offset + 2 : offset + 4], "big")

        if not 0 <= hour <= 23:
            raise ValueError(f"Schedule hour must be 0-23, received {hour}")
        if not 0 <= minute <= 59:
            raise ValueError(f"Schedule minute must be 0-59, received {minute}")
        if not 0 <= temperature <= 500:
            raise ValueError(
                f"Schedule temperature must be 0-500 tenths of a degree, received {temperature}"
            )

    return t.Bytes(data)


def _schedule_attributes(value: str | bytes | t.LVBytes) -> dict[str, Any]:
    """Parse the six workday and two weekend schedule slots."""
    data = _schedule_data(value)

    def slots(offset: int, count: int) -> list[dict[str, int | float]]:
        result = []
        for slot in range(count):
            slot_offset = offset + slot * SCHEDULE_SLOT_SIZE
            result.append(
                {
                    "hour": data[slot_offset],
                    "minute": data[slot_offset + 1],
                    "temperature": int.from_bytes(
                        data[slot_offset + 2 : slot_offset + 4], "big"
                    )
                    / 10,
                }
            )
        return result

    return {
        "workday_schedule": slots(0, WEEKDAY_SCHEDULE_SLOT_COUNT),
        "weekend_schedule": slots(
            WEEKDAY_SCHEDULE_SLOT_COUNT * SCHEDULE_SLOT_SIZE,
            WEEKEND_SCHEDULE_SLOT_COUNT,
        ),
    }


@dataclass(frozen=True, kw_only=True)
class TuyaThermostatScheduleSensorState(SensorState):
    """Sensor state with schedule attributes for Home Assistant."""

    workday_schedule: list[dict[str, int | float]] | None = None
    weekend_schedule: list[dict[str, int | float]] | None = None
    working_day: str | None = None
    schedule_payload: str | None = None
    schedule_error: str | None = None


class TuyaThermostatScheduleSensor(Sensor):
    """Diagnostic sensor displaying the packed Tuya thermostat schedule."""

    @property
    def state(self) -> TuyaThermostatScheduleSensorState:
        """Include parsed schedule values in the ZHA state."""
        state = super().state
        attributes = self.extra_state_attributes
        return TuyaThermostatScheduleSensorState(
            **{
                **state.__dict__,
                "extra_state_attribute_names": frozenset(attributes),
                **attributes,
            }
        )

    def on_add(self) -> None:
        """Listen for working-day changes on the Tuya cluster."""
        super().on_add()
        tuya_cluster = getattr(
            self.endpoint.zigpy_endpoint, TuyaMCUCluster.ep_attribute, None
        )
        if tuya_cluster is None:
            return

        for event_type in (
            AttributeReadEvent,
            AttributeReportedEvent,
            AttributeUpdatedEvent,
            AttributeWrittenEvent,
        ):
            self._on_remove_callbacks.append(
                tuya_cluster.on_event(
                    event_type.event_type, self._handle_working_day_updated
                )
            )

    def _handle_working_day_updated(self, event: Any) -> None:
        if event.attribute_name == "working_day":
            self.maybe_emit_state_changed_event()

    @property
    def native_value(self) -> str | None:
        """Return a short state for the schedule."""
        value = self._cluster.get("schedule_payload")
        if value is None:
            return None
        try:
            _schedule_data(value)
        except ValueError:
            return "Invalid schedule"
        return "Configured"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return parsed schedule slots and working-day context."""
        value = self._cluster.get("schedule_payload")
        if value is None:
            return {}

        try:
            attributes = _schedule_attributes(value)
        except ValueError as err:
            attributes = {
                "schedule_payload": (
                    value if isinstance(value, str) else bytes(value).hex()
                ),
                "schedule_error": str(err),
            }
        tuya_cluster = getattr(
            self.endpoint.zigpy_endpoint, TuyaMCUCluster.ep_attribute, None
        )
        working_day = tuya_cluster.get("working_day") if tuya_cluster else None
        if working_day is not None:
            attributes["working_day"] = (
                getattr(working_day, "name", str(working_day)).lower().replace("_", "-")
            )

        return attributes


thermostat_zxkwaztm = (
    TuyaQuirkBuilder("_TZE204_zxkwaztm", "TS0601")
    .tuya_dp(
        dp_id=1,
        ep_attribute=TuyaThermostatSchedule.ep_attribute,
        attribute_name=TuyaThermostat.AttributeDefs.system_mode.name,
        converter=lambda x: {
            True: Thermostat.SystemMode.Heat,
            False: Thermostat.SystemMode.Off,
        }[x],
        dp_converter=lambda x: {
            Thermostat.SystemMode.Heat: True,
            Thermostat.SystemMode.Off: False,
        }[x],
    )
    .tuya_enum(
        dp_id=2,
        attribute_name="preset_mode",
        enum_class=PresetModeV05,
        translation_key="preset_mode",
        fallback_name="Preset mode",
    )
    .tuya_switch(
        dp_id=10,
        attribute_name="frost_protection",
        translation_key="frost_protection",
        fallback_name="Frost protection",
    )
    .tuya_dp(
        dp_id=16,
        ep_attribute=TuyaThermostatSchedule.ep_attribute,
        attribute_name=TuyaThermostat.AttributeDefs.occupied_heating_setpoint.name,
        converter=lambda x: x * 10,
        dp_converter=lambda x: x // 10,
    )
    .tuya_dp(
        dp_id=24,
        ep_attribute=TuyaThermostatSchedule.ep_attribute,
        attribute_name=TuyaThermostat.AttributeDefs.local_temperature.name,
        converter=lambda x: x * 10,
    )
    .tuya_dp(
        dp_id=36,
        ep_attribute=TuyaThermostatSchedule.ep_attribute,
        attribute_name=TuyaThermostat.AttributeDefs.running_state.name,
        converter=lambda x: RunningState.Idle if not x else RunningState.Heat_State_On,
    )
    .tuya_switch(
        dp_id=40,
        attribute_name="child_lock",
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    .tuya_number(
        dp_id=109,
        attribute_name=TuyaThermostat.AttributeDefs.local_temperature_calibration.name,
        type=t.int32s,
        min_value=-9.9,
        max_value=9.9,
        unit=UnitOfTemperature.CELSIUS,
        step=0.1,
        multiplier=0.1,
        device_class=NumberDeviceClass.TEMPERATURE,
        translation_key="local_temperature_calibration",
        fallback_name="Local temperature calibration",
    )
    .tuya_number(
        dp_id=112,
        attribute_name="temperature_delta",
        type=t.uint16_t,
        unit=UnitOfTemperature.CELSIUS,
        min_value=0.1,
        max_value=10,
        step=0.1,
        multiplier=0.1,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        translation_key="temperature_delta",
        fallback_name="Temperature delta",
    )
    .tuya_enum(
        dp_id=31,
        attribute_name="working_day",
        enum_class=WorkingDayV03,
        translation_key="working_day",
        fallback_name="Working day",
    )
    .tuya_dp(
        dp_id=67,
        ep_attribute=TuyaThermostatSchedule.ep_attribute,
        attribute_name=TuyaThermostatSchedule.AttributeDefs.schedule_payload.name,
        converter=_schedule_from_dp,
        dp_converter=_schedule_to_dp,
    )
    .tuya_enchantment(read_attr_spell=False, data_query_spell=True)
)

thermostat_zxkwaztm.adds_entity(
    TuyaThermostatScheduleSensor,
    endpoint_id=1,
    cluster_id=TuyaThermostatSchedule.cluster_id,
    attribute_name=TuyaThermostatSchedule.AttributeDefs.schedule_payload.name,
    force_create=True,
    unique_id_suffix="schedule",
    entity_type=EntityType.DIAGNOSTIC,
    translation_key="schedule",
    fallback_name="Schedule",
)

(
    thermostat_zxkwaztm.adds(TuyaThermostatSchedule)
    .skip_configuration()
    .add_to_registry()
)
