"""Shelly Power Strip Gen4 LED settings over the manufacturer RPC cluster.

The documented POWERSTRIP_UI palette is shared by the four sockets. Firmware
does not reliably return RPC results over Zigbee: these are last-sent settings,
not reported device state. No configuration is sent during initialization.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import math
from typing import Any

from zha.application.platforms import ZclPlatformEntity
from zha.application.platforms.light import BaseLight
from zha.application.platforms.light.const import ColorMode, FlashMode
from zigpy.exceptions import ZigbeeException
import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import (
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    AttributeWrittenEvent,
    foundation,
)
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import PERCENTAGE, EntityType, QuirkBuilder
from zhaquirks.shelly import SHELLY_MANUFACTURER_CODE
from zhaquirks.shelly.wifi import (
    SHELLY_WIFI_SETUP_ENDPOINT_ID,
    ShellyCustomProfileDevice,
    ShellyRpcCluster,
    ShellyWiFiSetupCluster,
)

_LED_SETTINGS_UPDATED = "shelly_led_settings_updated"


class LedMode(t.enum8):
    """LED indication modes supported by POWERSTRIP_UI."""

    Off = 0
    Switch = 1
    Power = 2


def _percentage_attribute(attribute_id: int) -> ZCLAttributeDef:
    """Define a local, percentage-valued LED setting."""
    return ZCLAttributeDef(
        id=attribute_id,
        type=t.uint8_t,
        access="rw",
        manufacturer_code=SHELLY_MANUFACTURER_CODE,
    )


class ShellyPowerStripLEDCluster(LocalDataCluster):
    """Local settings translated into partial POWERSTRIP_UI.SetConfig RPCs."""

    # This cluster exists only in the quirk, never on the physical device.
    cluster_id = 0xFC10
    name = "Shelly Power Strip LEDs"
    ep_attribute = "shelly_power_strip_leds"

    class AttributeDefs(BaseAttributeDefs):
        """Last-sent settings; unknown until a write or cache restoration."""

        led_mode = ZCLAttributeDef(
            id=0x0000,
            type=LedMode,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        led_on_red = _percentage_attribute(0x0001)
        led_on_green = _percentage_attribute(0x0002)
        led_on_blue = _percentage_attribute(0x0003)
        led_on_brightness = _percentage_attribute(0x0004)
        led_off_red = _percentage_attribute(0x0005)
        led_off_green = _percentage_attribute(0x0006)
        led_off_blue = _percentage_attribute(0x0007)
        led_off_brightness = _percentage_attribute(0x0008)
        led_power_brightness = _percentage_attribute(0x0009)

    def __init__(self, *args, **kwargs):
        """Protect partial color updates, including their cached components."""
        super().__init__(*args, **kwargs)
        self._settings_lock = asyncio.Lock()
        self._updating_cache = False

    async def read_attributes(
        self,
        attributes: list[int | str | ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs,
    ) -> tuple[dict, dict]:
        """Return last-sent values without polling broken firmware RPC reads."""
        success = {}
        failure = {}
        for attribute in attributes:
            attr = self.find_attribute(attribute)
            value = self.get(attr.name)
            if value is None:
                # Unknown is temporary, not an unsupported attribute.
                failure[attribute] = foundation.Status.FAILURE
            else:
                success[attribute] = value
        return success, failure

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        *,
        update_cache: bool = True,
        **kwargs,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Validate settings, send only changed fields, then remember them."""
        return await self.update_settings(lambda: attributes, update_cache=update_cache)

    async def update_settings(
        self,
        build: Callable[[], dict[str | int | ZCLAttributeDef, Any]],
        *,
        update_cache: bool = True,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Build dependent settings and commit them under the same lock."""
        async with self._settings_lock:
            values = {}
            errors = []
            for attribute, value in build().items():
                attr = self.find_attribute(attribute)
                maximum = 2 if attr.name == "led_mode" else 100
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or value not in range(maximum + 1)
                ):
                    errors.append(
                        foundation.WriteAttributesStatusRecord(
                            foundation.Status.INVALID_VALUE, attr.id
                        )
                    )
                else:
                    values[attr.name] = attr.type(int(value))
            if errors:
                return [errors]
            if not values:
                return [
                    [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
                ]

            config = self._led_config(values)
            rpc = self.endpoint.in_clusters[ShellyRpcCluster.cluster_id]
            await rpc.send_rpc("POWERSTRIP_UI.SetConfig", {"config": {"leds": config}})
            if update_cache:
                # Attribute events still update persistence and individual sliders,
                # but color entities must see the whole palette in one state.
                self._updating_cache = True
                try:
                    for name, value in values.items():
                        self._update_attribute(self.attributes_by_name[name].id, value)
                finally:
                    self._updating_cache = False
                self.emit(_LED_SETTINGS_UPDATED)

        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    def _led_config(self, values: dict[str, Any]) -> dict[str, Any]:
        """Build a partial LED config, completing RGB arrays from cached values."""
        config: dict[str, Any] = {}
        if "led_mode" in values:
            config["mode"] = LedMode(values["led_mode"]).name.lower()

        colors: dict[str, Any] = {}
        for state in ("on", "off"):
            palette: dict[str, Any] = {}
            names = [f"led_{state}_{channel}" for channel in ("red", "green", "blue")]
            if any(name in values for name in names):
                # A color is an atomic RGB array in Shelly's API. The first edit
                # defines unset peers as zero; subsequent edits preserve them.
                for name in names:
                    values.setdefault(name, self.get(name, 0))
                palette["rgb"] = [int(values[name]) for name in names]
            if (brightness := f"led_{state}_brightness") in values:
                palette["brightness"] = int(values[brightness])
            if palette:
                colors.setdefault("switch:0", {})[state] = palette

        if "led_power_brightness" in values:
            colors["power"] = {"brightness": int(values["led_power_brightness"])}
        if colors:
            config["colors"] = colors
        return config


def rgb_to_xy(rgb: tuple[int, int, int]) -> tuple[float, float]:
    """Convert Shelly RGB percentages to the D65 XY space used by HA lights."""
    linear = [
        ((value / 100 + 0.055) / 1.055) ** 2.4
        if value / 100 > 0.04045
        else value / 100 / 12.92
        for value in rgb
    ]
    red, green, blue = linear
    x = red * 0.664511 + green * 0.154324 + blue * 0.162028
    y = red * 0.283881 + green * 0.668433 + blue * 0.047685
    z = red * 0.000088 + green * 0.072310 + blue * 0.986039
    total = x + y + z
    return (round(x / total, 4), round(y / total, 4)) if total else (0.0, 0.0)


def xy_to_rgb(xy: tuple[float, float]) -> tuple[int, int, int]:
    """Convert an XY chromaticity to normalized Shelly RGB percentages."""
    x, y = xy
    if x == y == 0:
        return (0, 0, 0)
    if (
        not all(math.isfinite(v) and 0 <= v <= 1 for v in xy)
        or y == 0
        or x + y > 1.00001
    ):
        raise ValueError("Invalid XY color")
    # Peak normalization cancels luminance, so avoid dividing by a tiny y.
    z = 1 - x - y
    linear = (
        x * 1.656492 - y * 0.354851 - z * 0.255038,
        -x * 0.707196 + y * 1.655397 + z * 0.036152,
        x * 0.051713 - y * 0.121364 + z * 1.011530,
    )
    # Normalize before gamma correction to preserve chromaticity. Brightness
    # is controlled independently, so the strongest RGB channel is 100%.
    scale = max(linear)
    normalized = [max(0, v) / scale for v in linear]
    return tuple(
        round((12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055) * 100)
        for v in normalized
    )


class ShellyLEDPaletteLight(BaseLight, ZclPlatformEntity):
    """A color picker for one shared LED palette, never an outlet relay."""

    def __init__(self, *args, palette: str, **kwargs):
        """Bind the light to the shared LED settings cache."""
        self._prefix = f"led_{palette}_"
        super().__init__(*args, **kwargs)
        self._state = None
        self._color_mode = ColorMode.XY
        self._supported_color_modes = {ColorMode.XY}

    @property
    def is_on(self) -> bool:
        """Whether this palette is enabled in the manual indication mode."""
        return self._cluster.get("led_mode") == LedMode.Switch and bool(self.brightness)

    @property
    def brightness(self) -> int | None:
        """Map the remembered percentage to HA's 0–255 brightness range."""
        value = self._cluster.get(f"{self._prefix}brightness")
        return round(value * 255 / 100) if value is not None else None

    @property
    def xy_color(self) -> tuple[float, float] | None:
        """Derive color from the shared cache, including old slider updates."""
        values = tuple(
            self._cluster.get(f"{self._prefix}{channel}")
            for channel in ("red", "green", "blue")
        )
        return rgb_to_xy(values) if all(v is not None for v in values) else None

    def on_add(self) -> None:
        """Listen for local settings changes and release listeners on removal."""
        super().on_add()
        self._on_remove_callbacks.append(
            self._cluster.on_event(_LED_SETTINGS_UPDATED, self._settings_updated)
        )
        for event_type in (
            AttributeReadEvent,
            AttributeReportedEvent,
            AttributeUpdatedEvent,
            AttributeWrittenEvent,
        ):
            self._on_remove_callbacks.append(
                self._cluster.on_event(event_type.event_type, self._settings_updated)
            )

    def _settings_updated(self, event: Any) -> None:
        """Refresh both palettes when their values or the shared mode changes."""
        if not self._cluster._updating_cache:
            self.maybe_emit_state_changed_event()

    async def async_turn_on(
        self,
        *,
        transition: float | None = None,
        brightness: int | None = None,
        effect: str | None = None,
        flash: FlashMode | None = None,
        color_temp: int | None = None,
        xy_color: tuple[float, float] | None = None,
    ) -> None:
        """Set a complete palette update and select Switch mode in one RPC."""
        if brightness is not None and (
            isinstance(brightness, bool)
            or not isinstance(brightness, (int, float))
            or brightness not in range(256)
        ):
            raise ValueError("Brightness must be an integer from 0 to 255")
        rgb = xy_to_rgb(xy_color) if xy_color is not None else None
        if brightness == 0:
            await self.async_turn_off()
            return
        values = {"led_mode": LedMode.Switch}
        if rgb is not None:
            values.update(
                {
                    f"{self._prefix}{channel}": value
                    for channel, value in zip(
                        ("red", "green", "blue"), rgb, strict=True
                    )
                }
            )

        def prepare():
            requested = brightness
            if requested is None and not self.brightness:
                requested = self._off_brightness or 255
            if requested is not None:
                values[f"{self._prefix}brightness"] = max(
                    1, round(requested * 100 / 255)
                )
            return values

        result = await self._cluster.update_settings(prepare)
        if any(record.status != foundation.Status.SUCCESS for record in result[0]):
            raise ZigbeeException("LED palette update rejected")

    async def async_turn_off(self, *, transition: float | None = None) -> None:
        """Extinguish only this palette without touching the relays or mode."""
        previous = None

        def prepare():
            nonlocal previous
            previous = self.brightness
            return {f"{self._prefix}brightness": 0}

        result = await self._cluster.update_settings(prepare)
        if any(record.status != foundation.Status.SUCCESS for record in result[0]):
            raise ZigbeeException("LED palette update rejected")
        if previous:
            self._off_brightness = previous
            self.maybe_emit_state_changed_event()


builder = (
    QuirkBuilder("Shelly", "Power Strip")
    .zigpy_device_class(ShellyCustomProfileDevice)
    .replaces(ShellyRpcCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .replaces(ShellyWiFiSetupCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .adds(ShellyPowerStripLEDCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .enum(
        attribute_name="led_mode",
        enum_class=LedMode,
        cluster_id=ShellyPowerStripLEDCluster.cluster_id,
        endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID,
        translation_key="shelly_led_mode",
        fallback_name="LED indication mode",
    )
)

for palette in ("on", "off"):
    builder.adds_entity(
        ShellyLEDPaletteLight,
        endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID,
        cluster_id=ShellyPowerStripLEDCluster.cluster_id,
        palette=palette,
        unique_id_suffix=f"led_{palette}_color",
        entity_type=EntityType.CONFIG,
        primary=False,
        translation_key=f"shelly_led_{palette}_color",
        fallback_name=f"LED color (socket {palette})",
    )

for attribute_name, label in (
    ("led_on_red", "LED red (socket on)"),
    ("led_on_green", "LED green (socket on)"),
    ("led_on_blue", "LED blue (socket on)"),
    ("led_on_brightness", "LED brightness (socket on)"),
    ("led_off_red", "LED red (socket off)"),
    ("led_off_green", "LED green (socket off)"),
    ("led_off_blue", "LED blue (socket off)"),
    ("led_off_brightness", "LED brightness (socket off)"),
    ("led_power_brightness", "LED brightness (Power mode)"),
):
    builder.number(
        attribute_name=attribute_name,
        cluster_id=ShellyPowerStripLEDCluster.cluster_id,
        endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID,
        min_value=0,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        mode="slider",
        initially_disabled=attribute_name != "led_power_brightness",
        translation_key=f"shelly_{attribute_name}",
        fallback_name=label,
    )

builder.add_to_registry()
