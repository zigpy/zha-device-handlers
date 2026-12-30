"""Tests for Tuya Thermostat."""

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.types import LVBytes
from zigpy.zcl import foundation
from zigpy.zcl.clusters.hvac import RunningState, Thermostat

from tests.common import ClusterListener
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.tuya import (
    TUYA_MCU_VERSION_RSP,
    TuyaCommand,
    TuyaData,
    TuyaDatapointData,
    TuyaDPType,
)
from zhaquirks.tuya.mcu import TuyaClusterData, TuyaMCUCluster
from zhaquirks.tuya.ts0601_trv_moes_brt100 import Preset, format_schedule

zhaquirks.setup()

ZCL_TUYA_VERSION_RSP = b"\x09\x06\x11\x01\x6d\x82"
ZCL_TUYA_SET_TIME = b"\x09\x12\x24\x0d\x00"


def make_dp(dp_id, dp_type, payload):
    """Build a Tuya datapoint."""
    data = TuyaData()
    data.dp_type = dp_type
    if dp_type is TuyaDPType.RAW:
        data.raw = LVBytes(payload)
    else:
        data.payload = payload
    return TuyaDatapointData(dp_id, data)


@pytest.mark.parametrize(
    "manuf,msg,attr,value",
    [
        (
            "_TZE204_p3lqqy2r",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE204_p3lqqy2r",
            b"\t\x16\x02\x00\t\x18\x02\x00\x04\x00\x00\x00\x18",
            Thermostat.AttributeDefs.local_temperature,
            2400,
        ),  # Current temp 24, dp 24
        (
            "_TZE204_p3lqqy2r",
            b"\t\x15\x02\x00\x08\x10\x02\x00\x04\x00\x00\x00\x19",
            Thermostat.AttributeDefs.occupied_heating_setpoint,
            2500,
        ),  # Setpoint to 25, dp 16
        (
            "_TZE204_p3lqqy2r",
            b"\t\x1c\x02\x00\x0fh\x01\x00\x01\x01",
            Thermostat.AttributeDefs.running_state,
            Thermostat.RunningState.Heat_State_On,
        ),  # Running state, dp 104
        (
            "_TZE204_p3lqqy2r",
            b"\t\x1d\x02\x00\x10k\x02\x00\x04\x00\x00\x00\x1b",
            Thermostat.AttributeDefs.max_heat_setpoint_limit,
            2700,
        ),  # Max heat set point, dp 107
        (
            "_TZE204_lzriup1j",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_aaeaifez",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_aaeaifez",
            b"\t\x15\x02\x00\x08\x02\x02\x00\x04\x00\x00\x00\xd2",
            Thermostat.AttributeDefs.occupied_heating_setpoint,
            2100,
        ),  # Setpoint to 21, dp 2
        (
            "_TZE284_aaeaifez",
            b"\t\x16\x02\x00\x09\x03\x02\x00\x04\x00\x00\x00\xf9",
            Thermostat.AttributeDefs.local_temperature,
            2490,
        ),  # Current temp 24.9, dp 3
        (
            "_TZE200_viy9ihs7",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE204_xnbkhhdr",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_xnbkhhdr",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE204_cvub6xbb",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_cvub6xbb",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
    ],
)
async def test_handle_get_data(zigpy_device_from_v2_quirk, manuf, msg, attr, value):
    """Test handle_get_data for multiple attributes."""

    quirked = zigpy_device_from_v2_quirk(manuf, "TS0601")
    ep = quirked.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    assert ep.thermostat is not None
    assert isinstance(ep.thermostat, Thermostat)

    thermostat_listener = ClusterListener(ep.thermostat)

    hdr, data = ep.tuya_manufacturer.deserialize(msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert len(thermostat_listener.attribute_updates) == 1
    assert thermostat_listener.attribute_updates[0][0] == attr.id
    assert thermostat_listener.attribute_updates[0][1] == value

    assert ep.thermostat.get(attr.id) == value


async def test_tuya_no_mcu_version(zigpy_device_from_v2_quirk):
    """Test lack of TUYA_MCU_VERSION_RSP messages."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE284_xnbkhhdr", "TS0601")

    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer
    cluster_listener = ClusterListener(tuya_cluster)

    assert len(cluster_listener.attribute_updates) == 0

    # simulate a TUYA_MCU_VERSION_RSP message
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VERSION_RSP)
    assert hdr.command_id == TUYA_MCU_VERSION_RSP

    tuya_cluster.handle_message(hdr, args)
    assert len(cluster_listener.attribute_updates) == 0


@pytest.mark.parametrize(
    "manuf,msg,dp_id,value",
    [
        (
            "_TZE204_p3lqqy2r",
            b"\t\x1d\x02\x00\x10\x1c\x02\x00\x04\xff\xff\xff\xf7",
            28,
            -9,
        ),  # Local temp calibration to -2, dp 28
        (
            "_TZE204_lzriup1j",
            b"\t\x1d\x02\x00\x10\x13\x02\x00\x04\xff\xff\xff\x9d",
            19,
            -99,
        ),  # Local temp calibration to -9.9, dp 19
        (
            "_TZE204_cvub6xbb",
            b"\t\x1d\x02\x00\x10\x13\x02\x00\x04\xff\xff\xff\x9d",
            19,
            -99,
        ),  # Local temp calibration to -9.9, dp 19
        (
            "_TZE284_cvub6xbb",
            b"\t\x1d\x02\x00\x10\x13\x02\x00\x04\xff\xff\xff\x9d",
            19,
            -99,
        ),  # Local temp calibration to -9.9, dp 19
    ],
)
async def test_handle_get_data_tmcu(
    zigpy_device_from_v2_quirk, manuf, msg, dp_id, value
):
    """Test handle_get_data for multiple attributes."""

    attr_id = (0xEF << 8) | dp_id

    quirked = zigpy_device_from_v2_quirk(manuf, "TS0601")
    ep = quirked.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    tmcu_listener = ClusterListener(ep.tuya_manufacturer)

    hdr, data = ep.tuya_manufacturer.deserialize(msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert len(tmcu_listener.attribute_updates) == 1
    assert tmcu_listener.attribute_updates[0][0] == attr_id
    assert tmcu_listener.attribute_updates[0][1] == value

    assert ep.tuya_manufacturer.get(attr_id) == value


@pytest.mark.parametrize(
    "dp,dp_type,payload,attr,value",
    [
        (
            2,
            TuyaDPType.VALUE,
            20,
            Thermostat.AttributeDefs.occupied_heating_setpoint,
            2000,
        ),
        (3, TuyaDPType.VALUE, 240, Thermostat.AttributeDefs.local_temperature, 2400),
        (
            7,
            TuyaDPType.ENUM,
            1,
            Thermostat.AttributeDefs.running_state,
            RunningState.Idle,
        ),
        (
            7,
            TuyaDPType.ENUM,
            0,
            Thermostat.AttributeDefs.running_state,
            RunningState.Heat_State_On,
        ),
    ],
)
async def test_moes_brt100_trv_thermostat_dp(
    zigpy_device_from_v2_quirk, dp, dp_type, payload, attr, value
):
    """Test datapoints mapped onto the thermostat cluster of the Moes BRT-100-TRV."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]

    assert ep.thermostat is not None
    assert isinstance(ep.thermostat, Thermostat)

    status = ep.tuya_manufacturer.handle_get_data(
        TuyaCommand(status=0, tsn=1, datapoints=[make_dp(dp, dp_type, payload)])
    )

    assert status == foundation.Status.SUCCESS
    assert ep.thermostat.get(attr.id) == value


@pytest.mark.parametrize(
    "dp,dp_type,payload,attr,value",
    [
        (4, TuyaDPType.BOOL, True, "boost_heating", True),
        (5, TuyaDPType.VALUE, 15, "boost_countdown", 15),
        (8, TuyaDPType.BOOL, True, "window_detection", True),
        (9, TuyaDPType.BOOL, False, "window", True),
        (13, TuyaDPType.BOOL, True, "child_lock", True),
        (103, TuyaDPType.VALUE, 900, "boost_duration", 900),
        (105, TuyaDPType.VALUE, -3, "temperature_calibration", -3),
        (106, TuyaDPType.BOOL, True, "eco_mode", True),
        (107, TuyaDPType.VALUE, 15, "eco_temperature", 15),
        (108, TuyaDPType.VALUE, 35, "max_temperature", 35),
        (109, TuyaDPType.VALUE, 5, "min_temperature", 5),
    ],
)
async def test_moes_brt100_trv_mcu_dp(
    zigpy_device_from_v2_quirk, dp, dp_type, payload, attr, value
):
    """Test datapoints mapped onto the Tuya cluster of the Moes BRT-100-TRV."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]

    status = ep.tuya_manufacturer.handle_get_data(
        TuyaCommand(status=0, tsn=1, datapoints=[make_dp(dp, dp_type, payload)])
    )

    assert status == foundation.Status.SUCCESS
    assert ep.tuya_manufacturer.get(attr) == value


async def test_moes_brt100_trv_presets(zigpy_device_from_v2_quirk):
    """Test that the preset follows the mode/boost/eco datapoints."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    presets = [
        (1, TuyaDPType.ENUM, 0, Preset.Schedule),
        (1, TuyaDPType.ENUM, 1, Preset.Manual),
        (1, TuyaDPType.ENUM, 2, Preset.TempManual),
        (1, TuyaDPType.ENUM, 3, Preset.Away),
        (4, TuyaDPType.BOOL, True, Preset.Boost),
        (4, TuyaDPType.BOOL, False, Preset.Away),
        (106, TuyaDPType.BOOL, True, Preset.Eco),
        (106, TuyaDPType.BOOL, False, Preset.Away),
    ]

    for dp, dp_type, payload, preset in presets:
        status = tuya.handle_get_data(
            TuyaCommand(status=0, tsn=1, datapoints=[make_dp(dp, dp_type, payload)])
        )
        assert status == foundation.Status.SUCCESS
        assert ep.thermostat.get("operation_preset") == preset


async def test_moes_brt100_trv_preset_write(zigpy_device_from_v2_quirk, monkeypatch):
    """Test that preset writes are expanded into the right datapoints."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]

    sent = []

    async def fake_command(*args, **kwargs):
        sent.append(args)
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(ep.tuya_manufacturer, "command", fake_command)

    await ep.thermostat.write_attributes({"operation_preset": Preset.Boost})
    await ep.thermostat.write_attributes({"operation_preset": Preset.Away})

    boost, away = sent
    assert {(dp.dp, dp.data.payload) for dp in boost[1].datapoints} == {(4, True)}
    assert {(dp.dp, dp.data.payload) for dp in away[1].datapoints} == {(1, 3)}


async def test_moes_brt100_trv_preset_write_clears_boost_eco(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Test leaving boost/eco clears their datapoints."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    sent = []

    async def fake_command(*args, **kwargs):
        sent.append(args)
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    # the device reports boost/eco as on
    for dp, dp_type, value in (
        (4, TuyaDPType.BOOL, True),
        (106, TuyaDPType.BOOL, True),
    ):
        tuya.handle_get_data(
            TuyaCommand(status=0, tsn=1, datapoints=[make_dp(dp, dp_type, value)])
        )

    await ep.thermostat.write_attributes({"operation_preset": Preset.Schedule})

    (schedule,) = sent
    assert {(dp.dp, dp.data.payload) for dp in schedule[1].datapoints} == {
        (1, 0),
        (4, False),
        (106, False),
    }


async def test_moes_brt100_trv_schedule_write(zigpy_device_from_v2_quirk, monkeypatch):
    """Test the weekly schedule can be written as raw bytes."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    schedule = bytes([6, 0, 40, 11, 30, 42, 13, 30, 44, 17, 30, 46] * 3)
    sent = []

    async def fake_command(*args, **kwargs):
        sent.append(args)
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    await ep.thermostat.write_attributes({"schedule": schedule})

    assert len(sent) == 1
    [(dp, data)] = [(dp.dp, dp.data) for dp in sent[0][1].datapoints]
    assert (dp, data.dp_type, bytes(data.payload)) == (101, TuyaDPType.RAW, schedule)


async def test_moes_brt100_trv_schedule_write_invalid(zigpy_device_from_v2_quirk):
    """Test an incomplete schedule is rejected before it reaches the device."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]

    with pytest.raises(ValueError, match="36 bytes"):
        await ep.thermostat.write_attributes({"schedule": b"\x01\x02\x03"})


async def test_moes_brt100_trv_schedule(zigpy_device_from_v2_quirk):
    """Test the weekly schedule is rendered as text."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]

    schedule = bytes([6, 0, 40, 11, 30, 42, 13, 30, 44, 17, 30, 46] * 3)
    status = ep.tuya_manufacturer.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[make_dp(101, TuyaDPType.RAW, schedule)],
        )
    )

    assert status == foundation.Status.SUCCESS
    assert ep.thermostat.get("schedule") == schedule
    assert format_schedule(schedule) == (
        "Mo-Fr 06:00/20°C, 11:30/21°C, 13:30/22°C, 17:30/23°C"
        " | Sat 06:00/20°C, 11:30/21°C, 13:30/22°C, 17:30/23°C"
        " | Sun 06:00/20°C, 11:30/21°C, 13:30/22°C, 17:30/23°C"
    )


@pytest.mark.parametrize("schedule", (b"", b"\x01\x02\x03"))
async def test_moes_brt100_trv_schedule_short(zigpy_device_from_v2_quirk, schedule):
    """Test incomplete schedule payloads are not rendered."""

    assert format_schedule(schedule) is None


async def test_moes_brt100_trv_setpoint_write(zigpy_device_from_v2_quirk, monkeypatch):
    """Test non-preset writes go through the regular datapoint mapping."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    sent = []

    def fake_mcu_command(cluster_data):
        sent.extend(tuya.from_cluster_data(cluster_data))

    monkeypatch.setattr(tuya, "tuya_mcu_command", fake_mcu_command)

    await ep.thermostat.write_attributes({"occupied_heating_setpoint": 2350})

    assert len(sent) == 1
    assert [(dp.dp, dp.data.payload) for dp in sent[0].datapoints] == [(2, 24)]


async def test_moes_brt100_trv_eco_preset_write(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Test that the eco preset is expanded into the eco datapoint."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]

    sent = []

    async def fake_command(*args, **kwargs):
        sent.append(args)
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(ep.tuya_manufacturer, "command", fake_command)

    await ep.thermostat.write_attributes({"operation_preset": Preset.Eco})

    assert len(sent) == 1
    assert {(dp.dp, dp.data.payload) for dp in sent[0][1].datapoints} == {(106, True)}


async def test_moes_brt100_trv_entities() -> None:
    """Test the entities created for the Moes BRT-100-TRV from device diagnostics."""

    ieee = "00:3c:84:ff:fe:f2:d6:14"

    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "moes-brt-100-trv-0x2a52.json", DEVICE_REGISTRY
        )

        climate = device.get_platform_entity(Platform.CLIMATE, f"{ieee}-1-513")
        assert climate is not None
        assert "boost" in climate.preset_modes
        assert "eco" in climate.preset_modes

        calibration = device.get_platform_entity(
            Platform.NUMBER, f"{ieee}-1-temperature_calibration"
        )
        assert calibration.native_unit_of_measurement == "K"
        assert calibration.native_min_value == -9
        assert calibration.native_max_value == 9

        device.get_platform_entity(Platform.NUMBER, f"{ieee}-1-boost_duration")
        device.get_platform_entity(Platform.SENSOR, f"{ieee}-1-schedule")
        device.get_platform_entity(Platform.SWITCH, f"{ieee}-1-boost_heating")
        device.get_platform_entity(Platform.SWITCH, f"{ieee}-1-eco_mode")

        valve_position = device.get_platform_entity(
            Platform.SENSOR, f"{ieee}-1-valve_position"
        )
        assert valve_position.native_unit_of_measurement == "%"

        # attributes this device never reports must not create entities
        assert not any(
            unique_id.endswith(("pi_heating_demand", "setpoint_change_source"))
            for _, unique_id in device.platform_entities
        )

        # the ZCL setpoint limits are only mirrors of DP 108/109, they are exposed
        # through the max/min temperature numbers instead
        assert not any(
            unique_id.endswith(("max_heat_setpoint_limit", "min_heat_setpoint_limit"))
            for _, unique_id in device.platform_entities
        )


async def test_moes_brt100_trv_calibration_updates_temperature(
    zigpy_device_from_v2_quirk,
):
    """Test a calibration change is applied to the reported room temperature."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    def send(*datapoints):
        status = tuya.handle_get_data(
            TuyaCommand(status=0, tsn=1, datapoints=list(datapoints))
        )
        assert status == foundation.Status.SUCCESS

    send(make_dp(3, TuyaDPType.VALUE, 200))
    send(make_dp(105, TuyaDPType.VALUE, 0))
    assert ep.thermostat.get("local_temperature") == 2000

    # the device keeps reporting the old temperature, the quirk compensates
    send(make_dp(105, TuyaDPType.VALUE, 3))
    assert ep.thermostat.get("local_temperature") == 2300

    send(make_dp(105, TuyaDPType.VALUE, -2))
    assert ep.thermostat.get("local_temperature") == 1800

    # a repeated report of the same calibration must not shift it again
    send(make_dp(105, TuyaDPType.VALUE, -2))
    assert ep.thermostat.get("local_temperature") == 1800


async def test_moes_brt100_trv_min_max_limits(zigpy_device_from_v2_quirk):
    """Test the min/max datapoints are mirrored on the thermostat limits."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    status = tuya.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[
                make_dp(108, TuyaDPType.VALUE, 20),
                make_dp(109, TuyaDPType.VALUE, 10),
            ],
        )
    )
    assert status == foundation.Status.SUCCESS

    assert ep.thermostat.get("max_heat_setpoint_limit") == 2000
    assert ep.thermostat.get("min_heat_setpoint_limit") == 1000


async def test_moes_brt100_trv_min_max_writes(zigpy_device_from_v2_quirk, monkeypatch):
    """Test local min/max writes are mirrored on the thermostat limits."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    async def fake_command(*args, **kwargs):
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    tuya.tuya_mcu_command(
        TuyaClusterData(
            endpoint_id=1,
            cluster_name="tuya_manufacturer",
            cluster_attr="min_temperature",
            attr_value=10,
        )
    )
    tuya.tuya_mcu_command(
        TuyaClusterData(
            endpoint_id=1,
            cluster_name="tuya_manufacturer",
            cluster_attr="max_temperature",
            attr_value=25,
        )
    )

    assert ep.thermostat.get("min_heat_setpoint_limit") == 1000
    assert ep.thermostat.get("max_heat_setpoint_limit") == 2500


async def test_moes_brt100_trv_calibration_write(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Test a local calibration write is mirrored on the room temperature."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    async def fake_command(*args, **kwargs):
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    def send(*datapoints):
        status = tuya.handle_get_data(
            TuyaCommand(status=0, tsn=1, datapoints=list(datapoints))
        )
        assert status == foundation.Status.SUCCESS

    # calibration reports before any temperature is known: nothing to adjust
    send(make_dp(105, TuyaDPType.VALUE, 0))
    send(make_dp(105, TuyaDPType.VALUE, 1))
    assert ep.thermostat.get("local_temperature") is None

    send(make_dp(3, TuyaDPType.VALUE, 200))

    tuya.tuya_mcu_command(
        TuyaClusterData(
            endpoint_id=1,
            cluster_name="tuya_manufacturer",
            cluster_attr="temperature_calibration",
            attr_value=-4,
        )
    )

    assert tuya.get("temperature_calibration") == -4
    assert ep.thermostat.get("local_temperature") == 1500


async def test_moes_brt100_trv_eco_setpoint(zigpy_device_from_v2_quirk):
    """Test the eco temperature is shown as the target while eco mode is on."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    def send(*datapoints):
        status = tuya.handle_get_data(
            TuyaCommand(status=0, tsn=1, datapoints=list(datapoints))
        )
        assert status == foundation.Status.SUCCESS

    send(make_dp(2, TuyaDPType.VALUE, 22))
    send(make_dp(107, TuyaDPType.VALUE, 15))
    assert ep.thermostat.get("occupied_heating_setpoint") == 2200

    send(make_dp(106, TuyaDPType.BOOL, True))
    assert ep.thermostat.get("occupied_heating_setpoint") == 1500

    # a setpoint report from the device must not replace the eco target
    send(make_dp(2, TuyaDPType.VALUE, 22))
    assert ep.thermostat.get("occupied_heating_setpoint") == 1500

    send(make_dp(106, TuyaDPType.BOOL, False))
    assert ep.thermostat.get("occupied_heating_setpoint") == 2200


async def test_moes_brt100_trv_eco_setpoint_write(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Test selecting the eco preset switches the shown target without an echo."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    async def fake_command(*args, **kwargs):
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    status = tuya.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[
                make_dp(2, TuyaDPType.VALUE, 22),
                make_dp(107, TuyaDPType.VALUE, 17),
            ],
        )
    )
    assert status == foundation.Status.SUCCESS

    await ep.thermostat.write_attributes({"operation_preset": Preset.Eco})
    assert ep.thermostat.get("occupied_heating_setpoint") == 1700

    await ep.thermostat.write_attributes({"operation_preset": Preset.Manual})
    assert ep.thermostat.get("occupied_heating_setpoint") == 2200


async def test_moes_brt100_trv_calibration_round_trip(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Test calibration writes shift the temperature back and forth."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    async def fake_command(*args, **kwargs):
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    status = tuya.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[
                make_dp(3, TuyaDPType.VALUE, 220),
                make_dp(105, TuyaDPType.VALUE, 0),
            ],
        )
    )
    assert status == foundation.Status.SUCCESS
    assert ep.thermostat.get("local_temperature") == 2200

    for calibration, expected in ((9, 3100), (0, 2200), (-3, 1900)):
        tuya.tuya_mcu_command(
            TuyaClusterData(
                endpoint_id=1,
                cluster_name="tuya_manufacturer",
                cluster_attr="temperature_calibration",
                attr_value=calibration,
            )
        )
        assert ep.thermostat.get("local_temperature") == expected


async def test_moes_brt100_trv_eco_without_setpoint(zigpy_device_from_v2_quirk):
    """Test eco mode without a known setpoint keeps the target unknown."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    status = tuya.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[
                make_dp(107, TuyaDPType.VALUE, 15),
                make_dp(106, TuyaDPType.BOOL, True),
            ],
        )
    )

    assert status == foundation.Status.SUCCESS
    assert ep.thermostat.get("occupied_heating_setpoint") is None


async def test_moes_brt100_trv_eco_temperature_write(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Test changing the eco temperature updates the shown target."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_b6wax7g0", "TS0601")
    ep = quirked.endpoints[1]
    tuya = ep.tuya_manufacturer

    async def fake_command(*args, **kwargs):
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    monkeypatch.setattr(tuya, "command", fake_command)

    status = tuya.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[
                make_dp(2, TuyaDPType.VALUE, 22),
                make_dp(107, TuyaDPType.VALUE, 15),
                make_dp(106, TuyaDPType.BOOL, True),
            ],
        )
    )
    assert status == foundation.Status.SUCCESS
    assert ep.thermostat.get("occupied_heating_setpoint") == 1500

    tuya.tuya_mcu_command(
        TuyaClusterData(
            endpoint_id=1,
            cluster_name="tuya_manufacturer",
            cluster_attr="eco_temperature",
            attr_value=18,
        )
    )

    assert ep.thermostat.get("occupied_heating_setpoint") == 1800
