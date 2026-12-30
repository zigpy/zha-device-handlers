"""Aqara Wall Switch H1 EU without neutral.

- WS-EUK01, single rocker: lumi.switch.l1aeu1
- WS-EUK02, double rocker: lumi.switch.l2aeu1

See switch_h1_single.py and switch_h1_double.py for the versions with neutral.
"""

from typing import Any, Final

from zigpy import types as t
from zigpy.profiles import zha
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import MultistateInput
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import (
    ButtonEvent,
    ButtonEventType,
    EntityType,
    QuirkBuilder,
    SensorStateClass,
)
from zhaquirks.const import (
    BUTTON,
    BUTTON_1,
    BUTTON_2,
    COMMAND_BUTTON_DOUBLE,
    COMMAND_BUTTON_SINGLE,
    DOUBLE_PRESS,
    SHORT_PRESS,
)
from zhaquirks.xiaomi import (
    LUMI,
    XIAOMI_ATTR_5,
    BasicCluster,
    DeviceTemperatureCluster,
    OnOffCluster,
)
from zhaquirks.xiaomi.aqara.opple_remote import MultistateInputCluster
from zhaquirks.xiaomi.aqara.opple_switch import (
    BOTH_BUTTONS,
    OppleSwitchCluster,
    XiaomiOpple2ButtonSwitchBase,
)
from zhaquirks.xiaomi.aqara.switch_h1_single import AqaraH1SingleRockerBase


class AqaraH1OperationMode(t.enum8):
    """What a rocker does."""

    Decoupled = 0x00  # only sends button events, the relay keeps its state
    Relay = 0x01


class AqaraH1ModeSwitch(t.enum16):
    """Load handling of the switches without neutral."""

    Quick = 0x0001
    AntiFlicker = 0x0004


class AqaraH1Diagnostics(LocalDataCluster):
    """Local cluster for heartbeat values without a standard ZCL attribute."""

    cluster_id = 0xFCF7
    name = "AqaraH1Diagnostics"
    ep_attribute = "aqara_h1_diagnostics"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        power_outage_count: Final = ZCLAttributeDef(
            id=0x0000, type=t.uint16_t, access="r"
        )

    _VALID_ATTRIBUTES = {AttributeDefs.power_outage_count.id}


class AqaraH1Cluster(OppleSwitchCluster):
    """Manufacturer-specific cluster of the H1 EU switches."""

    class AttributeDefs(OppleSwitchCluster.AttributeDefs):
        """Attribute definitions."""

        mode_switch: Final = ZCLAttributeDef(
            id=0x0004,
            type=AqaraH1ModeSwitch,
            zcl_type=DataTypeId.uint16,
            access="rw",
            manufacturer_code=0x115F,
        )
        operation_mode: Final = ZCLAttributeDef(
            id=0x0200,
            type=AqaraH1OperationMode,
            zcl_type=DataTypeId.uint8,
            access="rw",
            manufacturer_code=0x115F,
        )

    def _parse_aqara_attributes(self, value: bytes) -> dict[str, Any]:
        """Parse the heartbeat and pick up the power outage counter."""
        attributes = super()._parse_aqara_attributes(value)

        # The switch counts power-ups, so the first one is not an outage
        if (power_ups := attributes.get(XIAOMI_ATTR_5)) is not None:
            self.endpoint.device.endpoints[1].aqara_h1_diagnostics.update_attribute(
                AqaraH1Diagnostics.AttributeDefs.power_outage_count.id,
                max(0, power_ups - 1),
            )

        return attributes


def _press_events(single: tuple[str, str], double: tuple[str, str]):
    """Return the button events for a single and a double press trigger."""
    return [
        ButtonEvent(event_type=ButtonEventType.SINGLE_PRESS, trigger=single),
        ButtonEvent(
            event_type=ButtonEventType.MULTI_PRESS, trigger=double, press_count=2
        ),
    ]


common = (
    QuirkBuilder()
    .replaces_endpoint(1, device_type=zha.DeviceType.ON_OFF_SWITCH)
    .adds_endpoint(41, device_type=zha.DeviceType.ON_OFF_SWITCH)
    .replaces(BasicCluster)
    .replaces(OnOffCluster)
    .replaces(MultistateInputCluster)
    .replaces(AqaraH1Cluster)
    .adds(AqaraH1Diagnostics)
    .replaces(MultistateInputCluster, endpoint_id=41)
    .switch(
        AqaraH1Cluster.AttributeDefs.power_outage_memory.name,
        AqaraH1Cluster.cluster_id,
        translation_key="power_outage_memory",
        fallback_name="Power outage memory",
    )
    .switch(
        AqaraH1Cluster.AttributeDefs.do_not_disturb.name,
        AqaraH1Cluster.cluster_id,
        translation_key="led_disabled_night",
        fallback_name="Disable LED at night",
    )
    .switch(
        AqaraH1Cluster.AttributeDefs.reverse_indicator_light.name,
        AqaraH1Cluster.cluster_id,
        translation_key="flip_indicator_light",
        fallback_name="Flip indicator light",
    )
    .enum(
        AqaraH1Cluster.AttributeDefs.mode_switch.name,
        AqaraH1ModeSwitch,
        AqaraH1Cluster.cluster_id,
        translation_key="mode_switch",
        fallback_name="Mode switch",
    )
    .sensor(
        AqaraH1Diagnostics.AttributeDefs.power_outage_count.name,
        AqaraH1Diagnostics.cluster_id,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_type=EntityType.DIAGNOSTIC,
        suggested_display_precision=0,
        translation_key="power_outage_count",
        fallback_name="Power outage count",
    )
)

(
    common.clone()
    .applies_to(LUMI, "lumi.switch.l1aeu1")
    .friendly_name(manufacturer="Aqara", model="Wall Switch H1 EU")
    .enum(
        AqaraH1Cluster.AttributeDefs.operation_mode.name,
        AqaraH1OperationMode,
        AqaraH1Cluster.cluster_id,
        translation_key="operation_mode",
        fallback_name="Operation mode",
    )
    .device_automation_triggers(AqaraH1SingleRockerBase.device_automation_triggers)
    .button_event(
        events=_press_events((SHORT_PRESS, BUTTON), (DOUBLE_PRESS, BUTTON)),
        cluster_id=MultistateInput.cluster_id,
        cluster_type=ClusterType.Server,
        endpoint_id=41,
        unique_id_suffix="button",
        translation_key="button",
        fallback_name="Button",
    )
    .add_to_registry()
)

(
    common.clone()
    .applies_to(LUMI, "lumi.switch.l2aeu1")
    .friendly_name(manufacturer="Aqara", model="Double Wall Switch H1 EU")
    .replaces_endpoint(2, device_type=zha.DeviceType.ON_OFF_SWITCH)
    .adds_endpoint(42, device_type=zha.DeviceType.ON_OFF_SWITCH)
    .adds_endpoint(51, device_type=zha.DeviceType.ON_OFF_SWITCH)
    .replaces(DeviceTemperatureCluster)
    .replaces(BasicCluster, endpoint_id=2)
    .replaces(OnOffCluster, endpoint_id=2)
    .replaces(MultistateInputCluster, endpoint_id=2)
    .replaces(AqaraH1Cluster, endpoint_id=2)
    .replaces(MultistateInputCluster, endpoint_id=42)
    .replaces(MultistateInputCluster, endpoint_id=51)
    .enum(
        AqaraH1Cluster.AttributeDefs.operation_mode.name,
        AqaraH1OperationMode,
        AqaraH1Cluster.cluster_id,
        endpoint_id=1,
        translation_key="operation_mode_left",
        fallback_name="Operation mode left",
    )
    .enum(
        AqaraH1Cluster.AttributeDefs.operation_mode.name,
        AqaraH1OperationMode,
        AqaraH1Cluster.cluster_id,
        endpoint_id=2,
        translation_key="operation_mode_right",
        fallback_name="Operation mode right",
    )
    .device_automation_triggers(XiaomiOpple2ButtonSwitchBase.device_automation_triggers)
    .button_event_numbered(
        number=1,
        events=_press_events(
            (COMMAND_BUTTON_SINGLE, BUTTON_1), (COMMAND_BUTTON_DOUBLE, BUTTON_1)
        ),
        cluster_id=MultistateInput.cluster_id,
        cluster_type=ClusterType.Server,
        endpoint_id=41,
    )
    .button_event_numbered(
        number=2,
        events=_press_events(
            (COMMAND_BUTTON_SINGLE, BUTTON_2), (COMMAND_BUTTON_DOUBLE, BUTTON_2)
        ),
        cluster_id=MultistateInput.cluster_id,
        cluster_type=ClusterType.Server,
        endpoint_id=42,
    )
    .button_event(
        events=_press_events(
            (COMMAND_BUTTON_SINGLE, BOTH_BUTTONS), (COMMAND_BUTTON_DOUBLE, BOTH_BUTTONS)
        ),
        cluster_id=MultistateInput.cluster_id,
        cluster_type=ClusterType.Server,
        endpoint_id=51,
        unique_id_suffix="button_both",
        translation_key="both_buttons",
        fallback_name="Both buttons",
    )
    .add_to_registry()
)
