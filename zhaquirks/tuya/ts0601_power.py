"""Tuya Power Meter."""

import asyncio
from typing import Final

from zigpy.exceptions import ZigbeeException
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement

from zhaquirks import LocalDataCluster
from zhaquirks.builder import (
    PERCENTAGE,
    EntityType,
    NumberDeviceClass,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from zhaquirks.builder.device import QuirkV2Device
from zhaquirks.tuya import (
    TUYA_CLUSTER_ID,
    TuyaCommand,
    TuyaDatapointData,
    TuyaDPType,
    TuyaLocalCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import DPToAttributeMapping, TuyaMCUCluster


# Enum used by 1-phase Tongou TO-Q-SA1 Power Meter: TOSA1-01WXJAT1A, _TZE284_pglpvdar, TS0601
class OnlineState(t.enum8):
    """Online status reported by Tuya Power Meter."""

    Online = 0
    Offline = 1


# Enum used by 1-phase Tongou TO-Q-SA1 Power Meter: TOSA1-01WXJAT1A, _TZE284_pglpvdar, TS0601
class AlertEvent(t.enum8):
    """Protection and status events reported by Tuya Power Meter."""

    Normal = 0

    Over_Current_Trip = 1
    Over_Power_Trip = 2
    High_Temp_Trip = 3
    Over_Voltage_Trip = 4
    Under_Voltage_Trip = 5

    Over_Current_Alarm = 6
    Over_Power_Alarm = 7
    High_Temp_Alarm = 8
    Over_Voltage_Alarm = 9
    Under_Voltage_Alarm = 10

    Remote_ON = 11
    Remote_OFF = 12

    Manual_ON = 13
    Manual_OFF = 14

    Leakage_Trip = 15
    Leakage_Alarm = 16

    Restore_Default = 17
    Automatic_Closing = 18

    Electricity_Shortage = 19
    Electricity_Shortage_Alarm = 20

    Timing_Switch_ON = 21
    Timing_Switch_OFF = 22

    Electricity_Reset = 23


def dp_to_power(data: bytes) -> int:
    """Convert DP data to power value."""
    # From https://github.com/Koenkk/zigbee2mqtt/issues/18603#issuecomment-2277697295
    power = int(data)
    if power > 0x0FFFFFFF:
        power = (0x1999999C - power) * -1
    return power


def multi_dp_to_power(data: bytes) -> int:
    """Convert DP data to power value."""
    # Support negative power readings
    # From https://github.com/Koenkk/zigbee2mqtt/issues/18603#issuecomment-2277697295
    power = data[7] | (data[6] << 8)
    if power > 0x7FFF:
        power = (0x999A - power) * -1
    return power


def multi_dp_to_current(data: bytes) -> int:
    """Convert DP data to current value."""
    return data[4] | (data[3] << 8)


def multi_dp_to_voltage(data: bytes) -> int:
    """Convert DP data to voltage value."""
    return data[1] | (data[0] << 8)


class TuyaElectricalMeasurement(ElectricalMeasurement, TuyaLocalCluster):
    """Tuya Electrical Measurement cluster."""

    _CONSTANT_ATTRIBUTES = {
        ElectricalMeasurement.AttributeDefs.ac_current_multiplier.id: 1,
        ElectricalMeasurement.AttributeDefs.ac_current_divisor.id: 1000,
        ElectricalMeasurement.AttributeDefs.ac_voltage_multiplier.id: 1,
        ElectricalMeasurement.AttributeDefs.ac_voltage_divisor.id: 10,
    }


(
    TuyaQuirkBuilder("_TZE200_nslr42tt", "TS0601")
    .tuya_temperature(dp_id=133, scale=10)
    .tuya_sensor(
        dp_id=134,
        attribute_name="device_status",
        type=t.int32s,
        fallback_name="Device status",
        translation_key="device_status",
    )
    .tuya_dp(
        dp_id=132,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="ac_frequency",
    )
    # Energy
    .tuya_sensor(
        dp_id=1,
        attribute_name="energy",
        type=t.int32s,
        divisor=100,
        state_class=SensorStateClass.TOTAL,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        fallback_name="Total energy",
    )
    .tuya_sensor(
        dp_id=101,
        attribute_name="energy_ph_a",
        type=t.int32s,
        divisor=1000,
        state_class=SensorStateClass.TOTAL,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_ph_a",
        fallback_name="Energy phase A",
    )
    .tuya_sensor(
        dp_id=111,
        attribute_name="energy_ph_b",
        type=t.int32s,
        divisor=1000,
        state_class=SensorStateClass.TOTAL,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_ph_b",
        fallback_name="Energy phase B",
    )
    .tuya_sensor(
        dp_id=121,
        attribute_name="energy_ph_c",
        type=t.int32s,
        divisor=1000,
        state_class=SensorStateClass.TOTAL,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_ph_c",
        fallback_name="Energy phase C",
    )
    .tuya_sensor(
        dp_id=9,
        attribute_name="power",
        type=t.int32s,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER,
        unit=UnitOfPower.WATT,
        fallback_name="Total power",
        converter=dp_to_power,
    )
    .tuya_sensor(
        dp_id=131,
        attribute_name="current",
        type=t.int32s,
        divisor=1000,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.CURRENT,
        unit=UnitOfElectricCurrent.AMPERE,
        fallback_name="Total current",
    )
    .tuya_dp_multi(
        dp_id=6,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power",
                converter=multi_dp_to_power,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current",
                converter=multi_dp_to_current,
            ),
        ],
    )
    .tuya_dp_multi(
        dp_id=7,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power_ph_b",
                converter=multi_dp_to_power,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage_ph_b",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current_ph_b",
                converter=multi_dp_to_current,
            ),
        ],
    )
    .tuya_dp_multi(
        dp_id=8,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power_ph_c",
                converter=multi_dp_to_power,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage_ph_c",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current_ph_c",
                converter=multi_dp_to_current,
            ),
        ],
    )
    .tuya_dp(
        dp_id=102,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor",
    )
    .tuya_dp(
        dp_id=112,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor_ph_b",
    )
    .tuya_dp(
        dp_id=122,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor_ph_c",
    )
    .adds(TuyaElectricalMeasurement)
    .removes(LevelControl.cluster_id)
    .removes(OnOff.cluster_id)
    .skip_configuration()
    .add_to_registry()
)

(
    TuyaQuirkBuilder("_TZE200_dikb3dp6", "TS0601")
    .applies_to("_TZE204_dikb3dp6", "TS0601")
    .applies_to("_TZE284_dikb3dp6", "TS0601")
    .applies_to("_TZE284_wbhaespm", "TS0601")  # reported in #4277
    .tuya_sensor(
        dp_id=1,
        attribute_name="energy",
        type=t.int32s,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        fallback_name="Total energy",
    )
    .tuya_sensor(
        dp_id=23,
        attribute_name="energy_produced",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_produced",
        fallback_name="Energy produced",
    )
    .tuya_dp(
        dp_id=29,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="total_active_power",
    )
    .tuya_dp(
        dp_id=32,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="ac_frequency",
        converter=lambda x: x / 100,
    )
    .tuya_sensor(
        dp_id=50,
        attribute_name="power_factor",
        type=t.uint8_t,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.POWER_FACTOR,
        unit=PERCENTAGE,
        translation_key="total_power_factor",
        fallback_name="Total power factor",
    )
    .tuya_number(
        dp_id=102,
        attribute_name="update_frequency",
        type=t.uint16_t,
        device_class=NumberDeviceClass.DURATION,
        unit=UnitOfTime.SECONDS,
        min_value=5,
        max_value=3600,
        step=1,
        entity_type=EntityType.CONFIG,
        translation_key="update_frequency",
        fallback_name="Update frequency",
    )
    # Phase A
    .tuya_dp(
        dp_id=103,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="rms_voltage",
    )
    .tuya_dp(
        dp_id=104,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="rms_current",
    )
    .tuya_dp(
        dp_id=105,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="active_power",
    )
    .tuya_dp(
        dp_id=108,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor",
    )
    .tuya_sensor(
        dp_id=109,
        attribute_name="energy_consumed_ph_a",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_ph_a",
        fallback_name="Energy phase A",
    )
    .tuya_sensor(
        dp_id=110,
        attribute_name="energy_produced_ph_a",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_produced_ph_a",
        fallback_name="Energy produced phase A",
    )
    # Phase B
    .tuya_dp(
        dp_id=112,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="rms_voltage_ph_b",
    )
    .tuya_dp(
        dp_id=113,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="rms_current_ph_b",
    )
    .tuya_dp(
        dp_id=114,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="active_power_ph_b",
    )
    .tuya_dp(
        dp_id=117,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor_ph_b",
    )
    .tuya_sensor(
        dp_id=118,
        attribute_name="energy_consumed_ph_b",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_ph_b",
        fallback_name="Energy phase B",
    )
    .tuya_sensor(
        dp_id=119,
        attribute_name="energy_produced_ph_b",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_produced_ph_b",
        fallback_name="Energy produced phase B",
    )
    # Phase C
    .tuya_dp(
        dp_id=121,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="rms_voltage_ph_c",
    )
    .tuya_dp(
        dp_id=122,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="rms_current_ph_c",
    )
    .tuya_dp(
        dp_id=123,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="active_power_ph_c",
    )
    .tuya_dp(
        dp_id=126,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor_ph_c",
    )
    .tuya_sensor(
        dp_id=127,
        attribute_name="energy_consumed_ph_c",
        divisor=100,
        type=t.uint32_t,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_ph_c",
        fallback_name="Energy phase C",
    )
    .tuya_sensor(
        dp_id=128,
        attribute_name="energy_produced_ph_c",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_produced_ph_c",
        fallback_name="Energy produced phase C",
    )
    .adds(TuyaElectricalMeasurement)
    .skip_configuration()
    .add_to_registry()
)

(
    TuyaQuirkBuilder("_TZE284_a14rjslz", "TS0601")
    # Metering
    .tuya_sensor(
        dp_id=1,
        attribute_name="energy_consumed",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        fallback_name="Energy",
    )
    .tuya_sensor(
        dp_id=23,
        attribute_name="energy_produced",
        type=t.uint32_t,
        divisor=100,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        translation_key="energy_produced",
        fallback_name="Energy produced",
    )
    # ElectricalMeasurement
    .tuya_dp(
        dp_id=29,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="total_active_power",
    )
    .tuya_dp(
        dp_id=30,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="total_reactive_power",
    )
    .tuya_dp_multi(
        dp_id=6,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power",
                converter=multi_dp_to_power,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current",
                converter=multi_dp_to_current,
            ),
        ],
    )
    .tuya_dp_multi(
        dp_id=7,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power_ph_b",
                converter=multi_dp_to_power,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage_ph_b",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current_ph_b",
                converter=multi_dp_to_current,
            ),
        ],
    )
    .tuya_dp_multi(
        dp_id=8,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power_ph_c",
                converter=multi_dp_to_power,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage_ph_c",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current_ph_c",
                converter=multi_dp_to_current,
            ),
        ],
    )
    .tuya_dp(
        dp_id=50,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor",
    )
    .adds(TuyaElectricalMeasurement)
    .skip_configuration()
    .add_to_registry()
)


class TongouAlarmMode(t.enum8):
    """Alarm settings use Tuya ENUM on the wire, even for binary choices."""

    Ignore = 0
    Alarm = 1


class TongouKeepAlive(LocalDataCluster):
    """Per-meter settings and timer for the TO-Q-SA1 fast reporting window."""

    cluster_id = 0xFCF0
    ep_attribute = "tongou_keep_alive"
    MIN_INTERVAL = 5
    MAX_INTERVAL = 29
    START_DELAY = 30
    WAKE_DELAY = 2

    class AttributeDefs(foundation.BaseAttributeDefs):
        """Local settings backed by the zigpy device store when available."""

        keep_alive: Final = foundation.ZCLAttributeDef(id=0, type=t.Bool, access="rw")
        keep_alive_interval: Final = foundation.ZCLAttributeDef(
            id=1, type=t.uint8_t, access="rw"
        )

    _DEFAULT_VALUES = {
        AttributeDefs.keep_alive.id: False,
        AttributeDefs.keep_alive_interval.id: 20,
    }

    def __init__(self, *args, **kwargs):
        """Do not schedule traffic while zigpy is restoring its cache."""
        super().__init__(*args, **kwargs)
        self._started = False
        self._last_wake: float | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._wake_task: asyncio.Task | None = None

    def _settings_store(self):
        # The minimum supported zigpy (2.0) predates per-device storage.
        store = getattr(self.endpoint.device, "store", None)
        return store.namespace(self.ep_attribute) if store is not None else None

    def _restore_settings(self) -> None:
        settings = self._settings_store()
        if settings is None:
            return
        enabled = settings.get("enabled", False)
        interval = settings.get("interval")
        if (
            not isinstance(interval, int)
            or not self.MIN_INTERVAL <= interval <= self.MAX_INTERVAL
        ):
            interval = self._DEFAULT_VALUES[self.AttributeDefs.keep_alive_interval.id]
        self.update_attribute(
            self.AttributeDefs.keep_alive_interval.id, t.uint8_t(interval)
        )
        self.update_attribute(self.AttributeDefs.keep_alive.id, t.Bool(enabled is True))

    def start(self) -> None:
        """Arm at most one timer across cache and network initialization."""
        if not self._started:
            self._restore_settings()
            self._started = True
            self._last_wake = None
            self._schedule()

    async def stop(self) -> None:
        """Cancel pending work and let any in-flight pair finish before teardown."""
        self._started = False
        self._schedule()
        if self._wake_task is not None:
            await self._wake_task

    def _schedule(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._started or not self.get("keep_alive"):
            return
        interval = self.get("keep_alive_interval")
        if self.MIN_INTERVAL <= interval <= self.MAX_INTERVAL:
            loop = asyncio.get_running_loop()
            deadline = (
                loop.time() + self.START_DELAY
                if self._last_wake is None
                else self._last_wake + interval * 60
            )
            self._timer = loop.call_at(deadline, self._tick)

    async def write_attributes(self, attributes, **kwargs):
        """Validate both settings before changing local state or rescheduling."""
        updates = {}
        for key, value in attributes.items():
            attr = self.find_attribute(key)
            if attr.id == self.AttributeDefs.keep_alive.id:
                valid = value in (0, 1)
            else:
                valid = value in range(self.MIN_INTERVAL, self.MAX_INTERVAL + 1)
            if not valid:
                return [
                    [
                        foundation.WriteAttributesStatusRecord(
                            foundation.Status.INVALID_VALUE, attrid=attr.id
                        )
                    ]
                ]
            updates[attr.id] = attr.type(value)
        enabled = self.get("keep_alive")
        interval = self.get("keep_alive_interval")
        result = await super().write_attributes(updates, **kwargs)
        if (settings := self._settings_store()) is not None:
            if self.AttributeDefs.keep_alive_interval.id in updates:
                settings["interval"] = int(self.get("keep_alive_interval"))
            if self.AttributeDefs.keep_alive.id in updates:
                settings["enabled"] = bool(self.get("keep_alive"))
        if enabled != self.get("keep_alive"):
            self._last_wake = None
            self._schedule()
        elif (
            interval != self.get("keep_alive_interval") and self._last_wake is not None
        ):
            self._schedule()
        return result

    def _tick(self) -> None:
        self._timer = None
        if not self._started or not self.get("keep_alive"):
            return
        self._last_wake = asyncio.get_running_loop().time()
        self._schedule()
        if self._wake_task is None or self._wake_task.done():
            self._wake_task = asyncio.create_task(self._wake())

    async def _set_online_state(self, state: OnlineState) -> bool:
        """Await actual transmission instead of queuing two independent writes."""
        mcu = self.endpoint.tuya_manufacturer
        payload = TuyaCommand(
            status=0,
            tsn=self.endpoint.device.application.get_sequence(),
            datapoints=[TuyaDatapointData(109, state)],
        )
        try:
            async with asyncio.timeout(5):
                await mcu.command(mcu.mcu_write_command, payload, expect_reply=False)
        except (ZigbeeException, TimeoutError) as exc:
            self.warning("Tongou keep-alive %s failed: %s", state.name, exc)
            return False
        return True

    async def _wake(self) -> None:
        """DP 109 Offline then Online restarts 5 s reports for about 30 min."""
        try:
            await self._set_online_state(OnlineState.Offline)
            await asyncio.sleep(self.WAKE_DELAY)
        finally:
            # Never leave the meter offline just because the first send timed out.
            if not await self._set_online_state(OnlineState.Online):
                await self._set_online_state(OnlineState.Online)


class TongouDevice(QuirkV2Device):
    """Tie the local timer to ZHA initialization, reload and re-interview."""

    async def async_initialize(self, from_cache: bool = False) -> None:
        """Start after the device and its cached settings are available."""
        await super().async_initialize(from_cache=from_cache)
        self.device.endpoints[1].tongou_keep_alive.start()

    async def async_teardown(self, *, emit_entity_events: bool) -> None:
        """Stop before the gateway releases the radio or replaces the device."""
        try:
            await self.device.endpoints[1].tongou_keep_alive.stop()
        finally:
            await super().async_teardown(emit_entity_events=emit_entity_events)


class TongouMCUCluster(TuyaMCUCluster):
    """Validate the packed phase report before updating any of its attributes."""

    def _dp_2_attr_update(self, datapoint: TuyaDatapointData) -> None:
        if datapoint.dp == 6 and (
            datapoint.data.dp_type != TuyaDPType.RAW or len(datapoint.data.raw) != 8
        ):
            self.debug("Ignoring malformed Tongou DP 6 report")
            return
        super()._dp_2_attr_update(datapoint)


def tongou_power(data: bytes) -> int:
    """Read the full power field without changing the existing export handling."""
    value = int.from_bytes(data[5:8], "big")
    # Preserve legacy negative readings until reverse-flow frames are available.
    if value & 0x800000 or 0x8000 <= value <= 0x999A:
        return multi_dp_to_power(data)
    return value


class TongouElectricalMeasurement(TuyaElectricalMeasurement):
    """Single-phase TO-Q-SA1 measurements with frequency in hundredths of Hz."""

    class AttributeDefs(ElectricalMeasurement.AttributeDefs):
        """Use wider local attributes so a ZCL read preserves all three bytes."""

        rms_current: Final = foundation.ZCLAttributeDef(
            id=ElectricalMeasurement.AttributeDefs.rms_current.id,
            type=t.uint24_t,
            access="rp",
        )
        active_power: Final = foundation.ZCLAttributeDef(
            id=ElectricalMeasurement.AttributeDefs.active_power.id,
            type=t.int24s,
            access="rp",
        )

    _CONSTANT_ATTRIBUTES = {
        **TuyaElectricalMeasurement._CONSTANT_ATTRIBUTES,
        ElectricalMeasurement.AttributeDefs.ac_frequency_multiplier.id: 1,
        ElectricalMeasurement.AttributeDefs.ac_frequency_divisor.id: 100,
    }


tongou = (
    TuyaQuirkBuilder("_TZE284_pglpvdar", "TS0601")
    .applies_to("_TZE284_4hdbt6rn", "TS0601")
    # DP 6 packs voltage (2 bytes), current (3) and active power (3).
    .tuya_dp_multi(
        dp_id=6,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_voltage",
                converter=multi_dp_to_voltage,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="rms_current",
                converter=lambda data: int.from_bytes(data[2:5], "big"),
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaElectricalMeasurement.ep_attribute,
                attribute_name="active_power",
                converter=tongou_power,
            ),
        ],
    )
    # Energy
    .tuya_sensor(
        dp_id=1,
        attribute_name="energy",
        translation_key="total_forward_energy",
        type=t.uint32_t,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        divisor=100,
        fallback_name="Total forward energy",
    )
    .tuya_sensor(
        dp_id=125,
        attribute_name="forward_energy",
        translation_key="forward_energy",
        type=t.uint32_t,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        divisor=100,
        fallback_name="Forward electricity",
    )
    .tuya_sensor(
        dp_id=13,
        attribute_name="remaining_energy",
        translation_key="remaining_energy",
        type=t.uint32_t,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        divisor=100,
        fallback_name="Remaining electricity",
    )
    # Advanced measurements
    # Frequency and power factor go to the ElectricalMeasurement cluster, which ZHA
    # already exposes: a tuya_sensor on the same name would create duplicate entities.
    .tuya_dp(
        dp_id=32,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="ac_frequency",
    )
    .tuya_dp(
        dp_id=50,
        ep_attribute=TuyaElectricalMeasurement.ep_attribute,
        attribute_name="power_factor",
    )
    .tuya_sensor(
        dp_id=131,
        attribute_name="temperature",
        type=t.uint32_t,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfTemperature.CELSIUS,
        divisor=10,
        entity_type=EntityType.DIAGNOSTIC,
        fallback_name="Clamp temperature",
    )
    # Writable / config DPs
    .tuya_enum(
        dp_id=109,
        attribute_name="online_state",
        translation_key="online_state",
        enum_class=OnlineState,
        fallback_name="Online state",
    )
    .tuya_enum(
        dp_id=110,
        attribute_name="event",
        translation_key="event",
        enum_class=AlertEvent,
        fallback_name="Event",
    )
    .tuya_switch(
        dp_id=11,
        attribute_name="prepayment_switch",
        translation_key="prepayment_switch",
        fallback_name="Prepayment switch",
    )
)

for dp, action, label in (
    (12, "clear_remaining_energy", "Clear remaining electricity"),
    (34, "clear_forward_energy", "Clear forward electricity"),
    (113, "restore_default", "Restore default alarms/thresholds"),
):
    tongou.tuya_dp_attribute(
        dp_id=dp,
        attribute_name=action,
        type=t.Bool,
        access=foundation.ZCLAttributeAccess.Write,
    ).write_attr_button(
        attribute_name=action,
        cluster_id=TUYA_CLUSTER_ID,
        attribute_value=True,
        translation_key=action,
        fallback_name=label,
    )

# Keep existing HA switch entity IDs while writing Tuya type 0x04 (enum).
for dp, alarm_name, label in (
    (101, "balance_alarm", "Balance alarm"),
    (102, "overvoltage_alarm", "Over-voltage alarm"),
    (103, "undervoltage_alarm", "Under-voltage alarm"),
    (104, "overcurrent_alarm", "Over-current alarm"),
    (105, "overpower_alarm", "Over-power alarm"),
    (107, "temperature_alarm", "Temperature alarm"),
):
    tongou.tuya_dp_attribute(
        dp_id=dp,
        attribute_name=alarm_name,
        type=TongouAlarmMode,
        access=foundation.ZCLAttributeAccess.Read | foundation.ZCLAttributeAccess.Write,
    ).switch(
        attribute_name=alarm_name,
        cluster_id=TUYA_CLUSTER_ID,
        translation_key=alarm_name,
        fallback_name=label,
    )

(
    tongou
    # Numeric thresholds
    .tuya_number(
        dp_id=14,
        attribute_name="add_electricity_charge",
        translation_key="add_electricity_charge",
        type=t.uint32_t,
        min_value=0,
        max_value=500,
        step=1,
        multiplier=0.01,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        fallback_name="Add electricity charge, kWh [0..500]",
    )
    .tuya_number(
        dp_id=114,
        attribute_name="current_threshold",
        translation_key="current_threshold",
        type=t.uint32_t,
        min_value=1,
        max_value=50,
        step=1,
        unit=UnitOfElectricCurrent.AMPERE,
        fallback_name="Current threshold, A [1..50]",
    )
    .tuya_number(
        dp_id=115,
        attribute_name="overvoltage_threshold",
        translation_key="overvoltage_threshold",
        type=t.uint32_t,
        min_value=100,
        max_value=280,
        step=1,
        unit=UnitOfElectricPotential.VOLT,
        fallback_name="Over-voltage threshold, V [100..280]",
    )
    .tuya_number(
        dp_id=116,
        attribute_name="undervoltage_threshold",
        translation_key="undervoltage_threshold",
        type=t.uint32_t,
        min_value=100,
        max_value=280,
        step=1,
        unit=UnitOfElectricPotential.VOLT,
        fallback_name="Under-voltage threshold, V [100..280]",
    )
    .tuya_number(
        dp_id=118,
        attribute_name="temperature_threshold",
        translation_key="temperature_threshold",
        type=t.int32s,
        min_value=-25,
        max_value=100,
        step=1,
        multiplier=0.1,
        unit=UnitOfTemperature.CELSIUS,
        fallback_name="Temperature threshold, C [-25..100]",
    )
    # DP 119 reports consecutive watt values, including 1500 and 1501.
    .tuya_number(
        dp_id=119,
        attribute_name="overpower_threshold",
        translation_key="overpower_threshold",
        type=t.uint32_t,
        min_value=5,
        max_value=12000,
        step=1,
        unit=UnitOfPower.WATT,
        fallback_name="Over-power threshold, W [5..12000]",
    )
    .tuya_number(
        dp_id=120,
        attribute_name="balance_threshold",
        translation_key="balance_threshold",
        type=t.uint32_t,
        min_value=10,
        max_value=500,
        step=1,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        fallback_name="Balance threshold, kWh [10..500]",
    )
    .adds(TongouElectricalMeasurement)
    .adds(TongouKeepAlive)
    .switch(
        attribute_name="keep_alive",
        cluster_id=TongouKeepAlive.cluster_id,
        translation_key="keep_alive",
        fallback_name="Keep 5 s reporting",
    )
    .number(
        attribute_name="keep_alive_interval",
        cluster_id=TongouKeepAlive.cluster_id,
        min_value=TongouKeepAlive.MIN_INTERVAL,
        max_value=TongouKeepAlive.MAX_INTERVAL,
        step=1,
        unit=UnitOfTime.MINUTES,
        translation_key="keep_alive_interval",
        fallback_name="Keep-alive interval",
    )
    .zha_device_class(TongouDevice)
    # Query settings on configuration. DP 6 needs a separate wake-up.
    .tuya_enchantment(data_query_spell=True)
    .skip_configuration()
    .add_to_registry(replacement_cluster=TongouMCUCluster)
)
