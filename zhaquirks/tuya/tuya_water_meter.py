"""Quirk for the Zemismart 213E ultrasonic water meter."""

import zigpy.types as t

from zhaquirks.builder import (
    SensorDeviceClass,
    SensorStateClass,
    UnitOfElectricPotential,
    UnitOfTemperature,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder


def _parse_unsigned(value: int | bytes | bytearray) -> int:
    """Decode a Tuya VALUE or a four-byte, big-endian RAW reading."""
    if isinstance(value, (bytes, bytearray)):
        if len(value) != 4:
            raise ValueError(f"Expected a four-byte reading, got {value!r}")
        return int.from_bytes(value, byteorder="big")
    # Tuya decodes VALUE as signed, but these readings are unsigned.
    return value & 0xFFFFFFFF


class ReportPeriod(t.enum8):
    """Report period options in hours."""

    Hours_1 = 0
    Hours_2 = 1
    Hours_3 = 2
    Hours_4 = 3
    Hours_6 = 4
    Hours_8 = 5
    Hours_12 = 6
    Hours_24 = 7


# Scales from https://github.com/Koenkk/zigbee-herdsman-converters/pull/10469
(
    TuyaQuirkBuilder("_TZE284_ajlu4cud", "TS0601")
    .tuya_sensor(
        dp_id=1,
        attribute_name="water_volume",
        type=t.uint32_t,
        converter=_parse_unsigned,
        divisor=1000,
        state_class=SensorStateClass.TOTAL_INCREASING,
        device_class=SensorDeviceClass.WATER,
        unit=UnitOfVolume.CUBIC_METERS,
        translation_key="water_volume",
        fallback_name="Total water consumed",
    )
    .tuya_sensor(
        dp_id=21,
        attribute_name="water_flow_rate",
        type=t.uint32_t,
        converter=_parse_unsigned,
        # DP 21 / 1000 gives m³/h, so the unscaled reading is L/h.
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfVolumeFlowRate.LITERS_PER_HOUR,
        translation_key="water_flow_rate",
        fallback_name="Water flow rate",
    )
    .tuya_sensor(
        dp_id=22,
        attribute_name="water_temperature",
        type=t.uint32_t,
        converter=_parse_unsigned,
        divisor=100,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="water_temperature",
        fallback_name="Water temperature",
    )
    .tuya_sensor(
        dp_id=26,
        attribute_name="battery_voltage",
        type=t.uint32_t,
        converter=_parse_unsigned,
        divisor=100,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.VOLTAGE,
        unit=UnitOfElectricPotential.VOLT,
        translation_key="battery_voltage",
        fallback_name="Battery voltage",
    )
    .tuya_enum(
        dp_id=4,
        attribute_name="report_period",
        enum_class=ReportPeriod,
        translation_key="report_period",
        fallback_name="Report period",
    )
    .tuya_enchantment(read_attr_spell=True, data_query_spell=True)
    .skip_configuration()
    .add_to_registry()
)
