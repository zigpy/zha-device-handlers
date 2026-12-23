"""Tests for Heiman custom quirks."""

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import DeviceTemperature
from zigpy.zcl.clusters.security import IasZone

import zhaquirks.heiman.hs1rm_e
from zhaquirks.heiman.s2_e_edge import CustomHeimanCluster

zhaquirks.setup()

CURRENT_TEMP_ID = DeviceTemperature.AttributeDefs.current_temperature.id
MIN_TEMP_ID = DeviceTemperature.AttributeDefs.min_temp_experienced.id


def test_heiman_hs1rm_e_temperature_scaling(zigpy_device_from_v2_quirk):
    """Test that the Heiman HS1RM-E scales raw device temperatures by 100."""
    device = zigpy_device_from_v2_quirk("HEIMAN", "RelayModule-EF-3.0")
    device_temp_cluster = device.endpoints[1].device_temperature

    # current_temperature is scaled *100 to centidegrees for ZHA's /100 divisor
    device_temp_cluster.update_attribute(CURRENT_TEMP_ID, 25)
    assert device_temp_cluster.get(CURRENT_TEMP_ID) == 2500

    # other attributes pass through unchanged
    device_temp_cluster.update_attribute(MIN_TEMP_ID, 25)
    assert device_temp_cluster.get(MIN_TEMP_ID) == 25

    # a None current_temperature must not raise (no multiplication)
    device_temp_cluster.update_attribute(CURRENT_TEMP_ID, None)
    assert device_temp_cluster.get(CURRENT_TEMP_ID) is None


@pytest.mark.parametrize("model", ["S2-E", "S2-E Edge"])
def test_heiman_s2_e_edge(zigpy_device_from_v2_quirk, model):
    """Both Edge models expose temperature offset, shielding duration and tamper status."""
    device = zigpy_device_from_v2_quirk(
        "Heiman",
        model,
        cluster_ids={
            1: {
                IasZone.cluster_id: ClusterType.Server,
                CustomHeimanCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    cluster = device.endpoints[1].in_clusters[CustomHeimanCluster.cluster_id]
    assert isinstance(cluster, CustomHeimanCluster)
    entry = DEVICE_REGISTRY.match_entry(device)
    entities = {
        meta.resolved_unique_id_suffix: meta
        for meta in entry.zha_device_factory.quirk_definition.entity_metadata
    }
    offset = entities["temperature_offset"]
    assert (offset.min, offset.max, offset.step) == (-15, 15, 0.1)
    assert offset.multiplier == 0.01
    assert (
        cluster.attributes_by_name[offset.attribute_name].type(-120).serialize()
        == b"\x88\xff"
    )
    duration = entities["shielding_sensor_detection"]
    assert (duration.min, duration.max, duration.step) == (0, 20, 1)
    tamper = entities["tamper"].attribute_converter
    assert tamper(IasZone.ZoneStatus.Alarm_1) is False
    assert tamper(IasZone.ZoneStatus.Tamper) is True
    assert tamper(IasZone.ZoneStatus.Alarm_1 | IasZone.ZoneStatus.Tamper) is True
    assert tamper(0) is False
