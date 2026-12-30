"""Tests for the SONOFF ZBMINIL2 device."""

from datetime import date
from pathlib import Path

import pytest
from zha.quirks import DEVICE_REGISTRY, QuirkRegistryEntry
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import OnOff as OnOffCluster

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.sonoff.zbminil2 import (
    QUIRK_METADATA,
    ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION,
    SonoffCluster,
    SonoffExternalSwitchTriggerType,
)

zhaquirks.setup()

# the quirk replaces the Sonoff cluster on endpoint 1 only
DEVICE_CLUSTERS = {
    1: {
        OnOffCluster.cluster_id: ClusterType.Server,
        SonoffCluster.cluster_id: ClusterType.Server,
    },
}

EXTERNAL_TRIGGER_MODE_ATTR_ID = SonoffCluster.AttributeDefs.external_trigger_mode.id


def test_zbminil2_cluster_replacement(zigpy_device_from_v2_quirk):
    """The custom Sonoff cluster is installed on the device."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBMINIL2", cluster_ids=DEVICE_CLUSTERS
    )

    cluster = device.endpoints[1].in_clusters[SonoffCluster.cluster_id]
    assert isinstance(cluster, SonoffCluster)


def test_zbminil2_external_trigger_mode_attribute_definition():
    """The external trigger mode attribute is defined on the custom cluster."""
    attr_def = SonoffCluster.AttributeDefs.external_trigger_mode
    assert attr_def.id == EXTERNAL_TRIGGER_MODE_ATTR_ID == 0x0016
    assert attr_def.type is SonoffExternalSwitchTriggerType


@pytest.mark.parametrize(
    ("member", "raw_value", "name"),
    [
        (SonoffExternalSwitchTriggerType.Edge_trigger, 0x00, "Edge_trigger"),
        (SonoffExternalSwitchTriggerType.Pulse_trigger, 0x01, "Pulse_trigger"),
    ],
    ids=["edge", "pulse"],
)
def test_zbminil2_external_trigger_mode_enum(member, raw_value, name):
    """The external trigger mode enum exposes the expected members."""
    assert member.value == raw_value
    assert member.name == name
    assert SonoffExternalSwitchTriggerType(raw_value) == member


def test_zbminil2_external_trigger_mode_unknown_value():
    """Unknown trigger mode values fall back to a pseudo member."""
    unknown = SonoffExternalSwitchTriggerType(0x99)
    assert unknown.name == "undefined_0x99"


@pytest.mark.parametrize(
    "trigger_mode",
    [
        SonoffExternalSwitchTriggerType.Edge_trigger,
        SonoffExternalSwitchTriggerType.Pulse_trigger,
    ],
    ids=["edge", "pulse"],
)
def test_zbminil2_external_trigger_mode_update(
    zigpy_device_from_v2_quirk, trigger_mode
):
    """Updating the external trigger mode attribute reports the new value."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBMINIL2", cluster_ids=DEVICE_CLUSTERS
    )

    cluster = device.endpoints[1].in_clusters[SonoffCluster.cluster_id]
    attribute_listener = ClusterListener(cluster)

    cluster.update_attribute(EXTERNAL_TRIGGER_MODE_ATTR_ID, trigger_mode)

    assert attribute_listener.attribute_updates == [
        (EXTERNAL_TRIGGER_MODE_ATTR_ID, trigger_mode)
    ]
    assert cluster.get(EXTERNAL_TRIGGER_MODE_ATTR_ID) == trigger_mode


def _zbminil2_entries() -> dict[int | None, QuirkRegistryEntry]:
    """Return the ZBMINIL2 quirk entries keyed by firmware_version_min."""
    return {
        entry.device_match.firmware_version_min: entry
        for entry in DEVICE_REGISTRY
        if Path(entry.source.file).stem == "zbminil2"
    }


def test_zbminil2_quirk_metadata():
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
    assert QUIRK_METADATA["model"] == "ZBMINIL2"
    assert QUIRK_METADATA["manufacturer"] == "SONOFF"
    assert QUIRK_METADATA["name"]
    assert QUIRK_METADATA["version"]
    assert QUIRK_METADATA["description"]
    assert date.fromisoformat(QUIRK_METADATA["update_date"])


def test_zbminil2_external_trigger_mode_firmware_tiers():
    """The external trigger mode entity is only exposed from v1.1.0 on."""
    entries = _zbminil2_entries()
    assert set(entries) == {None, ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION}

    old_entry = entries[None]
    assert (
        old_entry.device_match.firmware_version_max
        == ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION
    )
    assert old_entry.device_match.firmware_version_allow_missing is True
    assert old_entry.zha_device_factory.quirk_definition.entity_metadata == ()

    new_entry = entries[ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION]
    assert new_entry.device_match.firmware_version_max is None
    assert new_entry.device_match.firmware_version_allow_missing is False

    (entity,) = new_entry.zha_device_factory.quirk_definition.entity_metadata
    assert (
        entity.attribute_name == SonoffCluster.AttributeDefs.external_trigger_mode.name
    )
    assert entity.cluster_id == SonoffCluster.cluster_id
    assert entity.translation_key == "external_trigger_mode"


@pytest.mark.parametrize(
    ("firmware_version", "exposed"),
    [
        (None, False),
        (ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION - 1, False),
        (ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION, True),
        (ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION + 1, True),
    ],
    ids=["no-version", "older", "v1.1.0", "newer"],
)
def test_zbminil2_quirk_selection_by_firmware(
    zigpy_device_from_v2_quirk, firmware_version, exposed
):
    """Devices pick the quirk branch matching their reported firmware version."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBMINIL2",
        cluster_ids=DEVICE_CLUSTERS,
        firmware_version=firmware_version,
    )

    entry = DEVICE_REGISTRY.match_entry(device)
    assert entry is not None
    has_entities = bool(entry.zha_device_factory.quirk_definition.entity_metadata)
    assert has_entities is exposed
