"""Tests for the Danfoss Icon main controller."""

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.clusters.measurement import TemperatureMeasurement

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.danfoss.icon import (
    MAIN_CONTROLLER_ENDPOINT,
    DanfossFloorSensorMode,
    DanfossIconDiagnosticsCluster,
    DanfossIconThermostatCluster,
    DanfossOutputStatus,
    DanfossSystemStatusWater,
    _room_count,
)

zhaquirks.setup()

DIAGNOSTICS = "danfoss-0x0200-0x00000214.json"
IEEE = "ab:cd:ef:12:34:56:78:90"
INVALID_TEMPERATURE = -0x8000
OUTPUT_STATUS = DanfossIconThermostatCluster.AttributeDefs.danfoss_output_status.id
SYSTEM_MODE = Thermostat.AttributeDefs.system_mode.id
MEASURED_VALUE = TemperatureMeasurement.AttributeDefs.measured_value.id
FLOOR_SENSOR_MODE = (
    DanfossIconThermostatCluster.AttributeDefs.danfoss_room_floor_sensor_mode.id
)
WATER_STATUS = (
    DanfossIconDiagnosticsCluster.AttributeDefs.danfoss_system_status_water.id
)


async def _join(gateway):
    """Join the controller from its diagnostics."""
    return await join_device_from_diagnostics(gateway, DIAGNOSTICS, DEVICE_REGISTRY)


def _climate(device, endpoint_id=1):
    """Return the climate entity of a room."""
    return next(
        entity
        for entity in device.platform_entities.values()
        if entity.PLATFORM == Platform.CLIMATE and entity.endpoint.id == endpoint_id
    )


@pytest.mark.parametrize(
    ("output", "running_state", "action"),
    [
        (
            DanfossOutputStatus.Active,
            Thermostat.RunningState.Heat_State_On,
            "heating",
        ),
        (DanfossOutputStatus.Inactive, Thermostat.RunningState.Idle, "idle"),
    ],
)
async def test_running_state(output, running_state, action):
    """The output status drives running_state and the HVAC action."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        thermostat.update_attribute(OUTPUT_STATUS, output)

        assert thermostat.get("running_state") == running_state
        assert _climate(device).hvac_action == action


async def test_running_state_read():
    """Reading running_state reads the output status from the device."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        thermostat.read_attributes_raw.reset_mock()

        success, failure = await thermostat.read_attributes(
            ["running_state", "local_temperature"]
        )

        assert success["running_state"] == Thermostat.RunningState.Idle
        assert success["local_temperature"] == 2066
        assert not failure
        read = [c.args[0] for c in thermostat.read_attributes_raw.call_args_list]
        assert [OUTPUT_STATUS] in read
        running_state = Thermostat.AttributeDefs.running_state.id
        assert not any(running_state in attributes for attributes in read)


async def test_running_state_read_timeout():
    """A room that doesn't answer fails only running_state."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        real_read = thermostat.read_attributes_raw

        async def read_attributes_raw(attributes, *args, **kwargs):
            if OUTPUT_STATUS in attributes:
                raise TimeoutError
            return await real_read(attributes, *args, **kwargs)

        thermostat.read_attributes_raw = read_attributes_raw
        success, failure = await thermostat.read_attributes(
            ["running_state", "local_temperature"]
        )

        assert success == {"local_temperature": 2066}
        assert "running_state" in failure


async def test_invalid_temperature_report():
    """A report of 0x8000 clears the room temperature instead of -327.68.

    Room 2 regulates the room air, so the climate entity shows it too.
    """
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[2].thermostat
        climate = _climate(device, 2)
        room_temperature = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{IEEE}-2-local_temperature"
        )

        def temperatures():
            """Return the climate and room temperature sensor values."""
            return climate.current_temperature, room_temperature.native_value

        assert temperatures() == (19.01, 19.01)

        thermostat.update_attribute(
            Thermostat.AttributeDefs.local_temperature.id, INVALID_TEMPERATURE
        )

        assert thermostat.get("local_temperature") is None
        assert temperatures() == (None, None)

        thermostat.update_attribute(Thermostat.AttributeDefs.local_temperature.id, 2100)
        assert temperatures() == (21.0, 21.0)


async def test_invalid_temperature_in_cache():
    """A cached 0x8000 from before a restart is not read as a temperature."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        super(type(thermostat), thermostat)._update_attribute(
            Thermostat.AttributeDefs.local_temperature.id, INVALID_TEMPERATURE
        )

        success, failure = await thermostat.read_attributes(
            ["local_temperature"], allow_cache=True, only_cache=True
        )

        assert "local_temperature" not in success
        assert "local_temperature" in failure
        assert thermostat.get("local_temperature") is None


async def test_room_count(caplog):
    """The controller gets entities only for the rooms it has."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)

        assert _room_count(device.device) == 13
        assert device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{IEEE}-13-local_temperature"
        )
        assert "does not have an endpoint" not in caplog.text


async def test_running_state_from_cache():
    """At startup, running_state comes from the cached output status."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        thermostat.update_attribute(OUTPUT_STATUS, DanfossOutputStatus.Active)
        thermostat.read_attributes_raw.reset_mock()

        success, failure = await thermostat.read_attributes(
            ["running_state"], allow_cache=True, only_cache=True
        )

        assert success == {"running_state": Thermostat.RunningState.Heat_State_On}
        assert not failure
        thermostat.read_attributes_raw.assert_not_called()


async def test_unknown_output_status():
    """An output status outside the spec leaves running_state as it was."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        thermostat.update_attribute(OUTPUT_STATUS, DanfossOutputStatus.Active)

        thermostat.update_attribute(OUTPUT_STATUS, 0x05)

        assert thermostat.get("running_state") == Thermostat.RunningState.Heat_State_On


async def test_cooling_from_system_mode():
    """An active output in cool system mode is cooling."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        thermostat.update_attribute(OUTPUT_STATUS, DanfossOutputStatus.Active)
        assert _climate(device).hvac_action == "heating"

        thermostat.update_attribute(SYSTEM_MODE, Thermostat.SystemMode.Cool)

        assert thermostat.get("running_state") == Thermostat.RunningState.Cool_State_On
        assert _climate(device).hvac_action == "cooling"


@pytest.mark.parametrize(
    ("system_mode", "water", "running_state"),
    [
        (
            Thermostat.SystemMode.Auto,
            DanfossSystemStatusWater.Cool_water_flow,
            Thermostat.RunningState.Cool_State_On,
        ),
        (
            Thermostat.SystemMode.Auto,
            DanfossSystemStatusWater.Hot_water_flow,
            Thermostat.RunningState.Heat_State_On,
        ),
        (
            Thermostat.SystemMode.Heat,
            DanfossSystemStatusWater.Cool_water_flow,
            Thermostat.RunningState.Heat_State_On,
        ),
    ],
)
async def test_cooling_from_water_flow(system_mode, water, running_state):
    """Without a heat or cool system mode, the water flow decides."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        rooms = [device.device.endpoints[ep].thermostat for ep in (1, 2)]
        for thermostat in rooms:
            thermostat.update_attribute(SYSTEM_MODE, system_mode)
            thermostat.update_attribute(OUTPUT_STATUS, DanfossOutputStatus.Active)

        diagnostic = device.device.endpoints[MAIN_CONTROLLER_ENDPOINT].diagnostic
        diagnostic.update_attribute(WATER_STATUS, water)

        for thermostat in rooms:
            assert thermostat.get("running_state") == running_state


async def test_heating_without_controller(monkeypatch):
    """Without the controller's water flow, an active output is heating."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        thermostat.update_attribute(SYSTEM_MODE, Thermostat.SystemMode.Auto)
        monkeypatch.delitem(device.device.endpoints, MAIN_CONTROLLER_ENDPOINT)

        thermostat.update_attribute(OUTPUT_STATUS, DanfossOutputStatus.Active)

        assert thermostat.get("running_state") == Thermostat.RunningState.Heat_State_On


async def test_running_state_without_output_status():
    """Clearing the output status leaves running_state alone."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        thermostat = device.device.endpoints[1].thermostat
        running_state = thermostat.get("running_state")

        thermostat.update_attribute(OUTPUT_STATUS, None)

        assert thermostat.get(OUTPUT_STATUS) is None
        assert thermostat.get("running_state") == running_state


async def test_floor_limits_only_with_floor_sensor():
    """Floor min/max are only created for rooms whose floor sensor reports."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        floor_limits = {
            unique_id.split("-")[1]
            for (platform, unique_id) in device.platform_entities
            if platform == Platform.NUMBER and "danfoss_floor_m" in unique_id
        }

        # Rooms 1, 3, 4, 7, 9 and 11 have a floor sensor, the others report 0x8000
        assert floor_limits == {"1", "3", "4", "7", "9", "11"}
        floor_min = device.get_platform_entity(
            Platform.NUMBER, unique_id=f"{IEEE}-1-danfoss_floor_min_setpoint"
        )
        assert floor_min.mode == "box"
        assert floor_min.native_value == 15.0


async def test_floor_only_current_temperature():
    """In floor only mode the climate entity shows the floor temperature."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        endpoint = device.device.endpoints[1]
        climate = _climate(device)
        room_temperature = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{IEEE}-1-local_temperature"
        )

        # Room 1 is in floor only mode: floor 20.27, room air 20.66
        assert climate.current_temperature == 20.27
        assert room_temperature.native_value == 20.66

        endpoint.temperature.update_attribute(MEASURED_VALUE, 2150)
        assert climate.current_temperature == 21.5

        endpoint.temperature.update_attribute(MEASURED_VALUE, INVALID_TEMPERATURE)
        assert climate.current_temperature is None

        endpoint.thermostat.update_attribute(
            FLOOR_SENSOR_MODE, DanfossFloorSensorMode.Comfort
        )
        assert climate.current_temperature == 20.66


async def test_comfort_mode_ignores_floor_temperature():
    """Outside floor only mode, floor reports don't change the climate entity."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        climate = _climate(device, 4)

        # Room 4 has a floor sensor (20.46) but regulates the room air (20.53)
        device.device.endpoints[4].temperature.update_attribute(MEASURED_VALUE, 2500)

        assert climate.current_temperature == 20.53
