"""Tests for the Aqara Wall Outlet H2 EU."""

from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import AnalogInput, DeviceTemperature, OnOff
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.smartenergy import Metering

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.xiaomi import AQARA
from zhaquirks.xiaomi.aqara.outlet_h2_eu import AqaraH2OutletDiagnostics

zhaquirks.setup()

CLUSTERS = {
    1: dict.fromkeys(
        [0, 3, 4, 5, 6, 0x0012, 0x0402, 0x0702, 0x0B04, 0xFCC0], ClusterType.Server
    ),
    2: {OnOff.cluster_id: ClusterType.Server},
    21: {AnalogInput.cluster_id: ClusterType.Server},
}


@pytest.fixture(name="outlet")
def outlet_fixture(zigpy_device_from_v2_quirk):
    """Return the quirked outlet."""
    return zigpy_device_from_v2_quirk(AQARA, "lumi.plug.aeu001", cluster_ids=CLUSTERS)


def test_heartbeat(outlet) -> None:
    """Test the values from the heartbeat."""
    ep = outlet.endpoints[1]
    cluster = ep.opple_cluster

    # 31 °C, 3 power-ups, 0.663 kWh, 231.6 V, 76 mA, 17.3 W
    cluster.handle_message(
        *cluster.deserialize(
            bytes.fromhex(
                "1c5f11010a f70041 1f 03281f 05210300"
                "9539 5eba293f 9639 00c01045 9739 00009842 9839 66668a41"
            )
        )
    )

    measurement = ElectricalMeasurement.AttributeDefs
    assert (
        ep.device_temperature.get(
            DeviceTemperature.AttributeDefs.current_temperature.id
        )
        == 3100
    )
    assert (
        ep.aqara_h2_outlet_diagnostics.get(
            AqaraH2OutletDiagnostics.AttributeDefs.power_outage_count.id
        )
        == 2
    )
    assert (
        ep.smartenergy_metering.get(Metering.AttributeDefs.current_summ_delivered.id)
        == 663
    )
    assert ep.electrical_measurement.get(measurement.rms_voltage.id) == pytest.approx(
        231.6
    )
    assert ep.electrical_measurement.get(measurement.rms_current.id) == 76
    assert ep.electrical_measurement.get(measurement.active_power.id) == 173


async def test_charging_limit() -> None:
    """Test the charging limit is written as a float and shown without noise."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "aqara-lumi-plug-aeu001-0x00000021.json", DEVICE_REGISTRY
        )
        entity = next(
            entity
            for (_, unique_id), entity in device.platform_entities.items()
            if unique_id.endswith("-1-charging_limit")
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
    _, payload = foundation.ZCLHeader.deserialize(
        endpoint.request.mock_calls[0].kwargs["data"]
    )
    assert payload == bytes.fromhex("0602 39 3333b33f")
