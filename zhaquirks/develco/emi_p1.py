"""Frient Electricity Meter Interface P1 variant."""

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
    # These endpoints are duplicates and completely broken: each one is a "mirror" of
    # endpoint 2 and will set up duplicate attribute reporting for every attribute, the
    # attribute reports will instead be emitted from endpoint 2!
    .prevent_default_entity_creation(endpoint_id=64)
    .prevent_default_entity_creation(endpoint_id=65)
    .prevent_default_entity_creation(endpoint_id=66)
    .prevent_default_entity_creation(endpoint_id=67)
    # No need for battery entity as the device is powered from the meter.
    .prevent_default_entity_creation(
        endpoint_id=2,
        cluster_id=PowerConfigurationCluster.cluster_id,
    )
    .add_to_registry()
)
