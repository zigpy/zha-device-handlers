"""Tests for the Tuya TS0001 water/gas valve controllers."""

from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY, TUYA_PLUG_ONOFF
from zigpy.profiles import zha
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Groups, Identify, OnOff, Ota, Scenes, Time
from zigpy.zcl.clusters.greenpower import GreenPowerProxy

from zhaquirks.builder.metadata import ExposesFeatureMetadata
import zhaquirks.tuya
from zhaquirks.tuya import (
    TUYA_CLUSTER_E000_ID,
    TUYA_CLUSTER_E001_ID,
    BaseEnchantedDevice,
    TuyaZBOnOffAttributeCluster,
)
import zhaquirks.tuya.ts0001_valve

zhaquirks.setup()

# Signature of a _TZ3000_cmcjbqup valve controller (device diagnostics):
# endpoint 1 reports the On/Off Light device type (0x0100).
EP1_CLUSTERS = {
    Identify.cluster_id: ClusterType.Server,
    Groups.cluster_id: ClusterType.Server,
    Scenes.cluster_id: ClusterType.Server,
    OnOff.cluster_id: ClusterType.Server,
    TUYA_CLUSTER_E000_ID: ClusterType.Server,
    TUYA_CLUSTER_E001_ID: ClusterType.Server,
    Time.cluster_id: ClusterType.Client,
    Ota.cluster_id: ClusterType.Client,
}


@pytest.mark.parametrize(
    "manufacturer",
    [
        "_TZ3000_cmcjbqup",
        "_TZ3000_o4cjetlm",
        "_TZ3000_iedbgyxt",
        "_TZ3000_h3noz0a5",
        "_TYZB01_4tlksk8a",
        "_TZ3000_5ucujjts",
        "_TZ3000_h8ngtlxy",
        "_TZ3000_w0ypwa1f",
        "_TZ3000_wpueorev",
    ],
)
async def test_ts0001_valve(zigpy_device_from_v2_quirk, manufacturer):
    """Test the valve is an On/Off Output with the Tuya plug features + spell."""
    device = zigpy_device_from_v2_quirk(
        manufacturer,
        "TS0001",
        cluster_ids={
            1: EP1_CLUSTERS,
            242: {GreenPowerProxy.cluster_id: ClusterType.Client},
        },
    )

    entry = DEVICE_REGISTRY.match_entry(device)
    assert entry is not None
    assert entry.source.file.endswith("ts0001_valve.py")
    assert ExposesFeatureMetadata(feature=TUYA_PLUG_ONOFF) in (
        entry.zha_device_factory.quirk_definition.exposes_features
    )

    # ZHA creates a switch, not a light, for an On/Off Output endpoint.
    assert device.endpoints[1].device_type == zha.DeviceType.ON_OFF_OUTPUT
    assert isinstance(device.endpoints[1].on_off, TuyaZBOnOffAttributeCluster)
    assert isinstance(device, BaseEnchantedDevice)

    with mock.patch(
        "zigpy.zcl.Cluster.request",
        mock.AsyncMock(return_value=(foundation.Status.SUCCESS, "done")),
    ) as request_mock:
        await device.apply_custom_configuration()

    read_calls = [
        c
        for c in request_mock.call_args_list
        if c.args[1] == foundation.GeneralCommand.Read_Attributes
    ]
    assert read_calls, "attribute read spell was not cast"
    assert read_calls[0].args[3] == [4, 0, 1, 5, 7, 65534]
