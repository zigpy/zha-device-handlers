"""Sonoff ZBM5 - Zigbee Switch Module."""

from contextlib import suppress
from typing import Any, Final

import zigpy.types as t
from zigpy.zcl import (
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    AttributeWrittenEvent,
    ClusterType,
)
from zigpy.zcl.clusters.general import OnOff
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, Status, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import EntityPlatform, EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import (
    BUTTON_1,
    BUTTON_2,
    BUTTON_3,
    CLUSTER_ID,
    COMMAND,
    COMMAND_TOGGLE,
    DOUBLE_PRESS,
    ENDPOINT_ID,
    LONG_PRESS,
    SHORT_PRESS,
    ZHA_SEND_EVENT,
)

# ============================================================
# Quirk Metadata
# ============================================================
QUIRK_METADATA = {
    "name": "SONOFF ZBM5",
    "model": (
        "ZBM5-1C-80/86, ZBM5-1C-120, "
        "ZBM5-2C-80/86, ZBM5-2C-120, "
        "ZBM5-3C-80/86, ZBM5-3C-120"
    ),
    "version": "1.1",
    "update_date": "2026-12-02",
    "author": "SONOFF",
    "manufacturer": "SONOFF",
    "description": (
        "SONOFF ZBM5 smart switch module quirk with detached relay, "
        "fast click and button action support. The fast click switches and "
        "the double/long press triggers are only exposed on firmware v1.0.9 "
        "and newer."
    ),
}


class SonoffWorkMode(t.enum8):
    """work mode."""

    EndDevice = 0x00
    Router = 0x01


class SonoffDetachedRelayMask(t.bitmap8):
    """detached relay mask."""

    Relay1 = 0b00000001
    Relay2 = 0b00000010
    Relay3 = 0b00000100


class SonoffFastClickMask(t.bitmap8):
    """fast click mask."""

    Relay1 = 0b00000001
    Relay2 = 0b00000010
    Relay3 = 0b00000100


class SonoffKeyAction(t.enum8):
    """key action."""

    Single_click = 0x01
    Double_click = 0x02
    Long_press = 0x03


class SonoffCluster(CustomCluster):
    """Custom Sonoff cluster for real device attributes."""

    cluster_id = 0xFC11
    ep_attribute = "sonoff_cluster"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        work_mode = ZCLAttributeDef(
            id=0x0018,
            type=SonoffWorkMode,
            manufacturer_code=None,
        )
        detach_relay_mask = ZCLAttributeDef(
            id=0x0019,
            type=SonoffDetachedRelayMask,
            manufacturer_code=None,
        )
        fast_click_mask = ZCLAttributeDef(
            id=0x002B,
            type=SonoffFastClickMask,
            manufacturer_code=None,
        )
        key_action = ZCLAttributeDef(
            id=0x0028,
            type=SonoffKeyAction,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )

    def __init__(self, *args, **kwargs):
        """Init and listen for mask attribute changes."""
        super().__init__(*args, **kwargs)
        self.on_event(AttributeReadEvent.event_type, self._handle_mask_change)
        self.on_event(AttributeReportedEvent.event_type, self._handle_mask_change)
        self.on_event(AttributeUpdatedEvent.event_type, self._handle_mask_change)
        self.on_event(AttributeWrittenEvent.event_type, self._handle_mask_change)

    def _handle_mask_change(
        self,
        event: AttributeReadEvent
        | AttributeReportedEvent
        | AttributeUpdatedEvent
        | AttributeWrittenEvent,
    ) -> None:
        """Sync relay states to local config cluster on mask change."""
        if isinstance(event, AttributeWrittenEvent) and event.status != Status.SUCCESS:
            return
        if event.attribute_id == self.AttributeDefs.detach_relay_mask.id:
            self.endpoint.sonoff_input_config.update_relay_states(event.value)
        elif event.attribute_id == self.AttributeDefs.fast_click_mask.id:
            self.endpoint.sonoff_input_config.update_fast_click_states(event.value)

    def _update_attribute(self, attrid, value):
        """Map key_action attribute updates into ZHA key events."""
        if attrid == self.AttributeDefs.key_action.id:
            with suppress(ValueError):
                value = SonoffKeyAction(value).name

        super()._update_attribute(attrid, value)

        if attrid == self.AttributeDefs.key_action.id:
            with suppress(Exception):
                self.listener_event(ZHA_SEND_EVENT, value, {})

    async def apply_custom_configuration(self, *args, **kwargs):
        """Read detach_relay_mask during pairing to populate local relay states."""
        # XXX: We should have a quirks v2 API for adding attributes to ZCL_INIT_ATTRS
        await self.read_attributes(
            [
                self.AttributeDefs.detach_relay_mask.id,
                self.AttributeDefs.fast_click_mask.id,
            ]
        )


class SonoffInputConfigCluster(LocalDataCluster):
    """Local cluster for individual relay detach switches."""

    cluster_id = 0xFBFE
    ep_attribute = "sonoff_input_config"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        relay_1_detached: Final = ZCLAttributeDef(id=0x0000, type=t.Bool)
        relay_2_detached: Final = ZCLAttributeDef(id=0x0001, type=t.Bool)
        relay_3_detached: Final = ZCLAttributeDef(id=0x0002, type=t.Bool)
        relay_1_fast_click: Final = ZCLAttributeDef(id=0x0003, type=t.Bool)
        relay_2_fast_click: Final = ZCLAttributeDef(id=0x0004, type=t.Bool)
        relay_3_fast_click: Final = ZCLAttributeDef(id=0x0005, type=t.Bool)

    _RELAY_BITS: dict[int, int] = {
        AttributeDefs.relay_1_detached.id: SonoffDetachedRelayMask.Relay1,
        AttributeDefs.relay_2_detached.id: SonoffDetachedRelayMask.Relay2,
        AttributeDefs.relay_3_detached.id: SonoffDetachedRelayMask.Relay3,
    }

    _FAST_CLICK_BITS: dict[int, int] = {
        AttributeDefs.relay_1_fast_click.id: SonoffFastClickMask.Relay1,
        AttributeDefs.relay_2_fast_click.id: SonoffFastClickMask.Relay2,
        AttributeDefs.relay_3_fast_click.id: SonoffFastClickMask.Relay3,
    }

    _DEFAULT_VALUES = {
        AttributeDefs.relay_1_detached.id: t.Bool.false,
        AttributeDefs.relay_2_detached.id: t.Bool.false,
        AttributeDefs.relay_3_detached.id: t.Bool.false,
    }

    def update_relay_states(self, mask: int) -> None:
        """Update individual relay states from a bitmap mask."""
        for attr_id, bit in self._RELAY_BITS.items():
            self._update_attribute(attr_id, bool(mask & bit))

    def update_fast_click_states(self, mask: int) -> None:
        """Update individual fast click states from a bitmap mask."""
        for attr_id, bit in self._FAST_CLICK_BITS.items():
            self._update_attribute(attr_id, bool(mask & bit))

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        **kwargs,
    ) -> list:
        """Translate per-relay writes into a mask write on real SonoffCluster."""
        detach_mask_attr_id = SonoffCluster.AttributeDefs.detach_relay_mask.id
        fast_click_mask_attr_id = SonoffCluster.AttributeDefs.fast_click_mask.id
        mask = self.endpoint.sonoff_cluster.get(detach_mask_attr_id, 0)
        fast_click_mask = self.endpoint.sonoff_cluster.get(fast_click_mask_attr_id, 0)

        detach_changed = False
        fast_click_changed = False

        for attr, value in attributes.items():
            attr_id = self.find_attribute(attr).id
            bit = self._RELAY_BITS.get(attr_id)
            if bit is not None:
                new_mask = (mask | bit) if value else (mask & ~bit)
                if new_mask != mask:
                    mask = new_mask
                    detach_changed = True
                continue
            fast_click_bit = self._FAST_CLICK_BITS.get(attr_id)
            if fast_click_bit is not None:
                new_mask = (
                    (fast_click_mask | fast_click_bit)
                    if value
                    else (fast_click_mask & ~fast_click_bit)
                )
                if new_mask != fast_click_mask:
                    fast_click_mask = new_mask
                    fast_click_changed = True

        write_dict: dict[int, int] = {}
        if detach_changed:
            write_dict[detach_mask_attr_id] = mask
        if fast_click_changed:
            write_dict[fast_click_mask_attr_id] = fast_click_mask

        if not write_dict:
            return await super().write_attributes(attributes, **kwargs)

        return await self.endpoint.sonoff_cluster.write_attributes(write_dict)


# Firmware version (OTA `current_file_version`) that introduced the fast click
# (0x002B) and key action (0x0028) attributes: v1.0.9. SONOFF encodes the
# version as `<major><minor><patch>`, so v1.0.9 is 0x00001009.
ZBM5_KEY_ACTION_MIN_FW_VERSION = 0x00001009


def _add_key_action_features(builder: QuirkBuilder, channels: int) -> QuirkBuilder:
    """Add the fast click switches and double/long press triggers of all channels."""
    for channel in range(1, channels + 1):
        button = (BUTTON_1, BUTTON_2, BUTTON_3)[channel - 1]
        builder = builder.switch(
            getattr(
                SonoffInputConfigCluster.AttributeDefs, f"relay_{channel}_fast_click"
            ).name,
            SonoffInputConfigCluster.cluster_id,
            translation_key="fast_click_id",
            fallback_name=f"Fast click {channel}",
            translation_placeholders={"id": str(channel)},
        ).device_automation_triggers(
            {
                (DOUBLE_PRESS, button): {
                    CLUSTER_ID: SonoffCluster.cluster_id,
                    ENDPOINT_ID: channel,
                    COMMAND: SonoffKeyAction.Double_click.name,
                },
                (LONG_PRESS, button): {
                    CLUSTER_ID: SonoffCluster.cluster_id,
                    ENDPOINT_ID: channel,
                    COMMAND: SonoffKeyAction.Long_press.name,
                },
            }
        )

    return builder


# Base quirk for 1-channel device, with the parts every firmware version supports
zbm_1c_quirk = (
    QuirkBuilder("SONOFF", "ZBM5-1C-80/86")
    .applies_to("SONOFF", "ZBM5-1C-120")
    .replaces(SonoffCluster)
    .adds(SonoffInputConfigCluster)
    .adds(OnOff, cluster_type=ClusterType.Client)
    # .prevent_default_entity_creation(
    #     endpoint_id=1,
    #     cluster_id=OnOff.cluster_id,
    #     function=lambda entity: entity.device_class == "opening",
    # )
    .enum(
        SonoffCluster.AttributeDefs.work_mode.name,
        SonoffWorkMode,
        SonoffCluster.cluster_id,
        entity_type=EntityType.DIAGNOSTIC,
        entity_platform=EntityPlatform.SENSOR,
        translation_key="work_mode",
        fallback_name="Work mode",
    )
    .switch(
        SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name,
        SonoffInputConfigCluster.cluster_id,
        translation_key="detach_relay_id",
        fallback_name="Detach relay 1",
        translation_placeholders={"id": "1"},
    )
    .device_automation_triggers(
        {
            (SHORT_PRESS, BUTTON_1): {COMMAND: COMMAND_TOGGLE, ENDPOINT_ID: 1},
        }
    )
)


# Base quirk for 2-channel device
zbm_2c_quirk = (
    zbm_1c_quirk.clone()
    .applies_to("SONOFF", "ZBM5-2C-80/86")
    .applies_to("SONOFF", "ZBM5-2C-120")
    .replaces(SonoffCluster, endpoint_id=2)
    .adds(OnOff, endpoint_id=2, cluster_type=ClusterType.Client)
    # .prevent_default_entity_creation(
    #     endpoint_id=2,
    #     cluster_id=OnOff.cluster_id,
    #     function=lambda entity: entity.device_class == "opening",
    # )
    .switch(
        SonoffInputConfigCluster.AttributeDefs.relay_2_detached.name,
        SonoffInputConfigCluster.cluster_id,
        translation_key="detach_relay_id",
        fallback_name="Detach relay 2",
        translation_placeholders={"id": "2"},
    )
    .device_automation_triggers(
        {
            (SHORT_PRESS, BUTTON_2): {COMMAND: COMMAND_TOGGLE, ENDPOINT_ID: 2},
        }
    )
)


# Base quirk for 3-channel device
zbm_3c_quirk = (
    zbm_2c_quirk.clone()
    .applies_to("SONOFF", "ZBM5-3C-80/86")
    .applies_to("SONOFF", "ZBM5-3C-120")
    .replaces(SonoffCluster, endpoint_id=3)
    .adds(OnOff, endpoint_id=3, cluster_type=ClusterType.Client)
    # .prevent_default_entity_creation(
    #     endpoint_id=3,
    #     cluster_id=OnOff.cluster_id,
    #     function=lambda entity: entity.device_class == "opening",
    # )
    .switch(
        SonoffInputConfigCluster.AttributeDefs.relay_3_detached.name,
        SonoffInputConfigCluster.cluster_id,
        translation_key="detach_relay_id",
        fallback_name="Detach relay 3",
        translation_placeholders={"id": "3"},
    )
    .device_automation_triggers(
        {
            (SHORT_PRESS, BUTTON_3): {COMMAND: COMMAND_TOGGLE, ENDPOINT_ID: 3},
        }
    )
)

# Firmware tiers of the ZBM5 family: (min_version, max_version, allow_missing,
# features added on top of the base quirk). v1.0.9 is the first tier reporting
# the fast click mask and key actions.
ZBM5_FIRMWARE_TIERS = (
    (None, ZBM5_KEY_ACTION_MIN_FW_VERSION, True, ()),
    (ZBM5_KEY_ACTION_MIN_FW_VERSION, None, False, (_add_key_action_features,)),
)

# (channels, base quirk) pairs sharing the same firmware tiers
ZBM5_BASE_QUIRKS = (
    (1, zbm_1c_quirk),
    (2, zbm_2c_quirk),
    (3, zbm_3c_quirk),
)


def _register_zbm5_quirks() -> None:
    """Register every ZBM5 channel count for each firmware tier."""
    for channels, base_quirk in ZBM5_BASE_QUIRKS:
        for min_version, max_version, allow_missing, features in ZBM5_FIRMWARE_TIERS:
            builder = base_quirk.clone(
                omit_man_model_data=False
            ).firmware_version_filter(
                min_version=min_version,
                max_version=max_version,
                allow_missing=allow_missing,
            )
            for add_feature in features:
                builder = add_feature(builder, channels)
            builder.add_to_registry()


_register_zbm5_quirks()
