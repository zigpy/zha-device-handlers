"""Quirk for the Centralite Pearl 3157100 thermostat."""

from zhaquirks import PowerConfigurationCluster
from zhaquirks.builder import QuirkBuilder
from zhaquirks.centralite import CENTRALITE

(
    QuirkBuilder(CENTRALITE, "3157100")
    .applies_to("Centralite", "3157100")
    .applies_to(CENTRALITE, "3157100-E")
    .applies_to("Centralite", "3157100-E")
    .replaces(PowerConfigurationCluster)
    .add_to_registry()
)
