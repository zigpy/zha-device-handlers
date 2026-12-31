"""Tests for Tuya quirks."""

from unittest import mock

import pytest
from zigpy.profiles import zha
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import LevelControl, OnOff

from tests.common import ClusterListener, wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.tuya.mcu import TuyaClusterData, TuyaLevelControl, TuyaMCUCluster
from zhaquirks.tuya.ts110e import (
    TUYA_CUSTOM_LEVEL_COMMAND,
    DimmerSwitchWithNeutral1Gang,
    DimmerSwitchWithNeutral2Gang,
    F000LevelControlCluster,
)

zhaquirks.setup()


@pytest.mark.parametrize("manufacturer", ("_TZE200_a1ovdobn", "_TZE284_a1ovdobn"))
async def test_moes_zs_d1(zigpy_device_from_v2_quirk, manufacturer):
    """Test the MOES ZS-D1 dimmer."""

    dimmer = zigpy_device_from_v2_quirk(manufacturer, "TS0601")
    endpoint = dimmer.endpoints[1]

    assert endpoint.device_type == zha.DeviceType.DIMMABLE_LIGHT
    assert isinstance(endpoint.tuya_manufacturer, TuyaMCUCluster)
    assert isinstance(endpoint.on_off, OnOff)
    assert isinstance(endpoint.level, TuyaLevelControl)

    tuya_cluster = endpoint.tuya_manufacturer

    hdr, data = tuya_cluster.deserialize(
        b"\x09\x01\x02\x00\x01\x02\x02\x00\x04\x00\x00\x03\x20"
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS
    assert endpoint.level.get(LevelControl.AttributeDefs.current_level.name) == 204

    hdr, data = tuya_cluster.deserialize(b"\x09\x02\x02\x00\x02\x01\x01\x00\x01\x01")
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS
    assert endpoint.on_off.get(OnOff.AttributeDefs.on_off.name) == 1

    commands = tuya_cluster.from_cluster_data(
        TuyaClusterData(
            endpoint_id=1,
            cluster_name=TuyaLevelControl.ep_attribute,
            cluster_attr=LevelControl.AttributeDefs.current_level.name,
            attr_value=204,
            expect_reply=True,
        )
    )
    assert len(commands) == 1
    assert commands[0].datapoints[0].dp == 2
    assert commands[0].datapoints[0].data.payload == 800


async def test_command(zigpy_device_from_v2_quirk):
    """Test write cluster attributes."""

    dimmer_dev = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")
    tuya_cluster = dimmer_dev.endpoints[1].tuya_manufacturer
    dimmer1_cluster = dimmer_dev.endpoints[1].level
    switch1_cluster = dimmer_dev.endpoints[1].on_off
    switch2_cluster = dimmer_dev.endpoints[2].on_off
    tuya_listener = ClusterListener(tuya_cluster)

    assert len(tuya_listener.cluster_commands) == 0
    assert len(tuya_listener.attribute_updates) == 0

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as m1:
        rsp = await switch2_cluster.command(0x0001)  # turn_on
        await wait_for_zigpy_tasks()

        m1.assert_called_with(
            cluster=61184,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x07\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS

        rsp = await dimmer1_cluster.command(0x0000, 225)  # move_to_level
        await wait_for_zigpy_tasks()

        m1.assert_called_with(
            cluster=61184,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02\x02\x02\x00\x04\x00\x00\x03r",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS

        rsp = await switch1_cluster.command(0x0001)  # turn_on
        await wait_for_zigpy_tasks()

        m1.assert_called_with(
            cluster=61184,
            sequence=3,
            data=b"\x01\x03\x00\x00\x03\x01\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS

        rsp = await dimmer1_cluster.command(0x0004, 125)  # move_to_level_with_on_off
        await wait_for_zigpy_tasks()

        # Should not trigger switch as it is already on
        m1.assert_called_with(
            cluster=61184,
            sequence=4,
            data=b"\x01\x04\x00\x00\x04\x02\x02\x00\x04\x00\x00\x01\xea",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS

        rsp = await dimmer1_cluster.command(0x0004, 0)  # move_to_level_with_on_off
        await wait_for_zigpy_tasks()

        # Should switch off without dimming
        m1.assert_called_with(
            cluster=61184,
            sequence=5,
            data=b"\x01\x05\x00\x00\x05\x01\x01\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS

        rsp = await dimmer1_cluster.command(0x0004, 25)  # move_to_level_with_on_off
        await wait_for_zigpy_tasks()

        # Should switch on and then switch to level
        m1.assert_any_call(
            cluster=61184,
            sequence=6,
            data=b"\x01\x06\x00\x00\x06\x01\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        m1.assert_called_with(
            cluster=61184,
            sequence=7,
            data=b"\x01\x07\x00\x00\x07\x02\x02\x00\x04\x00\x00\x00b",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS


async def test_write_attr(zigpy_device_from_v2_quirk):
    """Test write cluster attributes."""

    dimmer_dev = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")
    tuya_cluster = dimmer_dev.endpoints[1].tuya_manufacturer
    dimmer1_cluster = dimmer_dev.endpoints[1].level

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as m1:
        (status,) = await dimmer1_cluster.write_attributes(
            {
                "minimum_level": 25,
            }
        )
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=61184,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x03\x02\x00\x04\x00\x00\x00b",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

    # # write_attributes doesn't update the cluster's attribute value and
    # # delegates it to the device response message
    # succ, fail = await dimmer1_cluster.read_attributes(("minimum_level",))
    # assert succ["minimum_level"] == 25


async def test_dim_values(zigpy_device_from_v2_quirk):
    """Test dimming values."""

    dimmer_dev = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")

    dimmer2_cluster = dimmer_dev.endpoints[2].level
    dimmer2_listener = ClusterListener(dimmer2_cluster)

    tuya_cluster = dimmer_dev.endpoints[1].tuya_manufacturer

    assert len(dimmer2_listener.cluster_commands) == 0
    assert len(dimmer2_listener.attribute_updates) == 0

    # payload=553
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x02\x29"
    )
    tuya_cluster.handle_message(hdr, args)
    assert len(dimmer2_listener.attribute_updates) == 1
    assert dimmer2_listener.attribute_updates[0][0] == 0x0000
    assert dimmer2_listener.attribute_updates[0][1] == 141

    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 141

    # payload=700
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x02\xbc"
    )
    tuya_cluster.handle_message(hdr, args)
    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 178

    # payload=982
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x03\xd6"
    )
    tuya_cluster.handle_message(hdr, args)
    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 250

    # payload=657
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x02\x91"
    )
    tuya_cluster.handle_message(hdr, args)
    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 167

    # payload=400
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x01\x90"
    )
    tuya_cluster.handle_message(hdr, args)
    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 102

    # payload=149
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x00\x95"
    )
    tuya_cluster.handle_message(hdr, args)
    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 37

    # payload=339
    hdr, args = tuya_cluster.deserialize(
        b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x01\x53"
    )
    tuya_cluster.handle_message(hdr, args)
    succ, fail = await dimmer2_cluster.read_attributes(("current_level",))
    assert succ["current_level"] == 86


async def test_doubledimmer_state_report(zigpy_device_from_v2_quirk):
    """Test tuya double switch."""

    TUYA_EP2_DIMM_1 = b"\tV\x02\x01y\x08\x02\x00\x04\x00\x00\x02\xc5"
    TUYA_EP2_DIMM_2 = b"\tW\x02\x01z\x08\x02\x00\x04\x00\x00\x02\x9e"

    dimmer_dev = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")

    dimmer1_cluster = dimmer_dev.endpoints[1].level
    dimmer1_listener = ClusterListener(dimmer1_cluster)

    dimmer2_cluster = dimmer_dev.endpoints[2].level
    dimmer2_listener = ClusterListener(dimmer2_cluster)

    tuya_cluster = dimmer_dev.endpoints[1].tuya_manufacturer

    assert len(dimmer1_listener.cluster_commands) == 0
    assert len(dimmer1_listener.attribute_updates) == 0
    assert len(dimmer2_listener.cluster_commands) == 0
    assert len(dimmer2_listener.attribute_updates) == 0

    # events from channel 2 updates only EP 2
    hdr, args = tuya_cluster.deserialize(TUYA_EP2_DIMM_1)
    tuya_cluster.handle_message(hdr, args)
    assert len(dimmer1_listener.attribute_updates) == 0
    assert len(dimmer2_listener.attribute_updates) == 1
    assert dimmer2_listener.attribute_updates[0][0] == 0x0000
    assert dimmer2_listener.attribute_updates[0][1] == 180

    # events from channel 1 updates only EP 1
    hdr, args = tuya_cluster.deserialize(TUYA_EP2_DIMM_2)
    tuya_cluster.handle_message(hdr, args)
    assert len(dimmer1_listener.attribute_updates) == 0
    assert len(dimmer2_listener.attribute_updates) == 2
    assert dimmer2_listener.attribute_updates[1][0] == 0x0000
    assert dimmer2_listener.attribute_updates[1][1] == 170


@pytest.mark.parametrize(
    "manufacturer, gangs",
    (
        ("_TZE200_e3oitdyu", 2),
        ("_TZE204_bxoo2swd", 2),
        ("_TZE200_fjjbhx9d", 2),
        ("_TZE200_gwkapsoq", 2),
        ("_TZE204_zenj4lxv", 2),
        ("_TZE204_o9gyszw2", 2),
        ("_TZE204_jtbgusdc", 2),
        ("_TZE200_vm1gyrso", 3),
        ("_TZE204_1v1dxkck", 3),
        ("_TZE28C1000000_8jwv5lbl", 3),
    ),
)
async def test_multi_gang_dimmer(zigpy_device_from_v2_quirk, manufacturer, gangs):
    """Test that the DPs of a multi-gang dimmer's gang update only its endpoint."""

    dimmer = zigpy_device_from_v2_quirk(manufacturer, "TS0601")
    tuya_cluster = dimmer.endpoints[1].tuya_manufacturer

    # the on/off and brightness DPs of the last gang update only its own endpoint
    onoff_dp, level_dp = {2: (7, 8), 3: (15, 16)}[gangs]
    listeners = {
        ep_id: (
            ClusterListener(dimmer.endpoints[ep_id].on_off),
            ClusterListener(dimmer.endpoints[ep_id].level),
        )
        for ep_id in range(1, gangs + 1)
    }

    hdr, data = tuya_cluster.deserialize(
        b"\x09\x01\x02\x00\x01" + bytes([onoff_dp]) + b"\x01\x00\x01\x01"
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS
    hdr, data = tuya_cluster.deserialize(
        b"\x09\x02\x02\x00\x02" + bytes([level_dp]) + b"\x02\x00\x04\x00\x00\x03\x20"
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    for ep_id, (onoff_listener, level_listener) in listeners.items():
        if ep_id == gangs:
            assert onoff_listener.attribute_updates == [
                (OnOff.AttributeDefs.on_off.id, True)
            ]
            assert level_listener.attribute_updates == [
                (LevelControl.AttributeDefs.current_level.id, 204)
            ]
        else:
            assert onoff_listener.attribute_updates == []
            assert level_listener.attribute_updates == []


@pytest.mark.parametrize(
    "quirk", (DimmerSwitchWithNeutral1Gang, DimmerSwitchWithNeutral2Gang)
)
async def test_ts110e_level_commands(zigpy_device_from_quirk, quirk):
    """Test the TS110E level cluster's command conversion and fallthrough."""

    device = zigpy_device_from_quirk(quirk)
    level_cluster = device.endpoints[1].level
    assert isinstance(level_cluster, F000LevelControlCluster)

    with mock.patch.object(
        level_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as request:
        # move_to_level is sent as the Tuya level command, scaled to 10-1000
        await level_cluster.move_to_level(level=254, transition_time=0)
        assert request.call_count == 1
        assert request.call_args.kwargs["command_id"] == TUYA_CUSTOM_LEVEL_COMMAND
        assert request.call_args.kwargs["data"][-4:] == b"\xe8\x03\x00\x00"

        # other commands are sent unchanged
        request.reset_mock()
        await level_cluster.stop()
        assert request.call_count == 1
        assert (
            request.call_args.kwargs["command_id"]
            == LevelControl.ServerCommandDefs.stop.id
        )

        request.reset_mock()
        await level_cluster.step(step_mode=0, step_size=10, transition_time=5)
        assert request.call_count == 1
        assert (
            request.call_args.kwargs["command_id"]
            == LevelControl.ServerCommandDefs.step.id
        )
        # step_mode, step_size, transition_time (uint16)
        assert request.call_args.kwargs["data"][-4:] == b"\x00\x0a\x05\x00"


@pytest.mark.parametrize(
    ("quirk", "endpoint_id"),
    (
        (DimmerSwitchWithNeutral1Gang, 1),
        (DimmerSwitchWithNeutral2Gang, 1),
        (DimmerSwitchWithNeutral2Gang, 2),
    ),
)
@pytest.mark.parametrize(
    ("level", "on_off_status", "expected"),
    (
        # level 0 switches the light off instead of dimming it to the minimum
        (0, foundation.Status.SUCCESS, [(OnOff, 0x00, b"")]),
        # other levels switch it on first, whatever on_off the cache has
        (
            254,
            foundation.Status.SUCCESS,
            [
                (OnOff, 0x01, b""),
                (LevelControl, TUYA_CUSTOM_LEVEL_COMMAND, b"\xe8\x03\x00\x00"),
            ],
        ),
        # a light that can't be switched on isn't sent the level
        (254, foundation.Status.FAILURE, [(OnOff, 0x01, b"")]),
    ),
)
async def test_ts110e_move_to_level_with_on_off(
    zigpy_device_from_quirk, quirk, endpoint_id, level, on_off_status, expected
):
    """Test that move_to_level_with_on_off also switches the TS110E on and off."""

    endpoint = zigpy_device_from_quirk(quirk).endpoints[endpoint_id]
    endpoint.on_off.update_attribute(OnOff.AttributeDefs.on_off.id, True)

    async def request(cluster, *args, command_id, **kwargs):
        is_on_off = cluster == OnOff.cluster_id
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(
            command_id=command_id,
            status=on_off_status if is_on_off else foundation.Status.SUCCESS,
        )

    with mock.patch.object(endpoint, "request", side_effect=request) as mock_request:
        result = await endpoint.level.move_to_level_with_on_off(
            level=level, transition_time=10
        )

    # ZHA only takes over the new state when the light confirmed it
    assert result.status == on_off_status

    # the payload follows the 3-byte ZCL header
    assert [
        (call.kwargs["cluster"], call.kwargs["command_id"], call.kwargs["data"][3:])
        for call in mock_request.call_args_list
    ] == [
        (cluster.cluster_id, command_id, data) for cluster, command_id, data in expected
    ]
