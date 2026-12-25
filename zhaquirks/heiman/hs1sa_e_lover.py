"""Heiman HS1SA-E Lover smoke sensor."""

from zha.quirks import SIREN_BASIC
from zigpy.zcl.clusters.security import IasWd, IasZone

from zhaquirks.builder import EntityType, QuirkBuilder
from zhaquirks.heiman import HeimanCluster

(
    QuirkBuilder()
    .applies_to("HEIMAN", "SmokeSensor-EF2-3.0")
    .friendly_name(manufacturer="HEIMAN", model="HS1SA-E-Lover")
    .replaces(HeimanCluster)
    .exposes_feature(SIREN_BASIC)
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=IasWd.cluster_id,
        new_primary=False,
        new_entity_category=EntityType.CONFIG,
    )
    # XXX: siren_for_automation should be added as a siren entity, needs zigpy API
    .command_button(
        IasZone.ServerCommandDefs.init_test_mode.name,
        IasZone.cluster_id,
        command_kwargs={"test_mode_duration": 5, "current_zone_sensitivity_level": 0},
        translation_key="remote_test",
        fallback_name="Remote test",
    )
    # Zigbee debug sensors:
    .sensor(
        HeimanCluster.AttributeDefs.rebooted_count.name,
        HeimanCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="rebooted_count",
        fallback_name="Rebooted count",
    )
    .sensor(
        HeimanCluster.AttributeDefs.rejoined_count.name,
        HeimanCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="rejoined_count",
        fallback_name="Rejoined count",
    )
    .sensor(
        HeimanCluster.AttributeDefs.reported_packages.name,
        HeimanCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="reported_packages",
        fallback_name="Reported packages",
    )
    .add_to_registry()
)
