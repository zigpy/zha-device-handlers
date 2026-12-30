"""Sonoff ZBM5 - Zigbee Switch Module."""

import asyncio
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
from zigpy.zcl.foundation import BaseAttributeDefs, Status, ZCLAttributeDef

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
    COMMAND,
    COMMAND_TOGGLE,
    ENDPOINT_ID,
    SHORT_PRESS,
)


class SonoffWorkMode(t.enum8):
    """work mode."""

    EndDevice = 0x00
    Router = 0x01


class SonoffDetachedRelayMask(t.bitmap8):
    """detached relay mask."""

    Relay1 = 0b00000001
    Relay2 = 0b00000010
    Relay3 = 0b00000100


class SonoffCluster(CustomCluster):
    """Custom Sonoff cluster for real device attributes."""

    cluster_id = 0xFC11
    ep_attribute = "sonoff_cluster"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        network_led = ZCLAttributeDef(
            id=0x0001,
            type=t.Bool,
            manufacturer_code=None,
        )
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

    async def apply_custom_configuration(self, *args, **kwargs):
        """Read detach_relay_mask during pairing to populate local relay states."""
        # XXX: We should have a quirks v2 API for adding attributes to ZCL_INIT_ATTRS
        await self.read_attributes([self.AttributeDefs.detach_relay_mask.id])


class SonoffInputConfigCluster(LocalDataCluster):
    """Local cluster for individual relay detach switches."""

    cluster_id = 0xFBFE
    ep_attribute = "sonoff_input_config"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        relay_1_detached: Final = ZCLAttributeDef(id=0x0000, type=t.Bool)
        relay_2_detached: Final = ZCLAttributeDef(id=0x0001, type=t.Bool)
        relay_3_detached: Final = ZCLAttributeDef(id=0x0002, type=t.Bool)

    _RELAY_BITS: dict[int, int] = {
        AttributeDefs.relay_1_detached.id: SonoffDetachedRelayMask.Relay1,
        AttributeDefs.relay_2_detached.id: SonoffDetachedRelayMask.Relay2,
        AttributeDefs.relay_3_detached.id: SonoffDetachedRelayMask.Relay3,
    }

    _DEFAULT_VALUES = {
        AttributeDefs.relay_1_detached.id: t.Bool.false,
        AttributeDefs.relay_2_detached.id: t.Bool.false,
        AttributeDefs.relay_3_detached.id: t.Bool.false,
    }

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self._mask_write_lock = asyncio.Lock()

    def update_relay_states(self, mask: int) -> None:
        """Update individual relay states from a bitmap mask."""
        for attr_id, bit in self._RELAY_BITS.items():
            self._update_attribute(attr_id, bool(mask & bit))

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        **kwargs,
    ) -> list:
        """Translate per-relay writes into a mask write on real SonoffCluster."""
        mask_attr_id = SonoffCluster.AttributeDefs.detach_relay_mask.id

        # All relays share one mask, and its cached value only changes once a write is
        # done: an overlapping write has to wait, or it would undo the previous one
        async with self._mask_write_lock:
            mask = self.endpoint.sonoff_cluster.get(mask_attr_id, 0)

            for attr, value in attributes.items():
                bit = self._RELAY_BITS.get(self.find_attribute(attr).id)
                if bit is not None:
                    if value:
                        mask |= bit
                    else:
                        mask &= ~bit

            return await self.endpoint.sonoff_cluster.write_attributes(
                {mask_attr_id: mask}
            )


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
            child_device_id=None,
            translation_key="work_mode",
            fallback_name="Work mode",
        )
        .switch(
            SonoffCluster.AttributeDefs.network_led.name,
            SonoffCluster.cluster_id,
            child_device_id=None,
            translation_key="network_led",
            fallback_name="Network LED",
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
        .device_automation_triggers(
            {(SHORT_PRESS, button): {COMMAND: COMMAND_TOGGLE, ENDPOINT_ID: gang}}
        )
        .button_event(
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
_zbm5_1c.add_to_registry()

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
_zbm5_2c.add_to_registry()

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
_zbm5_3c.add_to_registry()
