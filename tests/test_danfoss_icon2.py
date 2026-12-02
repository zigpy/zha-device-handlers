"""Tests for the Danfoss Icon2 main controller quirk."""

import asyncio
from unittest import mock

import pytest
from zigpy.zcl import AttributeUnsupportedEvent, ClusterType
from zigpy.zcl.clusters.general import Basic, Identify
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.hvac import Thermostat, UserInterface
from zigpy.zcl.clusters.measurement import RelativeHumidity, TemperatureMeasurement

from tests.common import wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.danfoss.icon2 import (
    CONTROLLER_ENDPOINT,
    SYSTEM_STATUS_WATER_MAX_AGE,
    SYSTEM_STATUS_WATER_RETRY,
    DanfossIcon2DiagnosticCluster,
    DanfossIcon2ThermostatCluster,
    DanfossOutputStatus,
    DanfossSystemStatusWater,
)

zhaquirks.setup()

ZONE_CLUSTERS = {
    Basic.cluster_id: ClusterType.Server,
    Identify.cluster_id: ClusterType.Server,
    Thermostat.cluster_id: ClusterType.Server,
    UserInterface.cluster_id: ClusterType.Server,
    TemperatureMeasurement.cluster_id: ClusterType.Server,
    RelativeHumidity.cluster_id: ClusterType.Server,
    Diagnostic.cluster_id: ClusterType.Server,
}

CONTROLLER_CLUSTERS = {
    Basic.cluster_id: ClusterType.Server,
    Identify.cluster_id: ClusterType.Server,
    Diagnostic.cluster_id: ClusterType.Server,
}


def _icon2(zigpy_device_from_v2_quirk, model="0x0210", zones=(1, 2, 3, 4, 5)):
    """Create an Icon2 controller with the given zone endpoints."""
    cluster_ids = {zone: dict(ZONE_CLUSTERS) for zone in zones}
    cluster_ids[CONTROLLER_ENDPOINT] = dict(CONTROLLER_CLUSTERS)
    return zigpy_device_from_v2_quirk("Danfoss", model, cluster_ids=cluster_ids)


def _no_reads(device):
    """Answer reads of the controller's Diagnostic cluster without a value."""
    return mock.patch.object(
        device.endpoints[CONTROLLER_ENDPOINT].diagnostic,
        "read_attributes",
        mock.AsyncMock(return_value=({}, {})),
    )


@pytest.mark.parametrize(
    "output_status, running_state",
    [
        (DanfossOutputStatus.Active, Thermostat.RunningState.Heat_State_On),
        (DanfossOutputStatus.Inactive, Thermostat.RunningState.Idle),
    ],
)
async def test_icon2_running_state_from_output_status(
    zigpy_device_from_v2_quirk, output_status, running_state
):
    """The output status is mirrored into running_state."""
    device = _icon2(zigpy_device_from_v2_quirk)
    thermostat = device.endpoints[3].thermostat

    with _no_reads(device):
        thermostat.update_attribute(
            DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id,
            output_status,
        )
        await wait_for_zigpy_tasks()

    assert thermostat.get("output_status") == output_status
    assert thermostat.get("running_state") == running_state
    # Other zones are not affected
    assert device.endpoints[2].thermostat.get("running_state") is None


async def test_icon2_running_state_kept_when_unsupported(zigpy_device_from_v2_quirk):
    """An unsupported read of running_state keeps the derived value."""
    device = _icon2(zigpy_device_from_v2_quirk)
    thermostat = device.endpoints[1].thermostat

    with _no_reads(device):
        thermostat.update_attribute(
            DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id,
            DanfossOutputStatus.Active,
        )
        await wait_for_zigpy_tasks()
    thermostat._on_attribute_unsupported(
        AttributeUnsupportedEvent(
            device_ieee=str(device.ieee),
            endpoint_id=1,
            cluster_type=ClusterType.Server,
            cluster_id=Thermostat.cluster_id,
            attribute_name="running_state",
            attribute_id=Thermostat.AttributeDefs.running_state.id,
            manufacturer_code=None,
        )
    )

    assert thermostat.get("running_state") == Thermostat.RunningState.Heat_State_On


async def test_icon2_running_state_cooling(zigpy_device_from_v2_quirk):
    """Active zones show cooling while the controller reports cool water flow."""
    device = _icon2(zigpy_device_from_v2_quirk)
    diagnostic = device.endpoints[CONTROLLER_ENDPOINT].diagnostic
    zone1 = device.endpoints[1].thermostat
    zone2 = device.endpoints[2].thermostat
    output_status = DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id
    water = DanfossIcon2DiagnosticCluster.AttributeDefs.system_status_water.id

    diagnostic.update_attribute(water, DanfossSystemStatusWater.Cool_Water_Flow)
    zone1.update_attribute(output_status, DanfossOutputStatus.Active)
    zone2.update_attribute(output_status, DanfossOutputStatus.Inactive)
    await wait_for_zigpy_tasks()
    assert zone1.get("running_state") == Thermostat.RunningState.Cool_State_On
    assert zone2.get("running_state") == Thermostat.RunningState.Idle

    # Switching to hot water updates the zones that are already active
    diagnostic.update_attribute(water, DanfossSystemStatusWater.Hot_Water_Flow)
    assert zone1.get("running_state") == Thermostat.RunningState.Heat_State_On
    assert zone2.get("running_state") == Thermostat.RunningState.Idle


def test_icon2_running_state_from_cache(zigpy_device_from_v2_quirk):
    """running_state is derived from an output status restored from the cache."""
    device = _icon2(zigpy_device_from_v2_quirk)
    thermostat = device.endpoints[1].thermostat

    assert thermostat.get("running_state") is None

    # The attribute cache restored at startup bypasses `_update_attribute`
    thermostat._attr_cache.set_value(
        DanfossIcon2ThermostatCluster.AttributeDefs.output_status,
        DanfossOutputStatus.Active,
    )

    assert thermostat.get("running_state") == Thermostat.RunningState.Heat_State_On
    assert (
        thermostat.get(Thermostat.AttributeDefs.running_state.id)
        == Thermostat.RunningState.Heat_State_On
    )


async def test_icon2_system_status_water_refresh(zigpy_device_from_v2_quirk):
    """An active zone reads the water flow when it is missing or outdated."""
    device = _icon2(zigpy_device_from_v2_quirk)
    diagnostic = device.endpoints[CONTROLLER_ENDPOINT].diagnostic
    zone1 = device.endpoints[1].thermostat
    zone2 = device.endpoints[2].thermostat
    output_status = DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id
    water = DanfossIcon2DiagnosticCluster.AttributeDefs.system_status_water

    async def read_attributes(attributes, *args, **kwargs):
        diagnostic.update_attribute(water.id, DanfossSystemStatusWater.Cool_Water_Flow)
        return {water.id: DanfossSystemStatusWater.Cool_Water_Flow}, {}

    with (
        mock.patch.object(
            diagnostic, "read_attributes", side_effect=read_attributes
        ) as read_mock,
        mock.patch("zhaquirks.danfoss.icon2.time.monotonic", return_value=1000.0),
    ):
        # An inactive zone doesn't need the water flow
        zone2.update_attribute(output_status, DanfossOutputStatus.Inactive)
        await wait_for_zigpy_tasks()
        assert read_mock.call_count == 0

        # Heating is assumed until the read returns, then the zone shows cooling
        zone1.update_attribute(output_status, DanfossOutputStatus.Active)
        await wait_for_zigpy_tasks()
        assert read_mock.mock_calls == [mock.call([water.name])]
        assert zone1.get("running_state") == Thermostat.RunningState.Cool_State_On

        # A fresh value isn't read again
        zone2.update_attribute(output_status, DanfossOutputStatus.Active)
        await wait_for_zigpy_tasks()
        assert read_mock.call_count == 1
        assert zone2.get("running_state") == Thermostat.RunningState.Cool_State_On

    with (
        mock.patch.object(
            diagnostic, "read_attributes", side_effect=read_attributes
        ) as read_mock,
        mock.patch(
            "zhaquirks.danfoss.icon2.time.monotonic",
            return_value=1000.0 + SYSTEM_STATUS_WATER_MAX_AGE,
        ),
    ):
        # An outdated value is read again
        zone2.update_attribute(output_status, DanfossOutputStatus.Active)
        await wait_for_zigpy_tasks()
        assert read_mock.call_count == 1


async def test_icon2_system_status_water_retry(zigpy_device_from_v2_quirk):
    """An unanswered read of the water flow is retried after a short wait."""
    device = _icon2(zigpy_device_from_v2_quirk)
    diagnostic = device.endpoints[CONTROLLER_ENDPOINT].diagnostic
    zone = device.endpoints[1].thermostat
    output_status = DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id

    async def activate(now: float) -> None:
        zone.update_attribute(output_status, DanfossOutputStatus.Inactive)
        with mock.patch("zhaquirks.danfoss.icon2.time.monotonic", return_value=now):
            zone.update_attribute(output_status, DanfossOutputStatus.Active)
            await wait_for_zigpy_tasks()

    with mock.patch.object(
        diagnostic, "read_attributes", side_effect=asyncio.TimeoutError
    ) as read_mock:
        await activate(1000.0)
        assert read_mock.call_count == 1

        # Not retried right away
        await activate(1000.0 + SYSTEM_STATUS_WATER_RETRY - 1)
        assert read_mock.call_count == 1

        # But well before the max age of a value
        await activate(1000.0 + SYSTEM_STATUS_WATER_RETRY)
        assert read_mock.call_count == 2
        assert zone.get("running_state") == Thermostat.RunningState.Heat_State_On


async def test_icon2_without_controller_endpoint(zigpy_device_from_v2_quirk):
    """Zones fall back to heating when the controller endpoint is missing."""
    device = zigpy_device_from_v2_quirk(
        "Danfoss", "0x0210", cluster_ids={1: dict(ZONE_CLUSTERS)}
    )
    thermostat = device.endpoints[1].thermostat

    thermostat.update_attribute(
        DanfossIcon2ThermostatCluster.AttributeDefs.output_status,
        DanfossOutputStatus.Active,
    )
    await wait_for_zigpy_tasks()

    assert thermostat.get("running_state") == Thermostat.RunningState.Heat_State_On


async def test_icon2_other_attribute_unsupported(zigpy_device_from_v2_quirk):
    """Other unsupported attributes are still marked unsupported."""
    device = _icon2(zigpy_device_from_v2_quirk)
    diagnostic = device.endpoints[CONTROLLER_ENDPOINT].diagnostic
    thermostat = device.endpoints[1].thermostat
    water = DanfossIcon2DiagnosticCluster.AttributeDefs.system_status_water
    floor_mode = DanfossIcon2ThermostatCluster.AttributeDefs.room_floor_sensor_mode

    diagnostic.update_attribute(water, DanfossSystemStatusWater.Hot_Water_Flow)
    thermostat._on_attribute_unsupported(
        AttributeUnsupportedEvent(
            device_ieee=str(device.ieee),
            endpoint_id=1,
            cluster_type=ClusterType.Server,
            cluster_id=Thermostat.cluster_id,
            attribute_name=floor_mode.name,
            attribute_id=floor_mode.id,
            manufacturer_code=floor_mode.manufacturer_code,
        )
    )

    assert thermostat.is_attribute_unsupported(floor_mode)
