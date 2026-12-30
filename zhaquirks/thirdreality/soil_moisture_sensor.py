"""Third Reality soil moisture sensor devices."""

from typing import Final

from zha.application.platforms import ZclPlatformEntity
import zigpy.types as t
from zigpy.zcl.clusters.measurement import RelativeHumidity, SoilMoisture
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    PERCENTAGE,
    NumberDeviceClass,
    QuirkBuilder,
    SensorDeviceClass,
    UnitOfTemperature,
)
from zhaquirks.clusters import CustomCluster


class ThirdRealitySoilMoistureCluster(CustomCluster):
    """Third Reality's soil moisture sensor private cluster."""

    cluster_id = 0xFF01

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        temperature_offset_fahrenheit: Final = ZCLAttributeDef(
            id=0x0033,
            type=t.int16s,
            is_manufacturer_specific=True,
        )

        temperature_offset_celsius: Final = ZCLAttributeDef(
            id=0x0031,
            type=t.int16s,
            is_manufacturer_specific=True,
        )

        humidity_offset: Final = ZCLAttributeDef(
            id=0x0032,
            type=t.int16s,
            is_manufacturer_specific=True,
        )


def has_soil_moisture_cluster(entity: ZclPlatformEntity) -> bool:
    """Return True if the entity's endpoint also has a SoilMoisture cluster."""
    return SoilMoisture.cluster_id in entity.cluster.endpoint.in_clusters


(
    QuirkBuilder("Third Reality, Inc", "3RSM0147Z")
    .applies_to("Third Reality, Inc", "3RSM0347Z")
    .replaces(ThirdRealitySoilMoistureCluster)
    # The RelativeHumidity cluster reports soil moisture: relabel it. On devices
    # without a SoilMoisture cluster (e.g. 3RSM0147Z firmware 0x1F), it is the
    # only soil moisture reading.
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=RelativeHumidity.cluster_id,
        new_device_class=SensorDeviceClass.MOISTURE,
    )
    # Devices that also have a SoilMoisture cluster report the same value twice:
    # disable the duplicate by default, keeping it for existing installations.
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=RelativeHumidity.cluster_id,
        function=has_soil_moisture_cluster,
        new_entity_registry_enabled_default=False,
    )
    .number(
        attribute_name=ThirdRealitySoilMoistureCluster.AttributeDefs.temperature_offset_celsius.name,
        cluster_id=ThirdRealitySoilMoistureCluster.cluster_id,
        min_value=-10000,
        max_value=10000,
        multiplier=0.01,
        step=0.1,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="temperature_offset",
        fallback_name="Temperature offset",
    )
    .number(
        attribute_name=ThirdRealitySoilMoistureCluster.AttributeDefs.humidity_offset.name,
        cluster_id=ThirdRealitySoilMoistureCluster.cluster_id,
        min_value=-10000,
        max_value=10000,
        multiplier=0.01,
        step=0.1,
        device_class=NumberDeviceClass.HUMIDITY,
        unit=PERCENTAGE,
        translation_key="humidity_offset",
        fallback_name="Humidity offset",
    )
    .add_to_registry()
)
