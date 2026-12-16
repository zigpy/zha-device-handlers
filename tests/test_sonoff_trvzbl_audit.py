"""Regression tests for the Sonoff TRV-ZBL quirk audit fixes."""

import logging
from unittest import mock

import pytest
from zigpy.zcl import ClusterType, foundation

from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import (
    CustomSonoffCluster,
    SonoffTemporaryMode,
    SonoffTemporaryModeEditor,
    SonoffThermostat,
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


async def test_trvzbl_offset_read_failure_diagnostic(
    zigpy_device_from_v2_quirk,
):
    """Report a failed standard-cluster read instead of returning cached data."""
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

    endpoint = device.endpoints[1]
    private_cluster = endpoint.in_clusters[CustomSonoffCluster.cluster_id]
    thermostat_cluster = endpoint.in_clusters[SonoffThermostat.cluster_id]

    attr = CustomSonoffCluster.AttributeDefs.local_temperature_offset
    real_attr = SonoffThermostat.AttributeDefs.local_temperature_calibration

    private_cluster._update_attribute(attr.id, 15)

    with mock.patch.object(
        thermostat_cluster,
        "read_attributes",
        mock.AsyncMock(return_value=({}, {real_attr.name: foundation.Status.FAILURE})),
    ):
        success, failure = await private_cluster.read_attributes(
            [attr.name],
            allow_cache=False,
        )

    assert attr.name not in success
    assert failure == {attr.name: foundation.Status.FAILURE}


async def test_trvzbl_offset_read_without_thermostat(
    zigpy_device_from_v2_quirk,
):
    """Report failure when the standard Thermostat cluster is unavailable."""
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

    endpoint = device.endpoints[1]
    private_cluster = endpoint.in_clusters[CustomSonoffCluster.cluster_id]

    attr = CustomSonoffCluster.AttributeDefs.local_temperature_offset
    private_cluster._update_attribute(attr.id, 15)

    # Simulate a device without the standard Thermostat cluster.
    endpoint.in_clusters.pop(SonoffThermostat.cluster_id)

    success, failure = await private_cluster.read_attributes(
        [attr.name],
        allow_cache=False,
    )

    assert attr.name not in success
    assert failure == {attr.name: foundation.Status.FAILURE}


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
