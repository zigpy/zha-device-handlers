"""Tests for Tuya quirks."""

import pytest
from zigpy.zcl import foundation

import zhaquirks
import zhaquirks.tuya

zhaquirks.setup()


@pytest.mark.parametrize(
    "msg,attr_suffix,expected_power,expected_current,expected_volt",
    [
        (b"\t0\x02\x00\xd3\x06\x00\x00\x08\tn\x00\nA\x00\x01\xa6", "", 422, 2625, 2414),
        (b"\t2\x02\x00Z\x06\x00\x00\x08\ts\x00\n9\x00\x01\xa5", "", 421, 2617, 2419),
        (b"\t2\x02\x00Z\x06\x00\x00\x08\ts\x00\n9\x00\x91\xa5", "", -2037, 2617, 2419),
        (
            b"\t0\x02\x00\xd3\x07\x00\x00\x08\tn\x00\nA\x00\x01\xa6",
            "_ph_b",
            422,
            2625,
            2414,
        ),
        (
            b"\t2\x02\x00Z\x07\x00\x00\x08\ts\x00\n9\x00\x01\xa5",
            "_ph_b",
            421,
            2617,
            2419,
        ),
        (
            b"\t0\x02\x00\xd3\x08\x00\x00\x08\tn\x00\nA\x00\x01\xa6",
            "_ph_c",
            422,
            2625,
            2414,
        ),
        (
            b"\t2\x02\x00Z\x08\x00\x00\x08\ts\x00\n9\x00\x01\xa5",
            "_ph_c",
            421,
            2617,
            2419,
        ),
    ],
)
async def test_ts0601_electrical_measurement_multi_dp_converter(
    zigpy_device_from_v2_quirk,
    msg,
    attr_suffix,
    expected_power,
    expected_current,
    expected_volt,
):
    """Test converter for multiple electrical attributes mapped to the same tuya datapoint."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_nslr42tt", "TS0601")
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    electrical_meas_cluster = ep.electrical_measurement
    assert electrical_meas_cluster.get("active_power" + attr_suffix) == expected_power
    assert electrical_meas_cluster.get("rms_current" + attr_suffix) == expected_current
    assert electrical_meas_cluster.get("rms_voltage" + attr_suffix) == expected_volt


@pytest.mark.parametrize(
    "msg,expected_power",
    [
        (b"\x19\x8a\x02\x00\x0f\t\x02\x00\x04\x00\x00\x00\x80", 128),
        (b"\x19\x8a\x02\x00\x0f\t\x02\x00\x04\x19\x99\x99\x00", -156),
    ],
)
async def test_ts0601_power_converter(zigpy_device_from_v2_quirk, msg, expected_power):
    """Test converter for power."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_nslr42tt", "TS0601")
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert tuya_manufacturer.get("power") == expected_power


@pytest.mark.parametrize(
    "msg,expected_volt,expected_current,expected_power",
    [
        # Captured on a TO-Q-SA1 (_TZE284_pglpvdar) with no load: 235.3 V, 0 A, 0 W
        (b"\t1\x02\x00\xd3\x06\x00\x00\x08\t1\x00\x00\x00\x00\x00\x00", 2353, 0, 0),
        # Example from the Tuya DP description: 217.6 V, 1.000 A, 10000 W
        (
            b"\t1\x02\x00\xd4\x06\x00\x00\x08\x08\x80\x00\x03\xe8\x00\x27\x10",
            2176,
            1000,
            10000,
        ),
    ],
)
async def test_tongou_to_q_sa1_phase_dp(
    zigpy_device_from_v2_quirk, msg, expected_volt, expected_current, expected_power
):
    """Test DP 6 decoding and the data query spell of the Tongou TO-Q-SA1."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_pglpvdar", "TS0601")
    assert quirked.tuya_spell_data_query

    ep = quirked.endpoints[1]
    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    electrical_meas_cluster = ep.electrical_measurement
    assert electrical_meas_cluster.get("rms_voltage") == expected_volt
    assert electrical_meas_cluster.get("rms_current") == expected_current
    assert electrical_meas_cluster.get("active_power") == expected_power


@pytest.mark.parametrize("manufacturer", ["_TZE284_pglpvdar", "_TZE284_4hdbt6rn"])
async def test_tongou_frequency_and_power_factor(
    zigpy_device_from_v2_quirk, manufacturer
):
    """Keep hundredths of a Hz across ZCL reads and report power factor in percent."""
    device = zigpy_device_from_v2_quirk(manufacturer, "TS0601")
    ep = device.endpoints[1]
    # Synthetic Tuya frame with DP 32 = 5002 (50.02 Hz) and DP 50 = 96 (96%).
    frame = bytes.fromhex(
        "09 31 02 00 d3 20 02 00 04 00 00 13 8a 32 02 00 04 00 00 00 60"
    )
    _, data = ep.tuya_manufacturer.deserialize(frame)
    assert ep.tuya_manufacturer.handle_get_data(data.data) == foundation.Status.SUCCESS

    cluster = ep.electrical_measurement
    values, failures = await cluster.read_attributes(
        ["ac_frequency", "power_factor"], allow_cache=False
    )
    assert not failures
    assert values == {"ac_frequency": 5002, "power_factor": 96}
    assert cluster.get("ac_frequency_multiplier") == 1
    assert cluster.get("ac_frequency_divisor") == 100
    assert cluster.get("ac_voltage_divisor") == 10
    assert cluster.get("ac_current_divisor") == 1000
