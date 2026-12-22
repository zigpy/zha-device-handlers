"""Tests for the Aqara LED Bulb T2."""

from unittest import mock

from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import DeviceTemperature

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.xiaomi import AQARA
from zhaquirks.xiaomi.aqara.light_t2 import AqaraT2Diagnostics

zhaquirks.setup()

DIAGNOSTICS = "aqara-lumi-light-agl004-0x0000001f.json"

# Manufacturer specific report of attribute 0x00F7, 57 °C and 15 power-ups
HEARTBEAT = bytes.fromhex(
    "1c5f11010af700413b03283905210f0008211e0109210001"
    "0a2100000b20000c200a9a20006420016520be6621e3006a"
    "23d0072823692000712003a0200173231a5f4c5e"
)


def test_heartbeat(zigpy_device_from_v2_quirk) -> None:
    """Test device temperature and power outage count from the heartbeat."""
    device = zigpy_device_from_v2_quirk(AQARA, "lumi.light.agl004")
    endpoint = device.endpoints[1]
    cluster = endpoint.opple_cluster

    cluster.handle_message(*cluster.deserialize(HEARTBEAT))

    assert (
        endpoint.device_temperature.get(
            DeviceTemperature.AttributeDefs.current_temperature.id
        )
        == 5700
    )
    assert (
        endpoint.aqara_t2_diagnostics.get(
            AqaraT2Diagnostics.AttributeDefs.power_outage_count.id
        )
        == 14
    )


async def test_transition_curve() -> None:
    """Test the transition curve is written as a float and shown without noise."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, DIAGNOSTICS, DEVICE_REGISTRY
        )
        entity = next(
            entity
            for (_, entity_id), entity in device.platform_entities.items()
            if entity_id.endswith("-1-transition_curve")
        )

        endpoint = device.device.endpoints[1]
        endpoint.request = mock.AsyncMock(
            return_value=[
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
            ]
        )
        await entity.async_set_native_value(1.4)
        assert entity.native_value == 1.4

    assert endpoint.request.await_count == 1
    header, payload = foundation.ZCLHeader.deserialize(
        endpoint.request.mock_calls[0].kwargs["data"]
    )
    assert header.command_id == foundation.GeneralCommand.Write_Attributes
    assert header.manufacturer == 0x115F
    assert payload == bytes.fromhex("2805 39 3333b33f")
