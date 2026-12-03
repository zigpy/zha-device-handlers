"""Sonoff MINI-ZB2GS and MINI-ZB2GS-L - Zigbee Switches."""

from contextlib import suppress

from zigpy import types
import zigpy.types as t
from zigpy.zcl.clusters.general import OnOff as OnOffBase
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import CLUSTER_ID, COMMAND, ENDPOINT_ID, ZHA_SEND_EVENT

# ============================================================
# Quirk Metadata
# ============================================================
QUIRK_METADATA = {
    "name": "SONOFF MINI-ZB2GS",
    "model": "MINI-ZB2GS, MINI-ZB2GS-L",
    "version": "1.0",
    "update_date": "2026-12-02",
    "author": "SONOFF",
    "manufacturer": "SONOFF",
    "description": (
        "SONOFF MINI-ZB2GS / MINI-ZB2GS-L switch quirk. The single click "
        "trigger is available on every firmware version; the double/long press "
        "and follow on/off triggers are only exposed on firmware v1.1.1 and "
        "newer for MINI-ZB2GS, and v1.0.6 and newer for MINI-ZB2GS-L."
    ),
}

# Attribute Define
RELAY_DETACH_ATTR_ID = 0x0028


class SonoffExternalSwitchTriggerType(types.enum8):
    """External switch trigger type."""

    Edge_trigger = 0x00
    Pulse_trigger = 0x01
    Normally_off_follow_trigger = 0x02
    Normally_on_follow_trigger = 0x82


class SonoffDetachRelayType(types.enum8):
    """Detach relay type."""

    All_channels_disabled = 0x00
    CH1_enabled = 0x01
    CH2_enabled = 0x02
    All_channels_enabled = 0x03


class RelaySperaKeyAction(types.enum8):
    """Relay detached key action enumeration."""

    Unknown = 0x00
    Single_click = 0x01
    Double_click = 0x02
    Long_press = 0x03
    Follow_on = 0x04
    Follow_off = 0x05


class OnOff(CustomCluster, OnOffBase):
    """Map a `toggle` command received by the gateway into a single-click event."""

    def handle_cluster_request(self, hdr, args, *, dst_addressing=None):
        """Handle cluster request and map toggle command to single-click event."""
        if hdr.command_id == OnOffBase.ServerCommandDefs.toggle.id:
            sonoff_cluster = self.endpoint.in_clusters.get(SonoffCluster.cluster_id)
            if sonoff_cluster is not None:
                sonoff_cluster.update_attribute(
                    RELAY_DETACH_ATTR_ID, RelaySperaKeyAction.Single_click.value
                )
        return super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)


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
            id=0x0019,
            type=SonoffDetachRelayType,
            zcl_type=DataTypeId.map8,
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
        relay_spera_key_action_event = ZCLAttributeDef(
            id=RELAY_DETACH_ATTR_ID,
            type=RelaySperaKeyAction,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )

    def _update_attribute(self, attrid, value):
        if attrid == RELAY_DETACH_ATTR_ID and isinstance(value, int):
            with suppress(ValueError):
                value = RelaySperaKeyAction(value).name

        super()._update_attribute(attrid, value)

        if attrid == RELAY_DETACH_ATTR_ID:
            with suppress(Exception):
                self.listener_event(ZHA_SEND_EVENT, value, {})


def _add_key_action_triggers(builder: QuirkBuilder) -> QuirkBuilder:
    """Add the double/long press and follow on/off triggers of both endpoints."""
    return builder.device_automation_triggers(
        {
            (f"External Switch {endpoint_id} action", action): {
                CLUSTER_ID: SonoffCluster.cluster_id,
                ENDPOINT_ID: endpoint_id,
                COMMAND: command,
            }
            for endpoint_id in (1, 2)
            for action, command in (
                ("Double Click", "Double_click"),
                ("Long Press", "Long_press"),
                ("Follow On", "Follow_on"),
                ("Follow Off", "Follow_off"),
            )
        }
    )


# base for the two-gang model, only cloned from and never registered itself
zb2gs_l_quirk = (
    QuirkBuilder("SONOFF", "MINI-ZB2GS-L")
    .replaces(SonoffCluster, endpoint_id=1)
    .replaces(SonoffCluster, endpoint_id=2)
    .replace_cluster_occurrences(OnOff)
    .enum(
        SonoffCluster.AttributeDefs.external_trigger_mode.name,
        SonoffExternalSwitchTriggerType,
        SonoffCluster.cluster_id,
        endpoint_id=1,
        translation_key="external_trigger_mode",
        fallback_name="External trigger mode",
    )
    .enum(
        SonoffCluster.AttributeDefs.detach_relay.name,
        SonoffDetachRelayType,
        SonoffCluster.cluster_id,
        endpoint_id=1,
        translation_key="detach_relay",
        fallback_name="Detach relay",
    )
    .enum(
        SonoffCluster.AttributeDefs.external_trigger_mode.name,
        SonoffExternalSwitchTriggerType,
        SonoffCluster.cluster_id,
        endpoint_id=2,
        translation_key="external_trigger_mode",
        fallback_name="External trigger mode",
    )
    # single click is available on every firmware version
    .device_automation_triggers(
        {
            (f"External Switch {endpoint_id} action", "Single Click"): {
                CLUSTER_ID: SonoffCluster.cluster_id,
                ENDPOINT_ID: endpoint_id,
                COMMAND: "Single_click",
            }
            for endpoint_id in (1, 2)
        }
    )
)

# base for the single-gang model, only cloned from and never registered itself
zb2gs_quirk = (
    zb2gs_l_quirk.clone()
    .applies_to("SONOFF", "MINI-ZB2GS")
    .switch(
        SonoffCluster.AttributeDefs.turbo_mode.name,
        SonoffCluster.cluster_id,
        endpoint_id=1,
        off_value=9,
        on_value=20,
        translation_key="turbo_mode",
        fallback_name="Turbo mode",
    )
    .switch(
        SonoffCluster.AttributeDefs.network_led.name,
        SonoffCluster.cluster_id,
        endpoint_id=1,
        translation_key="network_led",
        fallback_name="Network LED",
    )
)

# first firmware version exposing the multi-action triggers, per model.
# SONOFF encodes the version as `<major><minor><patch>`.
ZB2GS_TRIGGER_MIN_FW_VERSION = 0x00001101  # MINI-ZB2GS: v1.1.1
ZB2GS_L_TRIGGER_MIN_FW_VERSION = 0x00001006  # MINI-ZB2GS-L: v1.0.6

# (base quirk, first firmware version exposing the multi-action triggers).
# Only the oldest tier is the fallback for devices without a reported version.
ZB2GS_FIRMWARE_TIERS = (
    (zb2gs_l_quirk, ZB2GS_L_TRIGGER_MIN_FW_VERSION),
    (zb2gs_quirk, ZB2GS_TRIGGER_MIN_FW_VERSION),
)


def _register_zb2gs_quirks() -> None:
    """Register both models for each firmware tier."""
    for base_quirk, trigger_min_version in ZB2GS_FIRMWARE_TIERS:
        (
            # older firmware, and devices not reporting a version, only expose
            # the single click trigger
            base_quirk.clone(omit_man_model_data=False)
            .firmware_version_filter(
                max_version=trigger_min_version, allow_missing=True
            )
            .add_to_registry()
        )

        (
            # firmware from the model's threshold on exposes the multi-action
            # (double/long press and follow on/off) triggers as well
            _add_key_action_triggers(base_quirk.clone(omit_man_model_data=False))
            .firmware_version_filter(
                min_version=trigger_min_version, allow_missing=False
            )
            .add_to_registry()
        )


_register_zb2gs_quirks()
