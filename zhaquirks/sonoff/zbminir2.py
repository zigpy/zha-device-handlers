"""Sonoff ZBMINIR2 and MINI-ZBD - Zigbee Switches."""

from zigpy import types
import zigpy.types as t
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import OnOff
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks.builder import (
    BinarySensorDeviceClass,
    ButtonEvent,
    ButtonEventType,
    QuirkBuilder,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import CLUSTER_ID, COMMAND, COMMAND_TOGGLE, ENDPOINT_ID


class SonoffExternalSwitchTriggerType(types.enum8):
    """External switch trigger type."""

    Edge_trigger = 0x00
    Pulse_trigger = 0x01
    Normally_off_follow_trigger = 0x02
    Normally_on_follow_trigger = 0x82


class SonoffCluster(CustomCluster):
    """Custom Sonoff cluster."""

    cluster_id = 0xFC11

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        external_trigger_mode = ZCLAttributeDef(
            id=0x0016,
            type=SonoffExternalSwitchTriggerType,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        detach_relay = ZCLAttributeDef(
            id=0x0017,
            type=t.Bool,
            manufacturer_code=None,
        )
        turbo_mode = ZCLAttributeDef(
            id=0x0012,
            type=t.int16s,
            manufacturer_code=None,
        )
        network_led = ZCLAttributeDef(
            id=0x0001,
            type=t.Bool,
            manufacturer_code=None,
        )


(
    QuirkBuilder("SONOFF", "ZBMINIR2")
    .applies_to("SONOFF", "MINI-ZBD")
    .replaces(SonoffCluster)
    # The external switch input only sends toggles, so ZHA's opening sensor can't show
    # its state. It is only disabled for now, as existing automations may use it.
    .change_entity_metadata(
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        # The button event entity is on the same cluster
        function=lambda entity: entity.device_class == BinarySensorDeviceClass.OPENING,
        new_entity_registry_enabled_default=False,
    )
    # Depending on the external trigger mode, a toggle is a press of a push-button or
    # a flip of a rocker switch
    .button_event(
        events=[
            ButtonEvent(
                event_type=ButtonEventType.SINGLE_PRESS,
                event_data={
                    COMMAND: COMMAND_TOGGLE,
                    CLUSTER_ID: OnOff.cluster_id,
                    ENDPOINT_ID: 1,
                },
            )
        ],
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        unique_id_suffix="button",
        translation_key="button",
        fallback_name="Button",
    )
    .enum(
        SonoffCluster.AttributeDefs.external_trigger_mode.name,
        SonoffExternalSwitchTriggerType,
        SonoffCluster.cluster_id,
        translation_key="external_trigger_mode",
        fallback_name="External trigger mode",
    )
    .switch(
        SonoffCluster.AttributeDefs.turbo_mode.name,
        SonoffCluster.cluster_id,
        off_value=9,
        on_value=20,
        translation_key="turbo_mode",
        fallback_name="Turbo mode",
    )
    .switch(
        SonoffCluster.AttributeDefs.detach_relay.name,
        SonoffCluster.cluster_id,
        translation_key="detach_relay",
        fallback_name="Detach relay",
    )
    .switch(
        SonoffCluster.AttributeDefs.network_led.name,
        SonoffCluster.cluster_id,
        translation_key="network_led",
        fallback_name="Network LED",
    )
    .add_to_registry()
)
