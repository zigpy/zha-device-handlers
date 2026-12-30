"""Tests for the SONOFF MINI-ZB2GS and MINI-ZB2GS-L devices."""

from unittest import mock

import pytest
from zigpy.zcl import ClusterType

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.sonoff.mini_zb2gs import (
    RELAY_DETACH_ATTR_ID,
    RelaySperaKeyAction,
    SonoffCluster,
)

zhaquirks.setup()

DEVICE_CLUSTERS = {
    1: {SonoffCluster.cluster_id: ClusterType.Server},
    2: {SonoffCluster.cluster_id: ClusterType.Server},
}


@pytest.mark.parametrize(
    ("key_action", "expected_command"),
    [
        (RelaySperaKeyAction.Single_click, "Single_click"),
        (RelaySperaKeyAction.Double_click, "Double_click"),
        (RelaySperaKeyAction.Long_press, "Long_press"),
        (RelaySperaKeyAction.Follow_on, "Follow_on"),
        (RelaySperaKeyAction.Follow_off, "Follow_off"),
    ],
    ids=["single", "double", "long", "follow_on", "follow_off"],
)
@pytest.mark.parametrize("endpoint_id", [1, 2])
def test_zb2gs_key_action_events(
    zigpy_device_from_v2_quirk, endpoint_id, key_action, expected_command
):
    """Every key action is converted into a matching ZHA event."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "MINI-ZB2GS-L", cluster_ids=DEVICE_CLUSTERS
    )

    cluster = device.endpoints[endpoint_id].in_clusters[SonoffCluster.cluster_id]
    event_listener = mock.MagicMock()
    cluster.add_listener(event_listener)
    attribute_listener = ClusterListener(cluster)

    cluster.update_attribute(RELAY_DETACH_ATTR_ID, key_action)

    assert attribute_listener.attribute_updates == [(RELAY_DETACH_ATTR_ID, key_action)]
    assert cluster.get(RELAY_DETACH_ATTR_ID) is key_action
    event_listener.zha_send_event.assert_called_once_with(expected_command, {})


def test_zb2gs_unknown_key_action_value(zigpy_device_from_v2_quirk):
    """Unknown key action values fall back to the enum's undefined member."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "MINI-ZB2GS-L", cluster_ids=DEVICE_CLUSTERS
    )

    cluster = device.endpoints[1].in_clusters[SonoffCluster.cluster_id]
    event_listener = mock.MagicMock()
    cluster.add_listener(event_listener)

    cluster.update_attribute(RELAY_DETACH_ATTR_ID, 0x99)

    event_listener.zha_send_event.assert_called_once_with("undefined_0x99", {})


def test_zb2gs_cleared_key_action_does_not_emit_event(zigpy_device_from_v2_quirk):
    """Clearing the cached key action is not an action."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "MINI-ZB2GS-L", cluster_ids=DEVICE_CLUSTERS
    )

    cluster = device.endpoints[1].in_clusters[SonoffCluster.cluster_id]
    cluster.update_attribute(RELAY_DETACH_ATTR_ID, RelaySperaKeyAction.Double_click)
    event_listener = mock.MagicMock()
    cluster.add_listener(event_listener)

    cluster.update_attribute(RELAY_DETACH_ATTR_ID, None)

    assert cluster.get(RELAY_DETACH_ATTR_ID) is None
    assert event_listener.zha_send_event.call_count == 0


def test_zb2gs_other_attribute_update_does_not_emit_event(
    zigpy_device_from_v2_quirk,
):
    """Only the detached relay attribute is forwarded as a ZHA event."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "MINI-ZB2GS-L", cluster_ids=DEVICE_CLUSTERS
    )

    cluster = device.endpoints[1].in_clusters[SonoffCluster.cluster_id]
    event_listener = mock.MagicMock()
    cluster.add_listener(event_listener)

    cluster.update_attribute(
        SonoffCluster.AttributeDefs.network_led.id,
        SonoffCluster.AttributeDefs.network_led.type.true,
    )

    assert event_listener.zha_send_event.call_count == 0
