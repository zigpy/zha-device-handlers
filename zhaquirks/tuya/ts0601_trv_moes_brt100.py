"""Moes BRT-100-TRV (TS0601) thermostat support.

Datapoint map taken from zigbee-herdsman-converters (``Moes BRT-100-TRV``)::

    DP    meaning                              unit / values
    ----  -----------------------------------  --------------------------------
      1   preset / mode                        enum 0 programming, 1 manual,
                                                   2 temporary_manual, 3 holiday
      2   occupied_heating_setpoint            °C (1 °C steps)
      3   local_temperature                    0.1 °C
      4   boost_heating                        bool
      5   boost_heating_countdown              min
      7   running state                        enum, 1 = idle
      8   window_detection (function)          bool
      9   window (status)                      bool, 0 = open
     13   child_lock                           bool
     14   battery                              %
    101   schedule (12 x h/m/temp)             36 bytes, read/write (raw)
    103   boost duration setting               s
    104   valve position                       %
    105   local temperature calibration        °C, -9..9 (whole kelvin)
    106   eco_mode                             bool
    107   eco_temperature                      °C
    108   max_temperature                      °C
    109   min_temperature                      °C

This replaces the legacy ``ts0601_trv.MoesHY368_Type1new`` quirk, which reused
the Moes HY368 datapoint map and therefore mapped most datapoints of this device
to the wrong attributes (mode, calibration, min/max temperatures, boost time and
window detection all differ).

Two device quirks are compensated in software:

* after a calibration change (DP 105) the TRV keeps reporting the previous room
  temperature until the temperature actually changes, so the calibration delta
  is applied to ``local_temperature`` (as zigbee2mqtt does);
* the min/max temperatures (DP 108/109) are mirrored on the ZCL
  ``min/max_heat_setpoint_limit`` attributes, so the climate entity uses the
  device's range instead of ZHA's 0-35 °C default.

The device only sends its configuration datapoints when they change, so the
Tuya "data query" spell is cast during configuration to request a full status
dump.
"""

from typing import Any

from zigpy.types import t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.hvac import RunningState, Thermostat

from zhaquirks.builder import (
    PERCENTAGE,
    BinarySensorDeviceClass,
    EntityType,
    NumberDeviceClass,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfTemperature,
    UnitOfTime,
)
from zhaquirks.tuya import (
    TUYA_SET_DATA,
    TuyaCommand,
    TuyaData,
    TuyaDatapointData,
    TuyaDPType,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import TuyaAttributesCluster, TuyaClusterData, TuyaMCUCluster

DP_MODE = 1
DP_SETPOINT = 2
DP_LOCAL_TEMPERATURE = 3
DP_BOOST = 4
DP_BOOST_COUNTDOWN = 5
DP_VALVE_STATE = 7
DP_WINDOW_DETECTION = 8
DP_WINDOW = 9
DP_CHILD_LOCK = 13
DP_BATTERY = 14
DP_SCHEDULE = 101
DP_BOOST_DURATION = 103
DP_VALVE_POSITION = 104
DP_TEMPERATURE_CALIBRATION = 105
DP_ECO_MODE = 106
DP_ECO_TEMPERATURE = 107
DP_MAX_TEMPERATURE = 108
DP_MIN_TEMPERATURE = 109

OPERATION_PRESET_ATTR = 0x4002
SCHEDULE_ATTR = 0x0065

SCHEDULE_DAYS = ("Mo-Fr", "Sat", "Sun")
SCHEDULE_SLOTS = 4
SCHEDULE_SLOT_SIZE = 3
SCHEDULE_SIZE = len(SCHEDULE_DAYS) * SCHEDULE_SLOTS * SCHEDULE_SLOT_SIZE


def pack_schedule(value: Any) -> bytes:
    """Validate the 36 byte weekly program before writing it to DP 101."""
    data = bytes(value or ())
    if len(data) != SCHEDULE_SIZE:
        raise ValueError(
            f"weekly schedule must be {SCHEDULE_SIZE} bytes, got {len(data)}"
        )

    return data


def format_schedule(value: Any) -> str | None:
    """Render the 36 byte weekly program (DP 101) as a readable string."""
    data = bytes(value or ())
    if len(data) < SCHEDULE_SIZE:
        return None

    days = []
    for day in range(len(SCHEDULE_DAYS)):
        slots = []
        for slot in range(SCHEDULE_SLOTS):
            index = (day * SCHEDULE_SLOTS + slot) * SCHEDULE_SLOT_SIZE
            hour, minute, temp = data[index : index + SCHEDULE_SLOT_SIZE]
            slots.append(f"{hour:02d}:{minute:02d}/{temp / 2:g}°C")
        days.append(f"{SCHEDULE_DAYS[day]} " + ", ".join(slots))

    return " | ".join(days)


class Preset(t.enum8):
    """Preset values understood by ZHA's `BecaThermostat` climate entity."""

    Away = 0x00
    Schedule = 0x01
    Manual = 0x02
    Comfort = 0x03
    Eco = 0x04
    Boost = 0x05
    Complex = 0x06
    TempManual = 0x07


# DP 1 (device) <-> operation_preset (ZHA)
MODE_TO_PRESET: dict[int, Preset] = {
    0: Preset.Schedule,
    1: Preset.Manual,
    2: Preset.TempManual,
    3: Preset.Away,
}
PRESET_TO_MODE: dict[Preset, int] = {
    Preset.Schedule: 0,
    Preset.Manual: 1,
    Preset.TempManual: 2,
    Preset.Away: 3,
    # not used by this device, keep sane fallbacks
    Preset.Comfort: 0,
    Preset.Complex: 0,
}


class BecaThermostatCluster(Thermostat, TuyaAttributesCluster):
    """Thermostat cluster fed by Tuya datapoints."""

    _CONSTANT_ATTRIBUTES = {
        Thermostat.AttributeDefs.ctrl_sequence_of_oper.id: (
            Thermostat.ControlSequenceOfOperation.Heating_Only
        ),
        Thermostat.AttributeDefs.system_mode.id: Thermostat.SystemMode.Heat,
        # the physical limits are enforced by the device itself
        Thermostat.AttributeDefs.abs_min_heat_setpoint_limit.id: 0,
        Thermostat.AttributeDefs.abs_max_heat_setpoint_limit.id: 3500,
    }

    class AttributeDefs(Thermostat.AttributeDefs):
        """Cluster attributes."""

        operation_preset = foundation.ZCLAttributeDef(
            id=OPERATION_PRESET_ATTR,
            type=Preset,
            is_manufacturer_specific=True,
        )
        schedule = foundation.ZCLAttributeDef(
            id=SCHEDULE_ATTR,
            type=t.LVBytes,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write
            | foundation.ZCLAttributeAccess.Report,
            is_manufacturer_specific=True,
        )

    def __init__(self, *args, **kwargs) -> None:
        """Init."""
        super().__init__(*args, **kwargs)
        # exposed as a separate, correctly scaled number entity instead
        self.add_unsupported_attribute(
            Thermostat.AttributeDefs.local_temperature_calibration.id
        )
        self.add_unsupported_attribute(Thermostat.AttributeDefs.pi_heating_demand.id)
        self.add_unsupported_attribute(Thermostat.AttributeDefs.pi_cooling_demand.id)
        self.add_unsupported_attribute(
            Thermostat.AttributeDefs.setpoint_change_source.id
        )
        self.add_unsupported_attribute(
            Thermostat.AttributeDefs.setpoint_change_source_timestamp.id
        )

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | t.uint16_t | None = None,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Expand preset/schedule writes into the datapoints the device expects."""
        records = self._write_attr_records(attributes)

        preset: Preset | None = None
        schedule: bytes | None = None
        remaining: dict[int, Any] = {}

        for record in records:
            name = self.attributes[record.attrid].name
            if name == "operation_preset":
                preset = Preset(record.value.value)
            elif name == "schedule":
                # `TuyaClusterData.attr_value` only carries integers, raw byte
                # attributes are written straight to the MCU below
                schedule = pack_schedule(record.value.value)
            else:
                remaining[record.attrid] = record.value.value

        if remaining:
            await super().write_attributes(
                remaining, manufacturer=manufacturer, **kwargs
            )

        mcu: BecaMCUCluster = self.endpoint.tuya_manufacturer
        if preset is not None:
            await mcu.async_write_preset(preset)
        if schedule is not None:
            await mcu.async_send_datapoints({DP_SCHEDULE: schedule})

        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]


class BecaMCUCluster(TuyaMCUCluster):
    """Tuya MCU cluster with BRT-100 specific datapoint handling."""

    # last mode reported through DP 1, used to fall back from boost/eco
    _mode_preset: Preset = Preset.Manual
    _boost_active: bool = False
    _eco_active: bool = False
    # last calibration value this cluster has seen, used to shift the temperature
    _calibration: int | None = None
    # setpoint shown by the device before eco mode replaced it
    _setpoint_before_eco: int | None = None

    def _dp_2_attr_update(self, datapoint: TuyaDatapointData) -> None:
        """Keep the thermostat cluster in sync with the mapped datapoints."""
        super()._dp_2_attr_update(datapoint)

        if datapoint.dp == DP_TEMPERATURE_CALIBRATION:
            self._track_calibration(int(datapoint.data.payload))
        elif datapoint.dp in (DP_MAX_TEMPERATURE, DP_MIN_TEMPERATURE):
            self._sync_setpoint_limits()
        elif datapoint.dp in (DP_ECO_TEMPERATURE, DP_SETPOINT) and self._eco_active:
            # the device keeps reporting its own setpoint, eco mode uses DP 107
            self._sync_eco_setpoint()

    def _track_calibration(self, value: int) -> None:
        """Mirror a calibration change on the reported room temperature.

        The TRV reports the *calibrated* room temperature, but after changing the
        calibration it keeps sending the previous value until the temperature
        actually changes.  Compensate in software by applying the calibration
        delta to ``local_temperature`` (zigbee2mqtt does the same).

        The delta is tracked here instead of being read from the attribute cache,
        because a local write updates the cache before this handler runs.
        """
        previous, self._calibration = self._calibration, value

        if previous is None or previous == value:
            return

        thermostat = self.endpoint.thermostat
        current = thermostat.get(Thermostat.AttributeDefs.local_temperature.name)
        if current is None:
            return

        thermostat.update_attribute(
            Thermostat.AttributeDefs.local_temperature.name,
            int(current) + (value - previous) * 100,
        )

    def _sync_eco_setpoint(self) -> None:
        """Show the eco temperature as the target while eco mode is active.

        In eco mode the TRV regulates to its own eco temperature (DP 107) and
        keeps reporting the manual setpoint, so the climate entity would show a
        target that is not actually used.
        """
        thermostat = self.endpoint.thermostat
        attribute = Thermostat.AttributeDefs.occupied_heating_setpoint.name

        if not self._eco_active:
            if self._setpoint_before_eco is not None:
                thermostat.update_attribute(attribute, self._setpoint_before_eco)
                self._setpoint_before_eco = None
            return

        eco_temperature = self.get("eco_temperature")
        if eco_temperature is None:
            return

        if self._setpoint_before_eco is None:
            current = thermostat.get(attribute)
            if current is None:
                return
            self._setpoint_before_eco = int(current)

        thermostat.update_attribute(attribute, int(eco_temperature) * 100)

    def _sync_setpoint_limits(self) -> None:
        """Mirror the min/max datapoints on the thermostat setpoint limits.

        ZHA derives the climate entity's ``min_temp``/``max_temp`` from the ZCL
        limits, so without this the climate card would keep offering 0-35 C.
        """
        thermostat = self.endpoint.thermostat
        for attribute, limit in (
            ("max_temperature", Thermostat.AttributeDefs.max_heat_setpoint_limit.name),
            ("min_temperature", Thermostat.AttributeDefs.min_heat_setpoint_limit.name),
        ):
            value = self.get(attribute)
            if value is not None:
                thermostat.update_attribute(limit, int(value) * 100)

    def tuya_mcu_command(self, cluster_data: TuyaClusterData) -> None:
        """Keep the thermostat cluster in sync with local writes."""
        super().tuya_mcu_command(cluster_data)

        if cluster_data.cluster_attr == "temperature_calibration":
            self._track_calibration(int(cluster_data.attr_value))
        elif cluster_data.cluster_attr in ("max_temperature", "min_temperature"):
            self._sync_setpoint_limits()
        elif cluster_data.cluster_attr == "eco_temperature":
            self._sync_eco_setpoint()

    def _update_operation_preset(self) -> None:
        """Recompute the preset exposed on the thermostat cluster."""
        if self._boost_active:
            preset = Preset.Boost
        elif self._eco_active:
            preset = Preset.Eco
        else:
            preset = self._mode_preset

        thermostat = self.endpoint.thermostat
        if thermostat.get("operation_preset") != preset:
            thermostat.update_attribute("operation_preset", preset)

    def _dp_2_mode_update(self, datapoint: TuyaDatapointData) -> None:
        """DP 1: preset / operating mode."""
        self._mode_preset = MODE_TO_PRESET.get(
            int(datapoint.data.payload), Preset.Manual
        )
        self._update_operation_preset()

    def _dp_2_boost_update(self, datapoint: TuyaDatapointData) -> None:
        """DP 4: boost heating."""
        self._dp_2_attr_update(datapoint)
        self._boost_active = bool(datapoint.data.payload)
        self._update_operation_preset()

    def _dp_2_eco_update(self, datapoint: TuyaDatapointData) -> None:
        """DP 106: eco mode."""
        self._dp_2_attr_update(datapoint)
        self._eco_active = bool(datapoint.data.payload)
        self._update_operation_preset()
        self._sync_eco_setpoint()

    @staticmethod
    def _tuya_data(value: Any) -> TuyaData:
        """Build a Tuya datapoint payload, deriving its type from the value.

        Raw payloads have to be handed over as ``raw`` bytes: ``TuyaData.payload``
        serialises the value including its own length prefix, which would end up
        duplicated in the frame.
        """
        if isinstance(value, (bytes, bytearray, t.LVBytes)):
            data = TuyaData(raw=bytes(value))
            data.dp_type = TuyaDPType.RAW
            return data

        return TuyaData(value)

    async def async_send_datapoints(self, datapoints: dict[int, Any]) -> None:
        """Send raw datapoints, the tuya data type is derived from the value."""
        tuya_datapoints = [
            TuyaDatapointData(dp, self._tuya_data(value))
            for dp, value in datapoints.items()
        ]
        command = TuyaCommand(
            status=0,
            tsn=self.endpoint.device.application.get_sequence(),
            datapoints=tuya_datapoints,
        )
        await self.command(TUYA_SET_DATA, command, expect_reply=False)

    async def async_write_preset(self, preset: Preset) -> None:
        """Write a preset, mirroring the zigbee2mqtt datapoints.

        zigbee2mqtt has three independent controls: ``preset`` (DP 1),
        ``boost_heating`` (DP 4) and ``eco_mode`` (DP 106).  The climate entity
        has a single preset, so leaving boost/eco clears the flag, while writing
        a mode preset only touches DP 1.
        """
        if preset is Preset.Boost:
            await self.async_send_datapoints({DP_BOOST: True})
        elif preset is Preset.Eco:
            await self.async_send_datapoints({DP_ECO_MODE: True})
            self._eco_active = True
            self._sync_eco_setpoint()
        else:
            datapoints: dict[int, Any] = {
                DP_MODE: t.enum8(PRESET_TO_MODE.get(preset, 1))
            }
            if self._boost_active:
                datapoints[DP_BOOST] = False
            if self._eco_active:
                datapoints[DP_ECO_MODE] = False

            await self.async_send_datapoints(datapoints)

            if DP_ECO_MODE in datapoints:
                self._eco_active = False
                self._sync_eco_setpoint()


(
    TuyaQuirkBuilder("_TZE200_b6wax7g0", "TS0601")
    .adds(BecaThermostatCluster)
    # DP 1: preset / mode -> operation_preset on the thermostat cluster
    .tuya_dp(
        dp_id=DP_MODE,
        ep_attribute=BecaThermostatCluster.ep_attribute,
        attribute_name="operation_preset",
        converter=lambda x: MODE_TO_PRESET.get(int(x), Preset.Manual),
        dp_converter=lambda x: PRESET_TO_MODE.get(Preset(int(x)), 1),
        dp_handler="_dp_2_mode_update",
    )
    # DP 2: setpoint, whole °C on the device
    .tuya_dp(
        dp_id=DP_SETPOINT,
        ep_attribute=BecaThermostatCluster.ep_attribute,
        attribute_name=Thermostat.AttributeDefs.occupied_heating_setpoint.name,
        converter=lambda x: int(x) * 100,
        dp_converter=lambda x: round(x / 100),
    )
    # DP 3: local temperature, 0.1 °C on the device
    .tuya_dp(
        dp_id=DP_LOCAL_TEMPERATURE,
        ep_attribute=BecaThermostatCluster.ep_attribute,
        attribute_name=Thermostat.AttributeDefs.local_temperature.name,
        converter=lambda x: int(x) * 10,
    )
    # DP 7: running state, 1 = idle (valve closed)
    .tuya_dp(
        dp_id=DP_VALVE_STATE,
        ep_attribute=BecaThermostatCluster.ep_attribute,
        attribute_name=Thermostat.AttributeDefs.running_state.name,
        converter=lambda x: RunningState.Idle if x else RunningState.Heat_State_On,
    )
    # DP 101: weekly schedule, 36 raw bytes (12 x hour/minute/temperature x 2)
    .tuya_dp(
        dp_id=DP_SCHEDULE,
        ep_attribute=BecaThermostatCluster.ep_attribute,
        attribute_name="schedule",
        converter=bytes,
    )
    .sensor(
        attribute_name="schedule",
        cluster_id=BecaThermostatCluster.cluster_id,
        endpoint_id=1,
        entity_type=EntityType.DIAGNOSTIC,
        attribute_converter=format_schedule,
        translation_key="schedule",
        fallback_name="Weekly schedule",
    )
    # DP 4: boost heating
    .tuya_dp_attribute(
        dp_id=DP_BOOST,
        attribute_name="boost_heating",
        type=t.Bool,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Write
        | foundation.ZCLAttributeAccess.Report,
        dp_handler="_dp_2_boost_update",
    )
    .switch(
        attribute_name="boost_heating",
        cluster_id=0xEF00,
        endpoint_id=1,
        translation_key="boost_heating",
        fallback_name="Boost heating",
    )
    # DP 5: boost countdown, the device reports whole minutes
    .tuya_sensor(
        dp_id=DP_BOOST_COUNTDOWN,
        attribute_name="boost_countdown",
        type=t.uint32_t,
        entity_type=EntityType.DIAGNOSTIC,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfTime.MINUTES,
        translation_key="boost_countdown",
        fallback_name="Boost countdown",
    )
    # DP 8: window detection function
    .tuya_switch(
        dp_id=DP_WINDOW_DETECTION,
        attribute_name="window_detection",
        entity_type=EntityType.CONFIG,
        translation_key="window_detection",
        fallback_name="Open window detection",
    )
    # DP 9: window status (DP value 0 means "window open")
    .tuya_dp_attribute(
        dp_id=DP_WINDOW,
        attribute_name="window",
        type=t.Bool,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Report,
        converter=lambda x: not x,
    )
    .binary_sensor(
        attribute_name="window",
        cluster_id=0xEF00,
        endpoint_id=1,
        entity_type=EntityType.DIAGNOSTIC,
        device_class=BinarySensorDeviceClass.WINDOW,
        translation_key="window",
        fallback_name="Window",
    )
    # DP 13: child lock
    .tuya_switch(
        dp_id=DP_CHILD_LOCK,
        attribute_name="child_lock",
        entity_type=EntityType.CONFIG,
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    # DP 14: battery percentage
    .tuya_battery(dp_id=DP_BATTERY)
    # DP 103: boost duration setting
    .tuya_number(
        dp_id=DP_BOOST_DURATION,
        attribute_name="boost_duration",
        type=t.uint32_t,
        min_value=0,
        max_value=900,
        step=1,
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        entity_type=EntityType.CONFIG,
        translation_key="boost_duration",
        fallback_name="Boost duration",
    )
    # DP 104: valve position
    .tuya_sensor(
        dp_id=DP_VALVE_POSITION,
        attribute_name="valve_position",
        type=t.uint8_t,
        entity_type=EntityType.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        unit=PERCENTAGE,
        translation_key="valve_position",
        fallback_name="Valve position",
    )
    # DP 105: temperature calibration, whole kelvin (-9..9)
    .tuya_number(
        dp_id=DP_TEMPERATURE_CALIBRATION,
        attribute_name="temperature_calibration",
        type=t.int32s,
        min_value=-9,
        max_value=9,
        step=1,
        unit=UnitOfTemperature.KELVIN,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        entity_type=EntityType.CONFIG,
        translation_key="temperature_calibration",
        fallback_name="Temperature calibration",
    )
    # DP 106: eco mode
    .tuya_dp_attribute(
        dp_id=DP_ECO_MODE,
        attribute_name="eco_mode",
        type=t.Bool,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Write
        | foundation.ZCLAttributeAccess.Report,
        dp_handler="_dp_2_eco_update",
    )
    .switch(
        attribute_name="eco_mode",
        cluster_id=0xEF00,
        endpoint_id=1,
        translation_key="eco_mode",
        fallback_name="Eco mode",
    )
    # DP 107: eco temperature
    .tuya_number(
        dp_id=DP_ECO_TEMPERATURE,
        attribute_name="eco_temperature",
        type=t.uint32_t,
        min_value=5,
        max_value=30,
        step=1,
        unit=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
        entity_type=EntityType.CONFIG,
        translation_key="eco_temperature",
        fallback_name="Eco temperature",
    )
    # DP 108: maximum setpoint
    .tuya_number(
        dp_id=DP_MAX_TEMPERATURE,
        attribute_name="max_temperature",
        type=t.uint32_t,
        min_value=5,
        max_value=45,
        step=1,
        unit=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
        entity_type=EntityType.CONFIG,
        translation_key="max_temperature",
        fallback_name="Max temperature",
    )
    # DP 109: minimum setpoint
    .tuya_number(
        dp_id=DP_MIN_TEMPERATURE,
        attribute_name="min_temperature",
        type=t.uint32_t,
        min_value=0,
        max_value=30,
        step=1,
        unit=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
        entity_type=EntityType.CONFIG,
        translation_key="min_temperature",
        fallback_name="Min temperature",
    )
    # Standard ZCL thermostat attributes this device never reports (no Tuya DP)
    .prevent_default_entity_creation(unique_id_suffix="setpoint_change_source")
    .prevent_default_entity_creation(
        unique_id_suffix="setpoint_change_source_timestamp"
    )
    .prevent_default_entity_creation(unique_id_suffix="pi_heating_demand")
    # `min/max_heat_setpoint_limit` are only mirrors of DP 108/109 for the climate
    # card bounds; the datapoints themselves are exposed as the temperature numbers
    .prevent_default_entity_creation(unique_id_suffix="max_heat_setpoint_limit")
    .prevent_default_entity_creation(unique_id_suffix="min_heat_setpoint_limit")
    .tuya_enchantment(read_attr_spell=True, data_query_spell=True)
    .skip_configuration()
    .add_to_registry(replacement_cluster=BecaMCUCluster)
)
