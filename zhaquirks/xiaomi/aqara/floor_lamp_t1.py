"""Aqara Floor Lamp T1 (LB-L18D / LB-L18E) lighting controls.

The selector shows the last known scene; the lamp does not report physical
button changes. Protocol: https://github.com/Koenkk/zigbee-herdsman-converters/pull/14015
"""

import asyncio
from enum import IntEnum
from itertools import groupby
from typing import Any, Self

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
from zigpy.zcl import (
    AttributeClearedEvent,
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    AttributeWrittenEvent,
    foundation,
)
from zigpy.zcl.clusters.general import LevelControl, OnOff

from zhaquirks.builder import EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.xiaomi import AQARA

AQARA_CODE = t.uint16_t(0x115F)
ZONE_COUNT = 18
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
ANIMATIONS = {
    "breathing": 1,
    "twinkle": 2,
    "rainbow_fade": 3,
    "color_fade": 5,
    "segment_fade": 6,
    "wave": 7,
    "running_wave": 8,
    "hard_switch": 9,
    "marquee": 10,
    "marquee_2": 11,
    "marquee_fast": 12,
    "marquee_reverse": 13,
    "alternating_dim": 15,
    "color_wipe": 16,
    "comet": 17,
    "comet_reverse": 18,
    "fill": 19,
}


class MusicMode(t.enum8):
    """Animation modes driven by the lamp's microphone."""

    Stretch = 1
    Pulse = 2
    Dash = 3
    Flash = 4


def _linear_channel(channel: object) -> float:
    if type(channel) is not int or not 0 <= channel <= 255:
        raise ValueError("Each color must have three RGB integers from 0 through 255")
    v = channel / 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _xy(rgb: object) -> bytes | None:
    """Pack sRGB into the lamp's two big-endian CIE xy coordinates."""
    if not isinstance(rgb, list) or len(rgb) != 3:
        raise ValueError("Expected an RGB triplet")
    r, g, b = map(_linear_channel, rgb)
    if r == g == b == 0:
        return None
    x = 0.4124564 * r + 0.3575761 * g + 0.1804375 * b
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = 0.0193339 * r + 0.1191920 * g + 0.9503041 * b
    return b"".join(
        int(v / (x + y + z) * 65535 + 0.5).to_bytes(2, "big") for v in (x, y)
    )


def _pattern_bytes(pattern: dict[str, object]) -> bytes:
    """Encode the lamp's version prefix and its small integer-keyed CBOR maps."""
    if pattern.keys() - {"style", "colors", "speed"}:
        raise ValueError("Pattern fields are style, colors, and optional speed")
    style, colors = pattern.get("style"), pattern.get("colors")
    if not isinstance(style, str) or style not in (
        "zones",
        "repeat",
        "gradient",
        "stretch",
        *ANIMATIONS,
    ):
        raise ValueError(f"Unknown T1 pattern style: {style!r}")
    limit = ZONE_COUNT if style == "zones" else 6 if style == "repeat" else 8
    if not isinstance(colors, list) or not 1 <= len(colors) <= limit:
        raise ValueError(f"{style} needs 1-{limit} RGB colors")
    palette = [_xy(rgb) for rgb in colors]
    if style == "zones":
        # The device consumes runs from the top down. Missing upper zones are off.
        palette.extend([None] * (ZONE_COUNT - len(palette)))
        runs = []
        for xy, group in groupby(reversed(palette)):
            count = len(list(group))
            runs.append(
                (b"\xa1" if xy is None else b"\xa2\x04\x1a" + xy) + bytes([9, count])
            )
        return (
            b"\x01\x00\xa4\x00\x03\x01\x04\x0f"
            + bytes([len(runs), 16, 0x80 + len(runs)])
            + b"".join(runs)
        )

    n = len(palette)
    if style in ANIMATIONS:
        speed = pattern.get("speed", 50)
        if (
            not isinstance(speed, (int, float))
            or isinstance(speed, bool)
            or not 1 <= speed <= 100
            or speed != int(speed)
        ):
            raise ValueError("Animation speed must be an integer from 1 through 100")
        speed = int(speed)
        speed_bytes = bytes([speed]) if speed < 24 else bytes([0x18, speed])
        header = (
            bytes([0xA5, 0, 1, 7, ANIMATIONS[style], 8])
            + speed_bytes
            + bytes([19, n, 20])
        )
    else:
        header = (
            b"\xa4\x00\x03\x01\x01"
            if style == "repeat"
            else bytes([0xA5, 0, 3, 1, 2, 14, 0xF5 if style == "gradient" else 0xF4])
        )
        header += bytes([15, n, 16])
    entry = b"\xa2\x09\x01\x04\x1a" if style == "repeat" else b"\xa1\x04\x1a"
    body = bytearray(b"\x01\x00" + header + bytes([0x80 + n]))
    for xy in palette:
        if xy is None:
            raise ValueError(
                "Black means off in zones; use non-black colors for a palette"
            )
        body.extend(entry + xy)
    return bytes(body)


class PatternData(t.LongOctetString):
    """Accept a blueprint's structured palette; serialize as one ZCL long octet string."""

    def __new__(cls, value: bytes | dict[str, object]) -> Self:
        """Convert a structured palette to the manufacturer's command payload."""
        if isinstance(value, dict):
            value = _pattern_bytes(value)
        if not isinstance(value, bytes):
            raise TypeError("Expected a T1 pattern object or bytes")
        return super().__new__(cls, value)


class SetPattern(foundation.CommandSchema):
    """Apply a custom pattern."""

    pattern: PatternData


class RecallScene(foundation.CommandSchema):
    """Recall a factory preset by its numeric ID."""

    scene_id: t.uint8_t


class AqaraSceneCluster(CustomCluster):
    """Manufacturer-specific lighting cluster on endpoint 1."""

    cluster_id = 0xFC0F
    ep_attribute = "aqara_light_scenes"

    class AttributeDefs(foundation.BaseAttributeDefs):
        """Scene and microphone settings."""

        active_scene = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0006),
            type=t.uint8_t,
            access=foundation.ZCLAttributeAccess.Read,
            manufacturer_code=AQARA_CODE,
        )
        music_sync = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0013),
            type=t.Bool,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write,
            manufacturer_code=AQARA_CODE,
        )
        music_mode = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0015),
            type=MusicMode,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write,
            manufacturer_code=AQARA_CODE,
        )
        music_sensitivity = foundation.ZCLAttributeDef(
            id=t.uint16_t(0x0016),
            type=t.uint8_t,
            access=foundation.ZCLAttributeAccess.Read
            | foundation.ZCLAttributeAccess.Write,
            manufacturer_code=AQARA_CODE,
        )

    class ServerCommandDefs(foundation.BaseCommandDefs):
        """Commands accepted by the lamp."""

        recall_scene = foundation.ZCLCommandDef(
            id=t.uint8_t(0x00), schema=RecallScene, manufacturer_code=AQARA_CODE
        )
        set_pattern = foundation.ZCLCommandDef(
            id=t.uint8_t(0x0A), schema=SetPattern, manufacturer_code=AQARA_CODE
        )

    @property
    def scene_name(self) -> str | None:
        """Return the last known built-in scene, if any."""
        scene_id = self.get(self.AttributeDefs.active_scene.name)
        # The lamp returns 0xFF when no built-in scene is running.
        return SCENE_NAMES[scene_id] if scene_id in range(len(SCENE_NAMES)) else None

    async def _send_scene(
        self,
        command: foundation.ZCLCommandDef,
        payload: int | PatternData,
        active_scene: int,
    ) -> None:
        if self.get("music_sync"):
            await write_attributes_safe(self, {"music_sync": False})
        await self.command(
            command.id,
            payload,
            expect_reply=False,
            disable_default_response=True,
            ask_for_ack=True,
        )
        self.update_attribute(self.AttributeDefs.active_scene, active_scene)
        self.update_attribute(self.AttributeDefs.music_sync, t.Bool.false)
        self.endpoint.in_clusters[OnOff.cluster_id].update_attribute(
            OnOff.AttributeDefs.on_off, t.Bool.true
        )

    async def recall_scene(self, scene_id: int) -> None:
        """Recall one of the lamp's built-in scenes."""
        if scene_id not in range(len(SCENE_NAMES)):
            raise ValueError("Built-in scene must be 0-47")
        await self._send_scene(self.ServerCommandDefs.recall_scene, scene_id, scene_id)

    async def set_pattern(self, pattern: PatternData) -> None:
        """Apply a palette and restore the previous nonzero brightness."""
        level = self.endpoint.in_clusters[LevelControl.cluster_id]
        values, failures = await level.read_attributes(
            ["current_level"], allow_cache=True
        )
        brightness = values.get("current_level")
        if brightness is None or brightness not in range(255):
            raise ZHAException(
                f"Cannot preserve the lamp's brightness: {brightness!r} ({failures})"
            )
        await self._send_scene(self.ServerCommandDefs.set_pattern, pattern, 0xFF)
        # Setting a custom pattern brings the lamp to full brightness.
        if 0 < brightness < 254:
            await asyncio.sleep(0.3)
            await level.command(
                LevelControl.ServerCommandDefs.move_to_level.id,
                brightness,
                0,
                0,
                0,
                expect_reply=False,
                disable_default_response=True,
                ask_for_ack=True,
            )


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
        await self._cluster.recall_scene(self.options.index(option))

    async def async_update(self) -> None:
        """Read the active scene on demand, without enabling background polling."""
        values, failures = await self.cluster.read_attributes([self._attribute_name])
        if self._attribute_name not in values:
            raise ZHAException(f"Could not read the active scene: {failures}")


class FloorLampT1Light(Light):
    """Expose Aqara scene recall through the native light effect picker."""

    _transition_brightness_buffer: int | None

    @property
    def _scenes(self) -> AqaraSceneCluster:
        cluster = self.endpoint.zigpy_endpoint.in_clusters[AqaraSceneCluster.cluster_id]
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
        if (
            self.is_transitioning
            and isinstance(event, AttributeUpdatedEvent)
            and event.attribute_id == OnOff.AttributeDefs.on_off.id
            and event.value
        ):
            # Scene recall sets this cache locally after acknowledgement. Unlike
            # an in-flight Zigbee report, it supersedes a preceding power-off.
            self._state = True
            self._off_with_transition = False
            self._off_brightness = None
            if self._transition_brightness_buffer == 0:
                self._transition_brightness_buffer = None
            self.maybe_emit_state_changed_event()
            return
        super().handle_attribute_updated(event)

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
        if effect is not None and effect != EFFECT_OFF:
            if effect not in SCENE_NAMES:
                raise ZHAException(f"Unknown Floor Lamp T1 effect: {effect}")
            await self._scenes.recall_scene(SCENE_NAMES.index(effect))
            # Recall turns the lamp on and supplies its colors, even if an HA
            # scene snapshot also contains the old static color.
            if brightness is None and transition is None and flash is None:
                return
            color_temp = xy_color = None
        elif effect == EFFECT_OFF and color_temp is None and xy_color is None:
            # The lamp has no stop-scene command. Reapply its last known solid
            # color, or use neutral white if it has not reported one yet.
            if self.color_mode == ColorMode.XY and self.xy_color not in (None, (0, 0)):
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
                AqaraSceneCluster.AttributeDefs.active_scene, 0xFF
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
        "music_sync",
        AqaraSceneCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        attribute_initialized_from_cache=False,
        translation_key="music_sync",
        fallback_name="Music sync",
    )
    .enum(
        "music_mode",
        MusicMode,
        AqaraSceneCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        attribute_initialized_from_cache=False,
        translation_key="music_sync_mode",
        fallback_name="Music sync mode",
    )
    .number(
        "music_sensitivity",
        AqaraSceneCluster.cluster_id,
        min_value=0,
        max_value=100,
        step=1,
        unit="%",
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
        translation_key="built_in_scene",
        fallback_name="Built-in scene",
        force_create=True,
    )
    .add_to_registry()
)
