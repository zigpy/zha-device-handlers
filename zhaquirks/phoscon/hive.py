"""Phoscon Hive portable lamp."""

from zigpy.zcl.clusters.general import PowerConfiguration

from zhaquirks.builder import (
    PERCENTAGE,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
    SensorDeviceClass,
    SensorStateClass,
)

(
    QuirkBuilder("Phoscon", "Hive")
    # The lamp has a rechargeable battery, but its node descriptor claims it is
    # mains powered, so ZHA does not create the standard battery sensor
    .sensor(
        attribute_name=PowerConfiguration.AttributeDefs.battery_percentage_remaining.name,
        cluster_id=PowerConfiguration.cluster_id,
        endpoint_id=1,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        unit=PERCENTAGE,
        divisor=2,  # ZCL reports battery in units of 0.5%, so 200 => 100%
        fallback_name="Battery",
        unique_id_suffix="battery",
        entity_type=EntityType.DIAGNOSTIC,
        # Raw units are 0.5 %, so a change of 2 is 1 %
        reporting_config=ReportingConfig(
            min_interval=3600, max_interval=14400, reportable_change=2
        ),
    )
    .add_to_registry()
)
