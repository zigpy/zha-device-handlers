"""Frient Electricity Meter Interface Norwegian HAN."""

from __future__ import annotations

from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.smartenergy import Metering

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster


class FrientMetering(CustomCluster, Metering):
    """Frient EMI Norwegian HAN Metering cluster definition.

    The device also has a manufacturer-specific "interface mode" attribute with the
    divisor's ID (0x0302), reported with the manufacturer-specific bit set. Since
    zigpy 0.91, such reports no longer update the ZCL divisor, so they aren't
    filtered anymore.

    The divisor is still forced to 1000, the fixed value from the technical manual.
    Installs from before zigpy 0.91 can have the interface mode value (512) cached as
    the divisor, and it's unverified what the device answers to a plain divisor read.
    """

    _CONSTANT_ATTRIBUTES = {Metering.AttributeDefs.divisor.id: 1000}


class FrientElectricalMeasurement(CustomCluster, ElectricalMeasurement):
    """Frient EMI Norwegian HAN Electrical Measurement cluster definition.

    The device reports the total active power in W and has no AC power multiplier
    or divisor. Without them, ZHA scales the total active power with the power
    divisor, which the technical manual fixes to 1000, so it would show 1/1000 of
    the value.
    """

    _CONSTANT_ATTRIBUTES = {
        ElectricalMeasurement.AttributeDefs.ac_power_multiplier.id: 1,
        ElectricalMeasurement.AttributeDefs.ac_power_divisor.id: 1,
    }


(
    QuirkBuilder("frient A/S", "EMIZB-132")
    .replaces(FrientMetering, endpoint_id=2)
    .replaces(FrientElectricalMeasurement, endpoint_id=2)
    # The device reports the same value as total active power and as instantaneous
    # demand, so "Total power" is disabled by default as a duplicate
    .change_entity_metadata(
        endpoint_id=2,
        cluster_id=ElectricalMeasurement.cluster_id,
        unique_id_suffix="total_active_power",
        new_entity_registry_enabled_default=False,
    )
    .add_to_registry()
)
