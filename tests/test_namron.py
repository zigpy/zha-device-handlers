"""Tests for Namron quirks."""

from unittest import mock

import pytest
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zdo.types import NodeDescriptor

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.namron.panel_heater_540139x import NamronPanelHeaterThermostat
from zhaquirks.namron.remote_4512793 import NamronPrivateRemoteCluster

zhaquirks.setup()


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


@pytest.mark.parametrize(
    "model",
    [
        "5401392",
        "5401393",
        "5401394",
        "5401395",
        "5401396",
        "5401397",
        "5401398",
        "5401399",
    ],
)
async def test_panel_heater_signature(zigpy_device_from_v2_quirk, model):
    """Test that the panel heater quirk replaces the thermostat cluster."""

    device = zigpy_device_from_v2_quirk(
        "NAMRON AS",
        model,
        cluster_ids={1: {Thermostat.cluster_id: ClusterType.Server}},
    )
    assert isinstance(device.endpoints[1].thermostat, NamronPanelHeaterThermostat)


async def test_panel_heater_constant_attributes(zigpy_device_from_v2_quirk):
    """Test the setpoint limits the heater does not support itself."""
    device = zigpy_device_from_v2_quirk(
        "NAMRON AS",
        "5401395",
        cluster_ids={1: {Thermostat.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].thermostat

    success, fail = await cluster.read_attributes(
        [
            Thermostat.AttributeDefs.abs_min_heat_setpoint_limit.name,
            Thermostat.AttributeDefs.abs_max_heat_setpoint_limit.name,
        ]
    )
    assert fail == {}
    assert success == {
        Thermostat.AttributeDefs.abs_min_heat_setpoint_limit.name: 500,
        Thermostat.AttributeDefs.abs_max_heat_setpoint_limit.name: 3500,
    }


async def test_panel_heater_reads_control_sequence_from_device(
    zigpy_device_from_v2_quirk,
):
    """Test that the control sequence is read from the heater, which reports it."""
    device = zigpy_device_from_v2_quirk(
        "NAMRON AS",
        "5401395",
        cluster_ids={1: {Thermostat.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].thermostat

    with mock.patch.object(cluster, "request", mock.AsyncMock()) as request_mock:
        request_mock.return_value = (
            [
                foundation.ReadAttributeRecord(
                    Thermostat.AttributeDefs.ctrl_sequence_of_oper.id,
                    foundation.Status.SUCCESS,
                    foundation.TypeValue(
                        type=t.enum8,
                        value=Thermostat.ControlSequenceOfOperation.Heating_Only,
                    ),
                )
            ],
        )
        success, _ = await cluster.read_attributes(
            [Thermostat.AttributeDefs.ctrl_sequence_of_oper.name], allow_cache=False
        )

    assert request_mock.call_count == 1
    assert success == {
        Thermostat.AttributeDefs.ctrl_sequence_of_oper.name: (
            Thermostat.ControlSequenceOfOperation.Heating_Only
        )
    }


@pytest.mark.parametrize(
    "attr_name, attr_id, value, zcl_type",
    [
        ("display_brightness", 0x1000, 5, 0x30),
        ("display_auto_off", 0x1001, 1, 0x30),
        ("power_up_status", 0x1004, 1, 0x30),
        ("window_open_detection", 0x1009, 1, 0x30),
        ("hysteresis", 0x100A, 10, 0x20),
    ],
)
async def test_panel_heater_write_manufacturer_attributes(
    zigpy_device_from_v2_quirk, attr_name, attr_id, value, zcl_type
):
    """Test that the Sunricher settings are written with the manufacturer code."""

    device = zigpy_device_from_v2_quirk(
        "NAMRON AS",
        "5401395",
        cluster_ids={1: {Thermostat.cluster_id: ClusterType.Server}},
    )
    device.node_desc = NodeDescriptor(manufacturer_code=0x1224)
    cluster = device.endpoints[1].thermostat

    with mock.patch.object(cluster, "request", mock.AsyncMock()) as request_mock:
        request_mock.return_value = (
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
        )
        await cluster.write_attributes({attr_name: value})

    assert request_mock.call_count == 1
    assert request_mock.call_args.kwargs["manufacturer"] == 0x1224
    records = request_mock.call_args[0][3]
    assert len(records) == 1
    assert records[0].attrid == attr_id
    assert records[0].value.type == zcl_type
    assert records[0].value.value == value


async def test_panel_heater_window_open_report(zigpy_device_from_v2_quirk):
    """Test that a window open report updates the cluster cache."""

    device = zigpy_device_from_v2_quirk(
        "NAMRON AS",
        "5401395",
        cluster_ids={1: {Thermostat.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].thermostat
    listener = ClusterListener(cluster)

    cluster.update_attribute(0x100B, 1)

    assert listener.attribute_updates == [(0x100B, 1)]
    assert cluster.get("window_open") == 1
