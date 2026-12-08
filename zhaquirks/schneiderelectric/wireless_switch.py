"""Quirk for the Schneider Electric FLS/AIRLINK/4 wireless wall switch."""

from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import LevelControl, OnOff, PowerConfiguration

from zhaquirks.builder import ButtonEvent, ButtonEventType, QuirkBuilder
from zhaquirks.const import (
    CLUSTER_ID,
    COMMAND,
    COMMAND_MOVE,
    COMMAND_MOVE_ON_OFF,
    COMMAND_OFF,
    COMMAND_ON,
    COMMAND_STOP,
    DIM_DOWN,
    DIM_UP,
    ENDPOINT_ID,
    LEFT,
    LONG_RELEASE,
    RIGHT,
    TURN_OFF,
    TURN_ON,
)
from zhaquirks.schneiderelectric import SE_MANUF_NAME

# Battery-powered remote with two rockers. Each rocker sends on/off on a short
# press (OnOff) and level move/stop on a long press/release (LevelControl).
LEFT_EP = 22
RIGHT_EP = 21

(
    QuirkBuilder(SE_MANUF_NAME, "FLS/AIRLINK/4")
    .device_automation_triggers(
        {
            # Left rocker (endpoint 22)
            (TURN_ON, LEFT): {
                COMMAND: COMMAND_ON,
                CLUSTER_ID: OnOff.cluster_id,
                ENDPOINT_ID: LEFT_EP,
            },
            (TURN_OFF, LEFT): {
                COMMAND: COMMAND_OFF,
                CLUSTER_ID: OnOff.cluster_id,
                ENDPOINT_ID: LEFT_EP,
            },
            (DIM_UP, LEFT): {
                COMMAND: COMMAND_MOVE_ON_OFF,
                CLUSTER_ID: LevelControl.cluster_id,
                ENDPOINT_ID: LEFT_EP,
            },
            (DIM_DOWN, LEFT): {
                COMMAND: COMMAND_MOVE,
                CLUSTER_ID: LevelControl.cluster_id,
                ENDPOINT_ID: LEFT_EP,
            },
            (LONG_RELEASE, LEFT): {
                COMMAND: COMMAND_STOP,
                CLUSTER_ID: LevelControl.cluster_id,
                ENDPOINT_ID: LEFT_EP,
            },
            # Right rocker (endpoint 21)
            (TURN_ON, RIGHT): {
                COMMAND: COMMAND_ON,
                CLUSTER_ID: OnOff.cluster_id,
                ENDPOINT_ID: RIGHT_EP,
            },
            (TURN_OFF, RIGHT): {
                COMMAND: COMMAND_OFF,
                CLUSTER_ID: OnOff.cluster_id,
                ENDPOINT_ID: RIGHT_EP,
            },
            (DIM_UP, RIGHT): {
                COMMAND: COMMAND_MOVE_ON_OFF,
                CLUSTER_ID: LevelControl.cluster_id,
                ENDPOINT_ID: RIGHT_EP,
            },
            (DIM_DOWN, RIGHT): {
                COMMAND: COMMAND_MOVE,
                CLUSTER_ID: LevelControl.cluster_id,
                ENDPOINT_ID: RIGHT_EP,
            },
            (LONG_RELEASE, RIGHT): {
                COMMAND: COMMAND_STOP,
                CLUSTER_ID: LevelControl.cluster_id,
                ENDPOINT_ID: RIGHT_EP,
            },
        }
    )
    # Expose a single battery entity: keep endpoint 21 (the main endpoint, which
    # also carries poll control and OTA) and hide the redundant ones.
    .prevent_default_entity_creation(
        endpoint_id=LEFT_EP, cluster_id=PowerConfiguration.cluster_id
    )
    .prevent_default_entity_creation(
        endpoint_id=23, cluster_id=PowerConfiguration.cluster_id
    )
    .prevent_default_entity_creation(
        endpoint_id=24, cluster_id=PowerConfiguration.cluster_id
    )
    # Each half of each rocker is a button. Per Schneider's Zigbee interface spec
    # for this switch (Dimmer switch action), nothing is sent when a half goes down:
    # on/off is sent on a short release, a move once the hold is long (a repeated
    # move fires once), and a stop on the release after it, the same for both
    # halves of a rocker. Left and right follow the Odace / Unica layout; on an
    # LK Fuga frame endpoint 21 is the top row and endpoint 22 the bottom row.
    .button_event(
        events=[
            ButtonEvent(
                event_type=ButtonEventType.PRESS_END,
                trigger=(TURN_ON, LEFT),
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(DIM_UP, LEFT),
                repeats=True,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                trigger=(LONG_RELEASE, LEFT),
                while_held=True,
            ),
        ],
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=LEFT_EP,
        unique_id_suffix="button_left_top",
        translation_key="rocker_top",
        translation_placeholders={"rocker": "left"},
        fallback_name="Rocker left top",
    )
    .button_event(
        events=[
            ButtonEvent(
                event_type=ButtonEventType.PRESS_END,
                trigger=(TURN_OFF, LEFT),
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(DIM_DOWN, LEFT),
                repeats=True,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                trigger=(LONG_RELEASE, LEFT),
                while_held=True,
            ),
        ],
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=LEFT_EP,
        unique_id_suffix="button_left_bottom",
        translation_key="rocker_bottom",
        translation_placeholders={"rocker": "left"},
        fallback_name="Rocker left bottom",
    )
    .button_event(
        events=[
            ButtonEvent(
                event_type=ButtonEventType.PRESS_END,
                trigger=(TURN_ON, RIGHT),
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(DIM_UP, RIGHT),
                repeats=True,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                trigger=(LONG_RELEASE, RIGHT),
                while_held=True,
            ),
        ],
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=RIGHT_EP,
        unique_id_suffix="button_right_top",
        translation_key="rocker_top",
        translation_placeholders={"rocker": "right"},
        fallback_name="Rocker right top",
    )
    .button_event(
        events=[
            ButtonEvent(
                event_type=ButtonEventType.PRESS_END,
                trigger=(TURN_OFF, RIGHT),
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(DIM_DOWN, RIGHT),
                repeats=True,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                trigger=(LONG_RELEASE, RIGHT),
                while_held=True,
            ),
        ],
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        endpoint_id=RIGHT_EP,
        unique_id_suffix="button_right_bottom",
        translation_key="rocker_bottom",
        translation_placeholders={"rocker": "right"},
        fallback_name="Rocker right bottom",
    )
    .add_to_registry()
)
