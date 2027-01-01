"""Tuya TS0505B (manufacturer _TZ3210_cjnogdm9) power-on defaults and transitions.

Adds a local configuration cluster to each matching bulb exposing its Tuya
"tuyaOnStartUp" power-on behaviour and default colour/brightness.  Writes are
translated into the manufacturer-specific command 0xF9 on the Color Control
cluster (0x0300), which is what these bulbs use to remember their state across
a mains power cycle (they do not support the ZCL start-up attributes).

Also replaces the Level Control and Color Control clusters to force
transition_time to 0 on level/colour commands.  These bulbs have a firmware
transition-timer bug: turning off with a transition, or turning on during a
transition, can leave them flashing, misreporting state, or turning back off
when the old transition timer expires.

This quirk is based on the TS0505B implementation in
zigbee-herdsman-converters (tuyaTz.color_power_on_behavior).
"""

from __future__ import annotations

import logging
from typing import Any

from zha.application.platforms.light import Light
from zha.application.platforms.light.const import LightEntityFeature
from zigpy import types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.lighting import Color
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    WriteAttributesStatusRecord,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks import LocalDataCluster
from zhaquirks.builder import DEGREE, PERCENTAGE, QuirkBuilder, UnitOfTemperature
from zhaquirks.clusters import CustomCluster

_LOGGER = logging.getLogger(__name__)

MANUFACTURER = "_TZ3210_cjnogdm9"
MODEL = "TS0505B"

POWER_ON_CLUSTER_ID = 0xFC00

BRIGHTNESS_MIN_PCT = 1
BRIGHTNESS_MAX_PCT = 100
BRIGHTNESS_MIN_RAW = 10
BRIGHTNESS_MAX_RAW = 1000

COLOR_TEMP_MIN_KELVIN = 2000
COLOR_TEMP_MAX_KELVIN = 6535
COLOR_TEMP_MIN_MIREDS = 153
COLOR_TEMP_MAX_MIREDS = 500

HUE_MAX = 360
SATURATION_MAX_PCT = 100
SATURATION_MAX_RAW = 1000

MODE_SCALE = 256


class PowerOnBehavior(t.enum8):
    """Tuya power-on behaviour modes."""

    Initial = 0x00
    Previous = 0x01
    Customized = 0x02


class PowerOnColorMode(t.enum8):
    """Which part of the customized state is stored."""

    Color_Temperature = 0x00
    Color = 0x01


class TuyaColorCluster(CustomCluster, Color):
    """Color Control cluster with Tuya power-on command and instant transitions."""

    class ServerCommandDefs(Color.ServerCommandDefs):
        """Server command definitions."""

        tuya_on_start_up = ZCLCommandDef(
            id=0xF9,
            schema={"mode": t.uint16_t, "data": t.List[t.uint8_t]},
            is_manufacturer_specific=False,
        )

    async def command(
        self, command_id, *args, manufacturer=None, expect_reply=True, **kwargs
    ):
        """Force transition_time to 0 for the TS0505B transition-timer bug."""
        if command_id in {
            Color.ServerCommandDefs.move_to_hue.id,
            Color.ServerCommandDefs.move_to_saturation.id,
            Color.ServerCommandDefs.move_to_hue_and_saturation.id,
            Color.ServerCommandDefs.move_to_color.id,
            Color.ServerCommandDefs.move_to_color_temp.id,
        }:
            if "transition_time" in kwargs:
                kwargs["transition_time"] = 0
            elif len(args) >= 2:
                args = args[:-1] + (0,)

        return await super().command(
            command_id,
            *args,
            manufacturer=manufacturer,
            expect_reply=expect_reply,
            **kwargs,
        )


class TuyaLevelControl(CustomCluster, LevelControl):
    """Level Control cluster that forces instant transitions on TS0505B."""

    async def command(
        self, command_id, *args, manufacturer=None, expect_reply=True, **kwargs
    ):
        """Force transition_time to 0 for the TS0505B transition-timer bug."""
        if command_id in {
            LevelControl.ServerCommandDefs.move_to_level.id,
            LevelControl.ServerCommandDefs.move_to_level_with_on_off.id,
        }:
            if "transition_time" in kwargs:
                kwargs["transition_time"] = 0
            elif len(args) >= 2:
                args = (args[0], 0) + tuple(args[2:])

        return await super().command(
            command_id,
            *args,
            manufacturer=manufacturer,
            expect_reply=expect_reply,
            **kwargs,
        )


class TuyaTS0505BLight(Light):
    """Light entity that does not advertise transition support."""

    def recompute_capabilities(self) -> None:
        """Recompute capabilities without transition support."""
        super().recompute_capabilities()
        self._supported_features &= ~LightEntityFeature.TRANSITION


class TuyaPowerOnConfigCluster(LocalDataCluster):
    """Local cluster exposing Tuya power-on defaults."""

    cluster_id = POWER_ON_CLUSTER_ID
    name = "Tuya power-on configuration"
    ep_attribute = "tuya_power_on_config"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        power_on_behavior = ZCLAttributeDef(
            id=0x0000,
            type=PowerOnBehavior,
            access="rw",
            is_manufacturer_specific=False,
        )
        power_on_color_mode = ZCLAttributeDef(
            id=0x0001,
            type=PowerOnColorMode,
            access="rw",
            is_manufacturer_specific=False,
        )
        power_on_brightness = ZCLAttributeDef(
            id=0x0002,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        power_on_color_temperature = ZCLAttributeDef(
            id=0x0003,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        power_on_hue = ZCLAttributeDef(
            id=0x0004,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        power_on_saturation = ZCLAttributeDef(
            id=0x0005,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=False,
        )

    # The bulbs do not expose their stored power-on state for reading, so these
    # are only the initial values shown in Home Assistant until changed.
    _DEFAULT_VALUES = {
        AttributeDefs.power_on_behavior.id: PowerOnBehavior.Previous,
        AttributeDefs.power_on_color_mode.id: PowerOnColorMode.Color_Temperature,
        AttributeDefs.power_on_brightness.id: 100,
        AttributeDefs.power_on_color_temperature.id: 4000,
        AttributeDefs.power_on_hue.id: 0,
        AttributeDefs.power_on_saturation.id: 100,
    }

    @staticmethod
    def _as_int(value: Any, default: int = 0) -> int:
        if value is None:
            return default
        if hasattr(value, "value"):
            return int(value.value)
        return int(value)

    def _get_int(self, name: str, default: int) -> int:
        return self._as_int(self.get(name), default)

    def _build_payload(self) -> tuple[int, list[int]]:
        behavior = self._get_int(
            self.AttributeDefs.power_on_behavior.name,
            PowerOnBehavior.Previous.value,
        )

        data = [0] * 10

        if behavior == PowerOnBehavior.Customized.value:
            brightness_pct = max(
                BRIGHTNESS_MIN_PCT,
                min(
                    BRIGHTNESS_MAX_PCT,
                    self._get_int(self.AttributeDefs.power_on_brightness.name, 100),
                ),
            )
            brightness = max(
                BRIGHTNESS_MIN_RAW,
                min(
                    BRIGHTNESS_MAX_RAW,
                    round(brightness_pct / BRIGHTNESS_MAX_PCT * BRIGHTNESS_MAX_RAW),
                ),
            )

            color_mode = self._get_int(
                self.AttributeDefs.power_on_color_mode.name,
                PowerOnColorMode.Color_Temperature.value,
            )

            if color_mode == PowerOnColorMode.Color.value:
                hue = max(
                    0,
                    min(
                        HUE_MAX,
                        self._get_int(self.AttributeDefs.power_on_hue.name, 0),
                    ),
                )
                saturation = max(
                    0,
                    min(
                        SATURATION_MAX_PCT,
                        self._get_int(self.AttributeDefs.power_on_saturation.name, 100),
                    ),
                )
                sat_norm = max(0, min(SATURATION_MAX_RAW, round(saturation * 10)))
                data = [
                    (hue >> 8) & 0xFF,
                    hue & 0xFF,
                    (sat_norm >> 8) & 0xFF,
                    sat_norm & 0xFF,
                    (brightness >> 8) & 0xFF,
                    brightness & 0xFF,
                    0,
                    0,
                    0,
                    0,
                ]
            else:
                kelvin = max(
                    COLOR_TEMP_MIN_KELVIN,
                    min(
                        COLOR_TEMP_MAX_KELVIN,
                        self._get_int(
                            self.AttributeDefs.power_on_color_temperature.name,
                            4000,
                        ),
                    ),
                )
                mireds = 1_000_000 / kelvin
                ct_norm = max(
                    0,
                    min(
                        1000,
                        round(
                            (COLOR_TEMP_MAX_MIREDS - mireds)
                            / (COLOR_TEMP_MAX_MIREDS - COLOR_TEMP_MIN_MIREDS)
                            * 1000
                        ),
                    ),
                )
                data = [
                    0,
                    0,
                    0,
                    0,
                    0,
                    0,
                    (brightness >> 8) & 0xFF,
                    brightness & 0xFF,
                    (ct_norm >> 8) & 0xFF,
                    ct_norm & 0xFF,
                ]

        return behavior * MODE_SCALE, data

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, object],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs,
    ) -> list[list[WriteAttributesStatusRecord]]:
        """Update local attributes and send the Tuya power-on command."""
        changed_names: set[str] = set()
        clean_attributes: dict[str | int | ZCLAttributeDef, object] = {}
        for key, value in attributes.items():
            if isinstance(key, str):
                attr_name = key
            elif isinstance(key, ZCLAttributeDef):
                attr_name = key.name
            else:
                try:
                    attr_name = self.find_attribute(key).name
                except KeyError:
                    attr_name = None

            if attr_name is not None:
                changed_names.add(attr_name)
                if attr_name in (
                    self.AttributeDefs.power_on_behavior.name,
                    self.AttributeDefs.power_on_color_mode.name,
                ):
                    value = self._as_int(value)

            clean_attributes[attr_name if attr_name is not None else key] = value

        result = await super().write_attributes(
            clean_attributes, manufacturer=manufacturer, **kwargs
        )

        state_attrs = {
            self.AttributeDefs.power_on_color_mode.name,
            self.AttributeDefs.power_on_brightness.name,
            self.AttributeDefs.power_on_color_temperature.name,
            self.AttributeDefs.power_on_hue.name,
            self.AttributeDefs.power_on_saturation.name,
        }

        if changed_names & state_attrs and (
            self.AttributeDefs.power_on_behavior.name not in changed_names
        ):
            self._update_attribute(
                self.AttributeDefs.power_on_behavior.id,
                PowerOnBehavior.Customized.value,
            )

        if changed_names & (state_attrs | {self.AttributeDefs.power_on_behavior.name}):
            await self._send_power_on_config()

        return result

    async def _send_power_on_config(self) -> None:
        """Send the Tuya tuyaOnStartUp command to the bulb."""
        mode, data = self._build_payload()
        color_cluster = self.endpoint.in_clusters.get(Color.cluster_id)
        if color_cluster is None:
            _LOGGER.warning(
                "No Color Control cluster on %s; cannot set power-on defaults",
                self.endpoint.device.ieee,
            )
            return

        try:
            await color_cluster.command(
                TuyaColorCluster.ServerCommandDefs.tuya_on_start_up.id,
                mode,
                t.List[t.uint8_t](data),
                expect_reply=False,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Failed to send power-on defaults to %s: %s",
                self.endpoint.device.ieee,
                err,
            )


(
    QuirkBuilder(MANUFACTURER, MODEL)
    .replaces(TuyaColorCluster, Color.cluster_id)
    .replaces(TuyaLevelControl, LevelControl.cluster_id)
    .replaces_entity(
        Light,
        TuyaTS0505BLight,
        endpoint_id=1,
        cluster_id=OnOff.cluster_id,
    )
    .adds(TuyaPowerOnConfigCluster)
    .enum(
        attribute_name=(TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name),
        enum_class=PowerOnBehavior,
        cluster_id=POWER_ON_CLUSTER_ID,
        translation_key="power_on_behavior",
        fallback_name="Power-on behavior",
    )
    .enum(
        attribute_name=(
            TuyaPowerOnConfigCluster.AttributeDefs.power_on_color_mode.name
        ),
        enum_class=PowerOnColorMode,
        cluster_id=POWER_ON_CLUSTER_ID,
        translation_key="power_on_color_mode",
        fallback_name="Power-on color mode",
    )
    .number(
        attribute_name=(
            TuyaPowerOnConfigCluster.AttributeDefs.power_on_brightness.name
        ),
        cluster_id=POWER_ON_CLUSTER_ID,
        min_value=BRIGHTNESS_MIN_PCT,
        max_value=BRIGHTNESS_MAX_PCT,
        step=1,
        unit=PERCENTAGE,
        mode="slider",
        translation_key="power_on_brightness",
        fallback_name="Power-on brightness",
    )
    .number(
        attribute_name=(
            TuyaPowerOnConfigCluster.AttributeDefs.power_on_color_temperature.name
        ),
        cluster_id=POWER_ON_CLUSTER_ID,
        min_value=COLOR_TEMP_MIN_KELVIN,
        max_value=COLOR_TEMP_MAX_KELVIN,
        step=1,
        unit=UnitOfTemperature.KELVIN,
        mode="box",
        translation_key="power_on_color_temperature",
        fallback_name="Power-on color temperature",
    )
    .number(
        attribute_name=TuyaPowerOnConfigCluster.AttributeDefs.power_on_hue.name,
        cluster_id=POWER_ON_CLUSTER_ID,
        min_value=0,
        max_value=HUE_MAX,
        step=1,
        unit=DEGREE,
        mode="box",
        translation_key="power_on_hue",
        fallback_name="Power-on hue",
    )
    .number(
        attribute_name=(
            TuyaPowerOnConfigCluster.AttributeDefs.power_on_saturation.name
        ),
        cluster_id=POWER_ON_CLUSTER_ID,
        min_value=0,
        max_value=SATURATION_MAX_PCT,
        step=1,
        unit=PERCENTAGE,
        mode="slider",
        translation_key="power_on_saturation",
        fallback_name="Power-on saturation",
    )
    .add_to_registry()
)
