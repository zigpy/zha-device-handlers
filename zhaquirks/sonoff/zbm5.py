"""Sonoff ZBM5 - Zigbee Switch Module."""

from contextlib import suppress
import logging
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
    ButtonEvent,
    ButtonEventType,
    EntityFilter,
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

_LOGGER = logging.getLogger(__name__)

# Metadata of the SONOFF ZBM5 quirks for the out-of-tree SONOFF quirk package, which
# copies them into custom quirks folders. zha-quirks itself doesn't read it.
QUIRK_METADATA = {
    "name": "SONOFF ZBM5",
    "model": (
        "ZBM5-1C-80/86, ZBM5-1C-120, "
        "ZBM5-2C-80/86, ZBM5-2C-120, "
        "ZBM5-3C-80/86, ZBM5-3C-120"
    ),
    "version": "1.2",
    "update_date": "2026-12-11",
    "author": "SONOFF",
    "manufacturer": "SONOFF",
    "description": (
        "SONOFF ZBM5 smart switch module quirk with detached relay, "
        "fast click and button action support. The fast click switches and "
        "the double/long press triggers are only exposed on firmware that "
        "reports the matching attributes."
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


# the key actions the device reports as events; zigpy also builds undefined_* values
# for bytes the device doesn't document, and those aren't passed on as ZHA events
_ZBM5_KEY_ACTIONS = frozenset(SonoffKeyAction)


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
        """Sync relay states to the local config cluster on mask change.

        The local cluster that caches the individual relay states only exists on
        endpoint 1, so the cluster of every other channel has nothing to update.
        """
        if self.endpoint.endpoint_id != 1:
            return
        if isinstance(event, AttributeWrittenEvent) and event.status != Status.SUCCESS:
            return
        if event.attribute_id == self.AttributeDefs.detach_relay_mask.id:
            self.endpoint.sonoff_input_config.update_relay_states(event.value)

    def _update_attribute(self, attrid: int, value: Any) -> None:
        """Cache the key action value and pass its name on as a ZHA event."""
        if attrid == self.AttributeDefs.key_action.id and not isinstance(
            value, SonoffKeyAction
        ):
            with suppress(ValueError):
                value = SonoffKeyAction(value)

        super()._update_attribute(attrid, value)

        if attrid == self.AttributeDefs.key_action.id and value in _ZBM5_KEY_ACTIONS:
            self.listener_event(ZHA_SEND_EVENT, value.name, {})

    async def apply_custom_configuration(self, *args, **kwargs):
        """Read detach_relay_mask during pairing to populate local relay states.

        Only the cluster of endpoint 1 reads the masks: it is the endpoint with the
        local cluster that caches the per-relay states, and the other channels would
        only repeat the same device-wide reads.
        """
        # XXX: We should have a quirks v2 API for adding attributes to ZCL_INIT_ATTRS
        if self.endpoint.endpoint_id != 1:
            return
        await self.read_attributes([self.AttributeDefs.detach_relay_mask.id])


class SonoffFastClickCluster(SonoffCluster):
    """Sonoff cluster with the fast click mask of newer firmware."""

    class AttributeDefs(SonoffCluster.AttributeDefs):
        """Attribute definitions."""

        fast_click_mask = ZCLAttributeDef(
            id=0x002B,
            type=SonoffFastClickMask,
            manufacturer_code=None,
        )

    def _handle_mask_change(
        self,
        event: AttributeReadEvent
        | AttributeReportedEvent
        | AttributeUpdatedEvent
        | AttributeWrittenEvent,
    ) -> None:
        """Sync fast click states to the local config cluster on mask change."""
        super()._handle_mask_change(event)

        if self.endpoint.endpoint_id != 1:
            return
        if isinstance(event, AttributeWrittenEvent) and event.status != Status.SUCCESS:
            return
        if event.attribute_id == self.AttributeDefs.fast_click_mask.id:
            self.endpoint.sonoff_input_config.update_fast_click_states(event.value)

    async def apply_custom_configuration(self, *args, **kwargs):
        """Read both masks during pairing to populate the local switch states."""
        if self.endpoint.endpoint_id != 1:
            return
        await self.read_attributes(
            [
                self.AttributeDefs.detach_relay_mask.id,
                self.AttributeDefs.fast_click_mask.id,
            ]
        )


class SonoffInputConfigCluster(LocalDataCluster):
    """Local cluster for individual relay detach and fast click switches."""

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
        AttributeDefs.relay_1_fast_click.id: t.Bool.false,
        AttributeDefs.relay_2_fast_click.id: t.Bool.false,
        AttributeDefs.relay_3_fast_click.id: t.Bool.false,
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
        """Translate per-relay writes into mask writes on the real SonoffCluster.

        The mask is always written, even when it matches the cached value: the cache
        can be missing or stale (the fast click mask is only read during
        configuration, and the mask can change outside Home Assistant), so a switch
        change has to reach the device.
        """
        detach_bits: dict[int, Any] = {}
        fast_click_bits: dict[int, Any] = {}

        for attr, value in attributes.items():
            attr_id = self.find_attribute(attr).id
            if attr_id in self._RELAY_BITS:
                detach_bits[attr_id] = value
            elif attr_id in self._FAST_CLICK_BITS:
                fast_click_bits[attr_id] = value

        sonoff_cluster = self.endpoint.sonoff_cluster
        write_dict: dict[int, int] = {}

        if detach_bits or not fast_click_bits:
            mask = sonoff_cluster.get(
                SonoffCluster.AttributeDefs.detach_relay_mask.id, 0
            )
            for attr_id, value in detach_bits.items():
                bit = self._RELAY_BITS[attr_id]
                mask = (mask | bit) if value else (mask & ~bit)
            write_dict[SonoffCluster.AttributeDefs.detach_relay_mask.id] = mask

        if fast_click_bits:
            fast_click_mask = sonoff_cluster.get(
                SonoffFastClickCluster.AttributeDefs.fast_click_mask.id, 0
            )
            for attr_id, value in fast_click_bits.items():
                bit = self._FAST_CLICK_BITS[attr_id]
                fast_click_mask = (
                    (fast_click_mask | bit) if value else (fast_click_mask & ~bit)
                )
            write_dict[SonoffFastClickCluster.AttributeDefs.fast_click_mask.id] = (
                fast_click_mask
            )

        return await sonoff_cluster.write_attributes(write_dict)


# SONOFF encodes the firmware version as `<major><minor><patch>`; the key action
# (0x0028) and fast click (0x002B) attributes come with v1.1.0 (0x00001100).
ZBM5_KEY_ACTION_MIN_FW_VERSION = 0x00001100

_BUTTONS = {1: BUTTON_1, 2: BUTTON_2, 3: BUTTON_3}


def _zbm5(builder: QuirkBuilder, cluster: type[SonoffCluster]) -> QuirkBuilder:
    """Add the clusters and the device-wide entities of a ZBM5.

    The work mode is a setting of the whole device, so it stays on the main device
    of a multi-gang model too. The Sonoff cluster is only replaced on the endpoints
    where the device has it: older firmware reports it on endpoint 1 only, and adding
    it to the other channels would change the clusters the device has.
    """
    return (
        builder.replace_cluster_occurrences(cluster)
        .adds(SonoffInputConfigCluster)
        .enum(
            SonoffCluster.AttributeDefs.work_mode.name,
            SonoffWorkMode,
            SonoffCluster.cluster_id,
            entity_type=EntityType.DIAGNOSTIC,
            entity_platform=EntityPlatform.SENSOR,
            child_device_id=None,
            translation_key="work_mode",
            fallback_name="Work mode",
        )
    )


def _channel(builder: QuirkBuilder, gang: int) -> QuirkBuilder:
    """Make a gang a child device, with the id and name ZHA's automatic split uses.

    The multi-gang models are on ZHA's allowlist; a quirk that defines child devices
    replaces that split, so each gang is defined here the way ZHA defines it.
    """
    return builder.child_device(
        str(gang),
        endpoint_id=gang,
        translation_key="channel",
        translation_placeholders={"index": str(gang)},
        fallback_name=f"Channel {gang}",
    )


def _gang(
    builder: QuirkBuilder,
    gang: int,
    *,
    detached_attribute: ZCLAttributeDef,
    button: str,
    button_unique_id_suffix: str,
    child_device_id: str | None,
    multi_click: bool,
) -> QuirkBuilder:
    """Add a gang's button and its detach relay switch to the given device.

    The button sends a toggle from the gang's endpoint and, on firmware with the key
    action attribute, also a double and a long press. The detach relay switches of all
    gangs are attributes on endpoint 1, so each is assigned to the device of its relay
    with `child_device_id`. Whether a press is sent when the button goes down or when
    it is released is not confirmed on hardware, so the toggle is a `single_press`,
    which holds either way.
    """
    triggers = {(SHORT_PRESS, button): {COMMAND: COMMAND_TOGGLE, ENDPOINT_ID: gang}}
    events = [
        ButtonEvent(
            event_type=ButtonEventType.SINGLE_PRESS,
            trigger=(SHORT_PRESS, button),
        )
    ]

    if multi_click:
        triggers |= {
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
        events += [
            ButtonEvent(
                event_type=ButtonEventType.MULTI_PRESS,
                trigger=(DOUBLE_PRESS, button),
                press_count=2,
            ),
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_START,
                trigger=(LONG_PRESS, button),
            ),
        ]

    return (
        builder.adds(OnOff, endpoint_id=gang, cluster_type=ClusterType.Client)
        .removes_entity(
            EntityFilter(
                endpoint_id=gang,
                cluster_id=OnOff.cluster_id,
                device_class=BinarySensorDeviceClass.OPENING,
            )
        )
        .switch(
            detached_attribute.name,
            SonoffInputConfigCluster.cluster_id,
            child_device_id=child_device_id,
            translation_key="detach_relay",
            fallback_name="Detach relay",
        )
        .device_automation_triggers(triggers)
        .button_event(
            events=events,
            cluster_id=OnOff.cluster_id,
            cluster_type=ClusterType.Client,
            endpoint_id=gang,
            unique_id_suffix=button_unique_id_suffix,
            translation_key="button",
            fallback_name="Button",
        )
    )


def _add_fast_click_switch(
    builder: QuirkBuilder,
    gang: int,
    child_device_id: str | None,
) -> QuirkBuilder:
    """Add the fast click switch of a gang to the device of its relay."""
    return builder.switch(
        getattr(
            SonoffInputConfigCluster.AttributeDefs, f"relay_{gang}_fast_click"
        ).name,
        SonoffInputConfigCluster.cluster_id,
        child_device_id=child_device_id,
        translation_key="fast_click",
        fallback_name="Fast click",
    )


_DETACHED = SonoffInputConfigCluster.AttributeDefs

_ZBM5_MODELS: dict[int, tuple[str, str]] = {
    1: ("ZBM5-1C-80/86", "ZBM5-1C-120"),
    2: ("ZBM5-2C-80/86", "ZBM5-2C-120"),
    3: ("ZBM5-3C-80/86", "ZBM5-3C-120"),
}

# (min_version, max_version, allow_missing, multi_click, fast_click) per firmware tier
_FIRMWARE_TIERS = (
    (None, ZBM5_KEY_ACTION_MIN_FW_VERSION, True, False, False),
    (ZBM5_KEY_ACTION_MIN_FW_VERSION, None, False, True, True),
)


def _build(
    gangs: int,
    *,
    model: str,
    alternate_model: str,
    cluster: type[SonoffCluster],
    multi_click: bool,
    fast_click: bool,
) -> QuirkBuilder:
    """Build the quirk of one firmware tier for a 1, 2 or 3 gang model."""
    builder = _zbm5(
        QuirkBuilder("SONOFF", model).applies_to("SONOFF", alternate_model),
        cluster,
    )

    for gang in range(1, gangs + 1):
        if gangs > 1:
            builder = _channel(builder, gang)

    for gang in range(1, gangs + 1):
        child_device_id = None if gangs == 1 else str(gang)
        builder = _gang(
            builder,
            gang,
            detached_attribute=getattr(_DETACHED, f"relay_{gang}_detached"),
            button=_BUTTONS[gang],
            button_unique_id_suffix="button" if gangs == 1 else f"button_{gang}",
            child_device_id=child_device_id,
            multi_click=multi_click,
        )
        if fast_click:
            builder = _add_fast_click_switch(builder, gang, child_device_id)

    return builder


def _register_quirks() -> None:
    """Register every model of every firmware tier."""
    for gangs, (model, alternate_model) in _ZBM5_MODELS.items():
        for (
            min_version,
            max_version,
            allow_missing,
            multi_click,
            fast_click,
        ) in _FIRMWARE_TIERS:
            _build(
                gangs,
                model=model,
                alternate_model=alternate_model,
                cluster=SonoffFastClickCluster if fast_click else SonoffCluster,
                multi_click=multi_click,
                fast_click=fast_click,
            ).firmware_version_filter(
                min_version=min_version,
                max_version=max_version,
                allow_missing=allow_missing,
            ).add_to_registry()


_register_quirks()

_LOGGER.debug(
    "%s quirk %s by %s (%s), updated %s",
    QUIRK_METADATA["name"],
    QUIRK_METADATA["version"],
    QUIRK_METADATA["author"],
    QUIRK_METADATA["manufacturer"],
    QUIRK_METADATA["update_date"],
)
