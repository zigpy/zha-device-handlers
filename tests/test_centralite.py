"""Tests for Centralite quirks."""

from unittest import mock

import pytest
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.hvac import Fan, Thermostat

import zhaquirks
from zhaquirks.centralite import CENTRALITE
from zhaquirks.centralite.cl_3157100 import CentraliteFanCluster

zhaquirks.setup()


@pytest.mark.parametrize(
    ("manufacturer", "model"),
    [
        (CENTRALITE, "3157100"),
        ("Centralite", "3157100"),
        (CENTRALITE, "3157100-E"),
        ("Centralite", "3157100-E"),
    ],
)
async def test_3157100_fan_mode_sequence(
    zigpy_device_from_v2_quirk, manufacturer, model
):
    """Test the 3157100 only offers the On and Auto fan modes it supports."""
    device = zigpy_device_from_v2_quirk(
        manufacturer,
        model,
        cluster_ids={
            1: {
                Thermostat.cluster_id: ClusterType.Server,
                Fan.cluster_id: ClusterType.Server,
            }
        },
    )
    fan_cluster = device.endpoints[1].fan
    assert isinstance(fan_cluster, CentraliteFanCluster)

    # The thermostat reports the ZCL default sequence, which it doesn't support
    fan_cluster.update_attribute(
        Fan.AttributeDefs.fan_mode_sequence.id, Fan.FanModeSequence.Low_Med_High_Auto
    )
    assert (
        fan_cluster.get(Fan.AttributeDefs.fan_mode_sequence.name)
        == Fan.FanModeSequence.On_Auto
    )

    with mock.patch.object(fan_cluster, "request", mock.AsyncMock()) as request:
        success, failure = await fan_cluster.read_attributes(
            [Fan.AttributeDefs.fan_mode_sequence.name]
        )
    assert success == {
        Fan.AttributeDefs.fan_mode_sequence.name: Fan.FanModeSequence.On_Auto
    }
    assert not failure
    request.assert_not_called()
