"""Heiman HS1CA-E-PLUS and HM-722ESY-E-PLUS CO sensors."""

from zha.quirks import SIREN_BASIC
from zigpy.zcl.clusters.security import IasWd, IasZone

from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
)
from zhaquirks.heiman import HeimanAlarmCluster, HeimanCOIasZone

heiman_co_quirk = (
    QuirkBuilder()
    .replaces(HeimanAlarmCluster)
    .replaces(HeimanCOIasZone)
    .exposes_feature(SIREN_BASIC)
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=IasWd.cluster_id,
        new_primary=False,
        new_entity_category=EntityType.CONFIG,
    )
    # XXX: siren_for_automation should be added as a siren entity, needs zigpy API
    .binary_sensor(
        HeimanAlarmCluster.AttributeDefs.sensor_self_check_state.name,
        HeimanAlarmCluster.cluster_id,
        reporting_config=ReportingConfig(
            min_interval=2, max_interval=0, reportable_change=1
        ),
        translation_key="self_test_state",
        fallback_name="Self-test",
    )
    .binary_sensor(
        HeimanAlarmCluster.AttributeDefs.sensor_fault_state.name,
        HeimanAlarmCluster.cluster_id,
        device_class=BinarySensorDeviceClass.PROBLEM,
        fallback_name="Fault",
    )
    .binary_sensor(
        HeimanAlarmCluster.AttributeDefs.sensor_mute_state.name,
        HeimanAlarmCluster.cluster_id,
        translation_key="muted",
        fallback_name="Muted",
    )
    .binary_sensor(
        HeimanAlarmCluster.AttributeDefs.interconnectable.name,
        HeimanAlarmCluster.cluster_id,
        translation_key="interconnectable",
        fallback_name="Interconnectable",
    )
    .switch(
        HeimanAlarmCluster.AttributeDefs.remote_mute.name,
        HeimanAlarmCluster.cluster_id,
        translation_key="buzzer_manual_mute",
        fallback_name="Buzzer manual mute",
    )
    .command_button(
        IasZone.ServerCommandDefs.init_test_mode.name,
        IasZone.cluster_id,
        command_kwargs={"test_mode_duration": 5, "current_zone_sensitivity_level": 0},
        translation_key="remote_test",
        fallback_name="Remote test",
    )
    # Zigbee debug sensors:
    .sensor(
        HeimanAlarmCluster.AttributeDefs.rebooted_count.name,
        HeimanAlarmCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="rebooted_count",
        fallback_name="Rebooted count",
    )
    .sensor(
        HeimanAlarmCluster.AttributeDefs.rejoined_count.name,
        HeimanAlarmCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="rejoined_count",
        fallback_name="Rejoined count",
    )
    .sensor(
        HeimanAlarmCluster.AttributeDefs.reported_packages.name,
        HeimanAlarmCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="reported_packages",
        fallback_name="Reported packages",
    )
)

(
    heiman_co_quirk.clone()
    .applies_to("HEIMAN", "HS1CA-E PLUS")
    .applies_to("HEIMAN", "HS1CA-E-PLUS")
    .friendly_name(manufacturer="HEIMAN", model="HS1CA-E-PLUS")
    .add_to_registry()
)

(
    heiman_co_quirk.clone()
    .applies_to("HEIMAN", "HM-722ESY-E-PLUS")
    .friendly_name(manufacturer="HEIMAN", model="HM-722ESY-E-PLUS")
    .add_to_registry()
)
