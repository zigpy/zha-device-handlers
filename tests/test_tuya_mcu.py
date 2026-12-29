"""Tests for Tuya quirks."""

import asyncio
import datetime
import logging
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from zha.quirks import DeviceRegistry
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zdo.types import NodeDescriptor

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.tuya import (
    TUYA_MCU_VERSION_RSP,
    TUYA_SET_TIME,
    TuyaDPType,
    TuyaLocalCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import (
    ATTR_MCU_VERSION,
    TUYA_MCU_CONNECTION_STATUS,
    DPToAttributeMapping,
    TuyaAttributesCluster,
    TuyaClusterData,
    TuyaMCUCluster,
    TuyaOnOffManufCluster,
)

zhaquirks.setup()

ZCL_TUYA_VERSION_RSP = b"\x09\x06\x11\x01\x6d\x82"
ZCL_TUYA_SET_TIME = b"\x09\x12\x24\x0d\x00"


@pytest.mark.parametrize(
    "frame, zcl_tsn, mcu_tsn",
    (
        (
            b"\t@%\t\x00",
            64,
            9,
        ),
        (
            b"\tA%\x0b\x00",
            65,
            11,
        ),
        (
            b"\tB%\r\x00",
            66,
            13,
        ),
        (
            b"\t\x13%/\x00",
            19,
            47,
        ),
        (
            b"\t\x14%1\x00",
            20,
            49,
        ),
        (
            b"\t\x15%3\x00",
            21,
            51,
        ),
        (
            b"\t\x1b%\xf1\x00",
            27,
            241,
        ),
        (
            b"\t\x1c%\xf3\x00",
            28,
            243,
        ),
        (
            b"\t@%\xb9\x00",
            64,
            185,
        ),
        (
            b"\t'%\x11\x00",
            39,
            17,
        ),
        (
            b"\tS%\xec\x00",
            83,
            236,
        ),
        (
            b"\tu%\xd4\x00",
            117,
            212,
        ),
        (
            b"\tv%\xd6\x00",
            118,
            214,
        ),
        (
            b"\tl%\x1e\x00",
            108,
            30,
        ),
    ),
)
async def test_tuya_connection_status(
    zigpy_device_from_v2_quirk, frame, zcl_tsn, mcu_tsn
):
    """Test TUYA_MCU_CONNECTION_STATUS messages."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")

    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer
    cluster_listener = ClusterListener(tuya_cluster)

    assert len(cluster_listener.attribute_updates) == 0

    # simulate a TUYA_MCU_CONNECTION_STATUS message
    hdr, args = tuya_cluster.deserialize(frame)
    assert hdr.command_id == TUYA_MCU_CONNECTION_STATUS
    assert hdr.tsn == zcl_tsn

    with mock.patch.object(
        TuyaAttributesCluster, "command"
    ) as m1:  # tuya_cluster parent class (because of super() call)
        tuya_cluster.handle_message(hdr, args)

        assert len(cluster_listener.cluster_commands) == 1
        assert cluster_listener.cluster_commands[0][1] == TUYA_MCU_CONNECTION_STATUS

        assert cluster_listener.cluster_commands[0][2].payload.tsn == mcu_tsn

        m1.assert_called_once_with(
            TUYA_MCU_CONNECTION_STATUS,
            tuya_cluster.TuyaConnectionStatus(tsn=mcu_tsn, status=1),
            expect_reply=False,
            disable_default_response=True,
        )


async def test_tuya_connection_status_rsp_frame(zigpy_device_from_v2_quirk):
    """Test the TUYA_MCU_CONNECTION_STATUS reply echoes the sequence number and has no manufacturer code or default response."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")
    tuya_device.node_desc = NodeDescriptor(manufacturer_code=0x1141)
    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer

    # the request carries a 16-bit MCU sequence number (0x022F here)
    hdr, args = tuya_cluster.deserialize(b"\t\x13%/\x02")

    with mock.patch.object(
        tuya_device.endpoints[1], "request", new=mock.AsyncMock()
    ) as request_mock:
        tuya_cluster.handle_message(hdr, args)
        await asyncio.sleep(0)

    assert request_mock.await_count == 1
    rsp_hdr, rsp_data = foundation.ZCLHeader.deserialize(
        request_mock.await_args.kwargs["data"]
    )
    assert rsp_hdr.command_id == TUYA_MCU_CONNECTION_STATUS
    assert not rsp_hdr.frame_control.is_manufacturer_specific
    assert rsp_hdr.frame_control.disable_default_response
    assert rsp_hdr.manufacturer is None
    # both MCU sequence number bytes echoed back, then status 0x01 (connected)
    assert rsp_data == b"\x2f\x02\x01"


async def test_tuya_version(zigpy_device_from_v2_quirk):
    """Test TUYA_MCU_VERSION_RSP messages."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")

    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer
    cluster_listener = ClusterListener(tuya_cluster)

    assert len(cluster_listener.attribute_updates) == 0

    # simulate a TUYA_MCU_VERSION_RSP message
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VERSION_RSP)
    assert hdr.command_id == TUYA_MCU_VERSION_RSP

    tuya_cluster.handle_message(hdr, args)
    assert len(cluster_listener.attribute_updates) == 1
    assert cluster_listener.attribute_updates[0][0] == ATTR_MCU_VERSION
    assert cluster_listener.attribute_updates[0][1] == "2.0.2"

    with mock.patch.object(tuya_cluster, "handle_mcu_version_response") as m1:
        tuya_cluster.handle_message(hdr, args)

        assert len(cluster_listener.cluster_commands) == 2
        assert cluster_listener.cluster_commands[1][1] == TUYA_MCU_VERSION_RSP
        assert cluster_listener.cluster_commands[1][2].version.version_raw == 130
        assert cluster_listener.cluster_commands[1][2].version.version == "2.0.2"

        m1.assert_called_once_with(
            tuya_cluster.MCUVersion(status=1, tsn=109, version_raw=130)
        )

    # read 'mcu_version' from cluster's attributes
    succ, fail = await tuya_cluster.read_attributes(("mcu_version",))
    assert succ["mcu_version"] == "2.0.2"


@time_machine.travel(datetime.datetime(1970, 1, 1, 1, 0, tzinfo=ZoneInfo("Etc/GMT+1")))
async def test_tuya_mcu_set_time(zigpy_device_from_v2_quirk):
    """Test set_time requests (0x24) messages for MCU devices."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")

    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer
    cluster_listener = ClusterListener(tuya_cluster)

    # simulate a SET_TIME message
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SET_TIME)
    assert hdr.command_id == TUYA_SET_TIME

    with mock.patch.object(
        TuyaAttributesCluster, "command"
    ) as m1:  # tuya_cluster parent class (because of super() call)
        tuya_cluster.handle_message(hdr, args)

        assert len(cluster_listener.cluster_commands) == 1
        assert cluster_listener.cluster_commands[0][1] == TUYA_SET_TIME

        m1.assert_called_once_with(
            TUYA_SET_TIME, [0, 0, 28, 32, 0, 0, 14, 16], expect_reply=False
        )


async def test_tuya_methods(zigpy_device_from_v2_quirk):
    """Test TUYA_MCU_VERSION_RSP messages."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE200_e3oitdyu", "TS0601")

    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer
    dimmer2_cluster = tuya_device.endpoints[2].level
    switch1_cluster = tuya_device.endpoints[1].on_off

    tcd_1 = TuyaClusterData(endpoint_id=2, cluster_attr="minimum_level", attr_value=25)

    tcd_switch1_on = TuyaClusterData(
        endpoint_id=1,
        cluster_name="on_off",
        cluster_attr="on_off",
        attr_value=1,
        expect_reply=True,
    )
    tcd_dimmer2_on = TuyaClusterData(
        endpoint_id=2,
        cluster_name="on_off",
        cluster_attr="on_off",
        attr_value=1,
        expect_reply=True,
    )
    tcd_dimmer2_off = TuyaClusterData(
        endpoint_id=2,
        cluster_name="on_off",
        cluster_attr="on_off",
        attr_value=0,
        expect_reply=True,
    )
    tcd_dimmer2_level = TuyaClusterData(
        endpoint_id=2,
        cluster_name="level",
        cluster_attr="current_level",
        attr_value=75,
        expect_reply=True,
    )
    tcd_dimmer2_level0 = TuyaClusterData(
        endpoint_id=2,
        cluster_name="level",
        cluster_attr="current_level",
        attr_value=0,
        expect_reply=True,
    )

    result_1 = tuya_cluster.from_cluster_data(tcd_1)
    assert result_1
    assert len(result_1) == 1
    assert result_1[0].datapoints
    assert len(result_1[0].datapoints) == 1
    assert result_1[0].datapoints[0].dp == 9
    assert result_1[0].datapoints[0].data.dp_type == TuyaDPType.VALUE
    assert result_1[0].datapoints[0].data.raw == b"\x00\x00\x00b"

    tcd_2 = TuyaClusterData(
        endpoint_id=7, cluster_attr="not_exists_attribute", attr_value=25
    )
    result_2 = tuya_cluster.from_cluster_data(tcd_2)
    assert not result_2

    with mock.patch.object(tuya_cluster, "create_catching_task") as m1:
        tuya_cluster.tuya_mcu_command(tcd_2)
        # no DP resolution will not call TUYA_SET_DATA command
        m1.assert_not_called()

    result_3 = await dimmer2_cluster.command(0x0006)
    assert result_3.status == foundation.Status.UNSUP_CLUSTER_COMMAND

    with mock.patch.object(tuya_cluster, "tuya_mcu_command") as m1:
        rsp = await switch1_cluster.command(0x0001)

        m1.assert_called_once_with(tcd_switch1_on)
        assert rsp.status == foundation.Status.SUCCESS
        assert m1.call_count == 1

        rsp = await switch1_cluster.command(0x0004)
        m1.assert_called_once_with(tcd_switch1_on)  # no extra calls
        assert rsp.status == foundation.Status.UNSUP_CLUSTER_COMMAND
        assert m1.call_count == 1

        # test `move_to_level_with_on_off` quirk (call on_off + current_level)
        rsp = await dimmer2_cluster.command(0x0004, 75)
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_any_call(tcd_dimmer2_on)  # on_off
        m1.assert_called_with(tcd_dimmer2_level)  # current_level
        assert m1.call_count == 3

        # test `move_to_level_with_on_off` quirk (call on_off + current_level)
        rsp = await dimmer2_cluster.command(
            0x0004, 75, 0
        )  # extra args ¿transition time?. Not on_off for sure
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_any_call(tcd_dimmer2_on)  # on_off
        m1.assert_called_with(tcd_dimmer2_level)  # current_level
        assert m1.call_count == 5

        # test `move_to_level_with_on_off` quirk (call on_off + current_level)
        rsp = await dimmer2_cluster.command(0x0004, 0, level=75)
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_any_call(tcd_dimmer2_on)  # on_off
        m1.assert_called_with(tcd_dimmer2_level)  # current_level
        assert m1.call_count == 7

        # test `move_to_level_with_on_off` quirk (call on_off only)
        rsp = await dimmer2_cluster.command(0x0004)
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_called_with(tcd_dimmer2_off)  # on_off
        assert m1.call_count == 8

        # test `move_to_level` quirk (only call current_level)
        rsp = await dimmer2_cluster.command(0x0000)
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_called_with(tcd_dimmer2_level0)  # current_level
        assert m1.call_count == 9

        # test `move_to_level` quirk (only call current_level)
        rsp = await dimmer2_cluster.command(0x0000, 75)
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_called_with(tcd_dimmer2_level)  # current_level
        assert m1.call_count == 10

        # test `move_to_level` quirk (only call current_level)
        rsp = await dimmer2_cluster.command(0x0000, level=75)
        assert rsp.status == foundation.Status.SUCCESS
        m1.assert_called_with(tcd_dimmer2_level)  # current_level
        assert m1.call_count == 11


async def test_tuya_mcu_classes():
    """Test tuya conversion from Data to ztype and reverse."""

    # Test TuyaMCUCluster.MCUVersion class
    mcu_version = TuyaMCUCluster.MCUVersion.deserialize(b"\x00\x03\x82")[0]
    assert mcu_version
    assert mcu_version.tsn == 3
    assert mcu_version.version_raw == 130
    assert mcu_version.version == "2.0.2"
    mcu_version = TuyaMCUCluster.MCUVersion.deserialize(b"\x00\x04\x01")[0]
    assert mcu_version
    assert mcu_version.version_raw == 1
    assert mcu_version.version == "0.0.1"
    mcu_version = TuyaMCUCluster.MCUVersion.deserialize(b"\x00\x05\xff")[0]
    assert mcu_version
    assert mcu_version.version_raw == 255
    assert mcu_version.version == "3.3.15"
    mcu_version = TuyaMCUCluster.MCUVersion()
    assert mcu_version
    assert not mcu_version.version

    # test TuyaClusterData.manufacturer values
    t_c_d = TuyaClusterData(manufacturer=None)
    assert t_c_d.manufacturer is None
    t_c_d = TuyaClusterData(manufacturer=4619)
    assert t_c_d.manufacturer == 4619
    t_c_d = TuyaClusterData(manufacturer=4098)
    assert t_c_d.manufacturer == 4098


async def test_from_cluster_data_multi_dp_cross_endpoint(device_mock):
    """Test from_cluster_data reads other attributes from correct endpoint via dp_attr.endpoint_id."""

    # Add a second endpoint to the device
    device_mock.add_endpoint(2)
    device_mock[2].profile_id = 0x0104
    device_mock[2].device_type = 0x0051

    registry = DeviceRegistry()

    class Ep1Measurement(ElectricalMeasurement, TuyaLocalCluster):
        """ElectricalMeasurement on endpoint 1."""

    class Ep2Measurement(ElectricalMeasurement, TuyaLocalCluster):
        """ElectricalMeasurement on endpoint 2."""

    def combine_power_and_current(power: int, current: int) -> int:
        """Combine active_power from ep1 and rms_current from ep2 into a DP value."""
        return power * 1000 + current

    (
        TuyaQuirkBuilder(device_mock.manufacturer, device_mock.model, registry=registry)
        .tuya_dp_multi(
            dp_id=1,
            attribute_mapping=[
                DPToAttributeMapping(
                    ep_attribute=Ep1Measurement.ep_attribute,
                    attribute_name="active_power",
                ),
                DPToAttributeMapping(
                    ep_attribute=Ep2Measurement.ep_attribute,
                    attribute_name="rms_current",
                    endpoint_id=2,
                ),
            ],
            dp_converter=combine_power_and_current,
        )
        .adds(Ep1Measurement)
        .adds(Ep2Measurement, endpoint_id=2)
        .skip_configuration()
        .add_to_registry()
    )

    quirked = registry.resolve(device_mock)
    assert isinstance(quirked, CustomZigpyDevice)

    ep1 = quirked.endpoints[1]
    ep2 = quirked.endpoints[2]

    tuya_cluster = ep1.tuya_manufacturer

    # Pre-set rms_current on endpoint 2 to a known value
    ep2_meas = ep2.electrical_measurement
    ep2_meas.update_attribute("rms_current", 42)
    assert ep2_meas.get("rms_current") == 42

    # Call from_cluster_data as if writing active_power=7 on ep1.
    # The converter should read rms_current from ep2 (not ep1).
    cluster_data = TuyaClusterData(
        endpoint_id=1,
        cluster_name=Ep1Measurement.ep_attribute,
        cluster_attr="active_power",
        attr_value=7,
        expect_reply=False,
        manufacturer=-1,
    )

    result = tuya_cluster.from_cluster_data(cluster_data)
    assert len(result) == 1
    assert result[0].datapoints[0].dp == 1
    # combine_power_and_current(7, 42) = 7 * 1000 + 42 = 7042
    assert result[0].datapoints[0].data.payload == 7042


def _on_off_switch(zigpy_device_from_v2_quirk):
    """Return a two-gang TS0601 switch and its MCU cluster, recording sent commands.

    While `mcu.stuck` is set, a sent command waits, as one the coordinator retries.
    """
    switch = zigpy_device_from_v2_quirk(
        "_TZE200_nkjintbl",
        "TS0601",
        cluster_ids={1: {TuyaOnOffManufCluster.cluster_id: ClusterType.Server}},
    )
    mcu = switch.endpoints[1].tuya_manufacturer
    mcu.sent, mcu.cancelled, mcu.stuck = [], [], False

    async def command(command_id, tuya_command, **kwargs):
        datapoint = tuya_command.datapoints[0]
        sent = (datapoint.dp, int(datapoint.data.payload))
        mcu.sent.append(sent)
        if mcu.stuck:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                mcu.cancelled.append(sent)
                raise

    mcu.command = command
    return switch, mcu


def _on_off_report(mcu, dp: int, value: int) -> None:
    """Handle the switch's report of the on/off state of a gang."""
    hdr, args = mcu.deserialize(bytes([0x09, 0x55, 0x02, 0, 1, dp, 1, 0, 1, value]))
    mcu.handle_message(hdr, args)


async def _switch(switch, value: int, gang: int = 1) -> None:
    await switch.endpoints[gang].on_off.command(value)
    await asyncio.sleep(0)


def _state(switch, gang: int = 1):
    return switch.endpoints[gang].on_off.get("on_off")


@pytest.fixture
def short_settle_time():
    """Hold back reports for 0.1 s instead of 11 s."""
    with mock.patch.object(TuyaOnOffManufCluster, "ON_OFF_SETTLE_TIME", 0.1):
        yield


async def test_on_off_command_cancels_older_one(zigpy_device_from_v2_quirk, caplog):
    """Test a new on/off command cancels the older one of the same gang only."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    mcu.stuck = True

    await _switch(switch, 1, gang=2)
    await _switch(switch, 1)
    await _switch(switch, 0)
    await asyncio.sleep(0.01)

    assert mcu.sent == [(2, 1), (1, 1), (1, 0)]
    assert mcu.cancelled == [(1, 1)]
    assert _state(switch) == 0
    assert _state(switch, gang=2) == 1
    # Cancelling is expected, so it isn't logged as an error
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_on_off_late_answers_ignored(zigpy_device_from_v2_quirk):
    """Test late answers to replaced commands don't flip the gang back."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    for value in (1, 0, 1):
        await _switch(switch, value)

    states = []
    for value in (1, 0, 1):
        _on_off_report(mcu, 1, value)
        states.append(_state(switch))
    assert states == [1, 1, 1]

    # With every command answered, a press on the wall switch is applied at once
    _on_off_report(mcu, 1, 0)
    assert _state(switch) == 0


async def test_on_off_commands_never_sent_not_awaited(zigpy_device_from_v2_quirk):
    """Test commands replaced before they were sent don't hold back the answer."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    on_off = switch.endpoints[1].on_off
    await asyncio.gather(*(on_off.command(value) for value in (1, 0, 1)))
    await asyncio.sleep(0.01)
    assert mcu.sent == [(1, 1)]

    _on_off_report(mcu, 1, 1)
    assert _state(switch) == 1
    # A press on the wall switch right after is applied at once
    _on_off_report(mcu, 1, 0)
    assert _state(switch) == 0


async def test_on_off_same_command_again_not_awaited(zigpy_device_from_v2_quirk):
    """Test a command replaced by the same command doesn't hold back the answer."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    mcu.stuck = True
    await _switch(switch, 1)
    await _switch(switch, 1)
    await asyncio.sleep(0.01)
    assert mcu.cancelled == [(1, 1)]

    _on_off_report(mcu, 1, 1)
    _on_off_report(mcu, 1, 0)
    assert _state(switch) == 0


async def test_on_off_held_back_report_applied(
    zigpy_device_from_v2_quirk, short_settle_time
):
    """Test a held back report is applied when no newer answer arrives."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    await _switch(switch, 1)
    await _switch(switch, 0)

    # The "off" command never reached the switch
    _on_off_report(mcu, 1, 1)
    assert _state(switch) == 0
    await asyncio.sleep(0.15)
    assert _state(switch) == 1


async def test_on_off_new_command_stops_held_back_report(
    zigpy_device_from_v2_quirk, short_settle_time
):
    """Test a new command drops a report that is held back."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    await _switch(switch, 1)
    await _switch(switch, 0)
    _on_off_report(mcu, 1, 1)
    await _switch(switch, 0)
    await asyncio.sleep(0.15)
    assert _state(switch) == 0


async def test_on_off_unanswered_commands_expire(zigpy_device_from_v2_quirk):
    """Test a report long after a command is applied at once."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)
    await _switch(switch, 0)
    with mock.patch.object(TuyaOnOffManufCluster, "ON_OFF_ANSWER_WINDOW", 0):
        _on_off_report(mcu, 1, 1)
    assert _state(switch) == 1


async def test_on_off_undelivered_command_quiet(zigpy_device_from_v2_quirk, caplog):
    """Test an on/off command that isn't confirmed logs no error."""
    switch, mcu = _on_off_switch(zigpy_device_from_v2_quirk)

    async def command(*args, **kwargs):
        raise TimeoutError

    mcu.command = command
    await _switch(switch, 1)
    await asyncio.sleep(0.01)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
