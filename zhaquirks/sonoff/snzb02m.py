"""SONOFF SNZB-02M - Zigbee Temperature, Humidity and Pressure Sensor."""

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    PERCENTAGE,
    NumberDeviceClass,
    QuirkBuilder,
    UnitOfPressure,
    UnitOfTemperature,
)
from zhaquirks.clusters import CustomCluster


class CustomSonoffCluster(CustomCluster):
    """SONOFF manufacturer configuration cluster."""

    cluster_id = 0xFC11

    class AttributeDefs(BaseAttributeDefs):
        """SONOFF configuration attributes."""

        temperature_offset = ZCLAttributeDef(
            id=0x2003,
            type=t.int16s,
            manufacturer_code=None,
        )

        humidity_offset = ZCLAttributeDef(
            id=0x2004,
            type=t.int16s,
            manufacturer_code=None,
        )

        pressure_offset = ZCLAttributeDef(
            id=0x2007,
            type=t.int16s,
            manufacturer_code=None,
        )

    @property
    def _is_manuf_specific(self):
        """SONOFF attributes are not manufacturer-specific ZCL attributes."""
        return False


(
    QuirkBuilder("SONOFF", "SNZB-02M")
    .replaces(CustomSonoffCluster)
    .number(
        attribute_name=CustomSonoffCluster.AttributeDefs.temperature_offset.name,
        cluster_id=CustomSonoffCluster.cluster_id,
        min_value=-50,
        max_value=50,
        step=0.1,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        translation_key="temperature_offset",
        fallback_name="Temperature offset",
    )
    .number(
        attribute_name=CustomSonoffCluster.AttributeDefs.humidity_offset.name,
        cluster_id=CustomSonoffCluster.cluster_id,
        min_value=-50,
        max_value=50,
        step=0.1,
        unit=PERCENTAGE,
        multiplier=0.01,
        device_class=NumberDeviceClass.HUMIDITY,
        translation_key="humidity_offset",
        fallback_name="Humidity offset",
    )
    .number(
        attribute_name=CustomSonoffCluster.AttributeDefs.pressure_offset.name,
        cluster_id=CustomSonoffCluster.cluster_id,
        min_value=-200,
        max_value=200,
        step=0.1,
        unit=UnitOfPressure.HPA,
        multiplier=0.01,
        device_class=NumberDeviceClass.PRESSURE,
        translation_key="pressure_offset",
        fallback_name="Pressure offset",
    )
    .add_to_registry()
)
