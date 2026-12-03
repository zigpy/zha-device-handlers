"""Quirk for the BSEED E-Series gas boiler thermostat (Tuya TS0601, _TZE204_5toc8efa).

Standalone quirk for one device (quirks v2). It does not touch the built-in Moes BHT
quirk (zhaquirks.tuya.ts0601_electric_heating), which keeps handling its own models.

Datapoints were observed on a real device by changing settings on the unit and
reading the raw Tuya frames:

  DP 1    bool   on/off                          (0 = off, 1 = on)
  DP 2    enum   operating mode                  (0 = schedule, 1 = manual)
  DP 16   value  target temperature              (decidegrees C)
  DP 24   value  room temperature                (decidegrees C)
  DP 36   enum   running state                   (0 = heating, 1 = idle)
  DP 40   bool   child lock                      (0 = unlocked)
  DP 43   enum   P4 sensor type                  (0 = In, 1 = AL, 2 = Ou)
  DP 27   value  P1 temperature calibration      (whole C, signed)
  DP 103  value  P2 deadzone                     (whole C)
  DP 20/26 value P5 minimum set temperature      (decidegrees C)
  DP 18/19 value P6 maximum set temperature      (decidegrees C)
  DP 104  value  P9 high temperature protection  (decidegrees C)
  DP 110, 109, 108, 107, 106, 105, 101  raw      weekly schedule, days 1 to 7

Minimum and maximum are each reported on two datapoints and a write to either one
moves both, but the unit echoes only the datapoint written. DP 20 and DP 18 are used.

Weekly schedule. One raw datapoint per day, 17 bytes: the day number (1 to 7), then
four periods of [hour, minute, temperature high byte, temperature low byte], the
temperature being decidegrees C as a big-endian 16 bit number. Example, day 7:

  07 | 06 00 00 c8 | 0b 23 00 dc | 0d 1e 00 c8 | 11 1e 00 c8
       06:00 20.0    11:35 22.0    13:30 20.0    17:30 20.0

The unit reports all seven days whenever the schedule is edited on it, but not in
reply to "query data", and a datapoint write is applied and echoed back. Entities:
a text sensor per day ("06:00 20.0 | 11:30 20.0 | ...") and a writable raw attribute
schedule_day_N, set from a hex string such as "07 06 00 00 c8 ..." with the
zha.set_zigbee_cluster_attribute service.

Settings with no datapoint, so they cannot be reached over Zigbee: P3 button
locking, P7 temperature display, P8 low temperature protection and the standby
brightness. Not understood: DP 3 (enum, always 1) and DP 102 (value, always 0,
reported every minute; possibly an external sensor reading).
"""

import asyncio

from zigpy.types import t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.hvac import RunningState, Thermostat

from zhaquirks.builder import UnitOfTemperature
from zhaquirks.tuya import (
    TUYA_QUERY_DATA,
    TUYA_SET_TIME,
    TuyaCommand,
    TuyaDatapointData,
    TuyaTimePayload,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import TuyaAttributesCluster, TuyaMCUCluster


class BseedMode(t.enum8):
    """Operating mode of the thermostat (DP 2)."""

    Schedule = 0x00
    Manual = 0x01


class BseedSensorType(t.enum8):
    """Temperature sensor used for control (DP 43, menu item "Sensor type")."""

    Internal = 0x00  # shown as "In"
    All = 0x01  # shown as "AL": internal for control, external for the limit
    External = 0x02  # shown as "Ou"


class ScheduleBytes(t.LVBytes):
    """Raw schedule payload. Tuya raw datapoints carry no length prefix of their own."""

    def __new__(cls, value=b""):
        """Accept bytes, a list of ints, or hex text such as "01 06 00 00 c8"."""
        if isinstance(value, str):
            value = bytes.fromhex(value)
        return super().__new__(cls, value)

    def serialize(self) -> bytes:
        """Serialize without the ZCL length prefix."""
        return bytes(self)


def format_schedule(raw) -> str:
    """Decode one day's raw schedule into text: "06:00 20.0 | 11:30 20.0 | ..."."""
    data = bytes(raw)
    if len(data) != 17:
        return data.hex(" ")  # not the layout we know: show the bytes unchanged
    periods = []
    for i in range(1, 17, 4):
        hour, minute, temp_hi, temp_lo = data[i : i + 4]
        temp = (temp_hi << 8 | temp_lo) / 10
        periods.append(f"{hour:02d}:{minute:02d} {temp:.1f}")
    return " | ".join(periods)


class BseedThermostat(Thermostat, TuyaAttributesCluster):
    """Local thermostat cluster for the BSEED boiler thermostat."""

    _CONSTANT_ATTRIBUTES = {
        Thermostat.AttributeDefs.ctrl_sequence_of_oper.id: Thermostat.ControlSequenceOfOperation.Heating_Only
    }

    def __init__(self, *args, **kwargs):
        """Init the thermostat cluster."""
        super().__init__(*args, **kwargs)
        self.add_unsupported_attribute(
            Thermostat.AttributeDefs.setpoint_change_source.id
        )
        self.add_unsupported_attribute(
            Thermostat.AttributeDefs.setpoint_change_source_timestamp.id
        )
        self.add_unsupported_attribute(Thermostat.AttributeDefs.pi_heating_demand.id)
        self.add_unsupported_attribute(
            Thermostat.AttributeDefs.local_temperature_calibration.id
        )


class BseedTuyaMCUCluster(TuyaMCUCluster):
    """Tuya MCU cluster. The time reply is a plain (not manufacturer specific) command.

    This is how the unit accepted the time in testing; it also ignores the MCU version.
    """

    class ServerCommandDefs(TuyaMCUCluster.ServerCommandDefs):
        """Server command definitions."""

        set_time = foundation.ZCLCommandDef(
            id=TUYA_SET_TIME,
            schema={"time": TuyaTimePayload},
            is_manufacturer_specific=False,
        )

    # Seconds to wait after a mode write before asking for the datapoints.
    REFRESH_DELAY = 1.0

    def handle_mcu_version_response(
        self,
        payload: TuyaMCUCluster.MCUVersion,  # type:ignore[valid-type]
    ) -> foundation.Status:
        """Ignore the MCU version response."""
        return foundation.Status.SUCCESS

    async def write_attributes(self, attributes, *args, **kwargs):
        """Write, then refresh the datapoints after a mode change.

        When the mode is changed from Home Assistant the unit only echoes the mode;
        it does not report the target temperature that goes with the new mode (it
        does when the mode is changed on the unit). Asking it to re-report fixes that.
        """
        names = {}
        for attr, value in attributes.items():
            try:
                names[self.find_attribute(attr).name] = value
            except (KeyError, AttributeError):
                names[attr] = value

        # The stock Tuya write path only carries integers, so raw datapoints (the
        # weekly schedule) are sent here.
        raw = {n: v for n, v in names.items() if str(n).startswith("schedule_day_")}
        rest = {n: v for n, v in names.items() if n not in raw}
        for name, value in raw.items():
            self._write_raw_datapoint(name, ScheduleBytes(value))

        result = [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]
        if rest:
            result = await super().write_attributes(rest, *args, **kwargs)
        if "operating_mode" in rest:
            self.create_catching_task(self._refresh_datapoints())
        return result

    def _write_raw_datapoint(self, attribute_name: str, value: ScheduleBytes) -> None:
        """Send one raw datapoint (Tuya set_data) and cache the new value."""
        for dp in self.get_dp_mapping(self.endpoint.endpoint_id, attribute_name):
            command = TuyaCommand(
                status=0,
                tsn=self.endpoint.device.application.get_sequence(),
                datapoints=[TuyaDatapointData(dp, value)],
            )
            self.create_catching_task(
                self.command(self.mcu_write_command, command, expect_reply=False)
            )
        self.update_attribute(attribute_name, value)

    async def _refresh_datapoints(self) -> None:
        """Ask the unit to report all its datapoints (Tuya "query data")."""
        await asyncio.sleep(self.REFRESH_DELAY)
        await self.command(TUYA_QUERY_DATA, expect_reply=False)


# Weekly schedule: one raw datapoint per weekday, 17 bytes each: the day number
# (1..7), then 4 periods of [hour, minute, temp_hi, temp_lo], the temperature being
# decidegrees C big-endian. Day 1 is DP 110 counting down to day 6 = DP 105, and
# day 7 = DP 101. The unit re-reports all seven whenever the schedule is edited.
SCHEDULE_DPS = ((110, 1), (109, 2), (108, 3), (107, 4), (106, 5), (105, 6), (101, 7))

builder = (
    TuyaQuirkBuilder("_TZE204_5toc8efa", "TS0601")
    .tuya_dp(
        dp_id=1,
        ep_attribute=BseedThermostat.ep_attribute,
        attribute_name=BseedThermostat.AttributeDefs.system_mode.name,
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
        attribute_name="operating_mode",
        enum_class=BseedMode,
        translation_key="operating_mode",
        fallback_name="Operating mode",
    )
    .tuya_dp(
        dp_id=16,
        ep_attribute=BseedThermostat.ep_attribute,
        attribute_name=BseedThermostat.AttributeDefs.occupied_heating_setpoint.name,
        converter=lambda x: x * 10,  # decidegrees -> ZCL centidegrees
        dp_converter=lambda x: round(x / 10),  # centidegrees -> decidegrees
    )
    .tuya_dp(
        dp_id=24,
        ep_attribute=BseedThermostat.ep_attribute,
        attribute_name=BseedThermostat.AttributeDefs.local_temperature.name,
        converter=lambda x: x * 10,
    )
    .tuya_dp(
        dp_id=36,
        ep_attribute=BseedThermostat.ep_attribute,
        attribute_name=BseedThermostat.AttributeDefs.running_state.name,
        # 0 = heating, 1 = idle
        converter=lambda x: RunningState.Idle if x else RunningState.Heat_State_On,
    )
    .tuya_enum(
        dp_id=43,
        attribute_name="sensor_type",
        enum_class=BseedSensorType,
        translation_key="sensor_type",
        fallback_name="Sensor type",
    )
    .tuya_switch(
        dp_id=40,
        attribute_name="child_lock",
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    # Settings menu items. Identified by changing each on the unit and watching the
    # datapoint that moved: P1 calibration -> DP 27, P2 deadzone -> DP 103,
    # P9 high temperature protection -> DP 104, P5 min -> DP 20 and 26,
    # P6 max -> DP 18 and 19 (see the limit entries further down).
    .tuya_number(
        dp_id=27,
        attribute_name="temperature_calibration",
        type=t.int32s,
        min_value=-9,
        max_value=9,
        step=1,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="temperature_calibration",
        fallback_name="Temperature calibration",
    )
    .tuya_number(
        dp_id=103,
        attribute_name="deadzone",
        type=t.uint32_t,
        min_value=1,
        max_value=5,
        step=1,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="deadzone",
        fallback_name="Deadzone",
    )
    .tuya_number(
        dp_id=104,
        attribute_name="high_temp_protection",
        type=t.uint32_t,
        min_value=10,
        max_value=70,
        step=1,
        multiplier=0.1,  # decidegrees -> degrees
        unit=UnitOfTemperature.CELSIUS,
        translation_key="high_temp_protection",
        fallback_name="High temperature protection",
    )
    # P5 / P6: the unit reports each limit on two datapoints (min 20 + 26, max 18 + 19)
    # and a write to either moves both, but it echoes only the datapoint written. DP 20
    # and DP 18 are used: they feed the thermostat's own limit attributes, which both
    # the climate range and the two number entities below use.
    .tuya_dp(
        dp_id=20,
        ep_attribute=BseedThermostat.ep_attribute,
        attribute_name=BseedThermostat.AttributeDefs.min_heat_setpoint_limit.name,
        converter=lambda x: x * 10,  # decidegrees -> ZCL centidegrees
        dp_converter=lambda x: round(x / 10),
    )
    .tuya_dp(
        dp_id=18,
        ep_attribute=BseedThermostat.ep_attribute,
        attribute_name=BseedThermostat.AttributeDefs.max_heat_setpoint_limit.name,
        converter=lambda x: x * 10,
        dp_converter=lambda x: round(x / 10),
    )
    .number(
        attribute_name=Thermostat.AttributeDefs.min_heat_setpoint_limit.name,
        cluster_id=Thermostat.cluster_id,
        min_value=5,
        max_value=15,
        step=1,
        multiplier=0.01,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="min_set_temperature",
        fallback_name="Minimum set temperature",
    )
    .number(
        attribute_name=Thermostat.AttributeDefs.max_heat_setpoint_limit.name,
        cluster_id=Thermostat.cluster_id,
        min_value=15,
        max_value=45,
        step=1,
        multiplier=0.01,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="max_set_temperature",
        fallback_name="Maximum set temperature",
    )
    .adds(BseedThermostat)
)

for _dp, _day in SCHEDULE_DPS:
    builder = builder.tuya_dp_attribute(
        dp_id=_dp,
        attribute_name=f"schedule_day_{_day}",
        type=ScheduleBytes,
        access=foundation.ZCLAttributeAccess.Read | foundation.ZCLAttributeAccess.Write,
        converter=ScheduleBytes,
        dp_converter=ScheduleBytes,
    )
    # A read-only text sensor showing the decoded schedule of that day.
    builder = builder.sensor(
        attribute_name=f"schedule_day_{_day}",
        cluster_id=TuyaMCUCluster.cluster_id,
        attribute_converter=format_schedule,
        translation_key=f"schedule_day_{_day}",
        fallback_name=f"Schedule day {_day}",
    )

builder.skip_configuration().add_to_registry(replacement_cluster=BseedTuyaMCUCluster)
