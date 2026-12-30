"""Tests for Tuya quirks."""

import asyncio
from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import foundation
from zigpy.zcl.clusters.measurement import IlluminanceMeasurement, OccupancySensing
from zigpy.zcl.clusters.security import IasZone

from tests.common import ClusterListener, wait_for_zigpy_tasks
import zhaquirks
import zhaquirks.tuya
from zhaquirks.tuya import TUYA_SET_DATA
from zhaquirks.tuya.mcu import TuyaMCUCluster

ZCL_TUYA_MOTION = b"\tL\x01\x00\x05\x01\x01\x00\x01\x01"  # DP 1
ZCL_TUYA_MOTION_V2 = b"\tL\x01\x00\x05\x65\x01\x00\x01\x01"  # DP 101
ZCL_TUYA_MOTION_V3 = b"\tL\x01\x00\x05\x03\x04\x00\x01\x02"  # DP 3, enum
ZCL_TUYA_MOTION_V4 = b"\tL\x01\x00\x05\x69\x01\x00\x01\x01"  # DP 105
ZCL_TUYA_MOTION_V5 = b"\tL\x01\x00\x05\x01\x01\x00\x01\x04"  # DP 1, motion is 0x04
ZCL_TUYA_MOTION_V6 = b"\tL\x01\x00\x05\x01\x04\x00\x01\x02"  # DP 1, enum
ZCL_TUYA_MOTION_V7 = b"\tL\x01\x00\x05\x01\x01\x00\x01\x00"  # DP 1, Inv
ZCL_TUYA_MOTION_V8 = b"\tL\x01\x00\x05\x65\x01\x00\x01\x00"  # DP 101, Inv


zhaquirks.setup()


@pytest.mark.parametrize(
    "model,manuf,occ_msg",
    [
        ("_TZE200_ya4ft0w4", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_ya4ft0w4", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_7hfcudw5", "TS0601", ZCL_TUYA_MOTION_V2),
        ("_TZE200_ppuj1vem", "TS0601", ZCL_TUYA_MOTION_V2),
        ("_TZE200_ar0slwnd", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_mrf6vtua", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_sfiy5tfs", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_sooucan5", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_wukb7rhc", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_qasjif9e", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_ztc6ggyl", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_ztc6ggyl", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_ztqnh5cg", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_sbyx0lm6", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_clrdrnya", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_dtzziy1e", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_iaeejhvf", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_mtoaryre", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_mp902om5", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_pfayrzcw", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE284_4qznlkbu", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_sbyx0lm6", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_muvkrjr5", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_kyhbrfyl", "TS0601", ZCL_TUYA_MOTION),
        ("_TZ6210_duv6fhwt", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_1youk3hj", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_3towulqd", "TS0601", ZCL_TUYA_MOTION_V7),
        ("_TZE200_1ibpyhdc", "TS0601", ZCL_TUYA_MOTION_V7),
        ("_TZE200_bh3n6gk8", "TS0601", ZCL_TUYA_MOTION_V7),
        ("_TZE200_ttcovulf", "TS0601", ZCL_TUYA_MOTION_V7),
        ("_TZE204_sxm7l9xa", "TS0601", ZCL_TUYA_MOTION_V4),
        ("_TZE204_e5m9c5hl", "TS0601", ZCL_TUYA_MOTION_V4),
        ("_TZE204_dapwryy7", "TS0601", ZCL_TUYA_MOTION_V6),
        ("_TZE204_uxllnywp", "TS0601", ZCL_TUYA_MOTION_V5),
        ("_TZE200_gjldowol", "TS0601", ZCL_TUYA_MOTION_V7),
        ("_TZE200_2aaelwxk", "TS0225", ZCL_TUYA_MOTION),
        ("_TZE200_crq3r3la", "CK-BL702-MWS-01(7016)", ZCL_TUYA_MOTION),
        ("HOBEIAN", "CK-BL702-MWS-01(7016)", ZCL_TUYA_MOTION),
        ("_TZE200_2aaelwxk", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE200_kb5noeto", "TS0601", ZCL_TUYA_MOTION),
        ("_TZE204_ex3rcdha", "TS0601", ZCL_TUYA_MOTION_V8),
    ],
)
async def test_tuya_motion_quirk_occ(zigpy_device_from_v2_quirk, model, manuf, occ_msg):
    """Test Tuya Motion Quirks using Occupancy cluster."""
    quirked_device = zigpy_device_from_v2_quirk(model, manuf)
    ep = quirked_device.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    assert ep.occupancy is not None
    assert isinstance(ep.occupancy, OccupancySensing)

    occupancy_listener = ClusterListener(ep.occupancy)

    hdr, data = ep.tuya_manufacturer.deserialize(occ_msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)

    assert status == foundation.Status.SUCCESS

    zcl_occupancy_id = OccupancySensing.AttributeDefs.occupancy.id

    assert len(occupancy_listener.attribute_updates) == 1
    assert occupancy_listener.attribute_updates[0][0] == zcl_occupancy_id
    assert (
        occupancy_listener.attribute_updates[0][1]
        == OccupancySensing.Occupancy.Occupied
    )


@pytest.mark.parametrize(
    "model,manuf,occ_msg",
    [
        ("_TYST11_i5j6ifxj", "5j6ifxj", ZCL_TUYA_MOTION_V3),
        ("_TYST11_7hfcudw5", "hfcudw5", ZCL_TUYA_MOTION_V3),
    ],
)
@pytest.mark.asyncio
async def test_tuya_motion_quirk_ias(zigpy_device_from_v2_quirk, model, manuf, occ_msg):
    """Test Tuya Motion Quirks using IasZone cluster."""
    quirked_device = zigpy_device_from_v2_quirk(model, manuf)
    ep = quirked_device.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    assert ep.ias_zone is not None
    assert isinstance(ep.ias_zone, IasZone)

    # lower reset_s of IasZone cluster
    ep.ias_zone.reset_s = 0

    ias_zone_listener = ClusterListener(ep.ias_zone)

    hdr, data = ep.tuya_manufacturer.deserialize(occ_msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)

    assert status == foundation.Status.SUCCESS

    zcl_zone_status_id = IasZone.AttributeDefs.zone_status.id

    # check that the zone status is set to alarm_1
    assert len(ias_zone_listener.attribute_updates) == 1
    assert ias_zone_listener.attribute_updates[0][0] == zcl_zone_status_id
    assert ias_zone_listener.attribute_updates[0][1] == IasZone.ZoneStatus.Alarm_1

    await asyncio.sleep(0.01)

    # check that the zone status is reset automatically
    assert len(ias_zone_listener.attribute_updates) == 2
    assert ias_zone_listener.attribute_updates[1][0] == zcl_zone_status_id
    assert ias_zone_listener.attribute_updates[1][1] == 0


@pytest.mark.parametrize(
    "model,manuf,illum_msg,exp_value",
    [
        ("_TZE204_1youk3hj", "TS0601", b"\tL\x01\x00\x05\x66\x04\x00\x01\x00", 10),
        ("_TZE204_1youk3hj", "TS0601", b"\tL\x01\x00\x05\x66\x04\x00\x01\x01", 20),
        ("_TZE204_1youk3hj", "TS0601", b"\tL\x01\x00\x05\x66\x04\x00\x01\x02", 50),
        ("_TZE204_1youk3hj", "TS0601", b"\tL\x01\x00\x05\x66\x04\x00\x01\x03", 100),
    ],
)
async def test_tuya_motion_quirk_enum_illum(
    zigpy_device_from_v2_quirk, model, manuf, illum_msg, exp_value
):
    """Test Tuya Motion Quirks using enum illumination."""
    quirked_device = zigpy_device_from_v2_quirk(model, manuf)
    ep = quirked_device.endpoints[1]

    assert ep.illuminance is not None
    assert isinstance(ep.illuminance, IlluminanceMeasurement)

    illum_listener = ClusterListener(ep.illuminance)

    hdr, data = ep.tuya_manufacturer.deserialize(illum_msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)

    assert status == foundation.Status.SUCCESS

    zcl_illum_id = IlluminanceMeasurement.AttributeDefs.measured_value.id

    assert len(illum_listener.attribute_updates) == 1
    assert illum_listener.attribute_updates[0][0] == zcl_illum_id
    assert illum_listener.attribute_updates[0][1] == exp_value


@pytest.mark.parametrize(
    "raw,exp_value",
    [
        (0, 0),
        (9, 0),  # 0.9 lx, below the 1 lx minimum of the ZCL attribute
        (10, 1),  # 1 lx
        (194, 12879),  # 19.4 lx
        (4200, 26233),  # 420 lx
    ],
)
async def test_tuya_motion_quirk_illum_tenths(
    zigpy_device_from_v2_quirk, raw, exp_value
):
    """Test the MTG075-ZB-RL family, which reports illuminance in 0.1 lx."""
    quirked_device = zigpy_device_from_v2_quirk("_TZE204_clrdrnya", "TS0601")
    ep = quirked_device.endpoints[1]

    illum_listener = ClusterListener(ep.illuminance)

    # DP 104, value
    hdr, data = ep.tuya_manufacturer.deserialize(
        b"\tL\x01\x00\x05\x68\x02\x00\x04" + raw.to_bytes(4, "big")
    )
    status = ep.tuya_manufacturer.handle_get_data(data.data)

    assert status == foundation.Status.SUCCESS

    zcl_illum_id = IlluminanceMeasurement.AttributeDefs.measured_value.id

    assert len(illum_listener.attribute_updates) == 1
    assert illum_listener.attribute_updates[0][0] == zcl_illum_id
    assert round(illum_listener.attribute_updates[0][1]) == exp_value


@pytest.mark.asyncio
async def test_hobeian_zg204zl_config_dps(zigpy_device_from_v2_quirk):
    """Test the HOBEIAN ZG-204ZL configuration datapoints.

    Occupancy/battery/illuminance stay on the native clusters, so only the
    sensitivity/fading/interval datapoints are mapped by this quirk.
    """

    quirked = zigpy_device_from_v2_quirk("HOBEIAN", "ZG-204ZL")
    ep = quirked.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    # DP 9 (enum): sensitivity 2 = High, DP 10 (enum): fading time 3 = 120 s
    for msg in (
        b"\tL\x01\x00\x05\x09\x04\x00\x01\x02",
        b"\tL\x01\x00\x05\x0a\x04\x00\x01\x03",
    ):
        hdr, data = ep.tuya_manufacturer.deserialize(msg)
        status = ep.tuya_manufacturer.handle_get_data(data.data)
        assert status == foundation.Status.SUCCESS

    assert ep.tuya_manufacturer.get("presence_sensitivity") == 2
    assert ep.tuya_manufacturer.get("fading_time") == 3


# HOBEIAN ZG-204ZX 24GHz mmWave presence + T/H/lux sensor.
# Frames captured from a live device; DP payloads are Tuya type 0x02 (4-byte value)
# unless noted.
ZCL_ZG204ZX_STATIC_SENS = b"\tL\x01\x00\x05\x02\x02\x00\x04\x00\x00\x00\x08"  # DP 2 = 8
ZCL_ZG204ZX_DISTANCE = b"\tL\x01\x00\x05\x04\x02\x00\x04\x00\x00\x01\xf4"  # DP 4 = 500
ZCL_ZG204ZX_FADING_TIME = (
    b"\tL\x01\x00\x05\x66\x02\x00\x04\x00\x00\x00\x3c"  # DP 102 = 60
)
ZCL_ZG204ZX_ANTI_INTERF = b"\tL\x01\x00\x05\x67\x01\x00\x01\x01"  # DP 103 = True, bool
ZCL_ZG204ZX_LUX_INTERVAL = (
    b"\tL\x01\x00\x05\x6b\x02\x00\x04\x00\x00\x00\x0f"  # DP 107 = 15
)
ZCL_ZG204ZX_INDICATOR = b"\tL\x01\x00\x05\x6c\x01\x00\x01\x00"  # DP 108 = False, bool
ZCL_ZG204ZX_MOTION_SENS = (
    b"\tL\x01\x00\x05\x7b\x02\x00\x04\x00\x00\x00\x05"  # DP 123 = 5
)


@pytest.mark.parametrize(
    "frame,attr_name,expected",
    [
        (ZCL_ZG204ZX_STATIC_SENS, "static_detection_sensitivity", 8),
        (ZCL_ZG204ZX_DISTANCE, "static_detection_distance", 500),
        (ZCL_ZG204ZX_FADING_TIME, "presence_timeout", 60),
        (ZCL_ZG204ZX_ANTI_INTERF, "anti_interference", 1),
        (ZCL_ZG204ZX_LUX_INTERVAL, "illuminance_interval", 15),
        (ZCL_ZG204ZX_INDICATOR, "indicator", 0),
        (ZCL_ZG204ZX_MOTION_SENS, "motion_detection_sensitivity", 5),
    ],
)
@pytest.mark.parametrize("manufacturer", ["_TZE200_w0ap83qu", "HOBEIAN"])
async def test_zg204zx_config_datapoints(
    zigpy_device_from_v2_quirk, manufacturer, frame, attr_name, expected
):
    """Test that ZG-204ZX radar tuning datapoints decode to the right attributes."""
    quirked_device = zigpy_device_from_v2_quirk(manufacturer, "ZG-204ZX")
    ep = quirked_device.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    listener = ClusterListener(ep.tuya_manufacturer)

    hdr, data = ep.tuya_manufacturer.deserialize(frame)
    status = ep.tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    attr_id = getattr(ep.tuya_manufacturer.AttributeDefs, attr_name).id
    updates = [u for u in listener.attribute_updates if u[0] == attr_id]
    assert len(updates) == 1
    assert updates[0][1] == expected


@pytest.mark.parametrize("manufacturer", ["_TZE200_w0ap83qu", "HOBEIAN"])
async def test_zg204zx_does_not_shadow_standard_clusters(
    zigpy_device_from_v2_quirk, manufacturer
):
    """ZG-204ZX exposes real ZCL clusters, so the quirk must not re-map their DPs.

    Unlike the ZG-204ZM, this device reports presence, temperature, humidity,
    illuminance and battery over standard clusters. DPs 1, 101, 106, 110 and 111 are
    therefore deliberately unmapped, and the ZG-204ZM's human_motion_state datapoint
    does not exist on this model at all.
    """
    quirked_device = zigpy_device_from_v2_quirk(manufacturer, "ZG-204ZX")
    ep = quirked_device.endpoints[1]

    # Configuration must run so ZHA enrolls the IAS zone, the only presence source
    # on the HOBEIAN variant.
    entry = DEVICE_REGISTRY.match_entry(quirked_device)
    assert not entry.zha_device_factory.quirk_definition.skip_configuration

    assert "human_motion_state" not in ep.tuya_manufacturer.AttributeDefs

    # The quirk adds no local shadow of the device's real measurement clusters.
    for ep_attribute in ("occupancy", "temperature", "humidity", "illuminance"):
        assert not hasattr(ep, ep_attribute)


@pytest.mark.parametrize("manufacturer", ["_TZE200_w0ap83qu", "HOBEIAN"])
def test_zg204zx_hides_pir_delays(zigpy_device_from_v2_quirk, manufacturer):
    """Test the ZG-204ZX hides the ZCL PIR delays, which the device ignores."""
    quirked_device = zigpy_device_from_v2_quirk(manufacturer, "ZG-204ZX")
    entry = DEVICE_REGISTRY.match_entry(quirked_device)
    rules = entry.zha_device_factory.quirk_definition.disabled_default_entities

    assert {
        (rule.endpoint_id, rule.cluster_id, rule.unique_id_suffix, rule.function)
        for rule in rules
    } == {
        (1, OccupancySensing.cluster_id, "pir_o_to_u_delay", None),
        (1, OccupancySensing.cluster_id, "pir_u_to_o_delay", None),
    }


@pytest.mark.parametrize(
    "attr_name,value,dp_data",
    [
        ("static_detection_distance", 437, b"\x04\x02\x00\x04\x00\x00\x01\xb5"),
        ("presence_timeout", 28800, b"\x66\x02\x00\x04\x00\x00\x70\x80"),
        ("indicator", True, b"\x6c\x01\x00\x01\x01"),
    ],
)
async def test_zg204zx_write(zigpy_device_from_v2_quirk, attr_name, value, dp_data):
    """Test the ZG-204ZX sends its settings as set_data datapoint frames."""
    quirked_device = zigpy_device_from_v2_quirk("HOBEIAN", "ZG-204ZX")
    tuya_cluster = quirked_device.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as request_mock:
        (status,) = await tuya_cluster.write_attributes({attr_name: value})
        await wait_for_zigpy_tasks()

    assert status == [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
    request_mock.assert_called_once()
    assert request_mock.call_args.kwargs["command_id"] == TUYA_SET_DATA
    assert request_mock.call_args.kwargs["data"].endswith(dp_data)
