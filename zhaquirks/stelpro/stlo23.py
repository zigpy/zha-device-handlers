"""ZHA Quirk (v2) for Stello STLO-23 water heater control.

Adds manufacturer attributes:
- 0x0001: uint8_t = 50, security high temp threshold Celsius (rwp)
- 0x0003: uint16_t = 1200 high temp duration in seconds (rwp)
- 0x0005: uint8_t Current temperature, Celsius (rp)
- 0x0006: uint8_t = 1 deprecated (rwp)
- 0x0007: uint8_t = 49, security low temp threshold Celsius (rwp)
"""

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    QuirkBuilder,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfTemperature,
)
from zhaquirks.builder.metadata import ReportingConfig
from zhaquirks.clusters import CustomCluster

STELLO_MANUFACTURER_ID = 4759

# ──────────────────────────────────────────────────────────────
# Custom Temperature cluster
# ──────────────────────────────────────────────────────────────


class STLO23TemperatureCluster(CustomCluster):
    """Custom Stello temperature cluster."""

    manufacturer_id_override = STELLO_MANUFACTURER_ID
    cluster_id = 0xFC02
    ep_attribute = "stlo23_temperature_cluster"

    class AttributeDefs(BaseAttributeDefs):
        """Vendor-specific attributes.

        - 0x0001: uint8_t = 50, security high temp threshold Celsius (rwp)
        - 0x0003: uint16_t = 1200 high temp duration in seconds (rwp)
        - 0x0005: uint8_t Current temperature, Celsius (rp)
        - 0x0006: uint8_t = 1 deprecated (rwp)
        - 0x0007: uint8_t = 49, security low temp threshold Celsius (rwp)
        """

        # 0x0001: uint8_t = 50, security high temp threshold Celsius (rwp)
        high_temp_threshold = ZCLAttributeDef(
            id=0x0001,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=STELLO_MANUFACTURER_ID,
        )
        # 0x0003: uint16_t = 1200 High temp duration in seconds (rwp)
        high_temp_duration = ZCLAttributeDef(
            id=0x0003,
            type=t.uint16_t,
            access="rwp",
            manufacturer_code=STELLO_MANUFACTURER_ID,
        )
        # 0x0005: uint8_t Current temperature, Celsius (rp)
        current_temperature = ZCLAttributeDef(
            id=0x0005,
            type=t.uint8_t,
            access="rp",
            manufacturer_code=STELLO_MANUFACTURER_ID,
        )
        # 0x0006: uint8_t = 1 deprecated (rwp)
        deprecated_0x0006 = ZCLAttributeDef(
            id=0x0006,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=STELLO_MANUFACTURER_ID,
        )
        # 0x0007: uint8_t = 49, security low temp threshold Celsius (rwp)
        low_temp_threshold = ZCLAttributeDef(
            id=0x0007,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=STELLO_MANUFACTURER_ID,
        )


(
    QuirkBuilder("Stello", "STLO-23")
    .replaces(STLO23TemperatureCluster)
    # Current temperature
    .sensor(
        attribute_name=STLO23TemperatureCluster.AttributeDefs.current_temperature.name,
        cluster_id=STLO23TemperatureCluster.cluster_id,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfTemperature.CELSIUS,
        suggested_display_precision=0,
        reporting_config=ReportingConfig(
            min_interval=60, max_interval=300, reportable_change=1
        ),
        translation_key="temperature",
        fallback_name="Temperature",
    )
    .add_to_registry()
)
