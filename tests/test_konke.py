"""Tests for konke quirks."""

import asyncio
from unittest import mock

import pytest
import zigpy.types as t
from zigpy.zcl import foundation

from tests.common import ZCL_IAS_MOTION_COMMAND, ClusterListener, wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.const import (
    COMMAND_DOUBLE,
    COMMAND_HOLD,
    COMMAND_ID,
    COMMAND_SINGLE,
    OFF,
    ON,
    PRESS_TYPE,
    ZONE_STATUS_CHANGE_COMMAND,
)
import zhaquirks.konke.motion

zhaquirks.setup()


@pytest.mark.parametrize(
    "quirk", (zhaquirks.konke.motion.KonkeMotion, zhaquirks.konke.motion.KonkeMotionB)
)
async def test_konke_motion(zigpy_device_from_quirk, quirk):
    """Test konke motion sensor."""

    motion_dev = zigpy_device_from_quirk(quirk)

    motion_cluster = motion_dev.endpoints[1].ias_zone
    motion_listener = ClusterListener(motion_cluster)

    occupancy_cluster = motion_dev.endpoints[1].occupancy
    occupancy_listener = ClusterListener(occupancy_cluster)

    p1 = mock.patch.object(motion_cluster, "reset_s", 0)
    p2 = mock.patch.object(occupancy_cluster, "reset_s", 0)
    # send motion on IAS zone command
    hdr, args = motion_cluster.deserialize(ZCL_IAS_MOTION_COMMAND)
    with p1, p2:
        motion_cluster.handle_message(hdr, args)

    assert len(motion_listener.cluster_commands) == 1
    assert len(motion_listener.attribute_updates) == 0
    assert motion_listener.cluster_commands[0][1] == ZONE_STATUS_CHANGE_COMMAND
    assert motion_listener.cluster_commands[0][2][0] == ON

    assert len(occupancy_listener.cluster_commands) == 0
    assert len(occupancy_listener.attribute_updates) == 1
    assert occupancy_listener.attribute_updates[0][0] == 0x0000
    assert occupancy_listener.attribute_updates[0][1] == 1

    await asyncio.sleep(0.1)

    assert len(motion_listener.cluster_commands) == 2
    assert motion_listener.cluster_commands[1][1] == ZONE_STATUS_CHANGE_COMMAND
    assert motion_listener.cluster_commands[1][2][0] == OFF

    assert len(occupancy_listener.cluster_commands) == 0
    assert len(occupancy_listener.attribute_updates) == 2
    assert occupancy_listener.attribute_updates[1][0] == 0x0000
    assert occupancy_listener.attribute_updates[1][1] == 0


@pytest.mark.parametrize("frame_control, requested", ((0x09, True), (0x19, False)))
async def test_motion_default_response(
    zigpy_device_from_quirk, frame_control, requested
):
    """Test a motion report gets a default response only if it requests one."""

    device = zigpy_device_from_quirk(zhaquirks.konke.motion.KonkeMotion)
    cluster = device.endpoints[1].ias_zone

    with mock.patch.object(cluster, "reply", mock.AsyncMock()) as reply:
        hdr, args = cluster.deserialize(
            bytes([frame_control]) + ZCL_IAS_MOTION_COMMAND[1:]
        )
        cluster.handle_message(hdr, args)
        await wait_for_zigpy_tasks()

    cluster._timer_handle.cancel()
    device.endpoints[1].occupancy._timer_handle.cancel()

    assert reply.call_count == int(requested)

    if requested:
        assert reply.mock_calls[0].args[1:] == (
            foundation.GeneralCommand.Default_Response,
            foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema,
            ZONE_STATUS_CHANGE_COMMAND,
            foundation.Status.SUCCESS,
        )
        assert reply.mock_calls[0].kwargs["tsn"] == hdr.tsn


@pytest.mark.parametrize(
    "quirk",
    (
        zhaquirks.konke.button.KonkeButtonRemote1,
        zhaquirks.konke.button.KonkeButtonRemote2,
    ),
)
async def test_konke_button(zigpy_device_from_quirk, quirk):
    """Test Konke button remotes."""

    device = zigpy_device_from_quirk(quirk)
    cluster = device.endpoints[1].konke_on_off

    listener = mock.MagicMock()
    cluster.add_listener(listener)

    # single press
    message = b"\x08W\n\x00\x00\x10\x80"
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=cluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(message),
        )
    )
    assert listener.zha_send_event.call_count == 1
    assert listener.zha_send_event.call_args_list[0][0][0] == COMMAND_SINGLE
    assert listener.zha_send_event.call_args_list[0][0][1][PRESS_TYPE] == COMMAND_SINGLE
    assert listener.zha_send_event.call_args_list[0][0][1][COMMAND_ID] == 0x80

    # double press
    listener.reset_mock()
    message = b"\x08X\n\x00\x00\x10\x81"
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=cluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(message),
        )
    )
    assert listener.zha_send_event.call_count == 1
    assert listener.zha_send_event.call_args_list[0][0][0] == COMMAND_DOUBLE
    assert listener.zha_send_event.call_args_list[0][0][1][PRESS_TYPE] == COMMAND_DOUBLE
    assert listener.zha_send_event.call_args_list[0][0][1][COMMAND_ID] == 0x81

    # long press
    listener.reset_mock()
    message = b"\x08Y\n\x00\x00\x10\x82"
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=cluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(message),
        )
    )
    assert listener.zha_send_event.call_count == 1
    assert listener.zha_send_event.call_args_list[0][0][0] == COMMAND_HOLD
    assert listener.zha_send_event.call_args_list[0][0][1][PRESS_TYPE] == COMMAND_HOLD
    assert listener.zha_send_event.call_args_list[0][0][1][COMMAND_ID] == 0x82


@pytest.mark.parametrize(
    "quirk",
    (
        zhaquirks.konke.button.KonkeButtonRemote1,
        zhaquirks.konke.button.KonkeButtonRemote2,
    ),
)
async def test_konke_button_general_requests(zigpy_device_from_quirk, quirk):
    """Test Konke button remotes still process general requests."""

    device = zigpy_device_from_quirk(quirk)
    cluster = device.endpoints[1].konke_on_off
    listener = mock.MagicMock()
    cluster.add_listener(listener)
    cluster_listener = ClusterListener(cluster)

    def receive(message: bytes) -> None:
        device.packet_received(
            t.ZigbeePacket(
                profile_id=260,
                cluster_id=cluster.cluster_id,
                src_ep=1,
                dst_ep=1,
                data=t.SerializableBytes(message),
            )
        )

    with (
        mock.patch.object(cluster, "send_default_rsp") as default_rsp_mock,
        mock.patch.object(cluster, "read_attributes_rsp") as read_rsp_mock,
    ):
        # single press, default response requested
        receive(b"\x08W\n\x00\x00\x10\x80")
        assert listener.zha_send_event.call_count == 1
        assert default_rsp_mock.call_count == 1
        assert cluster_listener.attribute_updates == []

        # single press followed by another attribute in the same report
        receive(b"\x08X\n\x00\x00\x10\x80\x00\x40\x10\x01")
        assert listener.zha_send_event.call_count == 2
        assert default_rsp_mock.call_count == 2
        assert cluster_listener.attribute_updates == [(0x4000, True)]

        # unknown button event value is skipped, the report is still acknowledged
        receive(b"\x08Z\n\x00\x00\x10\x83")
        assert listener.zha_send_event.call_count == 2
        assert default_rsp_mock.call_count == 3

        # button event sent as uint8 instead of Bool still fires its event
        receive(b"\x08[\n\x00\x00\x20\x81")
        assert listener.zha_send_event.call_count == 3
        assert listener.zha_send_event.call_args[0][1][COMMAND_ID] == 0x81
        assert default_rsp_mock.call_count == 4

        # read attributes request from the device is answered
        receive(b"\x08\\\x00\x01\x00")
        assert read_rsp_mock.call_count == 1
