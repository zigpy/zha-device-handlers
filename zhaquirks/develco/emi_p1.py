"""Frient Electricity Meter Interface P1 variant.

Endpoint 2 is the electricity meter. Endpoints 64 to 67 are for other meters connected
to it, e.g. a gas meter. ZHA creates no metering entities for the unused ones, as their
unit of measure is invalid (0xFF).
"""

from zha.application.platforms.sensor import (
    Tier1SmartEnergySummation,
    Tier2SmartEnergySummation,
)
from zigpy.zcl.clusters.smartenergy import Metering

from zhaquirks import PowerConfigurationCluster
from zhaquirks.builder import QuirkBuilder

(
    QuirkBuilder("frient A/S", "EMIZB-151")
    # The suffixes include the cluster ID (1794) to match the unique IDs ZHA gives these
    # sensors when it creates them itself.
    .adds_entity(
        Tier1SmartEnergySummation,
        endpoint_id=2,
        cluster_id=Metering.cluster_id,
        unique_id_suffix="1794-tier1_summation_delivered",
    )
    .adds_entity(
        Tier2SmartEnergySummation,
        endpoint_id=2,
        cluster_id=Metering.cluster_id,
        unique_id_suffix="1794-tier2_summation_delivered",
    )
    # No need for battery entity as the device is powered from the meter.
    .prevent_default_entity_creation(
        endpoint_id=2,
        cluster_id=PowerConfigurationCluster.cluster_id,
    )
    .add_to_registry()
)
