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


def _tuya_raw_dp(dp_id: int, payload: bytes) -> bytes:
    """Build a Tuya get_data frame carrying a raw datapoint."""
    return bytes([0x09, 0x30, 0x02, 0x00, 0x01, dp_id, 0x00, 0x00, len(payload)]) + (
        payload
    )


@pytest.mark.parametrize(
    "dp_id,payload,attr_suffix,expected_power,expected_current,expected_volt",
    [
        # Reported by a _TZE200_x8fp01wi on a two phase installation
        (6, bytes.fromhex("04c60007cd0000ca"), "", 202, 1997, 1222),
        (6, bytes.fromhex("04c70039c2000698"), "", 1688, 14786, 1223),
        (7, bytes.fromhex("04af003e1c0006aa"), "_ph_b", 1706, 15900, 1199),
        (8, bytes.fromhex("0000000000000000"), "_ph_c", 0, 0, 0),
        # 80 A, which a 16 bit current would wrap at 65.535 A
        (6, bytes.fromhex("04c6013880002710"), "", 10000, 80000, 1222),
        # Negative power as 0x99999A - |power|, zigbee2mqtt #18603
        (6, bytes.fromhex("0926000092999986"), "", -20, 146, 2342),
        # Negative power as two's complement, zigbee2mqtt #32995
        (6, bytes.fromhex("092600001dfffff7"), "", -9, 29, 2342),
    ],
)
async def test_dac7361c_phase_converters(
    zigpy_device_from_v2_quirk,
    dp_id,
    payload,
    attr_suffix,
    expected_power,
    expected_current,
    expected_volt,
):
    """Test the 24 bit current and power of the DAC7361C phase datapoints."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_x8fp01wi", "TS0601")
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(_tuya_raw_dp(dp_id, payload))
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    electrical_meas_cluster = ep.electrical_measurement
    assert electrical_meas_cluster.get("active_power" + attr_suffix) == expected_power
    assert electrical_meas_cluster.get("rms_current" + attr_suffix) == expected_current
    assert electrical_meas_cluster.get("rms_voltage" + attr_suffix) == expected_volt


@pytest.mark.parametrize(
    "dp_id,payload,attr,expected",
    [
        # November 2026, 703.04 kWh
        (3, bytes.fromhex("1a0b1a0b000112a0"), "energy_last_month", 70304),
        # November 30th, 15.38 kWh
        (4, bytes.fromhex("0b1e0b1e00000602"), "energy_yesterday", 1538),
        # Without the period header the energy is not trusted
        (4, bytes.fromhex("00000602"), "energy_yesterday", None),
    ],
)
async def test_dac7361c_period_energy_converter(
    zigpy_device_from_v2_quirk, dp_id, payload, attr, expected
):
    """Test the energy of the last closed month and day."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_x8fp01wi", "TS0601")
    tuya_manufacturer = quirked.endpoints[1].tuya_manufacturer

    hdr, data = tuya_manufacturer.deserialize(_tuya_raw_dp(dp_id, payload))
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert tuya_manufacturer.get(attr) == expected
