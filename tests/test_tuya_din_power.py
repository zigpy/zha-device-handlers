"""Tests for Tuya DIN power meters."""

import pytest
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement

from tests.common import ClusterListener
import zhaquirks
import zhaquirks.tuya.ts0601_din_power

zhaquirks.setup()

RMS_CURRENT = ElectricalMeasurement.AttributeDefs.rms_current.id
RMS_VOLTAGE = ElectricalMeasurement.AttributeDefs.rms_voltage.id


@pytest.mark.parametrize(
    "frame,current,voltage",
    (
        # Older firmware: 4-byte value, current (mA) << 16 | voltage (0.1 V)
        (
            bytes.fromhex("09 28 02 00 c8 06 00 00 04 07 fc 09 66"),
            2044,
            240.6,
        ),
        # Newer firmware: 15-byte raw block, captured from a _TZE200_bkkmqmyo meter
        # 583 W, 36 var, PF 0.801, 3.087 A, 235.6 V
        (
            bytes.fromhex(
                "09 28 02 00 c8 06 00 00 0f"
                " 00 00 02 47 00 00 00 24 03 21 00 0c 0f 09 34"
            ),
            3087,
            235.6,
        ),
        # 577 W, 39 var, PF 0.806, 3.036 A, 235.6 V
        (
            bytes.fromhex(
                "09 36 02 00 d5 06 00 00 0f"
                " 00 00 02 41 00 00 00 27 03 26 00 0b dc 09 34"
            ),
            3036,
            235.6,
        ),
        # 608 W, 37 var, PF 0.803, 3.213 A, 235.6 V
        (
            bytes.fromhex(
                "09 43 02 00 e2 06 00 00 0f"
                " 00 00 02 60 00 00 00 25 03 23 00 0c 8d 09 34"
            ),
            3213,
            235.6,
        ),
    ),
)
async def test_hiking_power_meter_voltage_current(
    zigpy_device_from_quirk, frame, current, voltage
):
    """Test that both datapoint 6 formats are decoded into current and voltage."""

    device = zigpy_device_from_quirk(zhaquirks.tuya.ts0601_din_power.HikingPowerMeter)
    tuya_cluster = device.endpoints[1].tuya_manufacturer
    measurement_listener = ClusterListener(device.endpoints[1].electrical_measurement)

    hdr, args = tuya_cluster.deserialize(frame)
    tuya_cluster.handle_message(hdr, args)

    assert measurement_listener.attribute_updates == [
        (RMS_CURRENT, current),
        (RMS_VOLTAGE, voltage),
    ]


async def test_hiking_power_meter_unknown_voltage_current_length(
    zigpy_device_from_quirk,
):
    """Test that an unknown datapoint 6 length is ignored instead of raising."""

    device = zigpy_device_from_quirk(zhaquirks.tuya.ts0601_din_power.HikingPowerMeter)
    tuya_cluster = device.endpoints[1].tuya_manufacturer
    measurement_listener = ClusterListener(device.endpoints[1].electrical_measurement)

    hdr, args = tuya_cluster.deserialize(
        bytes.fromhex("09 28 02 00 c8 06 00 00 03 00 0c 0f")
    )
    tuya_cluster.handle_message(hdr, args)

    assert measurement_listener.attribute_updates == []


def _value_report(datapoints: dict[int, int]) -> bytes:
    """Build a Tuya data report with a 4-byte value per datapoint."""
    return bytes.fromhex("09 28 02 00 c8") + b"".join(
        bytes([dp, 0x02, 0x00, 0x04]) + value.to_bytes(4, "big")
        for dp, value in datapoints.items()
    )


# The same measurements with the datapoints of both SDM01 firmwares
SDM01_OLD_DATAPOINTS = {
    1: 123456,
    2: 789,
    111: 1500,
    101: 5003,
    15: 97,
    102: 2301,
    103: 1234,
    104: 280,
    118: 95,
    112: 4567,
    113: 12,
    105: 2312,
    106: 2345,
    107: 540,
    119: 88,
    114: 6789,
    115: 34,
    108: 2295,
    109: 3456,
    110: 680,
    120: 91,
    116: 8901,
    117: 56,
}
SDM01_NEW_DATAPOINTS = {
    1: 123456,
    23: 789,
    29: 1500,
    32: 5003,
    50: 97,
    103: 2301,
    104: 1234,
    105: 280,
    108: 95,
    109: 4567,
    110: 12,
    112: 2312,
    113: 2345,
    114: 540,
    117: 88,
    118: 6789,
    119: 34,
    121: 2295,
    122: 3456,
    123: 680,
    126: 91,
    127: 8901,
    128: 56,
}


@pytest.mark.parametrize(
    "reports",
    (
        pytest.param([SDM01_OLD_DATAPOINTS], id="old"),
        pytest.param([SDM01_NEW_DATAPOINTS], id="new"),
        pytest.param(
            # The first datapoint shows which firmware it is
            [{dp: value} for dp, value in SDM01_OLD_DATAPOINTS.items() if dp != 1]
            + [{1: 123456}],
            id="old-single",
        ),
        pytest.param(
            [{dp: value} for dp, value in SDM01_NEW_DATAPOINTS.items() if dp != 1]
            + [{1: 123456}],
            id="new-single",
        ),
        pytest.param(
            [
                {dp: value + 100 for dp, value in SDM01_OLD_DATAPOINTS.items()},
                SDM01_NEW_DATAPOINTS,
            ],
            id="updated",
        ),
    ),
)
async def test_sdm01_datapoints(zigpy_device_from_v2_quirk, reports):
    """Test the datapoints of both SDM01 firmwares."""

    device = zigpy_device_from_v2_quirk("_TZE204_ugekduaj", "TS0601")
    tuya_cluster = device.endpoints[1].tuya_manufacturer
    measurement_cluster = device.endpoints[1].electrical_measurement

    for datapoints in reports:
        hdr, args = tuya_cluster.deserialize(_value_report(datapoints))
        tuya_cluster.handle_message(hdr, args)

    assert {
        name: measurement_cluster.get(name)
        for name in (
            "total_active_power",
            "ac_frequency",
            "rms_voltage",
            "rms_current",
            "active_power",
            "power_factor",
            "rms_voltage_ph_b",
            "rms_current_ph_b",
            "active_power_ph_b",
            "power_factor_ph_b",
            "rms_voltage_ph_c",
            "rms_current_ph_c",
            "active_power_ph_c",
            "power_factor_ph_c",
        )
    } == {
        "total_active_power": 1500,
        "ac_frequency": 5003,
        "rms_voltage": 2301,
        "rms_current": 1234,
        "active_power": 280,
        "power_factor": 95,
        "rms_voltage_ph_b": 2312,
        "rms_current_ph_b": 2345,
        "active_power_ph_b": 540,
        "power_factor_ph_b": 88,
        "rms_voltage_ph_c": 2295,
        "rms_current_ph_c": 3456,
        "active_power_ph_c": 680,
        "power_factor_ph_c": 91,
    }
    assert {
        name: tuya_cluster.get(name)
        for name in (
            "energy_consumed",
            "energy_produced",
            "power_factor",
            "energy_consumed_ph_a",
            "energy_produced_ph_a",
            "energy_consumed_ph_b",
            "energy_produced_ph_b",
            "energy_consumed_ph_c",
            "energy_produced_ph_c",
        )
    } == {
        "energy_consumed": 123456,
        "energy_produced": 789,
        "power_factor": 97,
        "energy_consumed_ph_a": 4567,
        "energy_produced_ph_a": 0.12,
        "energy_consumed_ph_b": 6789,
        "energy_produced_ph_b": 34,
        "energy_consumed_ph_c": 8901,
        "energy_produced_ph_c": 56,
    }


async def test_sdm01_unknown_firmware(zigpy_device_from_v2_quirk):
    """Test that ambiguous datapoints are skipped until the firmware is known."""

    device = zigpy_device_from_v2_quirk("_TZE204_ugekduaj", "TS0601")
    tuya_cluster = device.endpoints[1].tuya_manufacturer

    def report(datapoints: dict[int, int]) -> None:
        hdr, args = tuya_cluster.deserialize(_value_report(datapoints))
        tuya_cluster.handle_message(hdr, args)

    # 101, 102 and 112 are a frequency, a voltage and an energy on the older firmware,
    # but two settings and a voltage on the newer one
    report({101: 0, 102: 15, 112: 2312, 1: 123456})
    assert device.endpoints[1].electrical_measurement.get("ac_frequency") is None
    assert device.endpoints[1].electrical_measurement.get("rms_voltage") is None
    assert tuya_cluster.get("energy_consumed") == 123456
    assert tuya_cluster.get("energy_consumed_ph_a") is None

    # 111 is only sent by the older firmware
    report({111: 1500})
    report({112: 4567})
    assert tuya_cluster.get("energy_consumed_ph_a") == 4567
