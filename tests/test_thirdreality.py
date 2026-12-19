"""Tests for Third Reality quirks."""

from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import MultistateInput
from zigpy.zcl.clusters.measurement import RelativeHumidity, SoilMoisture
from zigpy.zcl.clusters.security import IasZone

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.builder.metadata import NumberMetadata
from zhaquirks.thirdreality.button import MultistateInputCluster
import zhaquirks.thirdreality.night_light
from zhaquirks.thirdreality.soil_moisture_sensor import has_soil_moisture_cluster
import zhaquirks.thirdreality.three_button

zhaquirks.setup()


@pytest.mark.parametrize("quirk", (zhaquirks.thirdreality.night_light.Nightlight,))
async def test_third_reality_nightlight(zigpy_device_from_quirk, quirk):
    """Test Third Reality night light forwarding motion attribute to IasZone cluster."""

    device = zigpy_device_from_quirk(quirk)

    ias_zone_cluster = device.endpoints[1].ias_zone
    ias_zone_listener = ClusterListener(ias_zone_cluster)

    ias_zone_status_id = IasZone.AttributeDefs.zone_status.id

    third_reality_cluster = device.endpoints[1].in_clusters[0xFC00]

    # 0x0002 is also used on manufacturer specific cluster for motion events
    third_reality_cluster.update_attribute(0x0002, IasZone.ZoneStatus.Alarm_1)

    assert len(ias_zone_listener.attribute_updates) == 1
    assert ias_zone_listener.attribute_updates[0][0] == ias_zone_status_id
    assert ias_zone_listener.attribute_updates[0][1] == IasZone.ZoneStatus.Alarm_1

    # turn off motion alarm
    third_reality_cluster.update_attribute(0x0002, 0)

    assert len(ias_zone_listener.attribute_updates) == 2
    assert ias_zone_listener.attribute_updates[1][0] == ias_zone_status_id
    assert ias_zone_listener.attribute_updates[1][1] == 0


@pytest.mark.parametrize(
    ("attr_value", "expected_action"),
    [
        (1, "single"),  # 1 corresponds to single click
        (2, "double"),  # 2 corresponds to double click
        (0, "hold"),  # 0 corresponds to hold
        (255, "release"),  # 255 corresponds to release
    ],
)
@pytest.mark.parametrize(
    ("manufacturer", "model"),
    [("Third Reality, Inc", "3RSB22BZ")],
)
async def test_third_reality_button_v2(
    zigpy_device_from_v2_quirk, manufacturer, model, attr_value, expected_action
):
    """Test Third Reality button event conversion and triggering functionality."""
    device = zigpy_device_from_v2_quirk(manufacturer, model)
    multistate_cluster = device.endpoints[1].in_clusters[
        MultistateInputCluster.cluster_id
    ]

    # Create mock listener and register it with the cluster
    listener = mock.MagicMock()
    multistate_cluster.add_listener(listener)

    multistate_cluster.update_attribute(
        0x0055, attr_value
    )  # 1 corresponds to single click
    assert listener.zha_send_event.call_count == 1
    assert listener.zha_send_event.call_args_list[0] == mock.call(
        expected_action, {"value": attr_value}
    )


@pytest.mark.parametrize(
    ("endpoint_id", "attr_value", "expected_action"),
    [
        (1, 1, "single"),
        (2, 2, "double"),
        (3, 0, "hold"),
    ],
)
async def test_third_reality_three_button_v2_events(
    zigpy_device_from_v2_quirk, endpoint_id, attr_value, expected_action
):
    """Test Third Reality three-button event conversion on all button endpoints."""
    device = zigpy_device_from_v2_quirk(
        "Third Reality, Inc",
        "3RSB01085Z",
        cluster_ids={
            1: {MultistateInput.cluster_id: ClusterType.Server},
            2: {MultistateInput.cluster_id: ClusterType.Server},
            3: {MultistateInput.cluster_id: ClusterType.Server},
        },
    )
    multistate_cluster = device.endpoints[endpoint_id].in_clusters[
        MultistateInput.cluster_id
    ]

    listener = mock.MagicMock()
    multistate_cluster.add_listener(listener)

    multistate_cluster.update_attribute(0x0055, attr_value)
    assert listener.zha_send_event.call_count == 1
    assert listener.zha_send_event.call_args_list[0] == mock.call(
        expected_action, {"value": attr_value}
    )


async def test_third_reality_three_button_v2_ignores_unknown_press_type(
    zigpy_device_from_v2_quirk,
):
    """Test unsupported button press values do not emit events."""
    device = zigpy_device_from_v2_quirk(
        "Third Reality, Inc",
        "3RSB01085Z",
        cluster_ids={
            1: {MultistateInput.cluster_id: ClusterType.Server},
            2: {MultistateInput.cluster_id: ClusterType.Server},
            3: {MultistateInput.cluster_id: ClusterType.Server},
        },
    )
    multistate_cluster = device.endpoints[1].in_clusters[MultistateInput.cluster_id]

    listener = mock.MagicMock()
    multistate_cluster.add_listener(listener)

    multistate_cluster.update_attribute(0x0055, 42)
    assert listener.zha_send_event.call_count == 0


@pytest.mark.parametrize("model", ["3RSM0147Z", "3RSM0347Z"])
@pytest.mark.parametrize("has_soil_moisture", [False, True])
def test_third_reality_soil_moisture_duplicate_filter(
    zigpy_device_from_v2_quirk, model, has_soil_moisture
):
    """Test the humidity entity only counts as a duplicate next to SoilMoisture."""
    clusters = {RelativeHumidity.cluster_id: ClusterType.Server}
    if has_soil_moisture:
        clusters[SoilMoisture.cluster_id] = ClusterType.Server

    device = zigpy_device_from_v2_quirk(
        "Third Reality, Inc", model, cluster_ids={1: clusters}
    )
    entity = mock.Mock(
        cluster=device.endpoints[1].in_clusters[RelativeHumidity.cluster_id]
    )

    assert has_soil_moisture_cluster(entity) is has_soil_moisture


@pytest.mark.parametrize(
    "model", ["3RTHS24BZ", "3RTHS0224Z", "3RTHS0324Z", "3RSM0147Z", "3RSM0347Z"]
)
def test_third_reality_offset_range_fits_attribute(zigpy_device_from_v2_quirk, model):
    """Test every value the offset numbers allow can be written to the device."""
    device = zigpy_device_from_v2_quirk(
        "Third Reality, Inc", model, cluster_ids={1: {0xFF01: ClusterType.Server}}
    )
    entry = DEVICE_REGISTRY.match_entry(device)
    numbers = [
        metadata
        for metadata in entry.zha_device_factory.quirk_definition.entity_metadata
        if isinstance(metadata, NumberMetadata)
    ]
    assert len(numbers) == 2

    for metadata in numbers:
        cluster = device.endpoints[metadata.endpoint_id].in_clusters[
            metadata.cluster_id
        ]
        attr_type = cluster.find_attribute(metadata.attribute_name).type
        assert metadata.multiplier is not None
        assert metadata.min is not None
        assert metadata.max is not None
        for value in (metadata.min, metadata.max):
            # ZHA's number entity writes round(value / multiplier)
            raw = round(value / metadata.multiplier)
            assert attr_type.min_value <= raw <= attr_type.max_value
