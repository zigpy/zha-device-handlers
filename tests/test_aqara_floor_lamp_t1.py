"""Tests for the Aqara Floor Lamp T1 scene and pattern commands."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from zha.application.helpers import LightOptions
from zha.exceptions import ZHAException
from zha.zigbee.device import BaseDevice
from zigpy.exceptions import DeliveryError
from zigpy.profiles import zha
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.lighting import Color

from zhaquirks.xiaomi.aqara.floor_lamp_t1 import (
    AqaraSceneCluster,
    BuiltInSceneSelect,
    FloorLampT1Light,
    PatternData,
)


@pytest.fixture
def lamp(zigpy_device_from_v2_quirk):
    """Build the Zigbee light endpoint used by the scene commands."""
    device = zigpy_device_from_v2_quirk(
        "Aqara",
        "lumi.models.4447_6207",
        cluster_ids={
            1: dict.fromkeys(
                (
                    OnOff.cluster_id,
                    LevelControl.cluster_id,
                    Color.cluster_id,
                    AqaraSceneCluster.cluster_id,
                ),
                ClusterType.Server,
            )
        },
    )
    ep = device.endpoints[1]
    ep.profile_id = zha.PROFILE_ID
    ep.device_type = zha.DeviceType.COLOR_DIMMABLE_LIGHT
    return device


async def test_scene_effect_and_select(lamp):
    """Both entities recall the correct scene and track readback and delivery errors."""
    gateway = MagicMock()
    gateway.config.config.light_options = LightOptions()
    entities = list(BaseDevice.new(lamp, gateway).discover_entities())
    (light,) = (e for e in entities if isinstance(e, FloorLampT1Light))
    (select,) = (e for e in entities if isinstance(e, BuiltInSceneSelect))
    ep = lamp.endpoints[1]
    with patch.object(ep, "request", new_callable=AsyncMock) as send:
        await light.async_turn_on(effect="Relax (35)")
        await select.async_select_option("Relax (0)")
        for call, scene_id in zip(send.await_args_list, (35, 0), strict=True):
            frame = call.kwargs
            header, payload = foundation.ZCLHeader.deserialize(frame["data"])
            assert (
                frame["cluster"],
                header.manufacturer,
                header.command_id,
                payload,
            ) == (
                0xFC0F,
                0x115F,
                0,
                bytes([scene_id]),
            )
            assert frame["ask_for_ack"] and not frame["expect_reply"]
        assert light.effect == select.current_option == "Relax (0)"
        send.side_effect = DeliveryError("No acknowledgement")
        with pytest.raises(DeliveryError):
            await light.async_turn_on(effect="Sunset")
        assert light.effect == select.current_option == "Relax (0)"
        with pytest.raises(ZHAException, match="Unknown"):
            await light.async_turn_on(effect="Relax")
    ep.aqara_light_scenes.update_attribute(
        AqaraSceneCluster.AttributeDefs.active_scene, 23
    )
    assert light.effect == select.current_option == "Fireflies"
    with patch.object(
        ep,
        "request",
        new_callable=AsyncMock,
        return_value=(0, foundation.Status.SUCCESS),
    ):
        await light.async_turn_on(xy_color=(0.4, 0.3))
    assert light.effect == "off"
    assert select.current_option is None


async def test_custom_zones_restore_brightness(lamp):
    """A custom pattern replaces a preset and restores dimming after the lamp resets it."""
    ep = lamp.endpoints[1]
    scenes = ep.aqara_light_scenes
    ep.level.update_attribute(LevelControl.AttributeDefs.current_level, 86)
    scenes.update_attribute(scenes.AttributeDefs.active_scene, 19)
    with patch.object(ep, "request", new_callable=AsyncMock) as send:
        await scenes.set_pattern(
            PatternData(
                {
                    "style": "zones",
                    "colors": [[255, 0, 0]] * 2 + [[0, 0, 0]] * 15 + [[0, 0, 255]],
                }
            )
        )
    pattern, dim = send.await_args_list
    header, payload = foundation.ZCLHeader.deserialize(pattern.kwargs["data"])
    assert (header.manufacturer, header.command_id) == (0x115F, 0x0A)
    assert int.from_bytes(payload[:2], "little") == len(payload[2:])
    assert (
        payload[2:].hex()
        == "0100a4000301040f031083a2041a26660f5c0901a1090fa2041aa3d6547b0902"
    )
    assert dim.kwargs["cluster"] == LevelControl.cluster_id
    header, payload = foundation.ZCLHeader.deserialize(dim.kwargs["data"])
    assert (header.command_id, payload) == (0, bytes([86, 0, 0, 0, 0]))
    assert scenes.scene_name is None


async def test_recall_immediately_after_off(lamp):
    """An acknowledged preset supersedes a buffered off report during a fade."""
    gateway = MagicMock()
    gateway.config.config.light_options = LightOptions()
    (light,) = (
        e
        for e in BaseDevice.new(lamp, gateway).discover_entities()
        if isinstance(e, FloorLampT1Light)
    )
    ep = lamp.endpoints[1]
    with patch.object(light, "start_polling"):
        light.on_add()
    try:
        with patch.object(
            ep,
            "request",
            new_callable=AsyncMock,
            return_value=(0, foundation.Status.SUCCESS),
        ):
            await light.async_turn_off(transition=1)
            ep.on_off.update_attribute(OnOff.AttributeDefs.on_off, False)
            await light.async_turn_on(effect="Candlelight")
            assert light.is_on
            light.async_transition_complete()
            assert light.is_on
            assert light.effect == "Candlelight"
    finally:
        await light.on_remove()


@pytest.mark.parametrize(
    ("style", "prefix"),
    [
        ("repeat", "0100a4000301010f011081a20901"),
        ("gradient", "0100a5000301020ef50f011081a1"),
        ("stretch", "0100a5000301020ef40f011081a1"),
        ("comet", "0100a50001071108186413011481a1"),
    ],
)
def test_pattern_encoding(style, prefix):
    """Encode each palette layout and animation speed for a known RGB color."""
    assert PatternData(
        {"style": style, "colors": [[255, 0, 0]], "speed": 100}
    ) == bytes.fromhex(prefix + "041aa3d6547b")
    with pytest.raises(ValueError, match="Black"):
        PatternData({"style": style, "colors": [[0, 0, 0]]})
