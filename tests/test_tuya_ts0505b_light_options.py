"""Tests for the Tuya TS0505B light option buttons."""

from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import (
    Groups,
    Identify,
    LevelControl,
    OnOff,
    Ota,
    Scenes,
    Time,
)
from zigpy.zcl.clusters.lighting import Color

from zhaquirks.builder.metadata import ZCLCommandButtonMetadata
import zhaquirks.tuya.ts0505b_light_options

zhaquirks.setup()

EP1_CLUSTERS = {
    1: {
        Identify.cluster_id: ClusterType.Server,
        Groups.cluster_id: ClusterType.Server,
        Scenes.cluster_id: ClusterType.Server,
        OnOff.cluster_id: ClusterType.Server,
        LevelControl.cluster_id: ClusterType.Server,
        Color.cluster_id: ClusterType.Server,
        Time.cluster_id: ClusterType.Client,
        Ota.cluster_id: ClusterType.Client,
    }
}


async def test_ts0505b_light_options(zigpy_device_from_v2_quirk):
    """Test every option of the light is exposed as a command button."""
    device = zigpy_device_from_v2_quirk(
        "_TZ3000_qd7hej8u", "TS0505B", cluster_ids=EP1_CLUSTERS
    )

    entry = DEVICE_REGISTRY.match_entry(device)
    assert entry is not None
    assert entry.source.file.endswith("ts0505b_light_options.py")

    metadata = entry.zha_device_factory.quirk_definition.entity_metadata
    assert all(isinstance(item, ZCLCommandButtonMetadata) for item in metadata)
    assert {item.translation_key for item in metadata} == {
        "effect_blink",
        "effect_breathe",
        "effect_okay",
        "effect_channel_change",
        "effect_finish",
        "effect_stop",
        "do_not_disturb_on",
        "do_not_disturb_off",
        "color_power_on_initial",
        "color_power_on_previous",
        "color_power_on_customized",
    }

    suffixes = {item.unique_id_suffix for item in metadata}
    assert len(suffixes) == len(metadata), "every button needs its own unique id"

    by_key = {item.translation_key: item for item in metadata}

    # the identify effects use the standard trigger_effect command
    assert by_key["effect_blink"].command_name == "trigger_effect"
    assert by_key["effect_stop"].command_name == "trigger_effect"
    assert by_key["effect_blink"].args[0] == 0
    assert by_key["effect_stop"].args[0] == 0xFF

    # the two Tuya options use the private commands of the color cluster
    assert by_key["do_not_disturb_on"].command_name == "tuya_do_not_disturb"
    assert by_key["do_not_disturb_on"].args == (1,)
    assert by_key["do_not_disturb_off"].args == (0,)
    assert by_key["color_power_on_previous"].command_name == "tuya_on_start_up"
    assert by_key["color_power_on_previous"].args[0] == 256
