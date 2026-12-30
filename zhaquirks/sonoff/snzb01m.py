"""SONOFF SNZB-01M 4-button wireless switch quirk."""

import zigpy.types as t
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import LevelControl, OnOffConfiguration
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks import CustomCluster
from zhaquirks.builder import ButtonEvent, ButtonEventType, EntityType, QuirkBuilder
from zhaquirks.const import (
    BUTTON_1,
    BUTTON_2,
    BUTTON_3,
    BUTTON_4,
    CLUSTER_ID,
    COMMAND,
    COMMAND_DOUBLE,
    COMMAND_HOLD,
    COMMAND_SINGLE,
    COMMAND_STOP,
    COMMAND_TRIPLE,
    DOUBLE_PRESS,
    ENDPOINT_ID,
    LONG_PRESS,
    SHORT_PRESS,
    TRIPLE_PRESS,
    ZHA_SEND_EVENT,
)

BUTTONS = {
    1: BUTTON_1,
    2: BUTTON_2,
    3: BUTTON_3,
    4: BUTTON_4,
}

ACTION_MAP = {
    1: COMMAND_SINGLE,
    2: COMMAND_DOUBLE,
    3: COMMAND_HOLD,
    4: COMMAND_TRIPLE,
}

# Firmware 1.1.1 adds the On/Off Switch Configuration cluster to each button's
# endpoint, so a bound press can send On/Off, Off/On or Toggle.
SNZB01M_SWITCH_ACTIONS_FW_VERSION = 0x00001101

TRIGGER_MAP = {
    COMMAND_SINGLE: SHORT_PRESS,
    COMMAND_DOUBLE: DOUBLE_PRESS,
    COMMAND_HOLD: LONG_PRESS,
    COMMAND_TRIPLE: TRIPLE_PRESS,
}


class SonoffButtonCluster(CustomCluster):
    """Sonoff button cluster for handling button events."""

    cluster_id = 0xFC12
    ep_attribute = "sonoff_button_cluster"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions for the Sonoff button cluster."""

        key_action_event = ZCLAttributeDef(
            id=0x0000,
            type=t.uint8_t,
            manufacturer_code=None,
        )

    def _update_attribute(self, attrid, value):
        super()._update_attribute(attrid, value)
        if attrid == self.AttributeDefs.key_action_event.id:
            action = ACTION_MAP.get(value)
            if action:
                self.listener_event(ZHA_SEND_EVENT, action, {})


# base for both firmware variants below, holding what applies to every firmware
# version. It is only cloned from, never added to the registry itself.
snzb01m_quirk = (
    QuirkBuilder("SONOFF", "SNZB-01M")
    .replaces(SonoffButtonCluster, endpoint_id=1)
    .replaces(SonoffButtonCluster, endpoint_id=2)
    .replaces(SonoffButtonCluster, endpoint_id=3)
    .replaces(SonoffButtonCluster, endpoint_id=4)
    .device_automation_triggers(
        {
            # (SHORT_PRESS, "button_1"): {COMMAND: COMMAND_SINGLE, ENDPOINT_ID: 1},
            # ...
            (trigger, button): {COMMAND: command, ENDPOINT_ID: ep}
            for ep, button in BUTTONS.items()
            for command, trigger in TRIGGER_MAP.items()
        }
    )
)

# Each button counts its presses, so its single press is a resolved gesture. The
# long press is one event, sent once when the hold reaches its threshold, so it
# starts the hold. The button sends no release on this cluster, but while held it
# also dims with Level control steps from its endpoint and stops them on release
# (seen on button 1 with firmware 0x00001100), so that stop ends the hold. The hold
# isn't marked to repeat, as a lost stop would then swallow the next hold.
for ep, button in BUTTONS.items():
    snzb01m_quirk.button_event_numbered(
        number=ep,
        events=[
            ButtonEvent(
                event_type=ButtonEventType.SINGLE_PRESS,
                trigger=(SHORT_PRESS, button),
            ),
            ButtonEvent(
                event_type=ButtonEventType.MULTI_PRESS,
                trigger=(DOUBLE_PRESS, button),
                press_count=2,
            ),
            ButtonEvent(
                event_type=ButtonEventType.MULTI_PRESS,
                trigger=(TRIPLE_PRESS, button),
                press_count=3,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(LONG_PRESS, button),
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                event_data={
                    COMMAND: COMMAND_STOP,
                    CLUSTER_ID: LevelControl.cluster_id,
                    ENDPOINT_ID: ep,
                },
                while_held=True,
            ),
        ],
        cluster_id=SonoffButtonCluster.cluster_id,
        cluster_type=ClusterType.Server,
        endpoint_id=ep,
    )

(
    # firmware before 1.1.1, and devices not reporting a firmware version at all
    snzb01m_quirk.clone(omit_man_model_data=False)
    .firmware_version_filter(
        max_version=SNZB01M_SWITCH_ACTIONS_FW_VERSION, allow_missing=True
    )
    .add_to_registry()
)

snzb01m_switch_actions_quirk = snzb01m_quirk.clone(
    omit_man_model_data=False
).firmware_version_filter(
    min_version=SNZB01M_SWITCH_ACTIONS_FW_VERSION, allow_missing=False
)
# 1.1.1 and newer: what each button sends to its bindings
for ep in BUTTONS:
    snzb01m_switch_actions_quirk.enum(
        attribute_name=OnOffConfiguration.AttributeDefs.switch_actions.name,
        enum_class=OnOffConfiguration.SwitchActions,
        cluster_id=OnOffConfiguration.cluster_id,
        endpoint_id=ep,
        entity_type=EntityType.CONFIG,
        translation_key="switch_actions",
        fallback_name="Switch actions",
    )
snzb01m_switch_actions_quirk.add_to_registry()
