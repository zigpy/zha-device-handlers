"""Third Reality siren devices."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.clusters.general import MultistateValue
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder, UnitOfTime
from zhaquirks.clusters import CustomCluster


class ThirdRealitySirenCluster(CustomCluster):
    """Third Reality's siren private cluster."""

    cluster_id = 0xFF01

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        siren_wait_seconds: Final = ZCLAttributeDef(
            id=0x0080,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=0x1407,
        )


(
    QuirkBuilder("Third Reality, Inc", "3RAS1098Z")
    .replaces(ThirdRealitySirenCluster)
    .number(
        attribute_name=ThirdRealitySirenCluster.AttributeDefs.siren_wait_seconds.name,
        min_value=0,
        max_value=255,
        unit=UnitOfTime.SECONDS,
        cluster_id=ThirdRealitySirenCluster.cluster_id,
        translation_key="siren_wait_seconds",
        fallback_name="Siren wait seconds",
    )
    .number(
        attribute_name=MultistateValue.AttributeDefs.present_value.name,
        min_value=1,
        max_value=100,
        mode="box",
        cluster_id=MultistateValue.cluster_id,
        translation_key="current_song",
        fallback_name="Current song",
    )
    .add_to_registry()
)
