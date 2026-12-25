"""Tuya PJ-1203A bidirectional 2-channel energy meter (TS0601 _TZE204_81yrt3lo).

Custom quirk for ZHA. Datapoints taken from the Zigbee2MQTT converter for the
PJ-1203A and from community quirks for the same device:

    101 power A (x0.1 W)        105 power B (x0.1 W)       115 power A+B (x0.1 W)
    113 current A (mA)          114 current B (mA)
    112 voltage (x0.1 V)        111 frequency (x0.01 Hz)
    110 power factor A (%)      121 power factor B (%)
    102 flow A (0 cons/1 prod)  104 flow B (0 cons/1 prod)
    106 energy A (x0.01 kWh)    108 energy B (x0.01 kWh)
    107 produced A (x0.01 kWh)  109 produced B (x0.01 kWh)

Per-channel power is reported unsigned (A+B is signed); the direction of each
channel is exposed as a separate binary sensor ("producing" = energy flowing back to the grid).
"""

import zigpy.types as t

from zhaquirks.builder import (
    PERCENTAGE,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder

MEAS = SensorStateClass.MEASUREMENT
TOTAL = SensorStateClass.TOTAL_INCREASING


def _power(builder, dp_id, name, label):
    return builder.tuya_sensor(
        dp_id=dp_id,
        attribute_name=name,
        translation_key=name,
        type=t.uint32_t,
        divisor=10,
        state_class=MEAS,
        device_class=SensorDeviceClass.POWER,
        unit=UnitOfPower.WATT,
        fallback_name=label,
    )


def _current(builder, dp_id, name, label):
    return builder.tuya_sensor(
        dp_id=dp_id,
        attribute_name=name,
        translation_key=name,
        type=t.uint32_t,
        divisor=1000,
        state_class=MEAS,
        device_class=SensorDeviceClass.CURRENT,
        unit=UnitOfElectricCurrent.AMPERE,
        fallback_name=label,
    )


def _pf(builder, dp_id, name, label):
    return builder.tuya_sensor(
        dp_id=dp_id,
        attribute_name=name,
        translation_key=name,
        type=t.uint32_t,
        state_class=MEAS,
        device_class=SensorDeviceClass.POWER_FACTOR,
        unit=PERCENTAGE,
        fallback_name=label,
    )


def _energy(builder, dp_id, name, label):
    return builder.tuya_sensor(
        dp_id=dp_id,
        attribute_name=name,
        translation_key=name,
        type=t.uint32_t,
        divisor=100,
        state_class=TOTAL,
        device_class=SensorDeviceClass.ENERGY,
        unit=UnitOfEnergy.KILO_WATT_HOUR,
        fallback_name=label,
    )


builder = TuyaQuirkBuilder("_TZE204_81yrt3lo", "TS0601")

# Shared measurements
builder.tuya_sensor(
    dp_id=112,
    attribute_name="voltage",
    translation_key="voltage",
    type=t.uint32_t,
    divisor=10,
    state_class=MEAS,
    device_class=SensorDeviceClass.VOLTAGE,
    unit=UnitOfElectricPotential.VOLT,
    fallback_name="Voltage",
)
builder.tuya_sensor(
    dp_id=111,
    attribute_name="ac_frequency",
    translation_key="ac_frequency",
    type=t.uint32_t,
    divisor=100,
    state_class=MEAS,
    device_class=SensorDeviceClass.FREQUENCY,
    unit=UnitOfFrequency.HERTZ,
    fallback_name="Frequency",
)

# Power, current, power factor
_power(builder, 101, "power_a", "Power A")
_power(builder, 105, "power_b", "Power B")
_power(builder, 115, "power_ab", "Power A+B")
_current(builder, 113, "current_a", "Current A")
_current(builder, 114, "current_b", "Current B")
_pf(builder, 110, "power_factor_a", "Power factor A")
_pf(builder, 121, "power_factor_b", "Power factor B")

# Energy consumed / produced
_energy(builder, 106, "energy_a", "Energy A")
_energy(builder, 108, "energy_b", "Energy B")
_energy(builder, 107, "energy_produced_a", "Energy produced A")
_energy(builder, 109, "energy_produced_b", "Energy produced B")

# Direction of each channel (True = producing / flowing back)
builder.tuya_binary_sensor(
    dp_id=102,
    attribute_name="energy_flow_a",
    translation_key="energy_flow_a",
    fallback_name="Producing A",
)
builder.tuya_binary_sensor(
    dp_id=104,
    attribute_name="energy_flow_b",
    translation_key="energy_flow_b",
    fallback_name="Producing B",
)

builder.add_to_registry()
