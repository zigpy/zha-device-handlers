"""Aqara Permanent Outdoor Lights H1.

The lighting effects, color patterns and music sync of these lights live on the
manufacturer-specific cluster 0xFC0F. The protocol was reverse engineered for the
sister model, the Aqara Outdoor String Lights H1 (lumi.models.4447_6205), in
zigbee-herdsman-converters PR #13997, and confirmed on a 4-strand, 60-light
lumi.models.4447_6206 kit.

Commands sent to the lights (manufacturer specific):
    0x00 recall_scene: uint8 scene id (0 is neutral white at 50%).
    0x0A apply_scene: long octet string, 0x01 0x00 followed by a CBOR map that
        describes an effect or a static pattern. Colors are CIE xy scaled to
        0-65535. Frames longer than about 70 bytes are not accepted without APS
        fragmentation.

The lights refuse hue/saturation commands (0x0300 command 0x06 is answered with
UNSUP_COMMAND) although color_capabilities advertises them, so the color
capabilities are fixed to xy and color temperature.
"""

from typing import Final

from zigpy import types as t
from zigpy.zcl.clusters.lighting import Color
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    DataTypeId,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks.builder import EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.xiaomi import AQARA, XiaomiAqaraE1Cluster

AQARA_MANUFACTURER_CODE = 0x115F


class SceneOctets(t.LongOctetString):
    """Long octet string that also accepts a hex string.

    Lets Home Assistant send a scene payload with zha.issue_zigbee_cluster_command,
    whose params arrive as strings.
    """

    def __new__(cls, value: bytes | str = b"") -> "SceneOctets":
        """Convert a hex string (spaces and colons allowed) to bytes."""
        if isinstance(value, str):
            value = bytes.fromhex(value.replace(" ", "").replace(":", ""))
        return super().__new__(cls, value)


class MusicSyncEffect(t.enum8):
    """Music sync effect."""

    Stretch = 0x01
    Pulse = 0x02
    Dash = 0x03
    Flash = 0x04


class AqaraLightingCluster(CustomCluster):
    """Aqara lighting effects cluster on the H1 outdoor lights."""

    cluster_id: Final = 0xFC0F
    name: Final = "Aqara Lighting"
    ep_attribute: Final = "aqara_lighting"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        strand_count: Final = ZCLAttributeDef(
            id=0x0002, type=t.uint8_t, manufacturer_code=AQARA_MANUFACTURER_CODE
        )
        # Bitmasks of the lights, bit 0 is the light nearest the controller.
        # 0x0012 lists the installed lights; 0x0011 selects the lit ones.
        light_mask: Final = ZCLAttributeDef(
            id=0x0011,
            type=t.LVBytes,
            zcl_type=DataTypeId.octstr,
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )
        installed_light_mask: Final = ZCLAttributeDef(
            id=0x0012,
            type=t.LVBytes,
            zcl_type=DataTypeId.octstr,
            access="r",
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )
        music_sync: Final = ZCLAttributeDef(
            id=0x0013, type=t.Bool, manufacturer_code=AQARA_MANUFACTURER_CODE
        )
        music_sync_effect: Final = ZCLAttributeDef(
            id=0x0015,
            type=MusicSyncEffect,
            zcl_type=DataTypeId.enum8,
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )
        music_sync_sensitivity: Final = ZCLAttributeDef(
            id=0x0016, type=t.uint8_t, manufacturer_code=AQARA_MANUFACTURER_CODE
        )

    class ServerCommandDefs(BaseCommandDefs):
        """Server command definitions."""

        recall_scene: Final = ZCLCommandDef(
            id=0x00,
            schema={"scene_id": t.uint8_t},
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )
        apply_scene: Final = ZCLCommandDef(
            id=0x0A,
            schema={"scene": SceneOctets},
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )

    class ClientCommandDefs(BaseCommandDefs):
        """Client command definitions."""

        recall_scene_rsp: Final = ZCLCommandDef(
            id=0x01,
            schema={"status": t.uint8_t, "scene_id?": t.uint8_t},
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )
        apply_scene_rsp: Final = ZCLCommandDef(
            id=0x0B,
            schema={"status": t.uint8_t},
            manufacturer_code=AQARA_MANUFACTURER_CODE,
        )


class OutdoorLightsColor(CustomCluster, Color):
    """Color cluster without the hue/saturation the lights refuse."""

    _CONSTANT_ATTRIBUTES = {
        Color.AttributeDefs.color_capabilities.id: (
            Color.ColorCapabilities.XY_attributes
            | Color.ColorCapabilities.Color_temperature
        )
    }


(
    QuirkBuilder(AQARA, "lumi.models.4447_6206")
    .friendly_name(manufacturer=AQARA, model="Permanent Outdoor Lights H1")
    .replaces(XiaomiAqaraE1Cluster)
    .replaces(AqaraLightingCluster)
    .replaces(OutdoorLightsColor)
    .sensor(
        attribute_name=AqaraLightingCluster.AttributeDefs.strand_count.name,
        cluster_id=AqaraLightingCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="strand_count",
        fallback_name="Strand count",
    )
    .switch(
        attribute_name=AqaraLightingCluster.AttributeDefs.music_sync.name,
        cluster_id=AqaraLightingCluster.cluster_id,
        translation_key="music_sync",
        fallback_name="Music sync",
    )
    .enum(
        attribute_name=AqaraLightingCluster.AttributeDefs.music_sync_effect.name,
        enum_class=MusicSyncEffect,
        cluster_id=AqaraLightingCluster.cluster_id,
        translation_key="music_sync_effect",
        fallback_name="Music sync effect",
    )
    .number(
        attribute_name=AqaraLightingCluster.AttributeDefs.music_sync_sensitivity.name,
        cluster_id=AqaraLightingCluster.cluster_id,
        min_value=1,
        max_value=100,
        step=1,
        translation_key="music_sync_sensitivity",
        fallback_name="Music sync sensitivity",
    )
    .add_to_registry()
)
