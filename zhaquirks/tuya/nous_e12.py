"""Tuya / NOUS E12 Carbon Monoxide (CO) sensor."""

from zigpy.quirks.v2.homeassistant.binary_sensor import BinarySensorDeviceClass
from zigpy.quirks.v2.homeassistant.sensor import SensorDeviceClass, SensorStateClass
from zigpy.types import Bool, uint16_t

from zhaquirks.tuya.builder import TuyaQuirkBuilder

(
    TuyaQuirkBuilder("_TZE2841000000_sonkaxrd", "TS0601")
    .applies_to("_TZE284_sonkaxrd", "TS0601")
    .tuya_dp_attribute(
        dp_id=1,
        attribute_name="co_alarm_raw",
        type=Bool,
    )
    .binary_sensor(
        attribute_name="co_alarm_raw",
        cluster_id=0xEF00,
        device_class=BinarySensorDeviceClass.CO,
        translation_key="carbon_monoxide",
        fallback_name="Carbon monoxide",
        attribute_converter=lambda x: not bool(x),
    )
    .tuya_sensor(
        dp_id=2,
        attribute_name="co_concentration",
        type=uint16_t,
        device_class=SensorDeviceClass.CO,
        state_class=SensorStateClass.MEASUREMENT,
        unit="ppm",
        translation_key="co_concentration",
        fallback_name="Carbon monoxide concentration",
    )
    .tuya_binary_sensor(
        dp_id=8,
        attribute_name="testing",
        translation_key="testing",
        fallback_name="Testing",
    )
    .tuya_switch(
        dp_id=9,
        attribute_name="test",
        translation_key="test",
        fallback_name="Test",
    )
    .tuya_binary_sensor(
        dp_id=10,
        attribute_name="warming_up",
        translation_key="warming_up",
        fallback_name="Warming up",
    )
    .tuya_binary_sensor(
        dp_id=11,
        attribute_name="fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        translation_key="fault",
        fallback_name="Fault",
    )
    .tuya_dp_attribute(
        dp_id=12,
        attribute_name="end_of_life_raw",
        type=Bool,
    )
    .binary_sensor(
        attribute_name="end_of_life_raw",
        cluster_id=0xEF00,
        device_class=BinarySensorDeviceClass.PROBLEM,
        translation_key="end_of_life",
        fallback_name="End of life",
        attribute_converter=lambda x: not bool(x),
    )
    .tuya_battery(
        dp_id=14,
        scale=50,
    )
    .add_to_registry()
)
