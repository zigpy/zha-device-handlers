"""Regression tests for the Sonoff TRV-ZBL quirk audit fixes."""

import asyncio
import json
import logging
from unittest import mock

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation

from tests import zha_helpers
from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import (
    CustomSonoffCluster,
    SonoffTemporaryMode,
    SonoffTemporaryModeEditor,
)


def _dispatch_trvzbl_schedule_response(cluster, payload, caplog):
    with caplog.at_level(logging.DEBUG):
        frame = (
            foundation.ZCLHeader.cluster(
                tsn=1,
                command_id=0x13,
                direction=foundation.Direction.Server_to_Client,
            ).serialize()
            + payload
        )
        hdr, args = cluster.deserialize(frame)

        assert isinstance(args.data, trvzbl.SonoffRawBytes)
        assert bytes(args.data) == payload

        cluster.handle_message(hdr, args)

    assert "Unknown cluster command 19" not in caplog.text


async def test_trvzbl_temporary_editor_invalid_duration_does_not_change_cache(
    zigpy_device_from_v2_quirk,
):
    """Reject a negative temporary-mode duration without changing the cache."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={
            1: {
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    defs = CustomSonoffCluster.AttributeDefs

    original_mode = cluster._attr_cache.get(defs.temporary_mode_editor_mode.id)
    original_duration = cluster._attr_cache.get(defs.temporary_mode_editor_duration.id)

    with pytest.raises(
        ValueError,
        match="temporary_mode_duration must not be negative",
    ):
        await cluster.write_attributes(
            {
                defs.temporary_mode_editor_mode.name: SonoffTemporaryModeEditor.Boost,
                defs.temporary_mode_editor_duration.name: 60,
                defs.temporary_mode.name: SonoffTemporaryMode.Boost,
                defs.temporary_mode_duration.name: -60,
            }
        )

    assert cluster._attr_cache.get(defs.temporary_mode_editor_mode.id) == original_mode
    assert (
        cluster._attr_cache.get(defs.temporary_mode_editor_duration.id)
        == original_duration
    )


async def test_trvzbl_schedule_fetch_does_not_overwrite_newer_editor_changes(
    zigpy_device_from_v2_quirk,
):
    """Keep newer local editor changes when an older schedule fetch completes."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={
            1: {
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    defs = CustomSonoffCluster.AttributeDefs

    cluster._update_attribute(defs.schedule_editor_group.id, 0)
    cluster._update_attribute(defs.schedule_editor_day.id, 1)

    temperature_attr = defs.schedule_period_1_temperature
    cluster._update_attribute(temperature_attr.id, 2100)

    cluster._sonoff_trvzbl_editor_dirty = True
    cluster._sonoff_trvzbl_editor_revision = 1
    cluster._sonoff_trvzbl_fetch_editor_revision = 0
    cluster._sonoff_trvzbl_fetch_deadline = 115.0

    schedule = {
        "active_num": 0,
        "day_of_week": 1,
        "editor_transitions": [(0, 1900), (360, 2000)],
        "schedule": [],
    }

    with mock.patch.object(trvzbl.time, "monotonic", return_value=100.0):
        applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(cluster, schedule)

    assert applied is False
    assert cluster._attr_cache[temperature_attr.id] == 2100
    assert cluster._sonoff_trvzbl_editor_dirty is True


async def test_trvzbl_schedule_fetch_accepts_edits_existing_before_fetch(
    zigpy_device_from_v2_quirk,
):
    """Apply fetched schedule data when editor changes predate the fetch."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={
            1: {
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    defs = CustomSonoffCluster.AttributeDefs

    cluster._update_attribute(defs.schedule_editor_group.id, 0)
    cluster._update_attribute(defs.schedule_editor_day.id, 1)

    temperature_attr = defs.schedule_period_1_temperature
    cluster._update_attribute(temperature_attr.id, 2100)

    cluster._sonoff_trvzbl_editor_dirty = True
    cluster._sonoff_trvzbl_editor_revision = 1
    cluster._sonoff_trvzbl_fetch_editor_revision = 1
    cluster._sonoff_trvzbl_fetch_deadline = 115.0

    schedule = {
        "active_num": 0,
        "day_of_week": 1,
        "editor_transitions": [(0, 1900), (360, 2000)],
        "schedule": [],
    }

    with mock.patch.object(trvzbl.time, "monotonic", return_value=100.0):
        applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(cluster, schedule)

    assert applied is True
    assert cluster._attr_cache[temperature_attr.id] == 1900
    assert cluster._sonoff_trvzbl_editor_dirty is False


def test_trvzbl_schedule_read_response_preserves_raw_payload(
    zigpy_device_from_v2_quirk,
    caplog,
):
    """Decode a schedule response and preserve its complete raw payload."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    cluster._update_attribute(cluster.AttributeDefs.schedule_editor_group.id, 2)
    payload = bytes.fromhex("01 00 02 02 01 00 00 00 5c 07 68 01 d0 07")

    _dispatch_trvzbl_schedule_response(cluster, payload, caplog)

    schedule_attr = trvzbl.SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x01]
    assert cluster.get(schedule_attr) == "00:00/18.84 06:00/20"


def test_trvzbl_schedule_write_ack_preserves_raw_payload(
    zigpy_device_from_v2_quirk,
    caplog,
):
    """Decode a successful schedule write acknowledgement."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    payload = bytes.fromhex("01 01 02 00")

    _dispatch_trvzbl_schedule_response(cluster, payload, caplog)

    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_STATUS_ATTR) == "success"


@pytest.fixture
def synthetic_trvzbl_diagnostics(tmp_path, monkeypatch):
    """Provide a minimal synthetic TRV-ZBL for gateway tests."""
    data = json.loads(
        (zha_helpers.DEVICES_DIR / "centralite-3405-l-0x10025310.json").read_text()
    )
    data["manufacturer"], data["model"] = "SONOFF", "TRV-ZBL"
    signature = data["original_signature"]["endpoints"]["1"]
    signature["device_type"] = "0x0301"
    signature["input_clusters"] = ["0x0000", "0x0201", "0xfc11"]
    signature["output_clusters"] = []
    data["endpoints"]["1"]["in_clusters"] = [
        {"cluster_id": cluster_id, "attributes": []}
        for cluster_id in signature["input_clusters"]
    ]
    data["endpoints"]["1"]["out_clusters"] = []
    (tmp_path / "synthetic-trv.json").write_text(json.dumps(data))
    monkeypatch.setattr(zha_helpers, "DEVICES_DIR", tmp_path)


async def test_schedule_entities_fetch_edit_and_apply(
    synthetic_trvzbl_diagnostics, monkeypatch, caplog
):
    """Exercise ZHA schedule controls and local attributes with a synthetic device."""
    async with zha_helpers.zha_gateway() as gateway:
        device = await zha_helpers.join_device_from_diagnostics(
            gateway, "synthetic-trv.json", DEVICE_REGISTRY
        )
        cluster = device.device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
        defs = cluster.AttributeDefs
        base_id = f"{device.ieee}-1"
        editor_group = device.get_platform_entity(
            Platform.SELECT, unique_id=f"{base_id}-schedule_editor_group"
        )
        editor_day = device.get_platform_entity(
            Platform.SELECT, unique_id=f"{base_id}-schedule_editor_day"
        )
        active_group = device.get_platform_entity(
            Platform.SELECT, unique_id=f"{base_id}-weekly_schedule_active_num"
        )
        fetch = device.get_platform_entity(
            Platform.BUTTON, unique_id=f"{base_id}-schedule_fetch"
        )
        apply = device.get_platform_entity(
            Platform.BUTTON, unique_id=f"{base_id}-schedule_apply"
        )
        temperature = device.get_platform_entity(
            Platform.NUMBER, unique_id=f"{base_id}-schedule_period_1_temperature"
        )
        second_time = device.get_platform_entity(
            Platform.SELECT, unique_id=f"{base_id}-schedule_period_2_time"
        )
        second_temperature = device.get_platform_entity(
            Platform.NUMBER, unique_id=f"{base_id}-schedule_period_2_temperature"
        )
        assert cluster.get(defs.schedule_editor_apply_status.id) == "not fetched"
        assert cluster.get(defs.weekly_schedule_status.id) is None
        assert cluster.get(defs.temporary_mode_editor_apply_status.id) == "not applied"
        for day in trvzbl.SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP.values():
            attr = getattr(defs, f"weekly_schedule_{day.lower()}")
            assert cluster.get(attr.id) is None

        cluster._update_attribute(defs.weekly_schedule_active_num.id, 0)
        _dispatch_trvzbl_schedule_response(
            cluster, bytes.fromhex("01 00 00 01 02 01 00 00 d0 07"), caplog
        )
        assert cluster.get(defs.weekly_schedule_monday.id) == "00:00/20"
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        cluster.write_attributes_raw = mock.AsyncMock(
            return_value=(
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
                None,
            )
        )
        await editor_group.async_select_option("Schedule_2")
        written = cluster.write_attributes_raw.await_args.args[0]
        assert written[0].attrid == defs.weekly_schedule_active_num.id
        assert written[0].value.value == 1
        assert cluster.get(defs.weekly_schedule_monday.id) == "00:00/20"
        assert cluster.get(defs.weekly_schedule_active_num.id) == 1

        await editor_day.async_select_option("Monday")
        monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
        await fetch.async_press()
        assert cluster.get(defs.schedule_editor_apply_status.id) == "fetch sent"
        _dispatch_trvzbl_schedule_response(
            cluster, bytes.fromhex("01 00 01 01 02 01 00 00 34 08"), caplog
        )
        assert cluster.get(defs.schedule_editor_apply_status.id) == "fetch loaded"
        assert cluster.get(defs.weekly_schedule_monday.id) == "00:00/21"
        assert temperature.native_value == 21
        await temperature.async_set_native_value(21.5)
        await second_time.async_select_option("06:00")
        await second_temperature.async_set_native_value(19)

        async def send_apply(*, data, expect_reply):
            assert data == bytes.fromhex("01 01 01 02 02 01 00 00 66 08 68 01 6c 07")
            _dispatch_trvzbl_schedule_response(
                cluster, bytes.fromhex("01 01 01 00"), caplog
            )

        monkeypatch.setattr(cluster, "schedule_group_raw", send_apply)
        await apply.async_press()
        assert cluster.get(defs.schedule_editor_apply_status.id) == "applied"
        assert cluster.get(defs.weekly_schedule_monday.id) == "00:00/21.5 06:00/19"
        assert cluster.get(defs.weekly_schedule_status.id) == "success"

        await active_group.async_select_option("Schedule_3")
        written = cluster.write_attributes_raw.await_args.args[0]
        assert written[0].attrid == defs.weekly_schedule_active_num.id
        assert written[0].value.value == 2
        assert cluster.get(defs.schedule_editor_group.id) == 1
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (1, 0x02)


async def test_schedule_status_restoration_and_active_group_refresh(
    synthetic_trvzbl_diagnostics, monkeypatch
):
    """Reconcile restored statuses and refresh the active group through ZHA."""
    async with zha_helpers.zha_gateway() as gateway:
        device = await zha_helpers.join_device_from_diagnostics(
            gateway, "synthetic-trv.json", DEVICE_REGISTRY
        )
        cluster = device.device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
        defs = cluster.AttributeDefs
        base_id = f"{device.ieee}-1"
        active = device.get_platform_entity(
            Platform.SELECT, unique_id=f"{base_id}-weekly_schedule_active_num"
        )
        status_attr = defs.schedule_editor_apply_status
        group_attr = defs.weekly_schedule_active_num
        assert any(
            group_attr in call.args[0]
            for call in cluster.configure_reporting_multiple.await_args_list
        )
        cluster._update_attribute(defs.schedule_editor_group.id, 1)
        cluster._update_attribute(group_attr.id, 0)
        cluster._attr_cache.set_value(status_attr, "fetch sent")
        zha_helpers._patch_cluster(cluster, {group_attr.id: t.uint8_t(2)})

        await device.async_initialize(from_cache=True)
        assert cluster.get(status_attr.id) == "fetch unconfirmed"
        assert cluster._attr_cache.get(status_attr.id) == "fetch unconfirmed"
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None

        read_state = cluster._sonoff_trvzbl_active_schedule_group_read_state
        read_task = cluster._sonoff_trvzbl_read_tasks["active schedule group"]
        read_state["due_at"] = 0
        read_state["wake_event"].set()
        await asyncio.wait_for(read_task, timeout=1)
        assert active.current_option == "Schedule 3"
        assert cluster.get(defs.schedule_editor_group.id) == 1
        assert any(
            group_attr.id in call.args[0]
            for call in cluster.read_attributes_raw.await_args_list
        )
        reporting = (
            active._server_cluster_config[cluster.cluster_id]
            .attributes[group_attr.name]
            .reporting
        )
        assert reporting is not None

        cluster._attr_cache.set_value(status_attr, "apply sent")
        await device.async_initialize(from_cache=True)
        assert cluster.get(status_attr.id) == "apply unconfirmed"

        report = foundation.Attribute(
            attrid=group_attr.id,
            value=foundation.TypeValue(type=group_attr.zcl_type, value=t.uint8_t(0)),
        )
        frame = foundation.ZCLHeader.general(
            tsn=1,
            command_id=foundation.GeneralCommand.Report_Attributes,
            direction=foundation.Direction.Server_to_Client,
        ).serialize() + (
            foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Report_Attributes]
            .schema([report])
            .serialize()
        )
        hdr, args = cluster.deserialize(frame)
        cluster.handle_message(hdr, args)
        assert active.current_option == "Schedule 1"
        assert cluster.get(defs.schedule_editor_group.id) == 1

        cluster._attr_cache.set_value(status_attr, "fetch superseded")
        await device.async_initialize(from_cache=True)
        assert cluster.get(status_attr.id) == "fetch superseded"

        monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
        await cluster.schedule_fetch()
        await device.async_initialize(from_cache=True)
        assert cluster.get(status_attr.id) == "fetch sent"
        cluster._sonoff_trvzbl_finish_fetch(
            cluster._sonoff_trvzbl_fetch_state, "fetch unconfirmed"
        )

        selected_key = (1, cluster.get(defs.schedule_editor_day.id))
        cluster._sonoff_trvzbl_editor_loaded_key = selected_key
        cluster._sonoff_trvzbl_confirmed_fetch_key = selected_key
        started = asyncio.Event()

        async def send(**kwargs):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(cluster, "schedule_group_raw", send)
        apply_task = asyncio.create_task(cluster.schedule_apply())
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            await device.async_initialize(from_cache=True)
            assert cluster.get(status_attr.id) == "apply sent"
        finally:
            apply_task.cancel()
            await asyncio.gather(apply_task, return_exceptions=True)
            cluster.sonoff_trvzbl_cancel_tasks()
