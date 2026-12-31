"""Third Reality motion sensor devices."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder, UnitOfTime
from zhaquirks.clusters import CustomCluster


class ThirdRealityMotionCluster(CustomCluster):
    """Third Reality's motion sensor private cluster."""

    cluster_id = 0xFF01

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        detection_interval: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.uint16_t,
            is_manufacturer_specific=True,
        )
        siren_zone_id: Final = ZCLAttributeDef(
            id=0x0004,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=None,
        )


(
    QuirkBuilder("Third Reality, Inc", "3RMS16BZ")
    .replaces(ThirdRealityMotionCluster)
    .number(
        attribute_name=ThirdRealityMotionCluster.AttributeDefs.detection_interval.name,
        min_value=5,
        max_value=3600,
        unit=UnitOfTime.SECONDS,
        cluster_id=ThirdRealityMotionCluster.cluster_id,
        translation_key="detection_interval",
        fallback_name="Detection interval",
    )
    .number(
        attribute_name=ThirdRealityMotionCluster.AttributeDefs.siren_zone_id.name,
        cluster_id=ThirdRealityMotionCluster.cluster_id,
        min_value=0,
        max_value=255,
        translation_key="siren_zone_id",
        fallback_name="Siren zone ID",
    )
    .add_to_registry()
)
