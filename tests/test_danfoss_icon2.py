"""Tests for the Danfoss Icon2 main controller quirk."""

import asyncio
from unittest import mock

import pytest
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import Basic, Identify
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.hvac import Thermostat, UserInterface
from zigpy.zcl.clusters.measurement import RelativeHumidity, TemperatureMeasurement

from tests.common import wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.danfoss.icon2 import (
    CONTROLLER_ENDPOINT,
    REFRESH_MAX_AGE,
    REFRESH_RETRY,
    DanfossIcon2DiagnosticCluster,
    DanfossIcon2ThermostatCluster,
    DanfossOutputStatus,
    DanfossRoomStatusCode,
    DanfossSystemStatusWater,
    RefreshingCluster,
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


@pytest.mark.parametrize("model", ["0x0210", "0x0211", "0x8020", "0x8021"])
def test_icon2_models(zigpy_device_from_v2_quirk, model):
    """The quirk applies to the controllers and the room thermostat models."""
    device = _icon2(zigpy_device_from_v2_quirk, model=model)

    assert isinstance(device.endpoints[1].thermostat, DanfossIcon2ThermostatCluster)
    assert isinstance(
        device.endpoints[CONTROLLER_ENDPOINT].diagnostic,
        DanfossIcon2DiagnosticCluster,
    )


@pytest.fixture(autouse=True)
def no_reads():
    """Answer reads of unreported attributes without a value."""
    with mock.patch.object(
        RefreshingCluster, "read_attributes", mock.AsyncMock(return_value=({}, {}))
    ):
        yield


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

    thermostat.update_attribute(
        DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id,
        output_status,
    )
    await wait_for_zigpy_tasks()

    assert thermostat.get("output_status") == output_status
    assert thermostat.get("running_state") == running_state
    # Other zones are not affected
    assert device.endpoints[2].thermostat.get("running_state") is None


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
    diagnostic.update_attribute(
        DanfossIcon2DiagnosticCluster.AttributeDefs.system_status_water,
        DanfossSystemStatusWater.Hot_Water_Flow,
    )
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
            return_value=1000.0 + REFRESH_MAX_AGE,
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
        await activate(1000.0 + REFRESH_RETRY - 1)
        assert read_mock.call_count == 1

        # But well before the max age of a value
        await activate(1000.0 + REFRESH_RETRY)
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


async def test_icon2_room_status_refresh(zigpy_device_from_v2_quirk):
    """A zone reads its room status on an output status report when it's old."""
    device = _icon2(zigpy_device_from_v2_quirk)
    zone = device.endpoints[1].thermostat
    output_status = DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id
    room_status = DanfossIcon2ThermostatCluster.AttributeDefs.room_status_code

    async def read_attributes(attributes, *args, **kwargs):
        zone.update_attribute(room_status.id, DanfossRoomStatusCode.Battery_Low)
        return {room_status.id: DanfossRoomStatusCode.Battery_Low}, {}

    def report(now: float) -> None:
        with mock.patch("zhaquirks.danfoss.icon2.time.monotonic", return_value=now):
            zone.update_attribute(output_status, DanfossOutputStatus.Inactive)

    with mock.patch.object(
        zone, "read_attributes", side_effect=read_attributes
    ) as read_mock:
        # The value read on startup is fresh
        with mock.patch("zhaquirks.danfoss.icon2.time.monotonic", return_value=1000.0):
            zone.update_attribute(room_status.id, DanfossRoomStatusCode.No_Error)
        report(1000.0 + REFRESH_MAX_AGE - 1)
        await wait_for_zigpy_tasks()
        assert read_mock.call_count == 0

        # An outdated value is read again on the next report
        report(1000.0 + REFRESH_MAX_AGE)
        await wait_for_zigpy_tasks()
        assert read_mock.mock_calls == [mock.call([room_status.name])]
        assert zone.get(room_status.name) == DanfossRoomStatusCode.Battery_Low


async def test_icon2_unsupported_attribute_not_refreshed(zigpy_device_from_v2_quirk):
    """An attribute the controller doesn't support isn't read again."""
    device = _icon2(zigpy_device_from_v2_quirk)
    zone = device.endpoints[1].thermostat
    output_status = DanfossIcon2ThermostatCluster.AttributeDefs.output_status.id
    room_status = DanfossIcon2ThermostatCluster.AttributeDefs.room_status_code

    zone.add_unsupported_attribute(room_status.id)
    with mock.patch.object(zone, "read_attributes") as read_mock:
        zone.update_attribute(output_status, DanfossOutputStatus.Inactive)
        await wait_for_zigpy_tasks()

    assert read_mock.call_count == 0
