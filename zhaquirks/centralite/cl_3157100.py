"""Quirk for the Centralite Pearl 3157100 thermostat."""

from zigpy.zcl.clusters.hvac import Fan

from zhaquirks import PowerConfigurationCluster
from zhaquirks.builder import QuirkBuilder
from zhaquirks.centralite import CENTRALITE
from zhaquirks.clusters import CustomCluster


class CentraliteFanCluster(CustomCluster, Fan):
    """Fan cluster that only offers the fan modes the thermostat supports.

    The thermostat reports the ZCL default fan mode sequence (Low/Med/High/Auto),
    but it only accepts On and Auto and rejects the speeds with INVALID_VALUE.
    """

    _CONSTANT_ATTRIBUTES = {
        Fan.AttributeDefs.fan_mode_sequence.id: Fan.FanModeSequence.On_Auto,
    }


(
    QuirkBuilder(CENTRALITE, "3157100")
    .applies_to("Centralite", "3157100")
    .applies_to(CENTRALITE, "3157100-E")
    .applies_to("Centralite", "3157100-E")
    .replaces(PowerConfigurationCluster)
    .replaces(CentraliteFanCluster)
    .add_to_registry()
)
