"""Tests for the Danfoss Icon main controller."""

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl.clusters.hvac import Thermostat

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.danfoss.icon import (
    DanfossIconDiagnosticsCluster,
    DanfossIconThermostatCluster,
    DanfossOutputStatus,
    DanfossRoomStatusCode,
)

zhaquirks.setup()

DIAGNOSTICS = "danfoss-0x0200-0x00000214.json"
IEEE = "ab:cd:ef:12:34:56:78:90"
ROOMS = range(1, 14)


async def _join(gateway):
    """Join the controller from its diagnostics."""
    return await join_device_from_diagnostics(gateway, DIAGNOSTICS, DEVICE_REGISTRY)


async def test_clusters_and_entities():
    """Every room and the controller use the custom clusters and get entities."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        endpoints = device.device.endpoints

        for room in ROOMS:
            assert isinstance(endpoints[room].thermostat, DanfossIconThermostatCluster)
            for platform, suffix in (
                (Platform.SENSOR, "battery_percentage_remaining"),
                (Platform.BINARY_SENSOR, "danfoss_output_status"),
                (Platform.SENSOR, "danfoss_room_status_code"),
                (Platform.SENSOR, "danfoss_room_floor_sensor_mode"),
                (Platform.NUMBER, "danfoss_floor_min_setpoint"),
                (Platform.NUMBER, "danfoss_floor_max_setpoint"),
            ):
                assert device.get_platform_entity(
                    platform, unique_id=f"{IEEE}-{room}-{suffix}"
                )

        assert isinstance(endpoints[232].diagnostic, DanfossIconDiagnosticsCluster)
        # Rooms that aren't configured don't get entities
        assert not any(
            key[1].startswith((f"{IEEE}-14-", f"{IEEE}-15-"))
            for key in device.platform_entities
        )


async def test_values_from_device():
    """Values from a real controller are shown correctly."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)

        battery = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{IEEE}-1-battery_percentage_remaining"
        )
        assert battery.native_value == 89

        status = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{IEEE}-13-danfoss_room_status_code"
        )
        assert status.native_value == "Rt_touch_error"


@pytest.mark.parametrize("code", list(DanfossRoomStatusCode))
async def test_room_status_is_an_option(code):
    """Home Assistant rejects enum sensor values that aren't an option."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)
        entity = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{IEEE}-1-danfoss_room_status_code"
        )
        device.device.endpoints[1].thermostat.update_attribute(0x4100, int(code))
        assert entity.native_value == code.name
        assert entity.native_value in entity.options


async def test_floor_limits():
    """The limits cover the device's values and write hundredths of a degree."""
    async with zha_gateway() as gateway:
        device = await _join(gateway)

        for room in ROOMS:
            for suffix in ("danfoss_floor_min_setpoint", "danfoss_floor_max_setpoint"):
                entity = device.get_platform_entity(
                    Platform.NUMBER, unique_id=f"{IEEE}-{room}-{suffix}"
                )
                assert (
                    entity.native_min_value
                    <= entity.native_value
                    <= entity.native_max_value
                )

        thermostat = device.device.endpoints[1].thermostat
        written = {}

        async def write_attributes(attributes, *args, **kwargs):
            written.update(attributes)
            return [[]]

        thermostat.write_attributes = write_attributes
        entity = device.get_platform_entity(
            Platform.NUMBER, unique_id=f"{IEEE}-1-danfoss_floor_min_setpoint"
        )
        await entity.async_set_native_value(15.5)
        assert written == {"danfoss_floor_min_setpoint": 1550}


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
        thermostat.update_attribute(0x4110, output)

        assert thermostat.get("running_state") == running_state

        climate = next(
            entity
            for entity in device.platform_entities.values()
            if entity.PLATFORM == Platform.CLIMATE and entity.endpoint.id == 1
        )
        assert climate.hvac_action == action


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
        assert [0x4110] in read
        assert not any(0x0029 in attributes for attributes in read)
