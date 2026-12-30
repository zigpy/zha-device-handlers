"""Test for Tuya rain sensor."""

from unittest import mock

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import PowerConfiguration
from zigpy.zcl.clusters.security import IasZone

from tests.common import ClusterListener, wait_for_zigpy_tasks
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks import LocalDataCluster
from zhaquirks.tuya.tuya_rain import TuyaRainPowerConfiguration

zhaquirks.setup()


ZCL_TUYA_RAIN_MV_01 = b"\tp\x02\x00\x02i\x02\x00\x04\x00\x00\x00\x20"  # 32mv
ZCL_TUYA_RAIN_MV_02 = b"\tp\x02\x00\x02i\x02\x00\x04\x00\x00\x01\xf4"  # 500mv
ZCL_TUYA_BATTERY_80 = b"\tp\x02\x00\x02\x04\x02\x00\x04\x00\x00\x00\x50"  # 80 %
ZCL_BATTERY_REPORT_78 = b"\x18\x01\x0a\x21\x00\x20\x9c"  # 156 half-percent


@pytest.mark.parametrize(
    "frame,value,rain_detected",
    [(ZCL_TUYA_RAIN_MV_01, 32, False), (ZCL_TUYA_RAIN_MV_02, 500, True)],
)
async def test_rain_sensor_state_report(
    zigpy_device_from_v2_quirk, frame, value, rain_detected
):
    """Test tuya rain sensor standard state reporting."""

    rain_dev = zigpy_device_from_v2_quirk("_TZ3210_tgvtvdoc", "TS0207")
    tuya_cluster = rain_dev.endpoints[1].tuya_manufacturer

    ias_listener = ClusterListener(rain_dev.endpoints[1].ias_zone)
    rain_listener = ClusterListener(tuya_cluster)

    hdr, args = tuya_cluster.deserialize(frame)
    tuya_cluster.handle_message(hdr, args)

    assert len(ias_listener.cluster_commands) == 0
    assert len(ias_listener.attribute_updates) == 1
    assert ias_listener.attribute_updates[0][0] == IasZone.AttributeDefs.zone_status.id
    assert ias_listener.attribute_updates[0][1] == (
        IasZone.ZoneStatus.Alarm_1 if rain_detected else 0
    )

    assert len(rain_listener.cluster_commands) == 1
    assert len(rain_listener.attribute_updates) == 1
    assert rain_listener.attribute_updates[0][0] == 0xEF69
    assert rain_listener.attribute_updates[0][1] == value


async def test_rain_sensor_battery_dp(zigpy_device_from_v2_quirk):
    """Test that the battery cluster is a real cluster that DP 4 still updates."""

    rain_dev = zigpy_device_from_v2_quirk("_TZ3210_tgvtvdoc", "TS0207")
    power = rain_dev.endpoints[1].power
    tuya_cluster = rain_dev.endpoints[1].tuya_manufacturer

    assert isinstance(power, TuyaRainPowerConfiguration)
    assert not isinstance(power, LocalDataCluster)

    power_listener = ClusterListener(power)

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_BATTERY_80)
    tuya_cluster.handle_message(hdr, args)

    assert power_listener.attribute_updates == [
        (PowerConfiguration.AttributeDefs.battery_percentage_remaining.id, 160)
    ]


async def test_rain_sensor_battery_reporting():
    """Test that ZHA sets up battery reporting and shows the reported level."""

    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "tz3210-tgvtvdoc-ts0207-0x00000043.json", DEVICE_REGISTRY
        )
        assert not device.skip_configuration

        power = device.device.endpoints[1].power
        power.bind.reset_mock()
        power.configure_reporting_multiple.reset_mock()

        await device.async_configure()

        assert power.bind.call_count == 1
        reported = {
            attr.name
            for call in power.configure_reporting_multiple.call_args_list
            for attr in call.args[0]
        }
        assert (
            PowerConfiguration.AttributeDefs.battery_percentage_remaining.name
            in reported
        )

        entity = device.get_platform_entity(
            Platform.SENSOR, unique_id="ab:cd:ef:12:9b:93:04:6b-1-1"
        )
        assert entity.native_value == 79  # from the diagnostics

        hdr, args = power.deserialize(ZCL_BATTERY_REPORT_78)
        power.handle_message(hdr, args)

        assert entity.native_value == 78
        assert entity.state.battery_size == "Other"
        assert entity.state.battery_quantity == 1


ZG223Z_RAIN_ON = b"\tp\x02\x00\x02\x01\x04\x00\x01\x01"  # DP 1 enum = 1
ZG223Z_RAIN_OFF = b"\tp\x02\x00\x02\x01\x04\x00\x01\x00"  # DP 1 enum = 0
ZG223Z_LUX_1000 = b"\tp\x02\x00\x02\x66\x02\x00\x04\x00\x00\x03\xe8"  # DP 102 = 1000
ZG223Z_BATTERY_80 = b"\tp\x02\x00\x02\x68\x02\x00\x04\x00\x00\x00\x50"  # DP 104 = 80
ZG223Z_SENSITIVITY_5 = b"\tp\x02\x00\x02\x02\x02\x00\x04\x00\x00\x00\x05"  # DP 2 = 5


@pytest.mark.parametrize(
    "manufacturer,model",
    [
        ("HOBEIAN", "ZG-223Z"),
        ("HYSYIOT", "HS118Z"),
        ("AOYAN", "AY-223Z"),
        ("_TZE200_jsaqgakf", "TS0601"),
        ("_TZD200_gt1gge3x", "TS0601"),
    ],
)
@pytest.mark.parametrize(
    "frame,ep_attribute,attribute,value",
    [
        (ZG223Z_RAIN_ON, "tuya_manufacturer", "rain_detected", True),
        (ZG223Z_RAIN_OFF, "tuya_manufacturer", "rain_detected", False),
        (ZG223Z_LUX_1000, "illuminance", "measured_value", 30001),
        (ZG223Z_BATTERY_80, "power", "battery_percentage_remaining", 160),
        (ZG223Z_SENSITIVITY_5, "tuya_manufacturer", "sensitivity", 5),
    ],
)
async def test_zg223z_state_report(
    zigpy_device_from_v2_quirk,
    manufacturer,
    model,
    frame,
    ep_attribute,
    attribute,
    value,
):
    """Test HOBEIAN ZG-223Z rain sensor datapoints."""

    dev = zigpy_device_from_v2_quirk(manufacturer, model)
    tuya_cluster = dev.endpoints[1].tuya_manufacturer
    target = getattr(dev.endpoints[1], ep_attribute)

    hdr, args = tuya_cluster.deserialize(frame)
    tuya_cluster.handle_message(hdr, args)

    assert target.get(attribute) == value


@pytest.mark.parametrize(
    "attribute,value,dp_bytes",
    [
        ("sensitivity", 7, b"\x02\x02\x00\x04\x00\x00\x00\x07"),
        ("illuminance_interval", 30, b"\x65\x02\x00\x04\x00\x00\x00\x1e"),
    ],
)
async def test_zg223z_write_settings(
    zigpy_device_from_v2_quirk, attribute, value, dp_bytes
):
    """Test that ZG-223Z settings are sent as Tuya value datapoints."""

    dev = zigpy_device_from_v2_quirk("HOBEIAN", "ZG-223Z")
    tuya_cluster = dev.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as request_mock:
        (status,) = await tuya_cluster.write_attributes({attribute: value})
        await wait_for_zigpy_tasks()

    assert status == [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
    assert request_mock.call_count == 1
    assert request_mock.call_args.kwargs["cluster"] == 0xEF00
    assert request_mock.call_args.kwargs["data"].endswith(dp_bytes)


def test_zg223z_removes_ias_zone(zigpy_device_from_v2_quirk):
    """Test the IAS Zone, which duplicates DP 1, is removed."""

    dev = zigpy_device_from_v2_quirk(
        "HOBEIAN",
        "ZG-223Z",
        cluster_ids={1: {IasZone.cluster_id: ClusterType.Server}},
    )
    assert IasZone.cluster_id not in dev.endpoints[1].in_clusters
