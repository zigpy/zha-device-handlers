"""Tests for the Tuya TS0011 switch module with switch options."""

from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import Groups, Identify, OnOff, Ota, Scenes, Time

from zhaquirks.tuya import (
    TUYA_CLUSTER_E000_ID,
    TUYA_CLUSTER_E001_ID,
    BaseEnchantedDevice,
    TuyaZBExternalSwitchTypeCluster,
    TuyaZBOnOffAttributeCluster,
)
import zhaquirks.tuya.ts0011_switch_options

zhaquirks.setup()

EP1_CLUSTERS = {
    1: {
        Identify.cluster_id: ClusterType.Server,
        Groups.cluster_id: ClusterType.Server,
        Scenes.cluster_id: ClusterType.Server,
        OnOff.cluster_id: ClusterType.Server,
        TUYA_CLUSTER_E000_ID: ClusterType.Server,
        TUYA_CLUSTER_E001_ID: ClusterType.Server,
        Time.cluster_id: ClusterType.Client,
        Ota.cluster_id: ClusterType.Client,
    },
}


async def test_ts0011_switch_options(zigpy_device_from_v2_quirk):
    """Test the v2 quirk matches the module and exposes both options."""
    device = zigpy_device_from_v2_quirk(
        "_TZ3000_ji4araar", "TS0011", cluster_ids=EP1_CLUSTERS
    )

    entry = DEVICE_REGISTRY.match_entry(device)
    assert entry is not None
    assert entry.source.file.endswith("ts0011_switch_options.py")

    metadata = entry.zha_device_factory.quirk_definition.entity_metadata
    assert {item.translation_key for item in metadata} == {
        "power_on_state",
        "external_switch_type",
    }

    on_off = device.endpoints[1].on_off
    switch_type = device.endpoints[1].tuya_external_switch_type
    assert isinstance(on_off, TuyaZBOnOffAttributeCluster)
    assert isinstance(switch_type, TuyaZBExternalSwitchTypeCluster)
    assert isinstance(device, BaseEnchantedDevice)

    # the device answers MAC_PAN_ACCESS_DENIED when these are written with a
    # manufacturer code, so both attributes must go out as plain ZCL writes
    assert (
        on_off._get_effective_manufacturer_code(
            TuyaZBOnOffAttributeCluster.AttributeDefs.power_on_state
        )
        is None
    )
    assert (
        switch_type._get_effective_manufacturer_code(
            TuyaZBExternalSwitchTypeCluster.AttributeDefs.external_switch_type
        )
        is None
    )
