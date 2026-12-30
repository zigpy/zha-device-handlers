"""Tests for custom call sensors on the XYZROE / DIYRuZ intercom adapter."""

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl.clusters.general import OnOff

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.xyzroe.zintercom import DIYZintercomDoorLockCluster, ZintercomState

zhaquirks.setup()


@pytest.mark.parametrize(
    ("state", "ringing", "opening"),
    [
        (ZintercomState.Idle, False, False),
        (ZintercomState.Ring, True, False),
        (ZintercomState.Talk, False, False),
        (ZintercomState.Open, False, True),
        (ZintercomState.Drop, False, False),
    ],
)
async def test_call_sensors(state, ringing, opening) -> None:
    """Convert call states and apply metadata to the existing call-active sensor."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "xyzroe-diy-zintercom.json", DEVICE_REGISTRY
        )
        ieee = str(device.device.ieee)
        cluster = device.device.endpoints[1].zintercom
        ringing_sensor = device.get_platform_entity(
            Platform.BINARY_SENSOR, f"{ieee}-1-ringing"
        )
        opening_sensor = device.get_platform_entity(
            Platform.BINARY_SENSOR, f"{ieee}-1-opening_signal"
        )
        cluster.update_attribute(
            DIYZintercomDoorLockCluster.AttributeDefs.state.id, state
        )
        assert ringing_sensor.is_on is ringing
        assert opening_sensor.is_on is opening
        # The metadata filter targets the existing OnOff client binary sensor.
        assert (
            device.get_platform_entity(
                Platform.BINARY_SENSOR, f"{ieee}-1-{OnOff.cluster_id}"
            ).device_class
            == "sound"
        )
