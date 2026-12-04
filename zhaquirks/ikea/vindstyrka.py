"""IKEA VINDSTYRKA device."""

from typing import Final

from zha.application.platforms import AttrConfig, ClusterConfig
from zha.application.platforms.sensor import PM25 as PM25Sensor
import zigpy.types as t
from zigpy.zcl import ReportingConfig as ZclReportingConfig
from zigpy.zcl.clusters.measurement import PM25
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    QuirkBuilder,
    ReportingConfig,
    SensorDeviceClass,
    SensorStateClass,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.ikea import IKEA


class VOCIndex(CustomCluster):
    """IKEA VOC index cluster."""

    cluster_id: t.uint16_t = 0xFC7E
    name: str = "IKEA VOC Index"
    ep_attribute: str = "voc_index"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        measured_value: Final = ZCLAttributeDef(
            id=0x0000, type=t.Single, access="rp", is_manufacturer_specific=True
        )
        min_measured_value: Final = ZCLAttributeDef(
            id=0x0001, type=t.Single, access="r", is_manufacturer_specific=True
        )
        max_measured_value: Final = ZCLAttributeDef(
            id=0x0002, type=t.Single, access="r", is_manufacturer_specific=True
        )


class VindstyrkaPM25Sensor(PM25Sensor):
    """PM2.5 sensor with a reportable change of 1 µg/m³.

    With ZHA's default reportable change of 0.1 µg/m³, the VINDSTYRKA appears to
    report only at the maximum interval. This sensor replaces ZHA's own PM2.5 sensor
    rather than being added next to it: reporting configs for the same attribute are
    merged, and the merge keeps the smaller reportable change.
    """

    _server_cluster_config = {
        PM25.cluster_id: ClusterConfig(
            bind=True,
            attributes={
                PM25.AttributeDefs.measured_value: AttrConfig(
                    read_on_startup=True,
                    reporting=ZclReportingConfig(
                        min_interval=20, max_interval=120, reportable_change=1
                    ),
                ),
            },
        ),
    }


(
    QuirkBuilder(IKEA, "VINDSTYRKA")
    .replaces(VOCIndex)
    .sensor(
        VOCIndex.AttributeDefs.measured_value.name,
        VOCIndex.cluster_id,
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.AQI,
        reporting_config=ReportingConfig(
            min_interval=60, max_interval=120, reportable_change=1
        ),
        translation_key="voc_index",
        fallback_name="VOC index",
    )
    .replaces_entity(
        PM25Sensor,
        VindstyrkaPM25Sensor,
        endpoint_id=1,
        cluster_id=PM25.cluster_id,
    )
    .add_to_registry()
)
