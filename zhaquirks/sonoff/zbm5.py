"""Sonoff ZBM5 - Zigbee Switch Module."""

from contextlib import suppress
import inspect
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
from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityPlatform,
    EntityType,
    QuirkBuilder,
)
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

try:  # button event entities and child devices (newer, unreleased zha-quirks)
    from zhaquirks.builder import ButtonEvent, ButtonEventType, EntityFilter
except ImportError:  # released zha-quirks: fall back to the older builder APIs
    ButtonEvent = ButtonEventType = EntityFilter = None

# A quirk copied into a custom quirks folder must still load on zha-quirks
# releases that predate the button event entities and child devices.
_HAS_CHILD_DEVICES = hasattr(QuirkBuilder, "child_device")
_HAS_BUTTON_EVENTS = hasattr(QuirkBuilder, "button_event") and ButtonEvent is not None
_HAS_REMOVES_ENTITY = (
    hasattr(QuirkBuilder, "removes_entity") and EntityFilter is not None
)
_HAS_CHILD_DEVICE_ID = (
    "child_device_id" in inspect.signature(QuirkBuilder.switch).parameters
)


def _child_device_kwargs(child_device_id: str | None) -> dict[str, str | None]:
    """Return the `child_device_id` keyword only if the builder supports it."""
    return {"child_device_id": child_device_id} if _HAS_CHILD_DEVICE_ID else {}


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


def _zbm5(builder: QuirkBuilder) -> QuirkBuilder:
    """Add the clusters and the device-wide entities of a ZBM5.

    The work mode is a setting of the whole device, so it stays on the main device
    of a multi-gang model too.
    """
    return (
        builder.replaces(SonoffCluster)
        .adds(SonoffInputConfigCluster)
        .enum(
            SonoffCluster.AttributeDefs.work_mode.name,
            SonoffWorkMode,
            SonoffCluster.cluster_id,
            entity_type=EntityType.DIAGNOSTIC,
            entity_platform=EntityPlatform.SENSOR,
            **_child_device_kwargs(None),
            translation_key="work_mode",
            fallback_name="Work mode",
        )
    )


def _gang(
    builder: QuirkBuilder,
    gang: int,
    *,
    detached_attribute: ZCLAttributeDef,
    button: str,
    button_unique_id_suffix: str,
    child_device_id: str | None,
) -> QuirkBuilder:
    """Add a gang's button and its detach relay switch to the given device.

    The button sends a toggle from the gang's endpoint. The detach relay switches of
    all gangs are attributes on endpoint 1, so each is assigned to the device of its
    relay with `child_device_id`. The button reports each press as a single toggle,
    with no hold or multi press, and whether it is sent when the button goes down or
    when it is released is not confirmed on hardware, so it is a `single_press`,
    which holds either way.
    """
    builder = (
        builder.replaces(SonoffCluster, endpoint_id=gang)
        .adds(OnOff, endpoint_id=gang, cluster_type=ClusterType.Client)
        .switch(
            detached_attribute.name,
            SonoffInputConfigCluster.cluster_id,
            **_child_device_kwargs(child_device_id),
            translation_key="detach_relay",
            fallback_name="Detach relay",
        )
        .device_automation_triggers(
            {(SHORT_PRESS, button): {COMMAND: COMMAND_TOGGLE, ENDPOINT_ID: gang}}
        )
    )

    if _HAS_REMOVES_ENTITY:
        builder = builder.removes_entity(
            EntityFilter(
                endpoint_id=gang,
                cluster_id=OnOff.cluster_id,
                device_class=BinarySensorDeviceClass.OPENING,
            )
        )
    else:
        builder = builder.prevent_default_entity_creation(
            endpoint_id=gang,
            cluster_id=OnOff.cluster_id,
            function=lambda entity: (
                entity.device_class == BinarySensorDeviceClass.OPENING
            ),
        )

    if _HAS_BUTTON_EVENTS:
        builder = builder.button_event(
            events=[
                ButtonEvent(
                    event_type=ButtonEventType.SINGLE_PRESS,
                    trigger=(SHORT_PRESS, button),
                )
            ],
            cluster_id=OnOff.cluster_id,
            cluster_type=ClusterType.Client,
            endpoint_id=gang,
            unique_id_suffix=button_unique_id_suffix,
            translation_key="button",
            fallback_name="Button",
        )

    return builder


def _channel(builder: QuirkBuilder, gang: int) -> QuirkBuilder:
    """Make a gang a child device, with the id and name ZHA's automatic split uses.

    The multi-gang models are on ZHA's allowlist; a quirk that defines child devices
    replaces that split, so each gang is defined here the way ZHA defines it. Older
    zha-quirks releases have no child devices, so the gang stays on the main device.
    """
    if not _HAS_CHILD_DEVICES:
        return builder

    return builder.child_device(
        str(gang),
        endpoint_id=gang,
        translation_key="channel",
        translation_placeholders={"index": str(gang)},
        fallback_name=f"Channel {gang}",
    )


def _add_fast_click_features(
    builder: QuirkBuilder,
    gang: int,
    button: str,
    child_device_id: str | None,
) -> QuirkBuilder:
    """Add the fast click switch and double/long press triggers for a gang."""
    return builder.switch(
        getattr(
            SonoffInputConfigCluster.AttributeDefs, f"relay_{gang}_fast_click"
        ).name,
        SonoffInputConfigCluster.cluster_id,
        **_child_device_kwargs(child_device_id),
        translation_key="fast_click_id",
        fallback_name=f"Fast click {gang}",
        translation_placeholders={"id": str(gang)},
    ).device_automation_triggers(
        {
            (DOUBLE_PRESS, button): {
                CLUSTER_ID: SonoffCluster.cluster_id,
                ENDPOINT_ID: gang,
                COMMAND: SonoffKeyAction.Double_click.name,
            },
            (LONG_PRESS, button): {
                CLUSTER_ID: SonoffCluster.cluster_id,
                ENDPOINT_ID: gang,
                COMMAND: SonoffKeyAction.Long_press.name,
            },
        }
    )


_DETACHED = SonoffInputConfigCluster.AttributeDefs


# 1 gang: no child devices, everything is on the device itself
_zbm5_1c = _zbm5(
    QuirkBuilder("SONOFF", "ZBM5-1C-80/86").applies_to("SONOFF", "ZBM5-1C-120")
)
_zbm5_1c = _gang(
    _zbm5_1c,
    1,
    detached_attribute=_DETACHED.relay_1_detached,
    button=BUTTON_1,
    button_unique_id_suffix="button",
    child_device_id=None,
)
_zbm5_1c.clone(omit_man_model_data=False).firmware_version_filter(
    max_version=ZBM5_KEY_ACTION_MIN_FW_VERSION, allow_missing=True
).add_to_registry()

_zbm5_1c_v2 = _add_fast_click_features(_zbm5_1c, 1, BUTTON_1, None)
_zbm5_1c_v2.clone(omit_man_model_data=False).firmware_version_filter(
    min_version=ZBM5_KEY_ACTION_MIN_FW_VERSION, allow_missing=False
).add_to_registry()


# 2 gangs: "Channel 1" and "Channel 2", each with its relay, button and detach switch
_zbm5_2c = _zbm5(
    QuirkBuilder("SONOFF", "ZBM5-2C-80/86").applies_to("SONOFF", "ZBM5-2C-120")
)
_zbm5_2c = _channel(_zbm5_2c, 1)
_zbm5_2c = _channel(_zbm5_2c, 2)
_zbm5_2c = _gang(
    _zbm5_2c,
    1,
    detached_attribute=_DETACHED.relay_1_detached,
    button=BUTTON_1,
    button_unique_id_suffix="button_1",
    child_device_id="1",
)
_zbm5_2c = _gang(
    _zbm5_2c,
    2,
    detached_attribute=_DETACHED.relay_2_detached,
    button=BUTTON_2,
    button_unique_id_suffix="button_2",
    child_device_id="2",
)
_zbm5_2c.clone(omit_man_model_data=False).firmware_version_filter(
    max_version=ZBM5_KEY_ACTION_MIN_FW_VERSION, allow_missing=True
).add_to_registry()

_zbm5_2c_v2 = _add_fast_click_features(_zbm5_2c, 1, BUTTON_1, "1")
_zbm5_2c_v2 = _add_fast_click_features(_zbm5_2c_v2, 2, BUTTON_2, "2")
_zbm5_2c_v2.clone(omit_man_model_data=False).firmware_version_filter(
    min_version=ZBM5_KEY_ACTION_MIN_FW_VERSION, allow_missing=False
).add_to_registry()


# 3 gangs: "Channel 1" to "Channel 3", each with its relay, button and detach switch
_zbm5_3c = _zbm5(
    QuirkBuilder("SONOFF", "ZBM5-3C-80/86").applies_to("SONOFF", "ZBM5-3C-120")
)
_zbm5_3c = _channel(_zbm5_3c, 1)
_zbm5_3c = _channel(_zbm5_3c, 2)
_zbm5_3c = _channel(_zbm5_3c, 3)
_zbm5_3c = _gang(
    _zbm5_3c,
    1,
    detached_attribute=_DETACHED.relay_1_detached,
    button=BUTTON_1,
    button_unique_id_suffix="button_1",
    child_device_id="1",
)
_zbm5_3c = _gang(
    _zbm5_3c,
    2,
    detached_attribute=_DETACHED.relay_2_detached,
    button=BUTTON_2,
    button_unique_id_suffix="button_2",
    child_device_id="2",
)
_zbm5_3c = _gang(
    _zbm5_3c,
    3,
    detached_attribute=_DETACHED.relay_3_detached,
    button=BUTTON_3,
    button_unique_id_suffix="button_3",
    child_device_id="3",
)
_zbm5_3c.clone(omit_man_model_data=False).firmware_version_filter(
    max_version=ZBM5_KEY_ACTION_MIN_FW_VERSION, allow_missing=True
).add_to_registry()

_zbm5_3c_v2 = _add_fast_click_features(_zbm5_3c, 1, BUTTON_1, "1")
_zbm5_3c_v2 = _add_fast_click_features(_zbm5_3c_v2, 2, BUTTON_2, "2")
_zbm5_3c_v2 = _add_fast_click_features(_zbm5_3c_v2, 3, BUTTON_3, "3")
_zbm5_3c_v2.clone(omit_man_model_data=False).firmware_version_filter(
    min_version=ZBM5_KEY_ACTION_MIN_FW_VERSION, allow_missing=False
).add_to_registry()
