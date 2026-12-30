"""Tests for the SONOFF TRV-ZBL Climate mode mapping."""

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest
import zha.application.platforms.climate as zha_climate
from zha.application.platforms.climate import HVACMode

from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import (
    SonoffSystemMode,
    SonoffThermostat,
    SonoffTRVZBLClimate,
)

THERMOSTAT = SonoffThermostat.AttributeDefs


class _CachedThermostat:
    """Provide the attribute cache interface used by ZHA's Climate entity."""

    def __init__(self, system_mode):
        self.attributes = {THERMOSTAT.system_mode.name: system_mode}

    def get(self, attribute_name, default=None):
        return self.attributes.get(attribute_name, default)


def _climate_entity(system_mode):
    """Create a Climate entity with only the state used by these tests."""
    entity = object.__new__(SonoffTRVZBLClimate)
    entity._cluster = _CachedThermostat(system_mode)
    entity._preset = "none"
    entity.debug = mock.Mock()
    entity.warning = mock.Mock()
    entity.maybe_emit_state_changed_event = mock.Mock()
    return entity


@pytest.mark.parametrize(
    ("system_mode", "hvac_mode"),
    [
        (SonoffSystemMode.Off, HVACMode.OFF),
        (SonoffSystemMode.Auto, HVACMode.AUTO),
        (SonoffSystemMode.Manual, HVACMode.HEAT),
    ],
)
def test_system_mode_maps_to_hvac_mode(system_mode, hvac_mode):
    """Map each supported ZCL mode to its intended HA mode and diagnostic text."""
    entity = _climate_entity(system_mode)

    assert entity.hvac_mode == hvac_mode
    assert entity.system_mode_string == f"[{system_mode}]/{hvac_mode.value}"


@pytest.mark.parametrize("system_mode", [None, 2, 255])
def test_unknown_system_mode_has_no_hvac_mode(system_mode):
    """Leave unknown values unmapped rather than advertising a false mode."""
    entity = _climate_entity(system_mode)

    assert entity.hvac_mode is None
    assert entity.system_mode_string is None


def test_supported_hvac_modes_are_heating_only():
    """Expose exactly Off, Auto, and Heat for the TRV-ZBL."""
    entity = _climate_entity(SonoffSystemMode.Auto)

    assert entity.hvac_modes == [HVACMode.OFF, HVACMode.AUTO, HVACMode.HEAT]


@pytest.mark.parametrize(
    ("hvac_mode", "system_mode"),
    [
        (HVACMode.OFF, SonoffSystemMode.Off),
        (HVACMode.AUTO, SonoffSystemMode.Auto),
        (HVACMode.HEAT, SonoffSystemMode.Manual),
    ],
)
async def test_hvac_mode_writes_matching_zcl_system_mode(
    monkeypatch, hvac_mode, system_mode
):
    """Write the exact standard ZCL values for the three device modes."""
    entity = _climate_entity(SonoffSystemMode.Auto)
    write = mock.AsyncMock()
    monkeypatch.setattr(trvzbl, "write_attributes_safe", write)

    await entity.async_set_hvac_mode(hvac_mode)

    write.assert_awaited_once_with(
        entity._cluster, {THERMOSTAT.system_mode.name: system_mode}
    )
    entity.maybe_emit_state_changed_event.assert_called_once_with()


async def test_unsupported_hvac_mode_does_not_write(monkeypatch):
    """Reject cooling modes without sending an attribute write."""
    entity = _climate_entity(SonoffSystemMode.Auto)
    write = mock.AsyncMock()
    monkeypatch.setattr(trvzbl, "write_attributes_safe", write)

    await entity.async_set_hvac_mode(HVACMode.COOL)

    write.assert_not_awaited()
    entity.warning.assert_called_once()
    entity.maybe_emit_state_changed_event.assert_not_called()


async def test_external_system_mode_update_refreshes_climate_state():
    """Keep inherited attribute-event handling and recalculate mapped state."""
    entity = _climate_entity(SonoffSystemMode.Auto)
    entity._cluster.attributes[THERMOSTAT.system_mode.name] = SonoffSystemMode.Manual
    tasks = []
    entity._device = SimpleNamespace(
        gateway=SimpleNamespace(
            async_create_task=lambda coroutine: tasks.append(
                asyncio.create_task(coroutine)
            )
        )
    )
    event = SimpleNamespace(
        attribute_name=THERMOSTAT.system_mode.name,
        value=SonoffSystemMode.Manual,
    )

    entity.handle_attribute_updated(event)
    await asyncio.gather(*tasks)

    assert entity.hvac_mode == HVACMode.HEAT
    entity.maybe_emit_state_changed_event.assert_called_once_with()


async def test_setting_temperature_in_auto_does_not_write(monkeypatch):
    """Do not write a setpoint or change mode for an Auto temperature request."""
    entity = _climate_entity(SonoffSystemMode.Auto)
    write = mock.AsyncMock()
    monkeypatch.setattr(zha_climate, "write_attributes_safe", write)

    await entity.async_set_temperature(temperature=22.0)

    write.assert_not_awaited()


async def test_setting_temperature_in_manual_writes_heating_setpoint(monkeypatch):
    """Preserve the standard heating setpoint write path in Manual mode."""
    entity = _climate_entity(SonoffSystemMode.Manual)
    write = mock.AsyncMock()
    monkeypatch.setattr(zha_climate, "write_attributes_safe", write)

    await entity.async_set_temperature(temperature=21.5)

    write.assert_awaited_once_with(
        entity._cluster,
        {THERMOSTAT.occupied_heating_setpoint.name: 2150},
    )
