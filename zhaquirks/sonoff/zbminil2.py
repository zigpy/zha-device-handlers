"""Sonoff ZBMINIL2 - Zigbee no-neutral switch."""

from zigpy import types
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import KeepAlive
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster

# ============================================================
# Quirk Metadata
# ============================================================
QUIRK_METADATA = {
    "name": "SONOFF ZBMINI-L2",
    "model": "ZBMINIL2",
    "version": "1.0",
    "update_date": "2026-12-02",
    "author": "SONOFF",
    "manufacturer": "SONOFF",
    "description": (
        "SONOFF ZBMINI-L2 no-neutral smart switch quirk. The external trigger "
        "mode entity is only exposed on firmware v1.1.0 and newer."
    ),
}


class SonoffExternalSwitchTriggerType(types.enum8):
    """External switch trigger type."""

    Edge_trigger = 0x00
    Pulse_trigger = 0x01


class SonoffCluster(CustomCluster):
    """Custom Sonoff cluster."""

    cluster_id = 0xFC11

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        external_trigger_mode = ZCLAttributeDef(
            id=0x0016,
            type=SonoffExternalSwitchTriggerType,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )


# firmware version that introduced the external trigger mode attribute: v1.1.0.
# SONOFF encodes the version as `<major><minor><patch>`, so v1.1.0 is 0x00001100.
ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION = 0x00001100


def _add_external_trigger_mode(builder: QuirkBuilder) -> QuirkBuilder:
    """Add the external trigger mode enum (firmware v1.1.0+)."""
    return builder.enum(
        SonoffCluster.AttributeDefs.external_trigger_mode.name,
        SonoffExternalSwitchTriggerType,
        SonoffCluster.cluster_id,
        translation_key="external_trigger_mode",
        fallback_name="External trigger mode",
    )


# base for every firmware version, only cloned from and never registered itself
zbminil2_quirk = (
    QuirkBuilder("SONOFF", "ZBMINIL2")
    .replaces(SonoffCluster)
    # The device reads the coordinator's KeepAlive server but does not advertise the
    # client side of the cluster. Unanswered reads make the device attempt a Trust
    # Center rejoin and eventually leave the network.
    .adds(KeepAlive, cluster_type=ClusterType.Client, endpoint_id=1)
)

# firmware tiers: (min_version, max_version, allow_missing, features added).
# Only the oldest tier is the fallback for devices without a reported version.
ZBMINIL2_FIRMWARE_TIERS = (
    (None, ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION, True, ()),
    (
        ZBMINIL2_EXTERNAL_TRIGGER_MIN_FW_VERSION,
        None,
        False,
        (_add_external_trigger_mode,),
    ),
)


def _register_zbminil2_quirks() -> None:
    """Register the ZBMINIL2 quirk for each firmware tier."""
    for min_version, max_version, allow_missing, features in ZBMINIL2_FIRMWARE_TIERS:
        builder = zbminil2_quirk.clone(
            omit_man_model_data=False
        ).firmware_version_filter(
            min_version=min_version,
            max_version=max_version,
            allow_missing=allow_missing,
        )
        for add_feature in features:
            builder = add_feature(builder)
        builder.add_to_registry()


_register_zbminil2_quirks()
