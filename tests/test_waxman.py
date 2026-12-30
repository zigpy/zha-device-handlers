"""Tests for the WAXMAN leakSMART water sensor."""

from unittest import mock

import pytest
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl.clusters.homeautomation import ApplianceEventAlerts
from zigpy.zcl.clusters.security import IasZone

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.waxman.leaksmart import WAXMANleakSMARTv2, WAXMANleakSMARTv2NOPOLL

zhaquirks.setup()

WATER_PRESENT = 0x1281  # alert id 0x81, category danger, present
WATER_RECOVERED = 0x0281  # alert id 0x81, category danger, recovered
LOW_BATTERY_PRESENT = 0x1182  # alert id 0x82, category warning, present
LOW_BATTERY_RECOVERED = 0x0182  # alert id 0x82, category warning, recovered


def _alerts_notification(tsn: int, alerts: list[int], manufacturer: bool) -> bytes:
    """Build an Alerts Notification frame (ZCL R8 15.4.2.4.2) sent by the device."""
    if manufacturer:
        # cluster specific, manufacturer specific, server to client, no default rsp
        header = bytes([0x1D, 0x00, 0x00, tsn, 0x01])
    else:
        header = bytes([0x19, tsn, 0x01])

    # Alerts count: number of alerts in bits 0-3, structure type 0 (unstructured)
    payload = bytes([len(alerts)])
    for alert in alerts:
        payload += alert.to_bytes(3, "little")

    return header + payload


def _send(device, tsn: int, alerts: list[int], manufacturer: bool) -> None:
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=ApplianceEventAlerts.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(_alerts_notification(tsn, alerts, manufacturer)),
        )
    )


@pytest.mark.parametrize("quirk", [WAXMANleakSMARTv2, WAXMANleakSMARTv2NOPOLL])
@pytest.mark.parametrize("manufacturer", [False, True], ids=["zcl", "mfr"])
@pytest.mark.parametrize("initially_wet", [False, True], ids=["from-dry", "from-wet"])
@pytest.mark.parametrize(
    ("alerts", "wet"),
    [
        pytest.param([WATER_PRESENT], True, id="water"),
        pytest.param([WATER_RECOVERED], False, id="dry"),
        pytest.param([LOW_BATTERY_PRESENT, WATER_PRESENT], True, id="battery-water"),
        pytest.param([WATER_PRESENT, LOW_BATTERY_PRESENT], True, id="water-battery"),
        pytest.param([LOW_BATTERY_PRESENT, WATER_RECOVERED], False, id="battery-dry"),
        # Alerts that say nothing about water leave the leak state alone
        pytest.param([LOW_BATTERY_PRESENT], None, id="battery-low"),
        pytest.param([LOW_BATTERY_RECOVERED], None, id="battery-ok"),
        pytest.param([], None, id="no-alerts"),
    ],
)
async def test_leaksmart_alerts(
    zigpy_device_from_quirk, quirk, manufacturer, initially_wet, alerts, wet
):
    """Test that only water alerts change the emulated IAS zone state."""
    device = zigpy_device_from_quirk(quirk)
    listener = ClusterListener(device.endpoints[1].ias_zone)

    _send(
        device,
        1,
        [WATER_PRESENT if initially_wet else WATER_RECOVERED],
        manufacturer,
    )
    assert len(listener.cluster_commands) == 1
    assert bool(listener.cluster_commands[0][2][0]) is initially_wet
    listener.cluster_commands.clear()

    cluster = device.endpoints[1].appliance_event
    with mock.patch.object(
        cluster, "handle_cluster_request", wraps=cluster.handle_cluster_request
    ) as handler:
        _send(device, 2, alerts, manufacturer)

    # The notification was parsed and handed to the quirk, whatever it carried
    assert handler.call_count == 1

    if wet is None:
        assert listener.cluster_commands == []
    else:
        assert len(listener.cluster_commands) == 1
        assert (
            listener.cluster_commands[0][1]
            == IasZone.ClientCommandDefs.status_change_notification.id
        )
        assert bool(listener.cluster_commands[0][2][0]) is wet


@pytest.mark.parametrize("quirk", [WAXMANleakSMARTv2, WAXMANleakSMARTv2NOPOLL])
async def test_leaksmart_ignores_client_to_server_command(
    zigpy_device_from_quirk, quirk
):
    """Test that a command 0x01 sent towards the alerts server is ignored."""
    device = zigpy_device_from_quirk(quirk)
    listener = ClusterListener(device.endpoints[1].ias_zone)

    # cluster specific, client to server, no default response
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=ApplianceEventAlerts.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(bytes([0x11, 0x05, 0x01, 0x01, 0x81, 0x12, 0x00])),
        )
    )

    assert listener.cluster_commands == []
