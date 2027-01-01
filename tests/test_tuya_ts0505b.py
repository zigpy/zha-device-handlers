"""Tests for the Tuya TS0505B power-on defaults and transition quirks."""

from unittest.mock import AsyncMock, patch

from zha.application.platforms.light import Light
from zha.application.platforms.light.const import LightEntityFeature
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.lighting import Color

import zhaquirks
from zhaquirks.tuya.ts0505b_power_on import (
    POWER_ON_CLUSTER_ID,
    PowerOnBehavior,
    PowerOnColorMode,
    TuyaColorCluster,
    TuyaLevelControl,
    TuyaPowerOnConfigCluster,
    TuyaTS0505BLight,
)

zhaquirks.setup()


def _device(zigpy_device_from_v2_quirk):
    """Return a quirked TS0505B device with its light clusters."""
    return zigpy_device_from_v2_quirk(
        "_TZ3210_cjnogdm9",
        "TS0505B",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                LevelControl.cluster_id: ClusterType.Server,
                Color.cluster_id: ClusterType.Server,
            }
        },
    )


async def test_power_on_write_sends_custom_color_temperature_payload(
    zigpy_device_from_v2_quirk,
):
    """Test white-mode power-on defaults are sent using the Tuya command."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]
    color = device.endpoints[1].in_clusters[Color.cluster_id]
    assert isinstance(config, TuyaPowerOnConfigCluster)
    assert isinstance(color, TuyaColorCluster)

    with patch.object(color, "command", new_callable=AsyncMock) as command:
        await config.write_attributes(
            {
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_color_temperature.name: 2700,
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_brightness.name: 78,
            }
        )

    command.assert_awaited_once()
    args = command.await_args.args
    assert args[0] == TuyaColorCluster.ServerCommandDefs.tuya_on_start_up.id
    assert args[1] == PowerOnBehavior.Customized.value * 256
    assert list(args[2]) == [
        0,
        0,
        0,
        0,
        0,
        0,
        0x03,
        0x0C,  # 78% brightness -> 780
        0x01,
        0x76,  # 2700 K -> 374
    ]
    assert (
        config.get(TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name)
        == PowerOnBehavior.Customized.value
    )


async def test_power_on_write_sends_custom_color_payload(
    zigpy_device_from_v2_quirk,
):
    """Test colour-mode power-on defaults are sent using the Tuya command."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]
    color = device.endpoints[1].in_clusters[Color.cluster_id]

    with patch.object(color, "command", new_callable=AsyncMock) as command:
        await config.write_attributes(
            {
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_color_mode.name: (
                    PowerOnColorMode.Color
                ),
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_hue.name: 200,
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_saturation.name: 50,
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_brightness.name: 100,
            }
        )

    args = command.await_args.args
    assert args[0] == TuyaColorCluster.ServerCommandDefs.tuya_on_start_up.id
    assert args[1] == PowerOnBehavior.Customized.value * 256
    assert list(args[2]) == [
        0x00,
        0xC8,  # hue 200
        0x01,
        0xF4,  # saturation 50% -> 500
        0x03,
        0xE8,  # brightness 100% -> 1000
        0,
        0,
        0,
        0,
    ]


async def test_power_on_write_sends_zeroed_payload_for_modes(
    zigpy_device_from_v2_quirk,
):
    """Test previous and initial modes send a zeroed data payload."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]
    color = device.endpoints[1].in_clusters[Color.cluster_id]

    with patch.object(color, "command", new_callable=AsyncMock) as command:
        await config.write_attributes(
            {
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name: (
                    PowerOnBehavior.Previous.value
                )
            }
        )
        await config.write_attributes(
            {
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name: (
                    PowerOnBehavior.Initial
                )
            }
        )

    assert [list(call.args[2]) for call in command.await_args_list] == [
        [0] * 10,
        [0] * 10,
    ]
    assert [call.args[1] for call in command.await_args_list] == [
        PowerOnBehavior.Previous.value * 256,
        PowerOnBehavior.Initial.value * 256,
    ]


async def test_level_control_command_forces_instant_transition(
    zigpy_device_from_v2_quirk,
):
    """Test Level Control commands clamp transition_time to zero."""
    device = _device(zigpy_device_from_v2_quirk)
    level = device.endpoints[1].in_clusters[LevelControl.cluster_id]
    assert isinstance(level, TuyaLevelControl)

    with patch.object(level, "request", new_callable=AsyncMock) as request:
        await level.move_to_level_with_on_off(level=128, transition_time=30)
        await level.command(
            LevelControl.ServerCommandDefs.move_to_level_with_on_off.id, 64, 30
        )

    assert request.await_args_list[0].kwargs["level"] == 128
    assert request.await_args_list[0].kwargs["transition_time"] == 0
    assert request.await_args_list[1].args[3:] == (64, 0)


async def test_color_control_command_forces_instant_transition(
    zigpy_device_from_v2_quirk,
):
    """Test Color Control commands clamp transition_time to zero."""
    device = _device(zigpy_device_from_v2_quirk)
    color = device.endpoints[1].in_clusters[Color.cluster_id]
    assert isinstance(color, TuyaColorCluster)

    with patch.object(color, "request", new_callable=AsyncMock) as request:
        await color.move_to_color_temp(color_temp_mireds=333, transition_time=30)
        await color.move_to_color(
            color_x=20000,
            color_y=30000,
            transition_time=30,
        )
        await color.command(Color.ServerCommandDefs.move_to_color_temp.id, 333, 30)

    assert request.await_args_list[0].kwargs["color_temp_mireds"] == 333
    assert request.await_args_list[0].kwargs["transition_time"] == 0
    assert request.await_args_list[1].kwargs["color_x"] == 20000
    assert request.await_args_list[1].kwargs["color_y"] == 30000
    assert request.await_args_list[1].kwargs["transition_time"] == 0
    assert request.await_args_list[2].args[3:] == (333, 0)


async def test_power_on_write_accepts_attribute_keys_and_ignores_unknown(
    zigpy_device_from_v2_quirk,
):
    """Test attribute-name, ZCLAttributeDef, integer, and unknown keys."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]
    color = device.endpoints[1].in_clusters[Color.cluster_id]

    with patch.object(color, "command", new_callable=AsyncMock) as command:
        await config.write_attributes(
            {
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior: (
                    PowerOnBehavior.Previous
                )
            }
        )
        await config.write_attributes(
            {
                TuyaPowerOnConfigCluster.AttributeDefs.power_on_brightness.id: 50,
                0x9999: 1,
            }
        )

    assert command.await_count == 2
    assert (
        config.get(TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name)
        == PowerOnBehavior.Customized.value
    )
    assert (
        config.get(TuyaPowerOnConfigCluster.AttributeDefs.power_on_brightness.name)
        == 50
    )


def test_light_entity_does_not_advertise_transition():
    """Test the light entity removes the transition supported feature flag."""
    entity = object.__new__(TuyaTS0505BLight)
    entity._supported_features = (
        LightEntityFeature.TRANSITION | LightEntityFeature.FLASH
    )

    with patch.object(Light, "recompute_capabilities"):
        entity.recompute_capabilities()

    assert entity._supported_features == LightEntityFeature.FLASH


def test_as_int_handles_none(zigpy_device_from_v2_quirk):
    """Test _as_int falls back to the default for None."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]

    assert config._as_int(None, 7) == 7


async def test_power_on_write_without_color_cluster_logs_warning(
    zigpy_device_from_v2_quirk, caplog
):
    """Test a missing Color Control cluster is handled without raising."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]
    device.endpoints[1].in_clusters.pop(Color.cluster_id)

    result = await config.write_attributes(
        {TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name: 1}
    )

    assert result
    assert "No Color Control cluster" in caplog.text


async def test_power_on_write_command_failure_logs_warning(
    zigpy_device_from_v2_quirk, caplog
):
    """Test a failed Tuya command is logged without raising."""
    device = _device(zigpy_device_from_v2_quirk)
    config = device.endpoints[1].in_clusters[POWER_ON_CLUSTER_ID]
    color = device.endpoints[1].in_clusters[Color.cluster_id]

    with patch.object(
        color,
        "command",
        new_callable=AsyncMock,
        side_effect=RuntimeError("delivery failed"),
    ):
        result = await config.write_attributes(
            {TuyaPowerOnConfigCluster.AttributeDefs.power_on_behavior.name: 1}
        )

    assert result
    assert "Failed to send power-on defaults" in caplog.text
