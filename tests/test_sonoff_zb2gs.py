"""Tests for the SONOFF MINI-ZB2GS and MINI-ZB2GS-L devices."""

from datetime import date
from pathlib import Path
from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY, QuirkRegistryEntry
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import OnOff as OnOffCluster

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.const import CLUSTER_ID, COMMAND, ENDPOINT_ID
from zhaquirks.sonoff.mini_zb2gs import (
    QUIRK_METADATA,
    RELAY_DETACH_ATTR_ID,
    ZB2GS_L_TRIGGER_MIN_FW_VERSION,
    ZB2GS_TRIGGER_MIN_FW_VERSION,
    OnOff,
    RelaySperaKeyAction,
    SonoffCluster,
)

zhaquirks.setup()

# first firmware version exposing the switch action triggers, per model
MODEL_TRIGGER_MIN_FW_VERSION = {
    "MINI-ZB2GS-L": ZB2GS_L_TRIGGER_MIN_FW_VERSION,
    "MINI-ZB2GS": ZB2GS_TRIGGER_MIN_FW_VERSION,
}
MODELS = list(MODEL_TRIGGER_MIN_FW_VERSION)

# the quirks replace the sonoff cluster on both endpoints and every OnOff instance
DEVICE_CLUSTERS = {
    1: {
        OnOffCluster.cluster_id: ClusterType.Server,
        SonoffCluster.cluster_id: ClusterType.Server,
    },
    2: {
        OnOffCluster.cluster_id: ClusterType.Server,
        SonoffCluster.cluster_id: ClusterType.Server,
    },
}

SWITCH_ACTIONS = {
    "Single Click": RelaySperaKeyAction.Single_click,
    "Double Click": RelaySperaKeyAction.Double_click,
    "Long Press": RelaySperaKeyAction.Long_press,
    "Follow On": RelaySperaKeyAction.Follow_on,
    "Follow Off": RelaySperaKeyAction.Follow_off,
}


def expected_triggers():
    """Return the device automation triggers both models are expected to expose."""
    return {
        (f"External Switch {endpoint_id} action", action): {
            CLUSTER_ID: SonoffCluster.cluster_id,
            ENDPOINT_ID: endpoint_id,
            COMMAND: key_action.name,
        }
        for endpoint_id in (1, 2)
        for action, key_action in SWITCH_ACTIONS.items()
    }


def expected_single_click_triggers():
    """Return the single click triggers exposed on every firmware version."""
    return {
        trigger: trigger_data
        for trigger, trigger_data in expected_triggers().items()
        if trigger[1] == "Single Click"
    }


@pytest.mark.parametrize("model", MODELS)
def test_zb2gs_cluster_replacement(zigpy_device_from_v2_quirk, model):
    """The custom clusters are installed on both endpoints of both models."""
    device = zigpy_device_from_v2_quirk("SONOFF", model, cluster_ids=DEVICE_CLUSTERS)

    for endpoint_id in (1, 2):
        endpoint = device.endpoints[endpoint_id]
        assert isinstance(endpoint.in_clusters[SonoffCluster.cluster_id], SonoffCluster)
        assert isinstance(endpoint.on_off, OnOff)


@pytest.mark.parametrize("model", MODELS)
def test_zb2gs_device_automation_triggers(zigpy_device_from_v2_quirk, model):
    """All switch action triggers are exposed from the model's firmware threshold."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids=DEVICE_CLUSTERS,
        firmware_version=MODEL_TRIGGER_MIN_FW_VERSION[model],
    )

    assert device.device_automation_triggers == expected_triggers()


@pytest.mark.parametrize("model", MODELS)
def test_zb2gs_triggers_hidden_below_firmware_threshold(
    zigpy_device_from_v2_quirk, model
):
    """Only single click triggers are exposed below the model's firmware threshold."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids=DEVICE_CLUSTERS,
        firmware_version=MODEL_TRIGGER_MIN_FW_VERSION[model] - 1,
    )

    assert (
        getattr(device, "device_automation_triggers", {})
        == expected_single_click_triggers()
    )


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

    assert attribute_listener.attribute_updates == [
        (RELAY_DETACH_ATTR_ID, expected_command)
    ]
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


@pytest.mark.parametrize("endpoint_id", [1, 2])
async def test_zb2gs_toggle_maps_to_single_click(
    zigpy_device_from_v2_quirk, endpoint_id
):
    """A toggle command from the gateway is reported as a single click event."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "MINI-ZB2GS-L", cluster_ids=DEVICE_CLUSTERS
    )

    on_off_cluster = device.endpoints[endpoint_id].on_off
    sonoff_cluster = device.endpoints[endpoint_id].in_clusters[SonoffCluster.cluster_id]
    event_listener = mock.MagicMock()
    sonoff_cluster.add_listener(event_listener)

    hdr = foundation.ZCLHeader.cluster(
        tsn=1, command_id=OnOffCluster.ServerCommandDefs.toggle.id
    )
    on_off_cluster.handle_cluster_request(hdr, [])

    assert sonoff_cluster.get(RELAY_DETACH_ATTR_ID) == "Single_click"
    event_listener.zha_send_event.assert_called_once_with("Single_click", {})


@pytest.mark.parametrize(
    "command_id",
    [OnOffCluster.ServerCommandDefs.off.id, OnOffCluster.ServerCommandDefs.on.id],
    ids=["off", "on"],
)
async def test_zb2gs_non_toggle_command_does_not_emit_event(
    zigpy_device_from_v2_quirk, command_id
):
    """Commands other than toggle do not create key action events."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "MINI-ZB2GS-L", cluster_ids=DEVICE_CLUSTERS
    )

    on_off_cluster = device.endpoints[1].on_off
    sonoff_cluster = device.endpoints[1].in_clusters[SonoffCluster.cluster_id]
    event_listener = mock.MagicMock()
    sonoff_cluster.add_listener(event_listener)

    hdr = foundation.ZCLHeader.cluster(tsn=1, command_id=command_id)
    on_off_cluster.handle_cluster_request(hdr, [])

    assert event_listener.zha_send_event.call_count == 0


def _zb2gs_entries() -> dict[tuple[str, int | None], QuirkRegistryEntry]:
    """Map (model, firmware_version_min) to the registered quirk entry."""
    return {
        (model_info.model, entry.device_match.firmware_version_min): entry
        for entry in DEVICE_REGISTRY
        if Path(entry.source.file).stem == "mini_zb2gs"
        for model_info in entry.device_match.applies_to
    }


def test_zb2gs_quirk_metadata():
    """The quirk metadata is complete."""
    assert set(QUIRK_METADATA) == {
        "name",
        "model",
        "version",
        "update_date",
        "author",
        "manufacturer",
        "description",
    }
    assert QUIRK_METADATA["manufacturer"] == "SONOFF"
    assert "MINI-ZB2GS" in QUIRK_METADATA["model"]
    assert "MINI-ZB2GS-L" in QUIRK_METADATA["model"]
    assert QUIRK_METADATA["name"]
    assert QUIRK_METADATA["version"]
    assert QUIRK_METADATA["description"]
    assert date.fromisoformat(QUIRK_METADATA["update_date"])


def test_zb2gs_firmware_tiers():
    """Each model has one quirk on each side of its firmware threshold."""
    entries = _zb2gs_entries()
    assert len(entries) == len(MODELS) * 2

    for model, min_version in MODEL_TRIGGER_MIN_FW_VERSION.items():
        old_entry = entries[(model, None)]
        old_definition = old_entry.zha_device_factory.quirk_definition
        assert old_entry.device_match.firmware_version_max == min_version
        assert old_entry.device_match.firmware_version_allow_missing is True
        assert set(old_definition.device_automation_triggers) == set(
            expected_single_click_triggers()
        )

        new_entry = entries[(model, min_version)]
        new_definition = new_entry.zha_device_factory.quirk_definition
        assert new_entry.device_match.firmware_version_max is None
        assert new_entry.device_match.firmware_version_allow_missing is False
        assert len(new_definition.device_automation_triggers) == len(
            expected_triggers()
        )


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(
    ("version_offset", "exposed"),
    [(None, False), (-1, False), (0, True), (1, True)],
    ids=["no-version", "older", "threshold", "newer"],
)
def test_zb2gs_quirk_selection_by_firmware(
    zigpy_device_from_v2_quirk, model, version_offset, exposed
):
    """Devices pick the quirk branch matching their reported firmware version."""
    min_version = MODEL_TRIGGER_MIN_FW_VERSION[model]
    firmware_version = None if version_offset is None else min_version + version_offset
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids=DEVICE_CLUSTERS,
        firmware_version=firmware_version,
    )

    triggers = getattr(device, "device_automation_triggers", {})
    assert (("External Switch 1 action", "Double Click") in triggers) is exposed
