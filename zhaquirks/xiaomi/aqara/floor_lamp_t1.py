"""Aqara Floor Lamp T1 (LB-L18D / LB-L18E) lighting controls."""

import asyncio
from enum import IntEnum
from functools import cached_property
from typing import Any, Final

from zha.application.helpers import write_attributes_safe
from zha.application.platforms import AttrConfig, ClusterConfig
from zha.application.platforms.light import Light
from zha.application.platforms.light.const import (
    EFFECT_OFF,
    ColorMode,
    FlashMode,
    LightEntityFeature,
)
from zha.application.platforms.select import ZCLEnumSelectEntity
from zha.exceptions import ZHAException
from zigpy import types as t
from zigpy.exceptions import ZigbeeException
from zigpy.zcl import (
    AttributeClearedEvent,
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    AttributeWrittenEvent,
    foundation,
)
from zigpy.zcl.clusters.general import OnOff

from zhaquirks.builder import PERCENTAGE, EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.xiaomi import AQARA

AQARA_CODE = t.uint16_t(0x115F)
NO_BUILT_IN_SCENE = 0xFF
# Aqara Home names in wire-ID order. The app calls both 0 and 35 "Relax".
# https://forum.aqara.com/t/h1-permanent-outdoor-lights-presets-exposed-to-apple-home-assistant/362676/6
SCENE_NAMES = (
    "Relax (0)",
    "Read",
    "Work",
    "Night",
    "Mindful Breathing",
    "Wake",
    "Sleep",
    "Candlelight",
    "Security",
    "Christmas",
    "Candy Cane",
    "Halloween",
    "4th of July",
    "Thanksgiving",
    "New Year's Eve",
    "Cheer",
    "Euphoria",
    "Dopamine",
    "Neon",
    "Sunset",
    "Blues",
    "Stream",
    "Ripples",
    "Fireflies",
    "Secret Garden",
    "Warm",
    "Focus",
    "Chinese New Year",
    "Easter",
    "Valentine's Day",
    "Father's Day",
    "Mother's Day",
    "Holiday",
    "Four leaf Clover",
    "Highlight",
    "Relax (35)",
    "Healing",
    "Sweet",
    "Joy",
    "Dream",
    "Dynamic",
    "Early Spring",
    "High Summer",
    "Winter Snow",
    "Dusk",
    "Ocean",
    "Morning Fog",
    "Nebula",
)
BuiltInScene = IntEnum("BuiltInScene", SCENE_NAMES, start=0)


class MusicMode(t.enum8):
    """Animation modes driven by the lamp's microphone."""

    Stretch = 1
    Pulse = 2
    Dash = 3
    Flash = 4


class RecallScene(foundation.CommandSchema):
    """Recall a factory preset by its numeric ID."""

    scene_id: t.uint8_t


class AqaraSceneCluster(CustomCluster):
    """Manufacturer-specific lighting cluster on endpoint 1."""

    cluster_id = 0xFC0F
    ep_attribute = "aqara_light_scenes"

    class AttributeDefs(foundation.BaseAttributeDefs):
        """Scene and microphone settings."""

        active_scene: Final = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0006),
            type=t.uint8_t,
            access=foundation.ZCLAttributeAccess.Read,
            manufacturer_code=AQARA_CODE,
        )
        music_sync: Final = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0013),
            type=t.Bool,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write,
            manufacturer_code=AQARA_CODE,
        )
        music_mode: Final = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0015),
            type=MusicMode,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write,
            manufacturer_code=AQARA_CODE,
        )
        music_sensitivity: Final = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0016),
            type=t.uint8_t,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write,
            manufacturer_code=AQARA_CODE,
        )

    class ServerCommandDefs(foundation.BaseCommandDefs):
        """Commands accepted by the lamp."""

        recall_scene: Final = foundation.ZCLCommandDef(
            id=t.uint8_t(0x00), schema=RecallScene, manufacturer_code=AQARA_CODE
        )

    @cached_property
    def command_lock(self) -> asyncio.Lock:
        """Keep multi-step commands from the light and scene selector in order."""
        return asyncio.Lock()

    @property
    def scene_name(self) -> str | None:
        """Return the last known built-in scene, if any."""
        scene_id = self.get(self.AttributeDefs.active_scene.name)
        # The lamp returns 0xFF when no built-in scene is running.
        return SCENE_NAMES[scene_id] if scene_id in range(len(SCENE_NAMES)) else None

    async def recall_scene(self, scene_id: int) -> None:
        """Recall one of the lamp's built-in scenes."""
        if scene_id not in range(len(SCENE_NAMES)):
            raise ValueError("Built-in scene must be 0-47")
        music_sync = self.AttributeDefs.music_sync
        if self.get(music_sync.name) != t.Bool.false:
            await write_attributes_safe(self, {music_sync.name: False})
        await self.command(
            self.ServerCommandDefs.recall_scene.id,
            scene_id,
            expect_reply=False,
            disable_default_response=True,
            ask_for_ack=True,
        )
        self.update_attribute(self.AttributeDefs.active_scene, scene_id)
        self.endpoint.on_off.update_attribute(OnOff.AttributeDefs.on_off, t.Bool.true)


class BuiltInSceneSelect(ZCLEnumSelectEntity):
    """Recall a built-in scene; the active scene attribute itself is read-only."""

    _attribute_name = AqaraSceneCluster.AttributeDefs.active_scene.name
    _enum = BuiltInScene
    _cluster: AqaraSceneCluster
    _server_cluster_config = {
        AqaraSceneCluster.cluster_id: ClusterConfig(
            attributes={_attribute_name: AttrConfig(read_on_startup=True)}
        )
    }

    @property
    def current_option(self) -> str | None:
        """Return the same active scene as the light effect."""
        return self._cluster.scene_name

    async def async_select_option(self, option: str) -> None:
        """Recall the selected scene rather than writing the read-only attribute."""
        async with self._cluster.command_lock:
            await self._cluster.recall_scene(self.options.index(option))

    async def async_update(self) -> None:
        """Read the active scene on demand, without enabling background polling."""
        values, failures = await self.cluster.read_attributes([self._attribute_name])
        if self._attribute_name not in values:
            raise ZHAException(f"Could not read the active scene: {failures}")


class FloorLampT1Light(Light):
    """Expose Aqara scene recall through the native light effect picker."""

    _transition_brightness_buffer: int | None
    _transition_on_off_buffer: bool | None = None
    _recalled_during_transition = False
    _power_check: asyncio.Task[None] | None = None

    @property
    def _scenes(self) -> AqaraSceneCluster:
        cluster = self.endpoint.zigpy_endpoint.aqara_light_scenes
        assert isinstance(cluster, AqaraSceneCluster)
        return cluster

    def recompute_capabilities(self) -> None:
        """Add built-in scenes without changing the standard light capabilities."""
        super().recompute_capabilities()
        self._supported_features |= LightEntityFeature.EFFECT
        self._effect_list = [EFFECT_OFF, *SCENE_NAMES]

    @property
    def effect(self) -> str:
        """Return the last known built-in scene or the standard off effect."""
        return self._scenes.scene_name or EFFECT_OFF

    def on_add(self) -> None:
        """Update the light when the shared scene attribute changes."""
        super().on_add()
        self._on_remove_callbacks.append(
            self._scenes.on_all_events(self._scene_changed)
        )

    def _scene_changed(self, event: object) -> None:
        if (
            isinstance(
                event,
                (
                    AttributeReadEvent,
                    AttributeReportedEvent,
                    AttributeUpdatedEvent,
                    AttributeClearedEvent,
                ),
            )
            and event.attribute_id == AqaraSceneCluster.AttributeDefs.active_scene.id
        ):
            self.maybe_emit_state_changed_event()

    def handle_attribute_updated(
        self,
        event: AttributeReadEvent
        | AttributeReportedEvent
        | AttributeUpdatedEvent
        | AttributeWrittenEvent,
    ) -> None:
        """Honor a locally acknowledged scene recall during an on/off transition."""
        power_on = event.attribute_id == OnOff.AttributeDefs.on_off.id and event.value
        if power_on and isinstance(
            event, (AttributeUpdatedEvent, AttributeReportedEvent)
        ):
            self._cancel_power_check()
            if self._recalled_during_transition and isinstance(
                event, AttributeReportedEvent
            ):
                self._clear_buffered_power()
        if (
            power_on
            and isinstance(event, AttributeUpdatedEvent)
            and self.is_transitioning
        ):
            # Scene recall sets this cache locally after acknowledgement. Unlike
            # an in-flight Zigbee report, it supersedes a preceding power-off.
            self._state = True
            self._off_with_transition = False
            self._off_brightness = None
            self._recalled_during_transition = self._transitioning_individual
            self._clear_buffered_power()
            self.maybe_emit_state_changed_event()
            return
        super().handle_attribute_updated(event)

    def _cancel_power_check(self) -> None:
        if self._power_check is not None:
            self._power_check.cancel()
            self._power_check = None

    def _clear_buffered_power(self) -> None:
        self._transition_on_off_buffer = None
        if self._transition_brightness_buffer == 0:
            self._transition_brightness_buffer = None

    def _supersede_recall(self) -> None:
        self._cancel_power_check()
        self._recalled_during_transition = False

    def async_transition_complete(self, _: Any = None) -> None:
        """Verify a conflicting off report rather than guessing which command won."""
        buffered_off = (
            self._transition_brightness_buffer == 0
            if self._transition_on_off_buffer is None
            else not self._transition_on_off_buffer
        )
        verify_off = self._recalled_during_transition and buffered_off
        self._recalled_during_transition = False
        if verify_off:
            self._clear_buffered_power()
        super().async_transition_complete()
        if verify_off:
            task = self.device.gateway.async_create_task(
                self._confirm_power(), name=f"confirm_scene_power_{self.unique_id}"
            )
            self._power_check = task
            self._tracked_tasks.append(task)
            task.add_done_callback(self._tracked_tasks.remove)

    async def _confirm_power(self) -> None:
        on_off = self.endpoint.zigpy_endpoint.on_off
        attr = OnOff.AttributeDefs.on_off.name
        try:
            values, failures = await on_off.read_attributes([attr], allow_cache=False)
            if attr in values:
                # The normal ZHA read-event handler applies the device's reply.
                return
            error = failures
        except (TimeoutError, ZigbeeException) as exc:
            error = exc
        self.warning(
            "Could not verify power after scene recall; using off report: %r", error
        )
        self._state = False
        self.maybe_emit_state_changed_event()

    async def async_turn_on(
        self,
        *,
        effect: str | None = None,
        transition: float | None = None,
        brightness: int | None = None,
        flash: FlashMode | None = None,
        color_temp: int | None = None,
        xy_color: tuple[float, float] | None = None,
    ) -> None:
        """Route named effects to scene recall and other controls to the ZHA light."""
        async with self._scenes.command_lock:
            if effect is not None and effect != EFFECT_OFF:
                if effect not in SCENE_NAMES:
                    raise ZHAException(f"Unknown Floor Lamp T1 effect: {effect}")
                await self._scenes.recall_scene(SCENE_NAMES.index(effect))
                # Recall turns the lamp on and supplies its colors, even if an HA
                # scene snapshot also contains the old static color.
                if brightness is None and transition is None and flash is None:
                    return
                color_temp = xy_color = None
            else:
                # Only a separate command supersedes the recall, not a brightness
                # adjustment sent as part of the same preset request.
                self._supersede_recall()
                if effect == EFFECT_OFF and color_temp is None and xy_color is None:
                    # The lamp has no stop-scene command. Reapply its last known solid
                    # color, or use neutral white if it has not reported one yet.
                    if self.color_mode == ColorMode.XY and self.xy_color not in (
                        None,
                        (0, 0),
                    ):
                        xy_color = self.xy_color
                    else:
                        color_temp = self.color_temp or 250  # 4000 K in mireds

            await super().async_turn_on(
                transition=transition,
                brightness=brightness,
                flash=flash,
                color_temp=color_temp,
                xy_color=xy_color,
            )

    async def async_turn_off(self, *, transition: float | None = None) -> None:
        """Let a new off command supersede an earlier scene recall."""
        async with self._scenes.command_lock:
            self._supersede_recall()
            await super().async_turn_off(transition=transition)

    async def async_handle_color_commands(
        self,
        color_temp: int | None,
        duration: float,
        xy_color: tuple[float, float] | None,
        new_color_provided_while_off: bool,
        t_log: dict[str, Any],
    ) -> bool:
        """Leave the active scene when a static color command succeeds."""
        applied = await super().async_handle_color_commands(
            color_temp, duration, xy_color, new_color_provided_while_off, t_log
        )
        if applied and (color_temp is not None or xy_color is not None):
            self._scenes.update_attribute(
                AqaraSceneCluster.AttributeDefs.active_scene, NO_BUILT_IN_SCENE
            )
        return applied


(
    QuirkBuilder(AQARA, "lumi.models.4447_6207")
    .friendly_name(manufacturer=AQARA, model="Floor Lamp T1")
    .replaces(AqaraSceneCluster)
    .replaces_entity(
        Light, FloorLampT1Light, endpoint_id=1, cluster_id=OnOff.cluster_id
    )
    .switch(
        AqaraSceneCluster.AttributeDefs.music_sync.name,
        AqaraSceneCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        attribute_initialized_from_cache=False,
        translation_key="music_sync",
        fallback_name="Music sync",
    )
    .enum(
        AqaraSceneCluster.AttributeDefs.music_mode.name,
        MusicMode,
        AqaraSceneCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        attribute_initialized_from_cache=False,
        translation_key="music_sync_mode",
        fallback_name="Music sync mode",
    )
    .number(
        AqaraSceneCluster.AttributeDefs.music_sensitivity.name,
        AqaraSceneCluster.cluster_id,
        min_value=0,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        entity_type=EntityType.STANDARD,
        attribute_initialized_from_cache=False,
        translation_key="music_sync_sensitivity",
        fallback_name="Music sync sensitivity",
    )
    .adds_entity(
        BuiltInSceneSelect,
        endpoint_id=1,
        cluster_id=AqaraSceneCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        unique_id_suffix="built_in_scene",
        force_create=True,
        translation_key="built_in_scene",
        fallback_name="Built-in scene",
    )
    .add_to_registry()
)
