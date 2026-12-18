"""Tests for Wenzhi quirks."""

from unittest import mock

import pytest
from zha.application import Platform, discovery  # noqa: F401
from zha.application.platforms.sensor import Illuminance
from zha.zigbee.device import ZigbeeDevice
from zigpy.profiles import zgp, zha
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import GreenPowerProxy, Groups, Ota, Scenes, Time
from zigpy.zcl.clusters.security import IasZone

from tests.common import wait_for_zigpy_tasks
import zhaquirks.wenzhi.mtd085_motion

zhaquirks.setup()


@pytest.fixture(params=["_TZ321C_fkzihax8", "_TZ321C_4slreunp"])
def radar(request, zigpy_device_from_v2_quirk):
    """Create either radar variant with its advertised clusters."""
    device = zigpy_device_from_v2_quirk(
        request.param,
        "TS0225",
        cluster_ids={
            1: {
                Groups.cluster_id: ClusterType.Server,
                Scenes.cluster_id: ClusterType.Server,
                IasZone.cluster_id: ClusterType.Server,
                Time.cluster_id: ClusterType.Client,
                Ota.cluster_id: ClusterType.Client,
            },
            242: {GreenPowerProxy.cluster_id: ClusterType.Client},
        },
    )
    device.endpoints[1].profile_id = zha.PROFILE_ID
    device.endpoints[1].device_type = zha.DeviceType.IAS_ZONE
    device.endpoints[242].profile_id = zgp.PROFILE_ID
    device.endpoints[242].device_type = zgp.DeviceType.PROXY_BASIC
    return device


async def test_mtd085_radar_datapoints(radar):
    """Convert live radar reports, prioritize them over defaults, and write settings."""
    endpoint = radar.endpoints[1]
    gateway = mock.Mock()
    gateway.config.config.device_overrides = {}
    device = ZigbeeDevice.new(radar, gateway)
    entities = list(device.discover_entities())
    selects = {
        e.unique_id.removeprefix(f"{radar.ieee}-1-"): e
        for e in entities
        if e.PLATFORM == Platform.SELECT
    }
    numbers = {
        e.unique_id.removeprefix(f"{radar.ieee}-1-"): e
        for e in entities
        if e.PLATFORM == Platform.NUMBER
    }

    with mock.patch.object(endpoint, "request") as request:
        assert {name: entity.current_option for name, entity in selects.items()} == {
            "debug_mode": "Off",
            "scene_preset": "Factory default",
            "presence_mode": "Normal",
            "status_led": "Off",
            "distance_report_mode": "Normal",
        }
        request.assert_not_awaited()

        # Tuya active status report with enum, distance, timing, and illuminance DPs.
        cluster = endpoint.tuya_manufacturer
        header, args = cluster.deserialize(
            bytes.fromhex(
                "19 01 06 00 01"
                " 6b 02 00 04 00 00 01 7c"  # 38 lx
                " 6c 04 00 01 01"  # Debug on
                " 6d 02 00 04 00 00 00 c8"  # Debug distance 2 m
                " 6e 02 00 04 00 00 00 0f"  # Countdown 15 s
                " 6f 04 00 01 00"  # Custom profile, enum value zero
                " 70 04 00 01 01"  # Force occupied
                " 72 04 00 01 01"  # LED on
                " 75 02 00 04 00 00 02 bc"  # Detection range 7 m
                " 77 02 00 04 00 00 00 ea"  # Target distance 2.34 m
                " 78 04 00 01 01"  # Report when occupied
            )
        )
        cluster.handle_message(header, args)
        await wait_for_zigpy_tasks()

        assert {name: entity.current_option for name, entity in selects.items()} == {
            "debug_mode": "On",
            "scene_preset": "Custom",
            "presence_mode": "Occupied",
            "status_led": "On",
            "distance_report_mode": "Occupancy detection",
        }
        sensors = {
            e.unique_id.removeprefix(f"{radar.ieee}-1-"): e.native_value
            for e in entities
            if e.PLATFORM == Platform.SENSOR
        }
        assert sensors["target_distance"] == pytest.approx(2.34)
        assert sensors["debug_distance"] == pytest.approx(2)
        assert sensors["debug_countdown"] == 15
        illuminance = next(e for e in entities if isinstance(e, Illuminance))
        assert illuminance.native_value == 38

        # A nonzero report below 1 lx maps to the ZCL too-low value.
        header, args = cluster.deserialize(
            bytes.fromhex("19 02 06 00 02 6b 02 00 04 00 00 00 09")
        )
        cluster.handle_message(header, args)
        await wait_for_zigpy_tasks()
        assert illuminance.native_value == 0

        assert numbers["detection_range"].native_value == pytest.approx(7)
        request.assert_not_awaited()

        await selects["status_led"].async_select_option("Off")
        await numbers["detection_range"].async_set_native_value(2.3)
        await wait_for_zigpy_tasks()

    frames = [call.kwargs["data"] for call in request.await_args_list]
    assert [frame[2] for frame in frames] == [0x04, 0x04]
    assert [frame[5:] for frame in frames] == [
        bytes.fromhex("72 04 00 01 00"),
        bytes.fromhex("75 02 00 04 00 00 00 e6"),
    ]
