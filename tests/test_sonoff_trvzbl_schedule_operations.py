"""Tests for the Sonoff TRV-ZBL schedule transport operations."""

import asyncio
from unittest import mock

import pytest
from zigpy.zcl import ClusterType, foundation

from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import CustomSonoffCluster


def _make_schedule_cluster(zigpy_device_from_v2_quirk):
    """Create a real TRV-ZBL custom cluster with a selected schedule group."""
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

    cluster._update_attribute(defs.schedule_editor_group.id, 2)
    cluster._update_attribute(defs.schedule_editor_day.id, 0x02)

    return cluster


def _mark_editor_loaded(cluster):
    """Mark the selected group and day as fetched into the local editor."""
    cluster._sonoff_trvzbl_editor_loaded_key = (2, 0x02)


def _dispatch_schedule_response(cluster, payload):
    """Deliver a raw schedule response through the normal Zigbee message path."""
    frame = (
        foundation.ZCLHeader.cluster(
            tsn=1,
            command_id=0x13,
            direction=foundation.Direction.Server_to_Client,
        ).serialize()
        + payload
    )
    hdr, args = cluster.deserialize(frame)
    cluster.handle_message(hdr, args)


async def test_schedule_apply_sends_payload_and_waits_for_matching_ack(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Complete apply only after the matching group acknowledges the write."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    cluster._sonoff_trvzbl_editor_dirty = True
    expected_payload = trvzbl._sonoff_trvzbl_build_editor_payload(cluster)[0]
    send = mock.AsyncMock()
    monkeypatch.setattr(cluster, "schedule_group_raw", send)

    apply_task = asyncio.create_task(cluster.schedule_apply())
    await asyncio.sleep(0)

    send.assert_awaited_once_with(
        data=expected_payload,
        expect_reply=False,
    )
    pending = cluster._sonoff_trvzbl_pending_apply
    assert pending is not None
    assert pending["active_num"] == 2
    assert not pending["future"].done()

    # A successful response for another group must not resolve this operation.
    _dispatch_schedule_response(cluster, bytes.fromhex("01 01 03 00"))
    assert cluster._sonoff_trvzbl_pending_apply is pending
    assert not pending["future"].done()

    _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))
    await apply_task

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster._sonoff_trvzbl_editor_dirty is False
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied"
    )


async def test_schedule_apply_raises_when_device_rejects_write(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Propagate a non-success status returned by the device."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())

    apply_task = asyncio.create_task(cluster.schedule_apply())
    await asyncio.sleep(0)

    _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 01"))

    with pytest.raises(ValueError, match="device rejected"):
        await apply_task

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply failed"
    )


async def test_schedule_apply_clears_pending_state_when_send_fails(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Invalidate the selected group when the command cannot be sent."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(
        cluster,
        "schedule_group_raw",
        mock.AsyncMock(side_effect=RuntimeError("transport failed")),
    )

    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_apply()

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply failed"
    )


async def test_schedule_apply_marks_timeout_as_unconfirmed(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Clear the pending write and mark it unconfirmed when no ACK arrives."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS", 0.001)

    with pytest.raises(TimeoutError):
        await cluster.schedule_apply()

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )


async def test_schedule_apply_marks_cancellation_as_unconfirmed(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Clear the pending write when the caller cancels while waiting for ACK."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())

    apply_task = asyncio.create_task(cluster.schedule_apply())
    await asyncio.sleep(0)
    assert cluster._sonoff_trvzbl_pending_apply is not None

    apply_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await apply_task

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )


async def test_schedule_fetch_sends_selected_group_and_tracks_editor_revision(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Send the selected group fetch and record the editor revision and deadline."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    cluster._sonoff_trvzbl_editor_revision = 7
    send = mock.AsyncMock()
    monkeypatch.setattr(cluster, "schedule_group_raw", send)

    await cluster.schedule_fetch()

    send.assert_awaited_once_with(data=bytes.fromhex("01 00 02"), expect_reply=False)
    assert cluster._sonoff_trvzbl_fetch_deadline > 0
    assert cluster._sonoff_trvzbl_fetch_editor_revision == 7
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch sent"
    )


async def test_schedule_fetch_clears_fetch_window_when_send_fails(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Reset fetch tracking when the raw schedule read cannot be sent."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    cluster._sonoff_trvzbl_editor_revision = 3
    monkeypatch.setattr(
        cluster,
        "schedule_group_raw",
        mock.AsyncMock(side_effect=RuntimeError("transport failed")),
    )

    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_fetch()

    assert cluster._sonoff_trvzbl_fetch_deadline == 0.0
    assert cluster._sonoff_trvzbl_fetch_editor_revision is None
