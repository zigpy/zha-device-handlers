"""IKEA KAJPLATS white spectrum bulbs."""

from zha.application.platforms.light import ForceOnLight, Light
from zigpy.zcl.clusters.general import OnOff

from zhaquirks.builder import QuirkBuilder

KAJPLATS_MANUFACTURER = "LED Light0x07C2"


# Firmware 1.1.20 only turns the bulb on with `move_to_level_with_on_off` when the
# level goes up, so ZHA also sends `on()` when turning the light on with a brightness.
(
    QuirkBuilder(KAJPLATS_MANUFACTURER, "KAJPLATS E26 WS globe 450lm")
    .applies_to(KAJPLATS_MANUFACTURER, "KAJPLATS E27 WS globe 470lm")
    .replaces_entity(
        Light,
        ForceOnLight,
        endpoint_id=1,
        cluster_id=OnOff.cluster_id,
    )
    .add_to_registry()
)
