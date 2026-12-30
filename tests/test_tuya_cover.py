"""Test units for Tuya covers."""

from unittest import mock

import pytest
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import WindowCovering

from tests.common import ClusterListener, wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.tuya import TuyaCommand, TuyaData, TuyaDatapointData
from zhaquirks.tuya.mcu import TuyaMCUCluster, TuyaWindowCovering
from zhaquirks.tuya.ts0601_cover import TuyaMoesCover0601
from zhaquirks.tuya.ts130f import TuyaTS130FTI
from zhaquirks.tuya.tuya_cover import MoesMotorCalibration, MoesWorkState

zhaquirks.setup()


def test_ts601_moes_signature(assert_signature_matches_quirk):
    """Test TS0121 cover signature is matched to its quirk."""
    signature = {
        "node_descriptor": "NodeDescriptor(logical_type=<LogicalType.EndDevice: 2>, complex_descriptor_available=0, user_descriptor_available=0, reserved=0, aps_flags=0, frequency_band=<FrequencyBand.Freq2400MHz: 8>, mac_capability_flags=<MACCapabilityFlags.AllocateAddress: 128>, manufacturer_code=4098, maximum_buffer_size=82, maximum_incoming_transfer_size=82, server_mask=11264, maximum_outgoing_transfer_size=82, descriptor_capability_field=<DescriptorCapability.NONE: 0>, *allocate_address=True, *is_alternate_pan_coordinator=False, *is_coordinator=False, *is_end_device=True, *is_full_function_device=False, *is_mains_powered=False, *is_receiver_on_when_idle=False, *is_router=False, *is_security_capable=False)",
        "endpoints": {
            "1": {
                "profile_id": 0x0104,
                "device_type": "0x0051",
                "in_clusters": ["0x0000", "0x0004", "0x0005", "0xef00"],
                "out_clusters": ["0x000a", "0x0019"],
            }
        },
        "manufacturer": "_TZE200_icka1clh",
        "model": "TS0601",
        "class": "zigpy.device.Device",
    }
    assert_signature_matches_quirk(TuyaMoesCover0601, signature)


async def test_zemismart_zm16b_quirk(zigpy_device_from_v2_quirk):
    """Test Zemismart ZM16B cover motor v2 quirk."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    assert isinstance(quirked, CustomZigpyDevice)

    ep = quirked.endpoints[1]

    # Verify clusters are present
    cover_cluster = ep.window_covering
    assert cover_cluster is not None
    assert isinstance(cover_cluster, TuyaWindowCovering)

    tuya_cluster = ep.tuya_manufacturer
    assert tuya_cluster is not None
    assert isinstance(tuya_cluster, TuyaMCUCluster)


async def test_zemismart_zm16b_position_report(zigpy_device_from_v2_quirk):
    """Test that incoming position DP reports update the cover position."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    ep = quirked.endpoints[1]

    cover_cluster = ep.window_covering
    cover_listener = ClusterListener(cover_cluster)

    tuya_cluster = ep.tuya_manufacturer

    # Simulate device reporting position 75 (75% open) via DP 8
    # Should convert to ZCL 25% (0%=open, 100%=closed)
    tuya_cluster.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=1,
            datapoints=[TuyaDatapointData(8, TuyaData(75))],
        )
    )

    assert (
        cover_cluster.get(
            WindowCovering.AttributeDefs.current_position_lift_percentage.name
        )
        == 25
    )

    # Verify attribute update event was fired
    assert len(cover_listener.attribute_updates) == 1
    assert (
        cover_listener.attribute_updates[0][0]
        == WindowCovering.AttributeDefs.current_position_lift_percentage.id
    )
    assert cover_listener.attribute_updates[0][1] == 25

    # Test DP 9 also updates position (position control echo)
    tuya_cluster.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=2,
            datapoints=[TuyaDatapointData(9, TuyaData(0))],
        )
    )

    assert (
        cover_cluster.get(
            WindowCovering.AttributeDefs.current_position_lift_percentage.name
        )
        == 100
    )


async def test_zemismart_zm16b_open_command(zigpy_device_from_v2_quirk):
    """Test that the open command sends the correct DP value."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    ep = quirked.endpoints[1]

    cover_cluster = ep.window_covering
    tuya_cluster = ep.tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as req_mock:
        await cover_cluster.command(WindowCovering.ServerCommandDefs.up_open.id)
        await wait_for_zigpy_tasks()

        req_mock.assert_called_once()
        # Verify the DP 1 command was sent with Open=0
        call_data = req_mock.call_args[1]["data"]
        # The payload contains DP 1 with value 0 (Open)
        assert b"\x01" in call_data  # DP ID 1
        assert call_data[-1:] == b"\x00"  # Value = Open (0)


async def test_zemismart_zm16b_close_command(zigpy_device_from_v2_quirk):
    """Test that the close command sends the correct DP value."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    ep = quirked.endpoints[1]

    cover_cluster = ep.window_covering
    tuya_cluster = ep.tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as req_mock:
        await cover_cluster.command(WindowCovering.ServerCommandDefs.down_close.id)
        await wait_for_zigpy_tasks()

        req_mock.assert_called_once()
        call_data = req_mock.call_args[1]["data"]
        # The payload contains DP 1 with value 2 (Close)
        assert b"\x01" in call_data  # DP ID 1
        assert call_data[-1:] == b"\x02"  # Value = Close (2)


async def test_zemismart_zm16b_stop_command(zigpy_device_from_v2_quirk):
    """Test that the stop command sends the correct DP value."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    ep = quirked.endpoints[1]

    cover_cluster = ep.window_covering
    tuya_cluster = ep.tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as req_mock:
        await cover_cluster.command(WindowCovering.ServerCommandDefs.stop.id)
        await wait_for_zigpy_tasks()

        req_mock.assert_called_once()
        call_data = req_mock.call_args[1]["data"]
        # The payload contains DP 1 with value 1 (Stop)
        assert b"\x01" in call_data  # DP ID 1
        assert call_data[-1:] == b"\x01"  # Value = Stop (1)


async def test_zemismart_zm16b_go_to_lift_percentage(zigpy_device_from_v2_quirk):
    """Test that go_to_lift_percentage sends correct inverted position."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    ep = quirked.endpoints[1]

    cover_cluster = ep.window_covering
    tuya_cluster = ep.tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as req_mock:
        # Send ZCL go_to_lift_percentage with 25% (25% closed = 75% open)
        await cover_cluster.command(
            WindowCovering.ServerCommandDefs.go_to_lift_percentage.id, 25
        )
        await wait_for_zigpy_tasks()

        # Should send inverted value (100 - 25 = 75) to device
        # Multiple calls expected (DP 8 and DP 9 both mapped)
        assert req_mock.call_count >= 1
        # Check that at least one call has the correct position value
        found_correct_position = False
        for call in req_mock.call_args_list:
            call_data = call[1]["data"]
            # DP 9 (position control) with value 75
            if b"\x09" in call_data and b"\x00\x00\x00\x4b" in call_data:
                found_correct_position = True
        assert found_correct_position, "Expected DP 9 with value 75 in sent data"

        # with keyword arguments, as ZHA sends a command with parameters
        positional_calls = req_mock.call_args_list
        req_mock.reset_mock()
        await cover_cluster.command(
            WindowCovering.ServerCommandDefs.go_to_lift_percentage.id,
            percentage_lift_value=25,
        )
        await wait_for_zigpy_tasks()

        # the same frames, apart from the ZCL and Tuya sequence numbers
        assert [c[1]["data"][5:] for c in req_mock.call_args_list] == [
            c[1]["data"][5:] for c in positional_calls
        ]


async def test_zemismart_zm16b_battery_report(zigpy_device_from_v2_quirk):
    """Test that battery DP reports update the battery percentage."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_3mzb0sdz", "TS0601")
    ep = quirked.endpoints[1]

    tuya_cluster = ep.tuya_manufacturer

    # Simulate device reporting battery 85% via DP 13
    tuya_cluster.handle_get_data(
        TuyaCommand(
            status=0,
            tsn=3,
            datapoints=[TuyaDatapointData(13, TuyaData(85))],
        )
    )

    # Battery percentage should be scaled by 2 (default tuya_battery scale)
    power_cluster = ep.power
    assert power_cluster.get("battery_percentage_remaining") == 170


async def test_ts130f_go_to_lift_percentage(zigpy_device_from_quirk):
    """Test the TS130F cover inverts the lift percentage it sends."""

    device = zigpy_device_from_quirk(TuyaTS130FTI)
    cover_cluster = device.endpoints[1].window_covering

    with mock.patch.object(
        cover_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as request:
        await cover_cluster.go_to_lift_percentage(30)
        assert request.call_count == 1
        assert (
            request.call_args.kwargs["command_id"]
            == WindowCovering.ServerCommandDefs.go_to_lift_percentage.id
        )
        assert request.call_args.kwargs["data"][-1] == 70
        assert request.call_args.kwargs["expect_reply"] is True

        # with keyword arguments, as ZHA sends a command with parameters
        request.reset_mock()
        await cover_cluster.go_to_lift_percentage(
            percentage_lift_value=20, expect_reply=False
        )
        assert request.call_count == 1
        assert request.call_args.kwargs["data"][-1] == 80
        assert request.call_args.kwargs["expect_reply"] is False


async def test_tuya_legacy_cover_go_to_lift_percentage(zigpy_device_from_quirk):
    """Test the legacy Tuya cover sends the same position with keyword arguments."""

    device = zigpy_device_from_quirk(TuyaMoesCover0601)
    cover_cluster = device.endpoints[1].window_covering
    tuya_cluster = device.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as request:
        await cover_cluster.go_to_lift_percentage(30)
        await wait_for_zigpy_tasks()
        assert request.call_count == 1
        positional_data = request.call_args.kwargs["data"]

        request.reset_mock()
        await cover_cluster.go_to_lift_percentage(percentage_lift_value=30)
        await wait_for_zigpy_tasks()
        assert request.call_count == 1
        # the same frame, apart from the ZCL sequence number
        assert request.call_args.kwargs["data"][2:] == positional_data[2:]
        assert request.call_args.kwargs["data"][-1] == 70


@pytest.fixture
def zc301(zigpy_device_from_v2_quirk):
    """Return the ZC301 motor endpoint."""
    return zigpy_device_from_v2_quirk("_TZ3210_hs01bacp", "TS030F").endpoints[1]


@pytest.mark.parametrize(
    ("command", "params", "payload"),
    [
        (WindowCovering.ServerCommandDefs.up_open, {}, b""),
        (WindowCovering.ServerCommandDefs.down_close, {}, b""),
        (WindowCovering.ServerCommandDefs.stop, {}, b""),
        (
            WindowCovering.ServerCommandDefs.go_to_lift_percentage,
            {"percentage_lift_value": 25},
            bytes([25]),
        ),
    ],
)
async def test_zc301_cover_command(zc301, command, params, payload):
    """Send one standard cover command, preserving the requested percentage."""
    with mock.patch.object(
        zc301, "request", return_value=foundation.Status.SUCCESS
    ) as request:
        await zc301.window_covering.command(command.id, expect_reply=False, **params)
        await wait_for_zigpy_tasks()

    request.assert_awaited_once()
    frame = request.call_args.kwargs
    assert frame["cluster"] == WindowCovering.cluster_id
    assert frame["expect_reply"] is False
    header, data = foundation.ZCLHeader.deserialize(frame["data"])
    assert header.frame_control.is_cluster
    assert header.command_id == command.id
    assert data == payload


@pytest.mark.parametrize(
    ("mode", "value"),
    [
        (MoesMotorCalibration.Enter, 0),
        (MoesMotorCalibration.Up_Start, 1),
        (MoesMotorCalibration.Down_Start, 2),
    ],
)
async def test_zc301_calibration_write(zc301, mode, value):
    """Verify the enum8 writes for entering calibration and starting each direction."""
    response = [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]
    with mock.patch.object(zc301, "request", return_value=response) as request:
        await zc301.window_covering.write_attributes({"motor_calibration": mode})
        await wait_for_zigpy_tasks()

    request.assert_awaited_once()
    frame = request.call_args.kwargs
    assert frame["cluster"] == WindowCovering.cluster_id
    header, data = foundation.ZCLHeader.deserialize(frame["data"])
    assert header.frame_control.is_general
    assert header.manufacturer is None
    assert header.command_id == foundation.GeneralCommand.Write_Attributes
    # Attribute 0xF002 (little endian), enum8, calibration step.
    assert data == bytes([0x02, 0xF0, 0x30, value])


async def test_zc301_calibration_completion(zc301):
    """Replay the motor's completion and travel time reports after the second Stop."""
    cover = zc301.window_covering
    cluster = zc301.tuya_manufacturer
    with (
        mock.patch.object(zc301, "request") as request,
        mock.patch.object(cluster, "send_default_rsp"),
    ):
        cover.handle_message(*cover.deserialize(bytes.fromhex("18 c4 0a 02 f0 30 03")))
        frame = bytes.fromhex("09 c6 05 01 81 0a 02 00 04 00 00 2b 5c")
        cluster.handle_cluster_request(*cluster.deserialize(frame))
        await wait_for_zigpy_tasks()

    assert cover.get("motor_calibration") == MoesMotorCalibration.Completed
    assert cluster.get("time_total") == 11100
    request.assert_not_awaited()


def test_zc301_data_report(zc301):
    """Route captured 0x05 work state and position reports through the Tuya handler."""
    cluster = zc301.tuya_manufacturer
    with mock.patch.object(cluster, "send_default_rsp") as reply:
        for frame in (
            "09 79 05 02 4b 07 04 00 01 01",
            "09 7c 05 02 4d 03 02 00 04 00 00 00 64",
        ):
            header, args = cluster.deserialize(bytes.fromhex(frame))
            cluster.handle_cluster_request(header, args)
            reply.assert_called_once_with(header, status=foundation.Status.SUCCESS)
            reply.reset_mock()

    assert cluster.get("work_state") == MoesWorkState.Opening
    assert zc301.window_covering.get("current_position_lift_percentage") == 100
