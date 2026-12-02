"""Namron 8-button wireless remote (4512772 white / 4512773 black)."""

from typing import Any

from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import LevelControl, OnOff, Ota, PowerConfiguration

from zhaquirks.builder import ButtonEvent, ButtonEventType, QuirkBuilder
from zhaquirks.const import (
    CLUSTER_ID,
    COMMAND,
    COMMAND_MOVE_ON_OFF,
    COMMAND_STOP_ON_OFF,
    ENDPOINT_ID,
    PARAMS,
)


def _button(
    number: int, endpoint_id: int, move_mode: LevelControl.MoveMode
) -> dict[str, Any]:
    """Return the button event entity of a button.

    Each of the 4 rocker channels is its own endpoint. Holding its on-side button
    starts a move up, holding its off-side button a move down, and releasing either
    stops it. The stop doesn't tell the two buttons apart, so it ends the hold of the
    held one. The short press (`on` / `off`) is left out, as it isn't confirmed when
    in the press the remote sends it.
    """
    return {
        "events": [
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                event_data={
                    COMMAND: COMMAND_MOVE_ON_OFF,
                    CLUSTER_ID: LevelControl.cluster_id,
                    ENDPOINT_ID: endpoint_id,
                    PARAMS: {"move_mode": move_mode},
                },
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                event_data={
                    COMMAND: COMMAND_STOP_ON_OFF,
                    CLUSTER_ID: LevelControl.cluster_id,
                    ENDPOINT_ID: endpoint_id,
                },
                while_held=True,
            ),
        ],
        "cluster_id": OnOff.cluster_id,
        "cluster_type": ClusterType.Client,
        "endpoint_id": endpoint_id,
        "unique_id_suffix": f"button_{number}",
        "translation_key": "button_numbered",
        "translation_placeholders": {"number": str(number)},
        "fallback_name": f"Button {number}",
    }


(
    QuirkBuilder("NAMRON AS", "4512772")
    .applies_to("NAMRON AS", "4512773")
    # Endpoints 2-4 mirror endpoint 1's battery/firmware exactly (same one
    # physical battery and firmware image), so only keep the entities on 1.
    .prevent_default_entity_creation(
        endpoint_id=2, cluster_id=PowerConfiguration.cluster_id
    )
    .prevent_default_entity_creation(
        endpoint_id=2, cluster_id=Ota.cluster_id, cluster_type=ClusterType.Client
    )
    .prevent_default_entity_creation(
        endpoint_id=3, cluster_id=PowerConfiguration.cluster_id
    )
    .prevent_default_entity_creation(
        endpoint_id=3, cluster_id=Ota.cluster_id, cluster_type=ClusterType.Client
    )
    .prevent_default_entity_creation(
        endpoint_id=4, cluster_id=PowerConfiguration.cluster_id
    )
    .prevent_default_entity_creation(
        endpoint_id=4, cluster_id=Ota.cluster_id, cluster_type=ClusterType.Client
    )
    # Endpoint 1 is physically the rightmost channel (buttons 7 / 8), endpoint 4 the
    # leftmost (buttons 1 / 2). The odd buttons are the on side of their channel.
    .button_event(**_button(1, endpoint_id=4, move_mode=LevelControl.MoveMode.Up))
    .button_event(**_button(2, endpoint_id=4, move_mode=LevelControl.MoveMode.Down))
    .button_event(**_button(3, endpoint_id=3, move_mode=LevelControl.MoveMode.Up))
    .button_event(**_button(4, endpoint_id=3, move_mode=LevelControl.MoveMode.Down))
    .button_event(**_button(5, endpoint_id=2, move_mode=LevelControl.MoveMode.Up))
    .button_event(**_button(6, endpoint_id=2, move_mode=LevelControl.MoveMode.Down))
    .button_event(**_button(7, endpoint_id=1, move_mode=LevelControl.MoveMode.Up))
    .button_event(**_button(8, endpoint_id=1, move_mode=LevelControl.MoveMode.Down))
    .add_to_registry()
)
