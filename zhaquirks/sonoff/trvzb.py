"""Sonoff TRVZB - Zigbee Thermostatic Radiator Valve."""

from typing import Any, Final

from zigpy.time import TimeSnapshot
import zigpy.types as t
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import Time
from zigpy.zcl.clusters.hvac import SeqDayOfWeek, SeqMode, Thermostat
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    Direction,
    Status,
    WriteAttributesStatusRecord,
    ZCLAttributeDef,
    ZCLHeader,
)

from zhaquirks import LocalDataCluster
from zhaquirks.builder import (
    NumberDeviceClass,
    QuirkBuilder,
    UnitOfTemperature,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster


class CustomSonoffCluster(CustomCluster):
    """Custom Sonoff cluster."""

    cluster_id = 0xFC11

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        child_lock = ZCLAttributeDef(
            id=0x0000,
            type=t.Bool,
            manufacturer_code=None,
        )
        open_window = ZCLAttributeDef(
            id=0x6000,
            type=t.Bool,
            manufacturer_code=None,
        )
        frost_protection_temperature = ZCLAttributeDef(
            id=0x6002,
            type=t.int16s,
            manufacturer_code=None,
        )
        idle_steps = ZCLAttributeDef(
            id=0x6003,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        closing_steps = ZCLAttributeDef(
            id=0x6004,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_opening_limit_voltage = ZCLAttributeDef(
            id=0x6005,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_closing_limit_voltage = ZCLAttributeDef(
            id=0x6006,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_motor_running_voltage = ZCLAttributeDef(
            id=0x6007,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_opening_degree = ZCLAttributeDef(
            id=0x600B,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        valve_closing_degree = ZCLAttributeDef(
            id=0x600C,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        external_temperature_sensor_enable = ZCLAttributeDef(
            id=0x600E,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        external_temperature_sensor_value = ZCLAttributeDef(
            id=0x600D,
            type=t.int16s,
            manufacturer_code=None,
        )
        temperature_control_accuracy = ZCLAttributeDef(
            id=0x6011,
            type=t.int16s,
            manufacturer_code=None,
        )
        temporary_mode = ZCLAttributeDef(
            id=0x6014,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        temporary_mode_duration = ZCLAttributeDef(
            id=0x6015,
            type=t.uint32_t,
            manufacturer_code=None,
        )
        timer_mode_target_temperature = ZCLAttributeDef(
            id=0x6016,
            type=t.int16s,
            manufacturer_code=None,
        )
        smart_temperature_control = ZCLAttributeDef(
            id=0x6017,
            type=t.bitmap8,
            manufacturer_code=None,
        )
        # TRV-ZBT only: adaptive control lives here instead of 0x6017
        temperature_control_mode = ZCLAttributeDef(
            id=0x6013,
            type=t.enum8,
            manufacturer_code=None,
        )


SCHEDULE_MAX_TRANSITIONS = 6
SCHEDULE_MIN_TEMPERATURE = 4.0
SCHEDULE_MAX_TEMPERATURE = 35.0

# Weekday names, in the bit order of `SeqDayOfWeek` (Sunday is bit 0)
SCHEDULE_DAYS = (
    "sunday",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
)


def parse_weekly_schedule(value: str) -> list[tuple[int, int]]:
    """Parse a day schedule such as `00:00/19 06:30/21.5 22:00/19`.

    Each transition is `HH:MM/temperature`, separated by spaces. Returns a list of
    `(minutes since midnight, setpoint in hundredths of a degree)`, sorted by time.
    The format and the limits are the ones Zigbee2MQTT uses for the TRVZB.
    """
    transitions: dict[int, int] = {}

    for transition in value.split():
        time, sep, temperature = transition.partition("/")
        hours, sep_time, minutes = time.partition(":")

        if not (
            sep
            and sep_time
            and len(hours) == 2
            and len(minutes) == 2
            and hours.isdigit()
            and minutes.isdigit()
        ):
            raise ValueError(
                f"Invalid transition {transition!r}: use HH:MM/temperature,"
                " for example 06:30/21.5"
            )

        try:
            setpoint = float(temperature)
        except ValueError:
            raise ValueError(
                f"Invalid temperature in transition {transition!r}"
            ) from None

        if int(hours) > 23 or int(minutes) > 59:
            raise ValueError(f"Invalid time in transition {transition!r}")

        if not SCHEDULE_MIN_TEMPERATURE <= setpoint <= SCHEDULE_MAX_TEMPERATURE:
            raise ValueError(
                f"Invalid temperature in transition {transition!r}: it must be"
                f" between {SCHEDULE_MIN_TEMPERATURE:g} and"
                f" {SCHEDULE_MAX_TEMPERATURE:g} °C"
            )

        if not (setpoint * 2).is_integer():
            raise ValueError(
                f"Invalid temperature in transition {transition!r}: use steps of 0.5 °C"
            )

        minute_of_day = int(hours) * 60 + int(minutes)
        setpoint_hundredths = round(setpoint * 100)

        # The valve pads a day to 6 transitions by repeating one, and Zigbee2MQTT
        # shows them as they are: accept a repeated transition, so a schedule can
        # be copied from Zigbee2MQTT
        if transitions.get(minute_of_day, setpoint_hundredths) != setpoint_hundredths:
            raise ValueError(f"Two temperatures start at {time}")

        transitions[minute_of_day] = setpoint_hundredths

    if not transitions:
        raise ValueError("A day schedule needs at least one transition")

    if len(transitions) > SCHEDULE_MAX_TRANSITIONS:
        raise ValueError(
            f"A day schedule has at most {SCHEDULE_MAX_TRANSITIONS} transitions"
        )

    if 0 not in transitions:
        raise ValueError("The first transition of a day must start at 00:00")

    return sorted(transitions.items())


def format_weekly_schedule(transitions: list[tuple[int, int]]) -> str:
    """Format transitions as `HH:MM/temperature`, the format of the attributes."""
    return " ".join(
        f"{minute // 60:02d}:{minute % 60:02d}/{setpoint / 100:g}"
        for minute, setpoint in transitions
    )


class SonoffWeeklyScheduleCluster(LocalDataCluster):
    """Weekly schedule of the TRVZB, one text attribute per day.

    The valve follows this schedule in its Auto mode. Writing an attribute sends
    `SetWeeklySchedule` for that day to the Thermostat cluster.

    The TRVZB answers `GetWeeklySchedule` with `UNSUP_CLUSTER_COMMAND`, so the
    schedule can't be requested. The valve sends its schedule on its own, as one
    `GetWeeklyScheduleResponse` per day, after it joins and after a schedule is
    written. `SonoffThermostatCluster` passes these responses here.
    """

    cluster_id: Final = 0xFBFE
    ep_attribute: Final = "sonoff_weekly_schedule"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions, one per day, with the day's bit as ID."""

        weekly_schedule_sunday: Final = ZCLAttributeDef(
            id=0x0000, type=t.CharacterString
        )
        weekly_schedule_monday: Final = ZCLAttributeDef(
            id=0x0001, type=t.CharacterString
        )
        weekly_schedule_tuesday: Final = ZCLAttributeDef(
            id=0x0002, type=t.CharacterString
        )
        weekly_schedule_wednesday: Final = ZCLAttributeDef(
            id=0x0003, type=t.CharacterString
        )
        weekly_schedule_thursday: Final = ZCLAttributeDef(
            id=0x0004, type=t.CharacterString
        )
        weekly_schedule_friday: Final = ZCLAttributeDef(
            id=0x0005, type=t.CharacterString
        )
        weekly_schedule_saturday: Final = ZCLAttributeDef(
            id=0x0006, type=t.CharacterString
        )

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        **kwargs,
    ) -> list[list[WriteAttributesStatusRecord]]:
        """Send each day schedule to the valve, and keep the ones it accepts."""
        # Validate every day before sending anything
        schedules = []
        for attr, value in attributes.items():
            attr_def = self.find_attribute(attr)
            transitions = parse_weekly_schedule(str(value))
            schedules.append((attr_def, transitions))

        failures = []
        for attr_def, transitions in schedules:
            values: list[int] = []
            for minute, setpoint in transitions:
                values += [minute, setpoint]

            response = await self.endpoint.thermostat.set_weekly_schedule(
                num_transitions_for_sequence=len(transitions),
                day_of_week_for_sequence=SeqDayOfWeek(1 << attr_def.id),
                mode_for_sequence=SeqMode.Heat,
                values=values,
            )

            if response.status != Status.SUCCESS:
                failures.append(
                    WriteAttributesStatusRecord(
                        status=response.status, attrid=attr_def.id
                    )
                )
                continue

            self._update_attribute(attr_def.id, format_weekly_schedule(transitions))

        if failures:
            return [failures]

        return [[WriteAttributesStatusRecord(status=Status.SUCCESS)]]

    def handle_weekly_schedule_response(self, response: Any) -> None:
        """Keep the schedule the valve sent for one or more days."""
        if response.mode_for_sequence != SeqMode.Heat:
            self.debug("Ignoring a schedule that is not for heating: %s", response)
            return

        values = list(response.values)
        # Drop the transitions the valve repeats to pad a day to 6
        transitions = list(dict.fromkeys(zip(values[0::2], values[1::2])))
        schedule = format_weekly_schedule(transitions)

        for attr_def in self.AttributeDefs:
            if response.day_of_week_for_sequence & (1 << attr_def.id):
                self._update_attribute(attr_def.id, schedule)


class SonoffThermostatCluster(CustomCluster, Thermostat):
    """Thermostat cluster that keeps the weekly schedule the valve sends."""

    def handle_cluster_request(
        self,
        hdr: ZCLHeader,
        args: list[Any],
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Pass the valve's weekly schedule to the schedule cluster."""
        if (
            hdr.direction == Direction.Server_to_Client
            and hdr.command_id
            == Thermostat.ClientCommandDefs.get_weekly_schedule_response.id
        ):
            self.endpoint.sonoff_weekly_schedule.handle_weekly_schedule_response(args)
            return

        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)


# Seconds from 1970-01-01 to 2000-01-01, the start of the ZCL time
SECONDS_FROM_1970_TO_2000 = 946_684_800


class SonoffTimeCluster(CustomCluster, Time):
    """Time cluster that answers the TRVZB in seconds since 1970.

    The valve reads `time` and `local_time` from the coordinator after it joins and
    regularly afterwards. It counts them from 1970 instead of 2000, as the SONOFF
    bridge answers. With the ZCL time, the valve is 2 days behind in the week, and
    its weekly schedule applies the wrong day.
    """

    @staticmethod
    def _since_1970(value: t.uint32_t) -> int:
        """Shift a ZCL time to 1970, keeping the invalid value."""
        if value == t.UTCTime.INVALID:
            return value
        return value + SECONDS_FROM_1970_TO_2000

    def handle_read_attribute_time(self, snapshot: TimeSnapshot) -> t.UTCTime:
        """Return the UTC time in seconds since 1970."""
        return t.UTCTime(self._since_1970(snapshot.time))

    def handle_read_attribute_local_time(self, snapshot: TimeSnapshot) -> t.LocalTime:
        """Return the local time in seconds since 1970."""
        return t.LocalTime(self._since_1970(snapshot.local_time))


BASE_TRVZB_QUIRK = (
    QuirkBuilder()
    .replaces(CustomSonoffCluster)
    .switch(
        CustomSonoffCluster.AttributeDefs.child_lock.name,
        CustomSonoffCluster.cluster_id,
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.open_window.name,
        CustomSonoffCluster.cluster_id,
        translation_key="open_window",
        fallback_name="Open window",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.temporary_mode_duration.name,
        CustomSonoffCluster.cluster_id,
        min_value=0,
        max_value=1440,
        step=1,
        device_class=NumberDeviceClass.DURATION,
        unit=UnitOfTime.MINUTES,
        multiplier=1 / 60,
        translation_key="temporary_mode_duration",
        fallback_name="Temporary mode duration",
    )
    .write_attr_button(
        attribute_name=CustomSonoffCluster.AttributeDefs.temporary_mode.name,
        cluster_id=CustomSonoffCluster.cluster_id,
        attribute_value=0x00,
        unique_id_suffix="boost_mode",
        translation_key="boost_mode",
        fallback_name="Boost mode",
    )
    .write_attr_button(
        attribute_name=CustomSonoffCluster.AttributeDefs.temporary_mode.name,
        cluster_id=CustomSonoffCluster.cluster_id,
        attribute_value=0x01,
        unique_id_suffix="timer_mode",
        translation_key="timer_mode",
        fallback_name="Timer mode",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.valve_opening_degree.name,
        CustomSonoffCluster.cluster_id,
        min_value=0.0,
        max_value=100.0,
        step=1.0,
        translation_key="valve_opening_degree",
        fallback_name="Valve opening degree",
        initially_disabled=True,
    )
    .number(
        CustomSonoffCluster.AttributeDefs.valve_closing_degree.name,
        CustomSonoffCluster.cluster_id,
        min_value=0.0,
        max_value=100.0,
        step=1.0,
        translation_key="valve_closing_degree",
        fallback_name="Valve closing degree",
        initially_disabled=True,
    )
    .number(
        CustomSonoffCluster.AttributeDefs.temperature_control_accuracy.name,
        CustomSonoffCluster.cluster_id,
        min_value=-1.0,
        max_value=-0.2,
        step=0.2,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="temperature_control_accuracy",
        fallback_name="Temperature control accuracy",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.external_temperature_sensor_enable.name,
        CustomSonoffCluster.cluster_id,
        translation_key="external_temperature_sensor",
        fallback_name="External temperature sensor",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.external_temperature_sensor_value.name,
        CustomSonoffCluster.cluster_id,
        min_value=0.0,
        max_value=99.9,
        step=0.1,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="external_temperature_sensor_value",
        fallback_name="External temperature sensor value",
    )
)

TRVZB_QUIRK = (
    BASE_TRVZB_QUIRK.clone()
    .applies_to("SONOFF", "TRVZB")
    .number(
        CustomSonoffCluster.AttributeDefs.timer_mode_target_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=4.0,
        max_value=35.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="timer_mode_target_temperature",
        fallback_name="Timer mode target temperature",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.frost_protection_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=4.0,
        max_value=35.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="frost_protection_temperature",
        fallback_name="Frost protection temperature",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.smart_temperature_control.name,
        # ControlModeType,
        CustomSonoffCluster.cluster_id,
        on_value=2,
        off_value=0,
        translation_key="adaptive_mode",
        fallback_name="Adaptive mode",
    )
    # The TRV-ZBT doesn't get it: Zigbee2MQTT programs its schedules with
    # Sonoff-specific schedule groups, not with SetWeeklySchedule
    .adds(SonoffWeeklyScheduleCluster)
    .replaces(SonoffThermostatCluster)
    .replaces(SonoffTimeCluster, cluster_type=ClusterType.Client)
)

# Numbered from Monday: Home Assistant sorts the entities by name, so the number
# keeps the days in order in every language
for _number, _day in enumerate(SCHEDULE_DAYS[1:] + SCHEDULE_DAYS[:1], start=1):
    # Disabled by default: on a valve paired before this quirk, they stay unknown
    # until the valve rejoins or a schedule is written
    TRVZB_QUIRK.sensor(
        f"weekly_schedule_{_day}",
        SonoffWeeklyScheduleCluster.cluster_id,
        initially_disabled=True,
        translation_key=f"weekly_schedule_{_day}",
        fallback_name=f"Weekly schedule {_number} {_day.capitalize()}",
    )

TRVZB_QUIRK.add_to_registry()

(
    # The TRV-ZBT has the same 0xFC11 attribute set, except that adaptive
    # control is `temperature_control_mode` (0x6013, enum8, 1 = manual,
    # 2 = adaptive); 0x6017 is unsupported on this model. It also only
    # accepts frost protection from 5 to 15 °C and a timer mode target
    # temperature from 5 to 30 °C; other values are rejected.
    BASE_TRVZB_QUIRK.clone()
    .applies_to("SONOFF", "TRV-ZBT")
    .number(
        CustomSonoffCluster.AttributeDefs.timer_mode_target_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=5.0,
        max_value=30.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="timer_mode_target_temperature",
        fallback_name="Timer mode target temperature",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.frost_protection_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=5.0,
        max_value=15.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="frost_protection_temperature",
        fallback_name="Frost protection temperature",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.temperature_control_mode.name,
        CustomSonoffCluster.cluster_id,
        on_value=2,
        off_value=1,
        translation_key="adaptive_mode",
        fallback_name="Adaptive mode",
    )
    .add_to_registry()
)
