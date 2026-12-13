"""Tests for the Tuya PJ-1203A energy meter quirk."""

import pytest
from zigpy.zcl import foundation

import zhaquirks
import zhaquirks.tuya

zhaquirks.setup()

ENERGY_METER = ("_TZE204_81yrt3lo", "TS0601")


@pytest.mark.parametrize(
    "msg,attribute,expected",
    [
        # DP 101 (power A), value 1250 -> 125.0 W once the x0.1 divisor is applied
        (b"\x19\x8a\x02\x00\x0f\x65\x02\x00\x04\x00\x00\x04\xe2", "power_a", 1250),
        # DP 105 (power B), value 1170
        (b"\x19\x8a\x02\x00\x0f\x69\x02\x00\x04\x00\x00\x04\x92", "power_b", 1170),
        # DP 112 (voltage), value 2410 -> 241.0 V
        (b"\x19\x8a\x02\x00\x0f\x70\x02\x00\x04\x00\x00\x09\x6a", "voltage", 2410),
        # DP 113 (current A), value 1000 -> 1.0 A
        (b"\x19\x8a\x02\x00\x0f\x71\x02\x00\x04\x00\x00\x03\xe8", "current_a", 1000),
        # DP 106 (energy A), value 283 -> 2.83 kWh
        (b"\x19\x8a\x02\x00\x0f\x6a\x02\x00\x04\x00\x00\x01\x1b", "energy_a", 283),
    ],
)
async def test_ts0601_energy_meter_datapoints(
    zigpy_device_from_v2_quirk, msg, attribute, expected
):
    """Test that Tuya datapoints are stored in the expected attributes."""

    quirked = zigpy_device_from_v2_quirk(*ENERGY_METER)
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert tuya_manufacturer.get(attribute) == expected


@pytest.mark.parametrize(
    "msg,attribute,expected",
    [
        # DP 102 (energy flow A): 0 = consuming, 1 = producing
        (b"\x19\x8a\x02\x00\x0f\x66\x01\x00\x01\x01", "energy_flow_a", True),
        (b"\x19\x8a\x02\x00\x0f\x68\x01\x00\x01\x00", "energy_flow_b", False),
    ],
)
async def test_ts0601_energy_meter_flow(
    zigpy_device_from_v2_quirk, msg, attribute, expected
):
    """Test the energy flow direction datapoints."""

    quirked = zigpy_device_from_v2_quirk(*ENERGY_METER)
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert bool(tuya_manufacturer.get(attribute)) is expected
