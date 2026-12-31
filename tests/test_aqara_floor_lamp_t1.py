"""Tests for the Aqara Floor Lamp T1 built-in scenes."""

import asyncio
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from zha.application.helpers import LightOptions
from zha.exceptions import ZHAException
from zha.zigbee.device import BaseDevice
from zigpy import types as t
from zigpy.exceptions import DeliveryError
from zigpy.profiles import zha
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.lighting import Color

from zhaquirks.xiaomi.aqara.floor_lamp_t1 import (
    AqaraSceneCluster,
    BuiltInSceneSelect,
    FloorLampT1Light,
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


@pytest.fixture
async def scene_entities(lamp):
    """Discover the two controls sharing the active scene."""
    gateway = MagicMock()
    gateway.config.config.light_options = LightOptions()
    entities = list(BaseDevice.new(lamp, gateway).discover_entities())
    (light,) = (e for e in entities if isinstance(e, FloorLampT1Light))
    (select,) = (e for e in entities if isinstance(e, BuiltInSceneSelect))
    lamp.endpoints[1].aqara_light_scenes.update_attribute(
        AqaraSceneCluster.AttributeDefs.music_sync, False
    )
    yield light, select
    await light.on_remove()


async def test_scene_effect_and_select(lamp, scene_entities):
    """Both entities recall the correct scene and track readback and delivery errors."""
    light, select = scene_entities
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


async def test_invalid_scene_id_does_not_touch_lamp(lamp):
    """An out-of-range ID must not disable music sync or send a recall."""
    ep = lamp.endpoints[1]
    scenes = ep.aqara_light_scenes
    scenes.update_attribute(scenes.AttributeDefs.music_sync, True)
    with patch.object(ep, "request", new_callable=AsyncMock) as send:
        with pytest.raises(ValueError, match="0-47"):
            await scenes.recall_scene(48)
        send.assert_not_awaited()
    assert scenes.get(scenes.AttributeDefs.music_sync.name)


async def test_refresh_scene_after_physical_change(lamp, scene_entities):
    """Refresh both controls from the lamp and keep that scene if the next read fails."""
    light, select = scene_entities
    scenes = lamp.endpoints[1].aqara_light_scenes
    active = scenes.AttributeDefs.active_scene
    scenes.update_attribute(active, 7)
    reply = foundation.ReadAttributeRecord(
        active.id, foundation.Status.SUCCESS, foundation.TypeValue(value=t.uint8_t(23))
    )
    with patch.object(
        scenes.endpoint,
        "request",
        side_effect=[([reply],), (foundation.Status.FAILURE,)],
    ):
        await select.async_update()
        assert light.effect == select.current_option == "Fireflies"
        with pytest.raises(ZHAException, match="Could not read the active scene"):
            await select.async_update()
        assert light.effect == select.current_option == "Fireflies"


async def test_recall_with_brightness_ignores_snapshot_color(lamp, scene_entities):
    """Restoring a scene's brightness must not overwrite its preset with a stale color."""
    light, select = scene_entities
    ep = lamp.endpoints[1]
    with patch.object(
        ep, "request", return_value=(0, foundation.Status.SUCCESS)
    ) as send:
        await light.async_turn_on(
            effect="Sunset", brightness=81, transition=1, xy_color=(0.4, 0.2)
        )
    assert [call.kwargs["cluster"] for call in send.await_args_list] == [
        AqaraSceneCluster.cluster_id,
        LevelControl.cluster_id,
    ]
    assert light.brightness == 81
    assert light.effect == select.current_option == "Sunset"


@pytest.mark.parametrize(
    ("previous", "command", "expected"),
    [
        (
            {"xy_color": (0.4, 0.2)},
            Color.ServerCommandDefs.move_to_color,
            {"color_x": 26214, "color_y": 13107},
        ),
        (
            {"color_temp": 200},
            Color.ServerCommandDefs.move_to_color_temp,
            {"color_temp_mireds": 200},
        ),
        ({}, Color.ServerCommandDefs.move_to_color_temp, {"color_temp_mireds": 250}),
    ],
    ids=["last-xy", "last-white", "default-white"],
)
async def test_effect_off_restores_static_color(
    lamp, scene_entities, previous, command, expected
):
    """Leaving a preset sends a solid color without turning the lamp off."""
    light, select = scene_entities
    ep = lamp.endpoints[1]
    success = (0, foundation.Status.SUCCESS)
    with patch.object(ep, "request", return_value=success):
        if previous:
            await light.async_turn_on(**previous)
        await light.async_turn_on(effect="Sunset")
        with patch.object(
            ep.light_color, command.name, new_callable=AsyncMock, return_value=success
        ) as restore:
            await light.async_turn_on(effect="off")
        restore.assert_awaited_once_with(**expected, transition_time=ANY)
    assert light.is_on and light.effect == "off"
    assert select.current_option is None


@pytest.mark.parametrize(
    "status", [foundation.Status.SUCCESS, foundation.Status.FAILURE]
)
async def test_recall_with_unknown_music_sync(lamp, status):
    """Do not claim music sync is off or apply the scene if the disable write failed."""
    cluster = lamp.endpoints[1].aqara_light_scenes
    music_sync = cluster.AttributeDefs.music_sync
    with (
        patch.object(cluster, "write_attributes_raw", return_value=[status]) as write,
        patch.object(cluster, "command", new_callable=AsyncMock) as recall,
    ):
        if status == foundation.Status.SUCCESS:
            await cluster.recall_scene(7)
            assert cluster.get(music_sync.name) == t.Bool.false
            assert cluster.scene_name == "Candlelight"
            recall.assert_awaited_once()
        else:
            with pytest.raises(ZHAException, match="music_sync"):
                await cluster.recall_scene(7)
            assert cluster.get(music_sync.name) is None
            assert cluster.scene_name is None
            recall.assert_not_awaited()
    (attributes,) = write.await_args.args
    assert [(attr.attrid, attr.value.value) for attr in attributes] == [
        (music_sync.id, t.Bool.false)
    ]


@pytest.mark.parametrize("source", ["effect", "select"])
@pytest.mark.parametrize("next_command", ["off", "color"])
async def test_command_during_scene_recall(lamp, scene_entities, source, next_command):
    """A newer off or static color must follow the entire pending preset request."""
    light, select = scene_entities
    ep = lamp.endpoints[1]
    scenes = ep.aqara_light_scenes
    scenes.update_attribute(scenes.AttributeDefs.music_sync, True)
    writing, release = asyncio.Event(), asyncio.Event()

    async def delayed_write(*args, **kwargs):
        writing.set()
        await release.wait()
        return [foundation.Status.SUCCESS]

    with (
        patch.object(scenes, "write_attributes_raw", side_effect=delayed_write),
        patch.object(
            ep, "request", return_value=(0, foundation.Status.SUCCESS)
        ) as send,
    ):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(
                select.async_select_option("Sunset")
                if source == "select"
                else light.async_turn_on(effect="Sunset", brightness=81)
            )
            await asyncio.wait_for(writing.wait(), timeout=2)
            # Start the newer command before letting the pending Zigbee write finish.
            asyncio.get_running_loop().call_soon(release.set)
            if next_command == "off":
                await light.async_turn_off()
            else:
                await light.async_turn_on(color_temp=200)

    clusters = [call.kwargs["cluster"] for call in send.await_args_list]
    assert clusters[0] == AqaraSceneCluster.cluster_id
    if source == "effect":
        assert clusters[1] == LevelControl.cluster_id
    if next_command == "off":
        assert clusters[-1] == OnOff.cluster_id
        assert not light.is_on
    else:
        assert Color.cluster_id in clusters
        assert light.effect == "off" and select.current_option is None


@pytest.fixture
async def fading_light(lamp):
    """Start a fade to off and deliver its first off report."""
    gateway = MagicMock()
    gateway.config.config.light_options = LightOptions()
    (light,) = (
        e
        for e in BaseDevice.new(lamp, gateway).discover_entities()
        if isinstance(e, FloorLampT1Light)
    )
    ep = lamp.endpoints[1]
    ep.aqara_light_scenes.update_attribute(
        AqaraSceneCluster.AttributeDefs.music_sync, False
    )
    with (
        patch.object(light, "start_polling"),
        patch.object(
            ep,
            "request",
            new_callable=AsyncMock,
            return_value=(0, foundation.Status.SUCCESS),
        ),
    ):
        light.on_add()
        try:
            await light.async_turn_off(transition=1)
            report_power(ep.on_off, False)
            yield light
        finally:
            await light.on_remove()


def report_power(cluster, on):
    """Deliver a server-to-client report of OnOff.on_off."""
    cluster.handle_message(
        *cluster.deserialize(bytes.fromhex("18 01 0a 0000 10") + bytes([on]))
    )


@pytest.mark.parametrize(
    ("brightness", "readback"),
    [
        (None, None),
        (None, True),
        (81, True),
        (81, False),
        (None, False),
        (None, TimeoutError()),
        (None, foundation.Status.FAILURE),
    ],
    ids=[
        "no-late-report",
        "stale-off",
        "brightness-stale-off",
        "brightness-real-off",
        "real-off",
        "unreachable",
        "read-rejected",
    ],
)
async def test_recall_immediately_after_off(
    lamp, fading_light, brightness, readback, caplog
):
    """Check a late off report against the lamp, but not an off report before recall."""
    light = fading_light
    await light.async_turn_on(effect="Candlelight", brightness=brightness)
    assert light.is_on
    power = lamp.endpoints[1].on_off
    with patch.object(power, "read_attributes_raw", new_callable=AsyncMock) as read:
        if readback is not None:
            report_power(power, False)
            if isinstance(readback, TimeoutError):
                read.side_effect = readback
            elif readback is foundation.Status.FAILURE:
                read.return_value = (readback,)
            else:
                read.return_value = (
                    [
                        foundation.ReadAttributeRecord(
                            OnOff.AttributeDefs.on_off.id,
                            foundation.Status.SUCCESS,
                            foundation.TypeValue(value=t.Bool(readback)),
                        )
                    ],
                )
        async with asyncio.TaskGroup() as tasks:
            light.device.gateway.async_create_task.side_effect = tasks.create_task
            light.async_transition_complete()
            assert light.is_on
        if readback is None:
            read.assert_not_awaited()
        else:
            read.assert_awaited_once()
    assert bool(light.is_on) == (readback is None or readback is True)
    assert light.effect == "Candlelight"
    if isinstance(readback, TimeoutError) or readback is foundation.Status.FAILURE:
        assert "Could not verify power" in caplog.text


async def test_on_report_supersedes_buffered_off(lamp, fading_light):
    """Trust the latest power report rather than verifying a superseded off."""
    power = lamp.endpoints[1].on_off
    await fading_light.async_turn_on(effect="Sunset")
    report_power(power, False)
    report_power(power, True)
    with patch.object(
        power, "read_attributes_raw", new_callable=AsyncMock, side_effect=TimeoutError
    ) as read:
        async with asyncio.TaskGroup() as tasks:
            fading_light.device.gateway.async_create_task.side_effect = (
                tasks.create_task
            )
            fading_light.async_transition_complete()
        read.assert_not_awaited()
    assert fading_light.is_on


async def test_new_off_supersedes_recall(lamp, fading_light):
    """An explicit off after a scene is not a conflicting report from the old fade."""
    power = lamp.endpoints[1].on_off
    await fading_light.async_turn_on(effect="Candlelight", brightness=81)
    await fading_light.async_turn_off(transition=1)
    with patch.object(fading_light.device.gateway, "async_create_task") as schedule:
        report_power(power, False)
        fading_light.async_transition_complete()
        assert not fading_light.is_on
        schedule.assert_not_called()


async def test_new_scene_supersedes_pending_power_check(lamp, fading_light):
    """An earlier readback must not undo a newer preset."""
    await fading_light.async_turn_on(effect="Candlelight")
    power = lamp.endpoints[1].on_off
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_read(*args, **kwargs):
        started.set()
        await release.wait()
        raise TimeoutError

    with patch.object(power, "read_attributes_raw", side_effect=delayed_read):
        async with asyncio.TaskGroup() as tasks:
            fading_light.device.gateway.async_create_task.side_effect = (
                tasks.create_task
            )
            report_power(power, False)
            fading_light.async_transition_complete()
            await asyncio.wait_for(started.wait(), timeout=2)
            await fading_light.async_turn_on(effect="Sunset")
            release.set()
    assert fading_light.is_on
    assert fading_light.effect == "Sunset"
