"""Quirk for TS0207 rain sensors."""

import zigpy.types as t
from zigpy.zcl.clusters.general import PowerConfiguration
from zigpy.zcl.clusters.security import IasZone

from zhaquirks.builder import (
    LIGHT_LUX,
    BinarySensorDeviceClass,
    EntityType,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfElectricPotential,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.tuya import TUYA_CLUSTER_ID, BatterySize, TuyaLocalCluster
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import DPToAttributeMapping, TuyaMCUCluster


class TuyaRainPowerConfiguration(CustomCluster, PowerConfiguration):
    """Power configuration for rain sensors.

    The battery level is reported over ZCL, so this is a real cluster that ZHA can
    bind, configure reporting on and read. Tuya DP 4 is still mapped onto it.
    """

    _CONSTANT_ATTRIBUTES = {
        PowerConfiguration.AttributeDefs.battery_size.id: BatterySize.Other,
        PowerConfiguration.AttributeDefs.battery_quantity.id: 1,
        PowerConfiguration.AttributeDefs.battery_rated_voltage.id: 30,
    }


class TuyaIasZone(IasZone, TuyaLocalCluster):
    """IAS Zone for rain sensors."""

    _CONSTANT_ATTRIBUTES = {
        IasZone.AttributeDefs.zone_type.id: IasZone.ZoneType.Water_Sensor
    }


(
    TuyaQuirkBuilder("_TZ3210_tgvtvdoc", "TS0207")
    .applies_to("_TZ3210_p68kms0l", "TS0207")
    .tuya_battery(dp_id=4, power_cfg=TuyaRainPowerConfiguration)
    .tuya_illuminance(dp_id=101)
    .tuya_sensor(
        dp_id=102,
        attribute_name="average_light_intensity_20mins",
        type=t.uint32_t,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.ILLUMINANCE,
        unit=LIGHT_LUX,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="average_light_intensity_20mins",
        fallback_name="Average light intensity last 20 min",
    )
    .tuya_sensor(
        dp_id=103,
        attribute_name="todays_max_light_intensity",
        type=t.uint32_t,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.ILLUMINANCE,
        unit=LIGHT_LUX,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="todays_max_light_intensity",
        fallback_name="Today's max light intensity",
    )
    .tuya_binary_sensor(
        dp_id=104,
        attribute_name="cleaning_reminder",
        device_class=BinarySensorDeviceClass.PROBLEM,
        fallback_name="Cleaning reminder",
    )
    .tuya_dp_multi(
        dp_id=105,
        attribute_mapping=[
            DPToAttributeMapping(
                ep_attribute=TuyaIasZone.ep_attribute,
                attribute_name=TuyaIasZone.AttributeDefs.zone_status.name,
                converter=lambda x: IasZone.ZoneStatus.Alarm_1 if x > 100 else 0,
            ),
            DPToAttributeMapping(
                ep_attribute=TuyaMCUCluster.ep_attribute,
                attribute_name="rain_intensity",
            ),
        ],
    )
    .tuya_attribute(
        dp_id=105,
        attribute_name="rain_intensity",
        type=t.uint32_t,
        is_manufacturer_specific=True,
    )
    .sensor(
        "rain_intensity",
        TUYA_CLUSTER_ID,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfElectricPotential.MILLIVOLT,
        entity_type=EntityType.STANDARD,
        fallback_name="Rain intensity",
    )
    .adds(TuyaIasZone)
    .add_to_registry()
)


# HOBEIAN ZG-223Z rain sensor with illuminance (Tuya EF00).
# Tuya DPs (from zigbee-herdsman-converters, src/devices/hobeian.ts):
#   DP 1:   rain (enum, 0=none, 1=raining)
#   DP 2:   sensitivity (0-9, writable, higher is more sensitive)
#   DP 101: illuminance sampling interval (1-480 min, writable)
#   DP 102: illuminance (lux)
#   DP 104: battery (0-100%)
# The device only applies written settings while it is awake.
# It also has an IAS Zone that mirrors DP 1 (Alarm_1 on rain); it is removed so
# rain is not exposed twice.
(
    TuyaQuirkBuilder("HOBEIAN", "ZG-223Z")
    .applies_to("HYSYIOT", "HS118Z")
    .applies_to("AOYAN", "AY-223Z")
    .applies_to("_TZE200_jsaqgakf", "TS0601")
    .applies_to("_TZE200_u6x1zyv2", "TS0601")
    .applies_to("_TZE200_2pddnnrk", "TS0601")
    .applies_to("_TZE200_gt1gge3x", "TS0601")
    .applies_to("_TZD200_gt1gge3x", "TS0601")
    .removes(IasZone.cluster_id)
    .tuya_binary_sensor(
        dp_id=1,
        attribute_name="rain_detected",
        device_class=BinarySensorDeviceClass.MOISTURE,
        entity_type=EntityType.STANDARD,
        fallback_name="Rain",
    )
    .tuya_illuminance(dp_id=102)
    .tuya_battery(dp_id=104, battery_type=None, battery_qty=None)
    .tuya_number(
        dp_id=2,
        type=t.uint32_t,
        attribute_name="sensitivity",
        min_value=0,
        max_value=9,
        step=1,
        translation_key="sensitivity",
        fallback_name="Sensitivity",
    )
    .tuya_number(
        dp_id=101,
        type=t.uint32_t,
        attribute_name="illuminance_interval",
        min_value=1,
        max_value=480,
        step=1,
        unit=UnitOfTime.MINUTES,
        translation_key="illuminance_interval",
        fallback_name="Illuminance interval",
    )
    .skip_configuration()
    .add_to_registry()
)
