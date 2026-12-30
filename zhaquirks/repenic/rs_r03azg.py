"""Repenic RS-R03AZG rocker switch."""

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster


class RepenicRemoteMode(t.enum8):
    """Whether the rocker switches its own load or controls what it's bound to."""

    Load = 0x00
    Remote = 0x01


class RepenicConfigCluster(CustomCluster):
    """Repenic configuration cluster."""

    cluster_id = 0xE00B
    name = "Repenic Config"
    ep_attribute = "repenic_config"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        # In remote mode the load stays powered and the rocker sends On/Off from
        # endpoint 2 to its bindings instead of switching the load.
        remote_mode = ZCLAttributeDef(
            id=0x0000,
            type=RepenicRemoteMode,
            access="rw",
        )


(
    QuirkBuilder("Repenic Ltd.", "RS-R03AZG")
    .replaces(RepenicConfigCluster, endpoint_id=1)
    .enum(
        RepenicConfigCluster.AttributeDefs.remote_mode.name,
        RepenicRemoteMode,
        RepenicConfigCluster.cluster_id,
        endpoint_id=1,
        entity_type=EntityType.CONFIG,
        translation_key="remote_mode",
        fallback_name="Remote mode",
    )
    .add_to_registry()
)
