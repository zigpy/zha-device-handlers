"""Third Reality door sensor devices."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import NumberDeviceClass, QuirkBuilder, UnitOfTime
from zhaquirks.clusters import CustomCluster


class ThirdRealityDoorCluster(CustomCluster):
    """Third Reality's door sensor private cluster."""

    cluster_id = 0xFF01

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        open_delay_time: Final = ZCLAttributeDef(
            id=0x0000,
            type=t.uint16_t,
            manufacturer_code=0x1233,
        )
        siren_zone_id: Final = ZCLAttributeDef(
            id=0x0004,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=0x1233,
        )


# firmware < v70
(
    QuirkBuilder("Third Reality, Inc", "3RDS17BZ")
    .replaces(ThirdRealityDoorCluster)
    .firmware_version_filter(max_version=0x46, allow_missing=True)
    .number(
        attribute_name=ThirdRealityDoorCluster.AttributeDefs.open_delay_time.name,
        cluster_id=ThirdRealityDoorCluster.cluster_id,
        min_value=0,
        max_value=3600,
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="open_delay_time",
        fallback_name="Open delay time",
    )
    .add_to_registry()
)

# firmware >= v70 add zone_id
(
    QuirkBuilder("Third Reality, Inc", "3RDS17BZ")
    .replaces(ThirdRealityDoorCluster)
    .firmware_version_filter(min_version=0x46, allow_missing=False)
    .number(
        attribute_name=ThirdRealityDoorCluster.AttributeDefs.open_delay_time.name,
        cluster_id=ThirdRealityDoorCluster.cluster_id,
        min_value=0,
        max_value=3600,
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="open_delay_time",
        fallback_name="Open delay time",
    )
    .number(
        attribute_name=ThirdRealityDoorCluster.AttributeDefs.siren_zone_id.name,
        cluster_id=ThirdRealityDoorCluster.cluster_id,
        min_value=0,
        max_value=255,
        mode="box",
        translation_key="siren_zone_id",
        fallback_name="Siren zone ID",
    )
    .add_to_registry()
)
