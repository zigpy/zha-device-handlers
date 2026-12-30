"""Sonoff SNZB-03PR2 - Zigbee motion sensor."""

from zha.application.platforms.number import (
    PIROccupiedToUnoccupiedDelayConfigurationEntity,
)
from zha.application.platforms.number.device_class import NumberDeviceClass
from zha.units import LIGHT_LUX
import zigpy.types as t
from zigpy.zcl.clusters.measurement import OccupancySensing
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster


class SonoffPrivateCluster(CustomCluster):
    """Manufacturer-specific cluster for Sonoff SNZB-03PR2."""

    cluster_id = 0xFC11
    ep_attribute = "sonoff_private"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions for the Sonoff private cluster."""

        illumination_compensation = ZCLAttributeDef(
            id=0x2018,
            type=t.int16s,
            access="rw",
            manufacturer_code=None,
        )


class SNZB03PR2MotionTimeout(PIROccupiedToUnoccupiedDelayConfigurationEntity):
    """Limit the native PIR delay entity to the firmware's 5–60 second range."""

    _attr_native_min_value: float = 5
    _attr_native_max_value: float = 60


(
    QuirkBuilder("SONOFF", "SNZB-03PR2")
    .replaces(SonoffPrivateCluster)
    .replaces_entity(
        PIROccupiedToUnoccupiedDelayConfigurationEntity,
        SNZB03PR2MotionTimeout,
        endpoint_id=1,
        cluster_id=OccupancySensing.cluster_id,
    )
    .number(
        SonoffPrivateCluster.AttributeDefs.illumination_compensation.id,
        SonoffPrivateCluster.cluster_id,
        min_value=-1000,
        max_value=1000,
        step=1,
        device_class=NumberDeviceClass.ILLUMINANCE,
        unit=LIGHT_LUX,
        translation_key="illuminance_offset",
        fallback_name="Illuminance offset",
    )
    .add_to_registry()
)
