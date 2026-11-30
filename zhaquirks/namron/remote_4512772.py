"""Namron 8-button wireless remote (4512772 white / 4512773 black)."""

from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import LevelControl, OnOff, Ota, PowerConfiguration

from zhaquirks.builder import ButtonEvent, ButtonEventType, QuirkBuilder
from zhaquirks.const import (
    BUTTON_1,
    BUTTON_2,
    BUTTON_3,
    BUTTON_4,
    BUTTON_5,
    BUTTON_6,
    BUTTON_7,
    BUTTON_8,
    CLUSTER_ID,
    COMMAND,
    COMMAND_MOVE_ON_OFF,
    COMMAND_OFF,
    COMMAND_ON,
    COMMAND_STOP_ON_OFF,
    ENDPOINT_ID,
    LONG_PRESS,
    LONG_RELEASE,
    PARAMS,
    SHORT_PRESS,
)

# (endpoint_id, "on"-side button, "off"-side button) - 4 rocker channels,
# each its own endpoint with a standard OnOff + LevelControl pair.
# Endpoint 1 is physically the rightmost channel, endpoint 4 the leftmost.
CHANNELS = (
    (4, BUTTON_1, BUTTON_2),
    (3, BUTTON_3, BUTTON_4),
    (2, BUTTON_5, BUTTON_6),
    (1, BUTTON_7, BUTTON_8),
)

# Stop carries no direction, so releasing either button reports the same
# command/cluster/endpoint. Both buttons get an identical release trigger
# dict so each is individually selectable (see paulmann/fourbtnremote.py
# for the same pattern on this manufacturer's other remotes).
_TRIGGERS = {
    key: value
    for endpoint_id, on_button, off_button in CHANNELS
    for key, value in (
        (
            (SHORT_PRESS, on_button),
            {
                COMMAND: COMMAND_ON,
                ENDPOINT_ID: endpoint_id,
                CLUSTER_ID: OnOff.cluster_id,
            },
        ),
        (
            (SHORT_PRESS, off_button),
            {
                COMMAND: COMMAND_OFF,
                ENDPOINT_ID: endpoint_id,
                CLUSTER_ID: OnOff.cluster_id,
            },
        ),
        (
            (LONG_PRESS, on_button),
            {
                COMMAND: COMMAND_MOVE_ON_OFF,
                ENDPOINT_ID: endpoint_id,
                CLUSTER_ID: LevelControl.cluster_id,
                PARAMS: {"move_mode": LevelControl.MoveMode.Up},
            },
        ),
        (
            (LONG_PRESS, off_button),
            {
                COMMAND: COMMAND_MOVE_ON_OFF,
                ENDPOINT_ID: endpoint_id,
                CLUSTER_ID: LevelControl.cluster_id,
                PARAMS: {"move_mode": LevelControl.MoveMode.Down},
            },
        ),
        (
            (LONG_RELEASE, on_button),
            {
                COMMAND: COMMAND_STOP_ON_OFF,
                ENDPOINT_ID: endpoint_id,
                CLUSTER_ID: LevelControl.cluster_id,
            },
        ),
        (
            (LONG_RELEASE, off_button),
            {
                COMMAND: COMMAND_STOP_ON_OFF,
                ENDPOINT_ID: endpoint_id,
                CLUSTER_ID: LevelControl.cluster_id,
            },
        ),
    )
}


namron_remote = (
    QuirkBuilder("NAMRON AS", "4512772")
    .applies_to("NAMRON AS", "4512773")
    .device_automation_triggers(_TRIGGERS)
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
)

# Holding a button starts a move (the on-side button up, the off-side button down).
# As for this manufacturer's other remotes, the short press is left out, as it is
# not confirmed when in the press the remote sends it. The stop does not tell the
# two buttons of a channel apart, so it is classified by the hold.
for index, (endpoint_id, on_button, off_button) in enumerate(CHANNELS):
    for number, button in enumerate((on_button, off_button), start=2 * index + 1):
        namron_remote.button_event(
            events=[
                ButtonEvent(
                    event_type=ButtonEventType.LONG_PRESS_START,
                    trigger=(LONG_PRESS, button),
                ),
                ButtonEvent(
                    event_type=ButtonEventType.LONG_PRESS_END,
                    trigger=(LONG_RELEASE, button),
                    while_held=True,
                ),
            ],
            cluster_id=OnOff.cluster_id,
            cluster_type=ClusterType.Client,
            endpoint_id=endpoint_id,
            unique_id_suffix=f"button_{number}",
            translation_key="button_numbered",
            translation_placeholders={"number": str(number)},
            fallback_name=f"Button {number}",
        )

namron_remote.add_to_registry()
