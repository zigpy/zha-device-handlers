"""Aqara led strip T1."""

from typing import Any, Final

from zigpy import types as t
from zigpy.zcl.clusters.general import DeviceTemperature
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import (
    PERCENTAGE,
    EntityType,
    NumberDeviceClass,
    QuirkBuilder,
    SensorStateClass,
    UnitOfLength,
)
from zhaquirks.xiaomi import XIAOMI_ATTR_5, XiaomiAqaraE1Cluster


class LedStripT1PowerOnStateMode(t.enum8):
    """Aqara led strip power on state."""

    On = 0x00
    Previous = 0x01
    Off = 0x02
    Toggle = 0x03


class LedStripT1Audio(t.enum8):
    """Aqara led strip audio enabled."""

    Off = 0x00
    On = 0x01


class LedStripT1AudioSensitivity(t.enum8):
    "Aqara led strip audio sensitivity."

    Low = 0x00
    Medium = 0x01
    High = 0x02


class LedStripT1AudioEffect(t.enum32):
    """Aqara led strip audio effect."""

    Random = 0x00
    Blink = 0x01
    Rainbow = 0x02
    Wave = 0x03


class LedStripT1Preset(t.enum32):
    """Aqara led strip preset."""

    Breathe = 0x00
    Rainbow = 0x01
    Sweep = 0x02
    Flashing = 0x03
    Strobe = 0x04
    ReversedRainbow = 0x05
    Colorful = 0x06
    Scan = 0x07


class LedStripT1DeviceTemperature(LocalDataCluster, DeviceTemperature):
    """Device temperature, filled from the Aqara heartbeat."""

    _VALID_ATTRIBUTES = {DeviceTemperature.AttributeDefs.current_temperature.id}


class LedStripT1Diagnostics(LocalDataCluster):
    """Local cluster for heartbeat values without a standard ZCL attribute."""

    cluster_id = 0xFCF7
    name = "LedStripT1Diagnostics"
    ep_attribute = "aqara_led_strip_diagnostics"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        power_outage_count: Final = ZCLAttributeDef(
            id=0x0000, type=t.uint16_t, access="r"
        )

    _VALID_ATTRIBUTES = {AttributeDefs.power_outage_count.id}


class AqaraLedStripT1(XiaomiAqaraE1Cluster):
    """Aqara LED Strip T1 manufacturer-specific cluster."""

    class AttributeDefs(XiaomiAqaraE1Cluster.AttributeDefs):
        """Attribute definitions."""

        min_brightness: Final = ZCLAttributeDef(
            id=0x0515,
            type=t.uint8_t,
            is_manufacturer_specific=True,
        )

        max_brightness: Final = ZCLAttributeDef(
            id=0x0516,
            type=t.uint8_t,
            is_manufacturer_specific=True,
        )

        power_on_state: Final = ZCLAttributeDef(
            id=0x0517,
            type=LedStripT1PowerOnStateMode,
            zcl_type=DataTypeId.uint8,
            is_manufacturer_specific=True,
        )

        length: Final = ZCLAttributeDef(
            id=0x051B,
            type=t.uint8_t,
            is_manufacturer_specific=True,
        )

        audio: Final = ZCLAttributeDef(
            id=0x051C,
            type=LedStripT1Audio,
            zcl_type=DataTypeId.uint8,
            is_manufacturer_specific=True,
        )

        audio_sensitivity: Final = ZCLAttributeDef(
            id=0x051E,
            type=LedStripT1AudioSensitivity,
            zcl_type=DataTypeId.uint8,
            is_manufacturer_specific=True,
        )

        audio_effect: Final = ZCLAttributeDef(
            id=0x051D,
            type=LedStripT1AudioEffect,
            zcl_type=DataTypeId.uint32,
            is_manufacturer_specific=True,
        )

        preset: Final = ZCLAttributeDef(
            id=0x051F,
            type=LedStripT1Preset,
            zcl_type=DataTypeId.uint32,
            is_manufacturer_specific=True,
        )

        speed: Final = ZCLAttributeDef(
            id=0x0520,
            type=t.uint8_t,
            is_manufacturer_specific=True,
        )

    def _parse_aqara_attributes(self, value: bytes) -> dict[str, Any]:
        """Parse the heartbeat and pick up the power outage counter."""
        attributes = super()._parse_aqara_attributes(value)

        # The strip counts power-ups, so the first one is not an outage
        if (power_ups := attributes.get(XIAOMI_ATTR_5)) is not None:
            self.endpoint.aqara_led_strip_diagnostics.update_attribute(
                LedStripT1Diagnostics.AttributeDefs.power_outage_count.id,
                max(0, power_ups - 1),
            )

        return attributes


(
    QuirkBuilder("Aqara", "lumi.light.acn132")
    .friendly_name(manufacturer="Aqara", model="Led strip T1")
    .replaces(AqaraLedStripT1)
    .adds(LedStripT1DeviceTemperature)
    .adds(LedStripT1Diagnostics)
    .number(
        AqaraLedStripT1.AttributeDefs.min_brightness.name,
        AqaraLedStripT1.cluster_id,
        min_value=0,
        max_value=99,
        step=1.0,
        unit=PERCENTAGE,
        translation_key="min_brightness",
        fallback_name="Minimum brightness",
    )
    .number(
        AqaraLedStripT1.AttributeDefs.max_brightness.name,
        AqaraLedStripT1.cluster_id,
        min_value=1,
        max_value=100,
        step=1.0,
        unit=PERCENTAGE,
        translation_key="max_brightness",
        fallback_name="Maximum brightness",
    )
    .enum(
        AqaraLedStripT1.AttributeDefs.power_on_state.name,
        LedStripT1PowerOnStateMode,
        AqaraLedStripT1.cluster_id,
        translation_key="power_on_state",
        fallback_name="Power on state",
    )
    .number(
        AqaraLedStripT1.AttributeDefs.length.name,
        AqaraLedStripT1.cluster_id,
        min_value=1,
        max_value=10,
        step=0.2,
        multiplier=0.2,
        unit=UnitOfLength.METERS,
        device_class=NumberDeviceClass.DISTANCE,
        translation_key="length",
        fallback_name="Length",
    )
    .enum(
        AqaraLedStripT1.AttributeDefs.audio.name,
        LedStripT1Audio,
        AqaraLedStripT1.cluster_id,
        translation_key="audio",
        fallback_name="Audio",
    )
    .enum(
        AqaraLedStripT1.AttributeDefs.audio_sensitivity.name,
        LedStripT1AudioSensitivity,
        AqaraLedStripT1.cluster_id,
        translation_key="audio_sensitivity",
        fallback_name="Audio sensitivity",
    )
    .enum(
        AqaraLedStripT1.AttributeDefs.audio_effect.name,
        LedStripT1AudioEffect,
        AqaraLedStripT1.cluster_id,
        translation_key="audio_effect",
        fallback_name="Audio effect",
    )
    .enum(
        AqaraLedStripT1.AttributeDefs.preset.name,
        LedStripT1Preset,
        AqaraLedStripT1.cluster_id,
        translation_key="preset",
        fallback_name="Preset",
    )
    .number(
        AqaraLedStripT1.AttributeDefs.speed.name,
        AqaraLedStripT1.cluster_id,
        min_value=1,
        max_value=100,
        step=1,
        translation_key="speed",
        fallback_name="Speed",
    )
    .sensor(
        LedStripT1Diagnostics.AttributeDefs.power_outage_count.name,
        LedStripT1Diagnostics.cluster_id,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_type=EntityType.DIAGNOSTIC,
        suggested_display_precision=0,
        translation_key="power_outage_count",
        fallback_name="Power outage count",
    )
    .add_to_registry()
)
