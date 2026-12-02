"""Namron 8-button wireless remote (4512772 white / 4512773 black)."""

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


def _hold_events(
    endpoint_id: int, move_mode: LevelControl.MoveMode
) -> list[ButtonEvent]:
    """Return the hold events of a button on the given endpoint.

    Each of the 4 rocker channels is its own endpoint. Holding its on-side button
    starts a move up, holding its off-side button a move down, and releasing either
    stops it. The stop doesn't tell the two buttons apart, so it ends the hold of the
    held one. The short press (`on` / `off`) is left out, as it isn't confirmed when
    in the press the remote sends it.
    """
    return [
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
    ]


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
    .numbered_button_event(
        number=1,
        events=_hold_events(endpoint_id=4, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=4,
    )
    .numbered_button_event(
        number=2,
        events=_hold_events(endpoint_id=4, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=4,
    )
    .numbered_button_event(
        number=3,
        events=_hold_events(endpoint_id=3, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=3,
    )
    .numbered_button_event(
        number=4,
        events=_hold_events(endpoint_id=3, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=3,
    )
    .numbered_button_event(
        number=5,
        events=_hold_events(endpoint_id=2, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=2,
    )
    .numbered_button_event(
        number=6,
        events=_hold_events(endpoint_id=2, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=2,
    )
    .numbered_button_event(
        number=7,
        events=_hold_events(endpoint_id=1, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=1,
    )
    .numbered_button_event(
        number=8,
        events=_hold_events(endpoint_id=1, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=1,
    )
    .add_to_registry()
)
