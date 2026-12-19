"""Tests for the SONOFF TRV-ZBL system-mode select."""

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest
from zha.application import EntityPlatform
from zha.application.platforms.climate import HVACMode
from zha.application.platforms.select import ZCLEnumSelectEntity
from zha.exceptions import ZHAException
from zigpy.zcl import ClusterType, foundation

from zhaquirks.builder.metadata import ZCLEnumMetadata
from zhaquirks.sonoff.trvzbl import (
    SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS,
    SONOFF_TRVZBL_QUIRK_BUILDER,
    CustomSonoffCluster,
    SonoffSystemMode,
    SonoffThermostat,
    SonoffTRVZBLClimate,
)

THERMOSTAT = SonoffThermostat.AttributeDefs


@pytest.fixture
async def trv_clusters(zigpy_device_from_v2_quirk):
    """Return the private and standard Thermostat clusters of a TRV-ZBL."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={
            1: {
                SonoffThermostat.cluster_id: ClusterType.Server,
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    private = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    thermostat = device.endpoints[1].in_clusters[SonoffThermostat.cluster_id]

    yield private, thermostat

    private.sonoff_trvzbl_cancel_tasks()


def _system_mode_select(cluster):
    """Create the ZHA Select entity bound to the Thermostat cluster."""
    select = ZCLEnumSelectEntity(
        endpoint=SimpleNamespace(id=1),
        device=SimpleNamespace(ieee="00:00:00:00:00:00:00:01"),
        cluster=cluster,
        unique_id="00:00:00:00:00:00:00:01-1",
        unique_id_suffix="system_mode",
        attribute_name=THERMOSTAT.system_mode.name,
        enum=SonoffSystemMode,
        force_create=True,
        translation_key="system_mode",
        fallback_name="System mode",
    )
    select.maybe_emit_state_changed_event = mock.Mock()
    return select


def test_system_mode_select_is_registered_for_standard_thermostat():
    """Register one Select backed by the standard system_mode attribute."""
    matches = [
        metadata
        for metadata in SONOFF_TRVZBL_QUIRK_BUILDER.entity_metadata
        if isinstance(metadata, ZCLEnumMetadata)
        and metadata.attribute_name == THERMOSTAT.system_mode.name
    ]

    assert len(matches) == 1
    metadata = matches[0]
    assert metadata.cluster_id == SonoffThermostat.cluster_id
    assert metadata.endpoint_id == 1
    assert metadata.cluster_type is ClusterType.Server
    assert metadata.entity_platform is EntityPlatform.SELECT
    assert metadata.enum is SonoffSystemMode
    assert metadata.unique_id_suffix == "system_mode"


def test_system_mode_select_has_only_supported_options(trv_clusters):
    """Expose the device's three supported modes as Select options."""
    _, thermostat = trv_clusters
    select = _system_mode_select(thermostat)

    assert select.options == ["Off", "Auto", "Manual"]


@pytest.mark.parametrize(
    ("option", "expected_value"),
    [
        ("Off", SonoffSystemMode.Off),
        ("Auto", SonoffSystemMode.Auto),
        ("Manual", SonoffSystemMode.Manual),
    ],
)
async def test_system_mode_select_write_triggers_priority_work_mode_refresh(
    trv_clusters, monkeypatch, option, expected_value
):
    """Write the selected mode through the custom cluster and request a refresh."""
    private, thermostat = trv_clusters
    select = _system_mode_select(thermostat)
    schedule_refresh = mock.Mock()
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_device_work_mode_read", schedule_refresh
    )
    raw_writes = []

    async def write_attributes_raw(attributes, **kwargs):
        raw_writes.append(attributes)
        return (
            [
                foundation.WriteAttributesStatusRecord(
                    foundation.Status.SUCCESS, attributes[0].attrid
                )
            ],
            None,
        )

    monkeypatch.setattr(thermostat, "write_attributes_raw", write_attributes_raw)
    write = mock.AsyncMock(wraps=thermostat.write_attributes)
    monkeypatch.setattr(thermostat, "write_attributes", write)

    await select.async_select_option(option)

    write.assert_awaited_once()
    assert write.await_args.args[0] == {THERMOSTAT.system_mode.name: expected_value}
    assert len(raw_writes) == 1
    assert int(raw_writes[0][0].value.value) == int(expected_value)
    assert thermostat.get(THERMOSTAT.system_mode.name) == expected_value
    schedule_refresh.assert_called_once_with(
        delay=SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS,
        priority=True,
    )


async def test_rejected_system_mode_select_write_does_not_schedule_refresh(
    trv_clusters, monkeypatch
):
    """Do not request a private-cluster refresh after a rejected Select write."""
    private, thermostat = trv_clusters
    select = _system_mode_select(thermostat)
    schedule_refresh = mock.Mock()
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_device_work_mode_read", schedule_refresh
    )

    async def reject_write(attributes, **kwargs):
        return (
            [
                foundation.WriteAttributesStatusRecord(
                    foundation.Status.FAILURE, attributes[0].attrid
                )
            ],
            None,
        )

    monkeypatch.setattr(thermostat, "write_attributes_raw", reject_write)

    with pytest.raises(ZHAException, match="Failed to write attribute system_mode"):
        await select.async_select_option("Manual")

    schedule_refresh.assert_not_called()
    assert thermostat.get(THERMOSTAT.system_mode.name) is None


def _climate_entity(cluster):
    """Create a Climate entity with the cluster and update-event path it needs."""
    tasks = []
    entity = object.__new__(SonoffTRVZBLClimate)
    entity._cluster = cluster
    entity._fan_cluster = None
    entity._preset = "none"
    entity._on_remove_callbacks = []
    entity._tracked_handles = []
    entity._tracked_tasks = []
    entity._device = SimpleNamespace(
        gateway=SimpleNamespace(
            async_create_task=lambda coroutine: tasks.append(
                asyncio.create_task(coroutine)
            )
        )
    )
    entity.debug = mock.Mock()
    entity.maybe_emit_state_changed_event = mock.Mock()
    entity.on_add()
    return entity, tasks


@pytest.mark.parametrize(
    ("system_mode", "option", "hvac_mode"),
    [
        (SonoffSystemMode.Off, "Off", HVACMode.OFF),
        (SonoffSystemMode.Auto, "Auto", HVACMode.AUTO),
        (SonoffSystemMode.Manual, "Manual", HVACMode.HEAT),
    ],
)
async def test_system_mode_attribute_update_refreshes_select_and_climate(
    trv_clusters, system_mode, option, hvac_mode
):
    """Keep both entity states aligned with updates to the shared cluster cache."""
    _, thermostat = trv_clusters
    select = _system_mode_select(thermostat)
    select.on_add()
    climate, climate_tasks = _climate_entity(thermostat)

    thermostat.update_attribute(THERMOSTAT.system_mode.id, system_mode)
    await asyncio.gather(*climate_tasks)

    assert select.current_option == option
    assert climate.hvac_mode == hvac_mode
    select.maybe_emit_state_changed_event.assert_called_once_with()
    climate.maybe_emit_state_changed_event.assert_called_once_with()
    await select.on_remove()
    await climate.on_remove()


async def test_unknown_system_mode_does_not_break_select_or_climate(trv_clusters):
    """Represent an unknown enum value without raising or mapping it as a mode."""
    _, thermostat = trv_clusters
    select = _system_mode_select(thermostat)
    climate, climate_tasks = _climate_entity(thermostat)

    thermostat.update_attribute(THERMOSTAT.system_mode.id, 2)
    await asyncio.gather(*climate_tasks)

    assert select.current_option == "undefined 0x02"
    assert select.current_option not in select.options
    assert climate.hvac_mode is None
    assert climate.system_mode_string is None
    await climate.on_remove()
