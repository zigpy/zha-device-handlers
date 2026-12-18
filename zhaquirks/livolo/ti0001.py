"""Quirks v2 definition for the Livolo ``TI0001`` wall switches.

All devices are controlled on endpoint 6.  The quirk replaces the standard
PowerConfiguration cluster (0x0001) with
:class:`~zhaquirks.livolo.cluster.LivoloPowerConfiguration`, which parses the
proprietary Livolo frames and exposes them as virtual ZCL attributes so that
regular ZHA entities can be bound to them.
"""

from __future__ import annotations

from zigpy.zcl.clusters.general import LevelControl, OnOff

from zhaquirks.builder import EntityType, QuirkBuilder

from . import (
    CLUSTER_POWER_CONFIGURATION,
    LIVOLO_ENDPOINT_ID,
    MAX_MODEL_PADDING,
    MODEL_IDS,
)
from .cluster import LivoloPowerConfiguration
from .device import LivoloDevice
from .zha_device import LivoloZhaDevice


def _add_switch(
    builder: QuirkBuilder,
    name: str,
    fallback_name: str,
) -> QuirkBuilder:
    """Add a gang switch entity."""
    return builder.switch(
        attribute_name=name,
        cluster_id=CLUSTER_POWER_CONFIGURATION,
        endpoint_id=LIVOLO_ENDPOINT_ID,
        entity_type=EntityType.STANDARD,
        translation_key=f"livolo_{name}",
        fallback_name=fallback_name,
    )


def _base() -> QuirkBuilder:
    """Create a builder with the shared cluster/device setup.

    The Livolo cluster is renamed (``livolo_power``), so ZHA excludes it from
    the standard cluster matching and never creates battery/voltage entities
    for it.  Do **not** add ``prevent_default_entity_creation(cluster_id=1)``:
    entity filters are applied to every discovered entity, including the ones
    below, and would remove all of them.
    """
    return (
        QuirkBuilder()
        .adds_endpoint(LIVOLO_ENDPOINT_ID)
        .adds(LivoloPowerConfiguration, endpoint_id=LIVOLO_ENDPOINT_ID)
        .adds(OnOff.cluster_id, endpoint_id=LIVOLO_ENDPOINT_ID)
        .adds(LevelControl.cluster_id, endpoint_id=LIVOLO_ENDPOINT_ID)
        .prevent_default_entity_creation(cluster_id=OnOff.cluster_id)
        .prevent_default_entity_creation(cluster_id=LevelControl.cluster_id)
        .command_button(
            command_name="refresh",
            cluster_id=CLUSTER_POWER_CONFIGURATION,
            endpoint_id=LIVOLO_ENDPOINT_ID,
            entity_type=EntityType.STANDARD,
            translation_key="livolo_refresh",
            fallback_name="Refresh",
        )
        .skip_configuration()
        .zigpy_device_class(LivoloDevice)
        .zha_device_class(LivoloZhaDevice)
    )


def _for_models(builder: QuirkBuilder, *models: str) -> QuirkBuilder:
    """Register a quirk for every trailing-space variant of the model ids."""
    for model in models:
        for padding in range(MAX_MODEL_PADDING + 1):
            builder = builder.applies_to(None, model + " " * padding)
    return builder


# The tested one gang and two gang units both report ``TI0001`` (padded with
# spaces).  The generic quirk exposes the two gangs the tested firmware
# supports; the second one is inert on a one gang unit.
(
    _for_models(
        _add_switch(
            _add_switch(_base(), "left", "Left"),
            "right",
            "Right",
        ),
        *MODEL_IDS,
    ).add_to_registry()
)
