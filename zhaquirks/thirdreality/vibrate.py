"""Third Reality vibration sensor devices."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    NumberDeviceClass,
    QuirkBuilder,
    SensorStateClass,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster


class ThirdRealityVibrationSensorCluster(CustomCluster):
    """Third Reality's vibration private cluster."""

    cluster_id = 0xFFF1

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        x_acceleration: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.int16s,
            access="rp",
            manufacturer_code=None,
        )
        y_acceleration: Final = ZCLAttributeDef(
            id=0x0002,
            type=t.int16s,
            access="rp",
            manufacturer_code=None,
        )
        z_acceleration: Final = ZCLAttributeDef(
            id=0x0003,
            type=t.int16s,
            access="rp",
            manufacturer_code=None,
        )
        cool_down_time: Final = ZCLAttributeDef(
            id=0x0004,
            type=t.uint16_t,
            access="rwp",
            manufacturer_code=None,
        )
        siren_zone_id: Final = ZCLAttributeDef(
            id=0x0008,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=None,
        )


(
    QuirkBuilder("Third Reality, Inc", "3RVS01031Z")
    .replaces(ThirdRealityVibrationSensorCluster)
    .number(
        attribute_name=ThirdRealityVibrationSensorCluster.AttributeDefs.cool_down_time.name,
        cluster_id=ThirdRealityVibrationSensorCluster.cluster_id,
        min_value=0,
        max_value=7200,
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="detection_interval",
        fallback_name="Detection interval",
    )
    .sensor(
        attribute_name=ThirdRealityVibrationSensorCluster.AttributeDefs.x_acceleration.name,
        cluster_id=ThirdRealityVibrationSensorCluster.cluster_id,
        state_class=SensorStateClass.MEASUREMENT,
        unit="g",  # g-force
        divisor=1000,
        translation_key="acceleration_x",
        fallback_name="Acceleration X",
    )
    .sensor(
        attribute_name=ThirdRealityVibrationSensorCluster.AttributeDefs.y_acceleration.name,
        cluster_id=ThirdRealityVibrationSensorCluster.cluster_id,
        state_class=SensorStateClass.MEASUREMENT,
        unit="g",  # g-force
        divisor=1000,
        translation_key="acceleration_y",
        fallback_name="Acceleration Y",
    )
    .sensor(
        attribute_name=ThirdRealityVibrationSensorCluster.AttributeDefs.z_acceleration.name,
        cluster_id=ThirdRealityVibrationSensorCluster.cluster_id,
        state_class=SensorStateClass.MEASUREMENT,
        unit="g",  # g-force
        divisor=1000,
        translation_key="acceleration_z",
        fallback_name="Acceleration Z",
    )
    .number(
        attribute_name=ThirdRealityVibrationSensorCluster.AttributeDefs.siren_zone_id.name,
        cluster_id=ThirdRealityVibrationSensorCluster.cluster_id,
        min_value=0,
        max_value=255,
        translation_key="siren_zone_id",
        fallback_name="Siren zone ID",
    )
    .add_to_registry()
)
