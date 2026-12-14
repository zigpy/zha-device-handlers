"""Tests for the Aqara Permanent Outdoor Lights H1."""

from unittest import mock

import pytest
from zigpy.zcl import foundation
from zigpy.zcl.clusters.lighting import Color

import zhaquirks
from zhaquirks.xiaomi.aqara.permanent_outdoor_lights_h1 import (
    AQARA_MANUFACTURER_CODE,
    AqaraLightingCluster,
    SceneOctets,
)

zhaquirks.setup()


@pytest.mark.parametrize(
    "value",
    [
        b"\x01\x00\xa1\x00\x01",
        "0100a10001",
        "01 00 a1 00 01",
        "01:00:a1:00:01",
    ],
)
def test_scene_octets_accepts_bytes_and_hex(value):
    """Scene payloads can be given as bytes or as a hex string."""

    scene = SceneOctets(value)
    assert scene == b"\x01\x00\xa1\x00\x01"
    # serialized with a 2-byte length prefix
    assert scene.serialize() == b"\x05\x00\x01\x00\xa1\x00\x01"


async def test_apply_scene_command(zigpy_device_from_v2_quirk):
    """A scene given as hex is sent as a manufacturer-specific command."""

    device = zigpy_device_from_v2_quirk("Aqara", "lumi.models.4447_6206")
    cluster = device.endpoints[1].aqara_lighting
    assert isinstance(cluster, AqaraLightingCluster)

    with mock.patch.object(
        cluster.endpoint, "request", mock.AsyncMock(return_value=[0x00])
    ) as request:
        await cluster.apply_scene("0100a10001")

    assert request.call_count == 1
    data = request.call_args.kwargs["data"]
    hdr, payload = foundation.ZCLHeader.deserialize(data)

    assert hdr.command_id == AqaraLightingCluster.ServerCommandDefs.apply_scene.id
    assert hdr.manufacturer == AQARA_MANUFACTURER_CODE
    assert payload == b"\x05\x00\x01\x00\xa1\x00\x01"


async def test_color_capabilities_exclude_hue_saturation(zigpy_device_from_v2_quirk):
    """The lights only accept xy and color temperature."""

    device = zigpy_device_from_v2_quirk("Aqara", "lumi.models.4447_6206")
    color = device.endpoints[1].light_color

    success, _ = await color.read_attributes(
        [Color.AttributeDefs.color_capabilities.name]
    )
    capabilities = success[Color.AttributeDefs.color_capabilities.name]

    assert capabilities & Color.ColorCapabilities.XY_attributes
    assert capabilities & Color.ColorCapabilities.Color_temperature
    assert not capabilities & Color.ColorCapabilities.Hue_and_saturation
