"""Linxura Aura Smart Button with twelve buttons and standard battery reporting."""

from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.security import IasZone

from zhaquirks.builder import ButtonEvent, ButtonEventType, QuirkBuilder
from zhaquirks.const import CLUSTER_ID, COMMAND, DOUBLE_PRESS, LONG_PRESS, SHORT_PRESS
from zhaquirks.linxura import LINXURA
from zhaquirks.linxura.button import LinxuraIASCluster


class LinxuraAuraIASCluster(LinxuraIASCluster):
    """Decode Aura's twelve buttons using the Linxura IAS event format."""

    button_count = 12


builder = (
    QuirkBuilder(LINXURA, "Aura Smart Button")
    .replaces(LinxuraAuraIASCluster)
    .device_automation_triggers(
        {
            (press_type, f"button_{button}"): {
                COMMAND: f"button_{button}_{press_type}",
                CLUSTER_ID: IasZone.cluster_id,
            }
            for press_type in (SHORT_PRESS, DOUBLE_PRESS, LONG_PRESS)
            for button in range(1, 13)
        }
    )
)

# Each button tells single from double presses and reports the hold threshold
# while the button is still held.
for button in range(1, 13):
    builder.button_event_numbered(
        number=button,
        events=[
            ButtonEvent(
                event_type=ButtonEventType.SINGLE_PRESS,
                trigger=(SHORT_PRESS, f"button_{button}"),
            ),
            ButtonEvent(
                event_type=ButtonEventType.MULTI_PRESS,
                trigger=(DOUBLE_PRESS, f"button_{button}"),
                press_count=2,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(LONG_PRESS, f"button_{button}"),
            ),
        ],
        cluster_id=IasZone.cluster_id,
        cluster_type=ClusterType.Server,
    )

builder.add_to_registry()
