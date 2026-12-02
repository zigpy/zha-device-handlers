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
    .button_event(
        events=_hold_events(endpoint_id=4, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=4,
        unique_id_suffix="button_1",
        translation_key="button_numbered",
        translation_placeholders={"number": "1"},
        fallback_name="Button 1",
    )
    .button_event(
        events=_hold_events(endpoint_id=4, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=4,
        unique_id_suffix="button_2",
        translation_key="button_numbered",
        translation_placeholders={"number": "2"},
        fallback_name="Button 2",
    )
    .button_event(
        events=_hold_events(endpoint_id=3, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=3,
        unique_id_suffix="button_3",
        translation_key="button_numbered",
        translation_placeholders={"number": "3"},
        fallback_name="Button 3",
    )
    .button_event(
        events=_hold_events(endpoint_id=3, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=3,
        unique_id_suffix="button_4",
        translation_key="button_numbered",
        translation_placeholders={"number": "4"},
        fallback_name="Button 4",
    )
    .button_event(
        events=_hold_events(endpoint_id=2, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=2,
        unique_id_suffix="button_5",
        translation_key="button_numbered",
        translation_placeholders={"number": "5"},
        fallback_name="Button 5",
    )
    .button_event(
        events=_hold_events(endpoint_id=2, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=2,
        unique_id_suffix="button_6",
        translation_key="button_numbered",
        translation_placeholders={"number": "6"},
        fallback_name="Button 6",
    )
    .button_event(
        events=_hold_events(endpoint_id=1, move_mode=LevelControl.MoveMode.Up),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=1,
        unique_id_suffix="button_7",
        translation_key="button_numbered",
        translation_placeholders={"number": "7"},
        fallback_name="Button 7",
    )
    .button_event(
        events=_hold_events(endpoint_id=1, move_mode=LevelControl.MoveMode.Down),
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=1,
        unique_id_suffix="button_8",
        translation_key="button_numbered",
        translation_placeholders={"number": "8"},
        fallback_name="Button 8",
    )
    .add_to_registry()
)
