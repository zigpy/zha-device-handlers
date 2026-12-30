"""Tuya water leak sensors."""

import zigpy.types as t

from zhaquirks.builder import BinarySensorDeviceClass, EntityPlatform, EntityType
from zhaquirks.const import BatterySize
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.tuya_siren import NeoBatteryState


class AlarmMode(t.enum8):
    """Alarm mode of the sensor, which can be configured by user."""

    Water_presence = 0x00
    Water_absence = 0x01


class Ringtone(t.enum8):
    """Alarm tone of the sensor, which can be configured by user."""

    Muted = 0x00
    Tone_1 = 0x01
    Tone_2 = 0x02
    Tone_3 = 0x03


(
    TuyaQuirkBuilder("_TYST11_qq9mpfhw", "q9mpfhw")  # Tuya SNTZ009
    .applies_to("_TZE200_qq9mpfhw", "TS0601")  # NEO NAS-WS02B0
    .tuya_water_leak(dp_id=101)
    .tuya_enum(
        dp_id=102,
        attribute_name="power_type",
        enum_class=NeoBatteryState,
        entity_type=EntityType.DIAGNOSTIC,
        entity_platform=EntityPlatform.SENSOR,
        translation_key="power_type",
        fallback_name="Power type",
    )
    .skip_configuration()
    .add_to_registry()
)


# Nous E13 water leak sensor with alarm
(
    TuyaQuirkBuilder("_TZE284_1di7ujzp", "TS0601")
    .tuya_water_leak(dp_id=1)
    .tuya_battery(dp_id=4, battery_type=BatterySize.AAA, battery_qty=2)
    .tuya_enum(
        dp_id=101,
        attribute_name="alarm_mode",
        enum_class=AlarmMode,
        translation_key="alarm_mode",
        fallback_name="Alarm mode",
    )
    .tuya_binary_sensor(  # On while the alarm is triggered, following the alarm mode
        dp_id=102,
        attribute_name="water_leak",
        entity_type=EntityType.STANDARD,
        device_class=BinarySensorDeviceClass.PROBLEM,
        translation_key="water_leak",
        fallback_name="Water leak",
    )
    .tuya_enum(
        dp_id=103,
        attribute_name="ringtone",
        enum_class=Ringtone,
        translation_key="alarm_ringtone",
        fallback_name="Alarm ringtone",
    )
    .skip_configuration()
    .add_to_registry()
)
