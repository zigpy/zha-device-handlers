"""ZHA quirk for the Wenzhi/LeapMMW MTD085-ZB mmWave presence sensor.

The physical IAS Zone cluster reports occupancy. Measurements and settings use
the unadvertised Tuya manufacturer cluster. Datapoint mappings follow the
Wenzhi MTD085 converter:
https://github.com/wzwenzhi/Wenzhi-ZigBee2mqtt/blob/main/mtd085_convertor_240628.js
"""

from math import log10

import zigpy.types as t

from zhaquirks.builder import (
    PERCENTAGE,
    EntityType,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfLength,
    UnitOfTime,
)
from zhaquirks.tuya import TUYA_SEND_DATA
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import TuyaMCUCluster


def _decilux_to_zcl_illuminance(value: int) -> int:
    """Convert Tuya decilux to the logarithmic ZCL illuminance attribute."""
    if value < 10:
        return 0
    return min(0xFFFE, round(10_000 * log10(value / 10) + 1))


class OnOffMode(t.enum8):
    """Status LED and debug mode options."""

    Off = 0
    On = 1


class ScenePreset(t.enum8):
    """Radar scene presets."""

    Custom = 0
    Bathroom = 1
    Kitchen = 2
    Hallway = 3
    Bedroom = 4
    Living_room = 5
    Meeting_room = 6
    Factory_default = 7


class PresenceMode(t.enum8):
    """Automatic and forced presence reporting modes."""

    Normal = 0
    Occupied = 1
    Unoccupied = 2


class DistanceReportMode(t.enum8):
    """Distance reporting modes."""

    Normal = 0
    Occupancy_detection = 1


class WenzhiRadarCluster(TuyaMCUCluster):
    """Provide select defaults when the corresponding datapoint is absent."""

    def __init__(self, *args, **kwargs):
        """Set local fallbacks for settings the device has yet to report."""
        super().__init__(*args, **kwargs)
        self._DEFAULT_VALUES = {
            self.find_attribute("debug_mode").id: OnOffMode.Off,
            self.find_attribute("scene_preset").id: ScenePreset.Factory_default,
            self.find_attribute("presence_mode").id: PresenceMode.Normal,
            self.find_attribute("status_led").id: OnOffMode.Off,
            self.find_attribute("distance_report_mode").id: DistanceReportMode.Normal,
        }


(
    TuyaQuirkBuilder("_TZ321C_fkzihax8", "TS0225")
    .applies_to("_TZ321C_4slreunp", "TS0225")
    .tuya_enchantment()
    .tuya_number(
        dp_id=101,
        type=t.uint32_t,
        attribute_name="entry_sensitivity",
        min_value=10,
        max_value=100,
        step=10,
        unit=PERCENTAGE,
        translation_key="entry_sensitivity",
        fallback_name="Entry sensitivity",
    )
    .tuya_number(
        dp_id=102,
        type=t.uint32_t,
        attribute_name="entry_distance",
        min_value=0,
        max_value=8,
        step=0.1,
        unit=UnitOfLength.METERS,
        multiplier=0.01,
        translation_key="entry_distance",
        fallback_name="Entry distance",
    )
    .tuya_number(
        dp_id=103,
        type=t.uint32_t,
        attribute_name="departure_delay",
        min_value=5,
        max_value=7200,
        step=1,
        unit=UnitOfTime.SECONDS,
        translation_key="departure_delay",
        fallback_name="Departure delay",
    )
    .tuya_number(
        dp_id=104,
        type=t.uint32_t,
        attribute_name="entry_filter_time",
        min_value=0,
        max_value=0.5,
        step=0.05,
        unit=UnitOfTime.SECONDS,
        multiplier=0.01,
        translation_key="entry_filter_time",
        fallback_name="Entry filter time",
    )
    .tuya_number(
        dp_id=105,
        type=t.uint32_t,
        attribute_name="block_time",
        min_value=0,
        max_value=10,
        step=0.1,
        unit=UnitOfTime.SECONDS,
        multiplier=0.1,
        translation_key="block_time",
        fallback_name="Block time",
    )
    .tuya_illuminance(dp_id=107, converter=_decilux_to_zcl_illuminance)
    .tuya_enum(
        dp_id=108,
        attribute_name="debug_mode",
        enum_class=OnOffMode,
        translation_key="debug_mode",
        fallback_name="Debug mode",
    )
    .tuya_sensor(
        dp_id=109,
        type=t.uint32_t,
        attribute_name="debug_distance",
        divisor=100,
        unit=UnitOfLength.METERS,
        device_class=SensorDeviceClass.DISTANCE,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="debug_distance",
        fallback_name="Debug distance",
    )
    .tuya_sensor(
        dp_id=110,
        type=t.uint32_t,
        attribute_name="debug_countdown",
        unit=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="debug_countdown",
        fallback_name="Debug countdown",
    )
    .tuya_enum(
        dp_id=111,
        attribute_name="scene_preset",
        enum_class=ScenePreset,
        translation_key="scene_preset",
        fallback_name="Radar profile",
    )
    .tuya_enum(
        dp_id=112,
        attribute_name="presence_mode",
        enum_class=PresenceMode,
        translation_key="presence_mode",
        fallback_name="Presence mode",
    )
    .tuya_enum(
        dp_id=114,
        attribute_name="status_led",
        enum_class=OnOffMode,
        translation_key="status_led",
        fallback_name="Status LED",
    )
    .tuya_number(
        dp_id=115,
        type=t.uint32_t,
        attribute_name="radar_sensitivity",
        min_value=10,
        max_value=100,
        step=10,
        unit=PERCENTAGE,
        translation_key="radar_sensitivity",
        fallback_name="Radar sensitivity",
    )
    .tuya_number(
        dp_id=116,
        type=t.uint32_t,
        attribute_name="shield_range",
        min_value=0,
        max_value=8,
        step=0.1,
        unit=UnitOfLength.METERS,
        multiplier=0.01,
        translation_key="shield_range",
        fallback_name="Blind zone",
    )
    .tuya_number(
        dp_id=117,
        type=t.uint32_t,
        attribute_name="detection_range",
        min_value=0,
        max_value=8,
        step=0.1,
        unit=UnitOfLength.METERS,
        multiplier=0.01,
        translation_key="detection_range",
        fallback_name="Detection range",
    )
    .tuya_sensor(
        dp_id=119,
        type=t.uint32_t,
        attribute_name="target_distance",
        divisor=100,
        unit=UnitOfLength.METERS,
        device_class=SensorDeviceClass.DISTANCE,
        translation_key="target_distance",
        state_class=SensorStateClass.MEASUREMENT,
        fallback_name="Target distance",
    )
    .tuya_enum(
        dp_id=120,
        attribute_name="distance_report_mode",
        enum_class=DistanceReportMode,
        translation_key="distance_report_mode",
        fallback_name="Distance report mode",
    )
    .add_to_registry(
        replacement_cluster=WenzhiRadarCluster,
        mcu_write_command=TUYA_SEND_DATA,
    )
)
