"""Tests for Linxura quirks."""

from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import AttributeUpdatedEvent, ClusterType
from zigpy.zcl.clusters.general import Basic, PowerConfiguration
from zigpy.zcl.clusters.security import IasZone

import zhaquirks
import zhaquirks.linxura
from zhaquirks.linxura.button import LinxuraButton

zhaquirks.setup()


async def test_button_ias(zigpy_device_from_quirk):
    """Test Linxura button remotes."""

    device = zigpy_device_from_quirk(zhaquirks.linxura.button.LinxuraButton)
    ias_zone_status_attr_id = IasZone.AttributeDefs.zone_status.id
    cluster = device.endpoints[1].ias_zone

    attribute_event_listener = mock.Mock()
    cluster.on_event(AttributeUpdatedEvent.event_type, attribute_event_listener)
    zha_listener = mock.MagicMock()
    cluster.add_listener(zha_listener)

    for i in range(0, 24):
        # button press
        cluster.update_attribute(ias_zone_status_attr_id, i)

        # update_attribute on the IasZone cluster is always called
        event = attribute_event_listener.mock_calls[-1].args[0]
        assert event.attribute_id == ias_zone_status_attr_id
        assert event.value == i

    # we get 24 attribute updates
    assert len(attribute_event_listener.mock_calls) == 24
    # we get 20 events, 4 are discarded as invalid (0, 6, 12, 18)
    assert zha_listener.zha_send_event.call_count == 20


@pytest.mark.parametrize(
    "message, button, press_type",
    [
        (
            b"\x18\n\n\x02\x00\x19\x01\x00\xfe\xff0\x01",
            "button_1",
            "remote_button_short_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x03\x00\xfe\xff0\x01",
            "button_1",
            "remote_button_double_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x05\x00\xfe\xff0\x01",
            "button_1",
            "remote_button_long_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x07\x00\xfe\xff0\x01",
            "button_2",
            "remote_button_short_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x09\x00\xfe\xff0\x01",
            "button_2",
            "remote_button_double_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x0b\x00\xfe\xff0\x01",
            "button_2",
            "remote_button_long_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x0d\x00\xfe\xff0\x01",
            "button_3",
            "remote_button_short_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x0f\x00\xfe\xff0\x01",
            "button_3",
            "remote_button_double_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x11\x00\xfe\xff0\x01",
            "button_3",
            "remote_button_long_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x13\x00\xfe\xff0\x01",
            "button_4",
            "remote_button_short_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x15\x00\xfe\xff0\x01",
            "button_4",
            "remote_button_double_press",
        ),
        (
            b"\x18\n\n\x02\x00\x19\x17\x00\xfe\xff0\x01",
            "button_4",
            "remote_button_long_press",
        ),
    ],
)
async def test_button_triggers(zigpy_device_from_quirk, message, button, press_type):
    """Test ZHA_SEND_EVENT case."""
    device = zigpy_device_from_quirk(zhaquirks.linxura.button.LinxuraButton)
    cluster = device.endpoints[1].ias_zone
    listener = mock.MagicMock()
    cluster.add_listener(listener)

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
    assert listener.zha_send_event.call_args == mock.call(
        f"{button}_{press_type}",
        {
            "button": button,
            "press_type": press_type,
        },
    )


@pytest.fixture(params=["Smart Controller", "Aura Smart Button"])
def linxura_device(request, zigpy_device_from_quirk, zigpy_device_from_v2_quirk):
    """Resolve both Linxura models through the device registry."""
    if request.param == "Smart Controller":
        raw = zigpy_device_from_quirk(LinxuraButton, apply_quirk=False)
        return DEVICE_REGISTRY.resolve(raw), 4

    device = zigpy_device_from_v2_quirk(
        "Linxura",
        "Aura Smart Button",
        cluster_ids={
            1: {
                Basic.cluster_id: ClusterType.Server,
                PowerConfiguration.cluster_id: ClusterType.Server,
                IasZone.cluster_id: ClusterType.Server,
            }
        },
    )
    return device, 12


@pytest.mark.parametrize(
    "press_code, press_type",
    [
        (1, "remote_button_short_press"),
        (2, "remote_button_double_press"),
        (3, "remote_button_double_press"),
        (4, "remote_button_long_press"),
        (5, "remote_button_long_press"),
    ],
)
async def test_linxura_reports_and_triggers(linxura_device, press_code, press_type):
    """Decode every valid code and repeated reports into exactly one event each."""
    device, button_count = linxura_device
    cluster = device.endpoints[1].ias_zone
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    for button in range(1, button_count + 1):
        # Attribute report format from the original Linxura packet fixtures.
        value = (button - 1) * 6 + press_code
        for sequence in range(2):
            message = bytes([0x18, sequence, 0x0A, 0x02, 0x00, 0x19]) + value.to_bytes(
                2, "little"
            )
            listener.reset_mock()
            device.packet_received(
                t.ZigbeePacket(
                    profile_id=zha.PROFILE_ID,
                    cluster_id=IasZone.cluster_id,
                    src_ep=1,
                    dst_ep=1,
                    data=t.SerializableBytes(message),
                )
            )
            command = f"button_{button}_{press_type}"
            listener.zha_send_event.assert_called_once_with(
                command, {"button": f"button_{button}", "press_type": press_type}
            )
            assert device.device_automation_triggers[
                (press_type, f"button_{button}")
            ] == {
                "command": command,
                "cluster_id": IasZone.cluster_id,
            }


async def test_linxura_invalid_codes(linxura_device):
    """Discard separator codes and codes outside each model's button range."""
    device, button_count = linxura_device
    cluster = device.endpoints[1].ias_zone
    listener = mock.MagicMock()
    cluster.add_listener(listener)
    for value in [
        -1,
        *range(0, button_count * 6, 6),
        *range(button_count * 6, 73),
        65535,
    ]:
        cluster.update_attribute(IasZone.AttributeDefs.zone_status.id, value)
    cluster.update_attribute(IasZone.AttributeDefs.zone_type.id, 1)
    listener.zha_send_event.assert_not_called()
