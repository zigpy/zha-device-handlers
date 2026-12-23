"""Device handler for Shelly Presence."""

from __future__ import annotations

from zhaquirks.builder import EntityPlatform, EntityType, QuirkBuilder, ReportingConfig
from zhaquirks.shelly import LightLevel, ShellyLightLevelCluster
from zhaquirks.shelly.wifi import (
    SHELLY_WIFI_SETUP_ENDPOINT_ID,
    ShellyCustomProfileDevice,
    ShellyRpcCluster,
    ShellyWiFiSetupCluster,
    add_wifi_setup_entities,
)

(
    add_wifi_setup_entities(
        QuirkBuilder("Shelly", "Presence")
        .zigpy_device_class(ShellyCustomProfileDevice)
        .replaces(ShellyRpcCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
        .replaces(ShellyWiFiSetupCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    )
    .replaces(ShellyLightLevelCluster, endpoint_id=1)
    .enum(
        attribute_name=ShellyLightLevelCluster.AttributeDefs.light_level.name,
        enum_class=LightLevel,
        cluster_id=ShellyLightLevelCluster.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        reporting_config=ReportingConfig(
            min_interval=15, max_interval=300, reportable_change=1
        ),
        translation_key="light_level",
        fallback_name="Light level",
    )
    .add_to_registry()
)
