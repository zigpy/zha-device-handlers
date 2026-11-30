"""Tests for Namron quirks."""

from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
import zigpy.types as t
from zigpy.zcl.clusters.general import LevelControl

import zhaquirks
from zhaquirks.namron.remote_4512793 import NamronPrivateRemoteCluster

zhaquirks.setup()


@pytest.mark.parametrize("model", ["4512772", "4512773"])
def test_remote_4512772_triggers(zigpy_device_from_v2_quirk, model):
    """Both color variants get the same 24 device automation triggers."""
    device = zigpy_device_from_v2_quirk("NAMRON AS", model)

    entry = DEVICE_REGISTRY.match_entry(device)
    triggers = entry.zha_device_factory.quirk_definition.device_automation_triggers
    assert len(triggers) == 24
    assert triggers[("remote_button_short_press", "button_1")]["command"] == "on"
    assert triggers[("remote_button_short_press", "button_2")]["command"] == "off"
    assert triggers[("remote_button_long_press", "button_1")]["params"] == {
        "move_mode": LevelControl.MoveMode.Up
    }
    assert triggers[("remote_button_long_press", "button_2")]["params"] == {
        "move_mode": LevelControl.MoveMode.Down
    }
    assert (
        triggers[("remote_button_long_release", "button_1")]["command"]
        == "stop_with_on_off"
    )
    # button_2 is the off-side sibling of button_1 on the same channel;
    # Stop carries no direction, so it gets an identical release trigger.
    assert (
        triggers[("remote_button_long_release", "button_2")]
        == triggers[("remote_button_long_release", "button_1")]
    )
    # endpoint 1 is physically the rightmost channel (button 7/8), endpoint 4
    # the leftmost (button 1/2) - regression guard for that mapping.
    assert triggers[("remote_button_short_press", "button_1")]["endpoint_id"] == 4
    assert triggers[("remote_button_short_press", "button_7")]["endpoint_id"] == 1


@pytest.mark.parametrize(
    "payload, event_name, event_args",
    [
        (
            b"\x01\x01",
            "button_1_remote_button_short_press",
            {"button": "button_1", "press_type": "remote_button_short_press"},
        ),
        (
            b"\x01\x02",
            "button_1_remote_button_long_press",
            {"button": "button_1", "press_type": "remote_button_long_press"},
        ),
        (
            b"\x01\x04",
            "button_1_remote_button_long_release",
            {"button": "button_1", "press_type": "remote_button_long_release"},
        ),
        (
            b"\x06\x01",
            "button_6_remote_button_short_press",
            {"button": "button_6", "press_type": "remote_button_short_press"},
        ),
        (
            b"\x03\x02",
            "button_3_remote_button_long_press",
            {"button": "button_3", "press_type": "remote_button_long_press"},
        ),
    ],
)
async def test_button_triggers(
    zigpy_device_from_v2_quirk, payload, event_name, event_args
):
    """Test that real captured button/action payloads produce the right zha_event."""
    device = zigpy_device_from_v2_quirk("Namron AS", "4512793")
    cluster = device.endpoints[1].namron_private_remote
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    # Real captured frame header: frame_control=0x19, tsn=<any>, command_id=0x00
    header = b"\x19" + bytes([0x42]) + b"\x00"
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=NamronPrivateRemoteCluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(header + payload),
        )
    )

    assert listener.zha_send_event.call_count == 1
    assert listener.zha_send_event.call_args == mock.call(event_name, event_args)


async def test_unknown_button_and_action_discarded(zigpy_device_from_v2_quirk):
    """Unrecognized button/action values should not raise or emit an event."""
    device = zigpy_device_from_v2_quirk("Namron AS", "4512793")
    cluster = device.endpoints[1].namron_private_remote
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    header = b"\x19" + bytes([0x42]) + b"\x00"
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=NamronPrivateRemoteCluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(header + b"\x09\x09"),
        )
    )

    assert listener.zha_send_event.call_count == 0


async def test_unrelated_command_falls_through(zigpy_device_from_v2_quirk):
    """A command other than button_action should fall through to the base handler."""
    device = zigpy_device_from_v2_quirk("Namron AS", "4512793")
    cluster = device.endpoints[1].namron_private_remote
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    # command_id 0x01, not button_action (0x00)
    header = b"\x19" + bytes([0x42]) + b"\x01"
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=NamronPrivateRemoteCluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(header),
        )
    )

    assert listener.zha_send_event.call_count == 0
