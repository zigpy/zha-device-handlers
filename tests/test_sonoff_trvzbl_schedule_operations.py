"""Tests for the Sonoff TRV-ZBL schedule transport operations."""

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest import mock
import weakref

import pytest
from zha.exceptions import ZHAException
import zigpy.zcl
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
    cluster._sonoff_trvzbl_confirmed_fetch_key = (2, 0x02)


def _dispatch_schedule_response(cluster, payload):
    """Deliver a raw schedule response through the normal Zigbee message path."""
    frame = (
        foundation.ZCLHeader.cluster(
            tsn=1,
            command_id=CustomSonoffCluster.ClientCommandDefs.schedule_group_response.id,
            direction=foundation.Direction.Server_to_Client,
        ).serialize()
        + payload
    )
    hdr, args = cluster.deserialize(frame)
    cluster.handle_message(hdr, args)


@pytest.fixture
async def schedule_cluster(zigpy_device_from_v2_quirk):
    """Create a schedule cluster and tear down its device tasks."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    yield cluster
    tasks = tuple(cluster._sonoff_trvzbl_tasks)
    cluster.endpoint.device.on_remove()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("delay_cancellation", [False, True])
async def test_active_group_read_timeout_allows_fetch_and_apply(
    schedule_cluster, monkeypatch, caplog, delay_cancellation
):
    """Release the operation lock after the timed-out read stops."""
    cluster = schedule_cluster
    defs = cluster.AttributeDefs
    caplog.set_level(logging.DEBUG, logger=trvzbl.LOGGER.name)
    started = asyncio.Event()
    cancelled = asyncio.Event()
    stopped = asyncio.Event()
    release = asyncio.Event()

    async def stalled_read(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            if delay_cancellation:
                await release.wait()
                return {defs.weekly_schedule_active_num.name: 2}, {}
            raise
        finally:
            stopped.set()

    async def send(*, data, expect_reply):
        assert stopped.is_set()
        if data[1] == 0:
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
        else:
            _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))

    monkeypatch.setattr(cluster, "read_attributes", stalled_read)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock(side_effect=send))
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_ACTIVE_GROUP_READ_TIMEOUT_SECONDS", 0.02)
    cluster._sonoff_trvzbl_schedule_read(
        "active schedule group", defs.weekly_schedule_active_num, delay=5
    )
    state = cluster._sonoff_trvzbl_active_schedule_group_read_state
    state["due_at"] = 0
    state["wake_event"].set()
    fetch = None
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        fetch = asyncio.create_task(cluster.schedule_fetch())
        await asyncio.wait_for(cancelled.wait(), timeout=1)
        if delay_cancellation:
            assert cluster._sonoff_trvzbl_op_lock.locked()
            assert not fetch.done()
            cluster.schedule_group_raw.assert_not_awaited()
            release.set()

        await asyncio.wait_for(fetch, timeout=1)
        assert stopped.is_set()
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
        await asyncio.wait_for(cluster.schedule_apply(), timeout=1)
        assert cluster.schedule_group_raw.await_count == 2
        assert not cluster._sonoff_trvzbl_op_lock.locked()
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "applied"
        )
        assert "active schedule group read timed out" in caplog.text
        assert "active schedule group read success" not in caplog.text
    finally:
        release.set()
        if fetch is not None:
            fetch.cancel()
            await asyncio.gather(fetch, return_exceptions=True)


async def test_active_group_read_rejects_success_after_deadline(
    schedule_cluster, monkeypatch, caplog
):
    """A late read cannot be recorded as successful if the event loop was blocked."""
    cluster = schedule_cluster
    clock = [0.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    caplog.set_level(logging.DEBUG, logger=trvzbl.LOGGER.name)

    async def late_read(*args, **kwargs):
        clock[0] = trvzbl.SONOFF_TRVZBL_ACTIVE_GROUP_READ_TIMEOUT_SECONDS
        return {cluster.AttributeDefs.weekly_schedule_active_num.name: 2}, {}

    monkeypatch.setattr(cluster, "read_attributes", late_read)
    result = await trvzbl._sonoff_trvzbl_read_attribute_once(
        weakref.ref(cluster),
        cluster.AttributeDefs.weekly_schedule_active_num.name,
        "active schedule group",
        1,
    )

    assert result is False
    assert "active schedule group read timed out" in caplog.text
    assert "active schedule group read success" not in caplog.text


async def test_cancelling_active_group_read_releases_operation_lock(
    schedule_cluster, monkeypatch
):
    """External cancellation still completes cleanup and releases the lock."""
    cluster = schedule_cluster
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def stalled_read(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(cluster, "read_attributes", stalled_read)
    cluster._sonoff_trvzbl_schedule_read(
        "active schedule group",
        cluster.AttributeDefs.weekly_schedule_active_num,
        delay=5,
    )
    state = cluster._sonoff_trvzbl_active_schedule_group_read_state
    task = cluster._sonoff_trvzbl_read_tasks["active schedule group"]
    state["due_at"] = 0
    state["wake_event"].set()
    await asyncio.wait_for(started.wait(), timeout=1)
    assert cluster._sonoff_trvzbl_op_lock.locked()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert stopped.is_set()
    assert not cluster._sonoff_trvzbl_op_lock.locked()


@pytest.mark.parametrize(("status", "expected"), [(0, "applied"), (1, "apply failed")])
async def test_schedule_apply_ack_before_transport_returns(
    schedule_cluster, monkeypatch, status, expected
):
    """Preserve a matching ACK received during the transport await."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)

    async def send(**kwargs):
        assert (
            cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
            == "apply sent"
        )
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    if status:
        with pytest.raises(ValueError, match="device rejected"):
            await cluster.schedule_apply()
    else:
        await cluster.schedule_apply()
    assert (
        cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == expected
    )


async def test_apply_ack_caches_schedule_for_editor(schedule_cluster, monkeypatch):
    """Reload acknowledged changes when returning to the same day."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    cluster._update_attribute(temperature.id, 2150)
    cluster._sonoff_trvzbl_editor_dirty = True

    async def send(**kwargs):
        _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    await cluster.schedule_apply()

    cached = cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]
    assert cached["editor_transitions"] == [(0, 2150)]
    assert cluster.get(temperature.id) == 2150
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied"
    )
    day = cluster.AttributeDefs.schedule_editor_day
    await cluster.write_attributes({day.name: 0x04})
    await cluster.write_attributes({day.name: 0x02})
    assert cluster.get(temperature.id) == 2150
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()


@pytest.mark.parametrize(("status", "expected"), [(0, "applied"), (1, "apply failed")])
async def test_schedule_apply_transport_error_after_ack(
    schedule_cluster, monkeypatch, status, expected
):
    """Do not invalidate a confirmed device response when transport later fails."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)

    async def send(**kwargs):
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))
        raise RuntimeError("transport failed")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_apply()
    assert (
        cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == expected
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)


@pytest.mark.parametrize("acknowledged", [False, True])
async def test_schedule_apply_cancellation_during_transport(
    schedule_cluster, monkeypatch, acknowledged
):
    """Keep a confirmed ACK; otherwise mark an interrupted send unconfirmed."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    started = asyncio.Event()

    async def send(**kwargs):
        if acknowledged:
            _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied" if acknowledged else "apply unconfirmed"
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key == (
        (2, 0x02) if acknowledged else None
    )


@pytest.mark.parametrize(("status", "expected"), [(0, "applied"), (1, "apply failed")])
async def test_schedule_apply_cancellation_after_ack_before_wait_resumes(
    schedule_cluster, monkeypatch, status, expected
):
    """Keep the device's result when cancellation races with a completed ACK."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.sleep(0)
        ack = cluster._sonoff_trvzbl_pending_apply["future"]
        assert not ack.done()
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))
        assert ack.done() and not ack.cancelled()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_pending_apply is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            expected
        )
        assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
        assert 2 not in cluster._sonoff_trvzbl_uncertain_schedule_groups
        assert ((2, 0x02) in cluster._sonoff_trvzbl_schedule_cache) == (status == 0)
        if status == 0:
            assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)][
                "editor_transitions"
            ] == [(0, 500)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("01 00 02 02 02 01 00 00 d0 07 68 01 66 08", "fetch loaded"),
        (
            "01 00 02 02 02 01 00 00 d0 07 2d 00 66 08",
            "unsupported times (not 30 min steps)",
        ),
    ],
)
async def test_schedule_fetch_response_before_transport_returns(
    schedule_cluster, monkeypatch, payload, expected
):
    """Process a matching response even when it arrives during transport."""
    cluster = schedule_cluster

    async def send(**kwargs):
        assert (
            cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
            == "fetch sent"
        )
        _dispatch_schedule_response(cluster, bytes.fromhex(payload))

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    await cluster.schedule_fetch()
    assert (
        cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == expected
    )
    key = (2, 0x02) if expected == "fetch loaded" else None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == key
    assert cluster._sonoff_trvzbl_editor_loaded_key == key
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    assert (2, 0x02) in cluster._sonoff_trvzbl_schedule_cache


@pytest.mark.parametrize("response_during_send", [False, True])
async def test_schedule_apply_requires_confirmed_fetch(
    schedule_cluster, monkeypatch, response_during_send
):
    """Only a matching fetch response permits editing and applying the schedule."""
    cluster = schedule_cluster
    response = bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")

    async def send_fetch(**kwargs):
        assert kwargs["data"] == bytes.fromhex("01 00 02")
        if response_during_send:
            _dispatch_schedule_response(cluster, response)

    monkeypatch.setattr(cluster, "schedule_group_raw", send_fetch)
    await cluster.schedule_fetch()
    if not response_during_send:
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        for payload in (
            "01 00 01 01 02 01 00 00 d0 07",
            "01 00 02 01 04 01 00 00 d0 07",
        ):
            _dispatch_schedule_response(cluster, bytes.fromhex(payload))
            assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
            await cluster.schedule_apply()
        _dispatch_schedule_response(cluster, response)

    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    assert cluster.get(temperature.id) == 2000
    await cluster.write_attributes({temperature.name: 2150})

    async def send_apply(**kwargs):
        assert kwargs["data"] == bytes.fromhex("01 01 02 01 02 01 00 00 66 08")
        _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))

    monkeypatch.setattr(cluster, "schedule_group_raw", send_apply)
    await cluster.schedule_apply()
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied"
    )
    assert cluster.get(cluster.AttributeDefs.weekly_schedule_status.id) == "success"


async def test_unsolicited_and_cached_schedules_do_not_confirm_fetch(
    schedule_cluster, monkeypatch
):
    """Neither an unsolicited response nor a cache reload enables apply."""
    cluster = schedule_cluster
    send = mock.AsyncMock()
    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "not fetched"
    )
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()

    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_editor_day.name: 0x04}
    )
    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_editor_day.name: 0x02}
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == 2000
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()
    send.assert_not_awaited()


async def test_schedule_reports_publish_responses_from_all_groups(schedule_cluster):
    """Publish each received day even when its group is not selected."""
    cluster = schedule_cluster
    defs = cluster.AttributeDefs
    monday = defs.weekly_schedule_monday
    tuesday = defs.weekly_schedule_tuesday
    cluster._update_attribute(tuesday.id, "old persisted data")
    assert cluster.get(tuesday.id) == "old persisted data"
    values, _ = await cluster.read_attributes([tuesday.name], allow_cache=True)
    assert values[tuesday.name] == "old persisted data"

    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 01 01 02 01 00 00 d0 07"))
    assert cluster.get(monday.id) == "00:00/20"
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster.get(monday.id) == "00:00/20"
    assert cluster.get(tuesday.id) == "old persisted data"
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None

    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 34 08"))
    assert cluster.get(monday.id) == "00:00/21"
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 01 01 02 01 00 00 34 08"))
    assert cluster.get(monday.id) == "00:00/21"
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()


@pytest.mark.parametrize("dirty", [False, True])
async def test_unsolicited_response_respects_dirty_editor_and_refreshes_cache(
    schedule_cluster, dirty
):
    """New responses refresh the cache without overwriting dirty local edits."""
    cluster = schedule_cluster
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    schedule = trvzbl.parse_sonoff_trvzbl_schedule_group(
        bytes.fromhex("01 00 02 01 02 01 00 00 34 08")
    )
    trvzbl._sonoff_trvzbl_cache_schedule(cluster, schedule)
    _mark_editor_loaded(cluster)
    cluster._update_attribute(temperature.id, 2150)
    cluster._sonoff_trvzbl_editor_dirty = dirty

    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    await cluster.write_attributes({cluster.AttributeDefs.schedule_editor_day.name: 2})

    assert cluster.get(temperature.id) == (2150 if dirty else 2000)
    assert cluster._sonoff_trvzbl_editor_dirty is dirty
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]


@pytest.mark.parametrize("superseded", [False, True])
async def test_fetch_timeout_clears_request_and_preserves_edits(
    schedule_cluster, monkeypatch, superseded
):
    """A late report may refresh a clean editor but cannot confirm the fetch."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_FETCH_WINDOW_SECONDS", 0.01)
    await cluster.schedule_fetch()
    timer = cluster._sonoff_trvzbl_fetch_state["task"]
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    if superseded:
        await cluster.write_attributes({temperature.name: 2150})
    await asyncio.wait_for(asyncio.shield(timer), timeout=1)

    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    assert cluster._sonoff_trvzbl_fetch_deadline == 0
    assert cluster._sonoff_trvzbl_fetch_editor_revision is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch superseded" if superseded else "fetch unconfirmed"
    )
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster.get(temperature.id) == (2150 if superseded else 2000)
    assert cluster._sonoff_trvzbl_editor_dirty is superseded
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_editor_loaded_key == (
        None if superseded else (2, 0x02)
    )
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()


async def test_old_fetch_timeout_cannot_retire_replacement(
    schedule_cluster, monkeypatch
):
    """A cancelled timer and delayed cleanup cannot affect a same-key fetch."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    old_state = cluster._sonoff_trvzbl_fetch_state
    old_timer = old_state["task"]
    await cluster.schedule_fetch()
    new_state = cluster._sonoff_trvzbl_fetch_state

    await asyncio.gather(old_timer, return_exceptions=True)
    cluster._sonoff_trvzbl_finish_fetch(old_state, "fetch unconfirmed")
    assert old_timer.cancelled()
    assert cluster._sonoff_trvzbl_fetch_state is new_state
    assert cluster._sonoff_trvzbl_fetch_request_key == (2, 0x02)
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch sent"
    )

    # The protocol cannot distinguish a delayed response to the first fetch.
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == 2000
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch loaded"
    )
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 34 08"))
    assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == 2100
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)


@pytest.mark.parametrize("response_during_send", [False, True])
async def test_stalled_fetch_transport_times_out_and_allows_queued_retry(
    schedule_cluster, monkeypatch, response_during_send
):
    """Release the operation lock when a fetch transport never finishes."""
    cluster = schedule_cluster
    started = asyncio.Event()
    cancelled = asyncio.Event()
    calls = 0

    async def send(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            if response_during_send:
                _dispatch_schedule_response(
                    cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
                )
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_FETCH_WINDOW_SECONDS", 0.1)
    first = asyncio.create_task(cluster.schedule_fetch())
    second = None
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        second = asyncio.create_task(cluster.schedule_fetch())
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(first, timeout=1)
        assert first.done() and not first.cancelled()
        assert cancelled.is_set()
        await asyncio.wait_for(second, timeout=1)
        assert calls == 2
        assert cluster._sonoff_trvzbl_fetch_request_key == (2, 0x02)
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch sent"
        )
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch loaded"
        )
    finally:
        first.cancel()
        if second is not None:
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)
        await asyncio.gather(first, return_exceptions=True)


@pytest.mark.parametrize("response_during_send", [False, True])
@pytest.mark.parametrize("outcome", ["success", "timeout", "failure"])
async def test_fetch_deadline_when_transport_blocks_event_loop(
    schedule_cluster, monkeypatch, response_during_send, outcome
):
    """A blocked event loop must not allow a late transport result to succeed."""
    cluster = schedule_cluster
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    await cluster.write_attributes({temperature.name: 2150})
    clock = mock.Mock(wraps=time)
    clock.monotonic.return_value = 1000.0
    monkeypatch.setattr(trvzbl, "time", clock)

    async def send(**kwargs):
        if response_during_send:
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
        clock.monotonic.return_value = 1001.0
        time.sleep(0.02)
        if outcome == "timeout":
            raise TimeoutError("transport timeout")
        if outcome == "failure":
            raise RuntimeError("transport failure")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_FETCH_WINDOW_SECONDS", 0.005)

    with pytest.raises(RuntimeError if outcome == "failure" else TimeoutError):
        await cluster.schedule_fetch()

    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    assert cluster._sonoff_trvzbl_fetch_deadline == 0
    expected_key = (2, 0x02) if response_during_send else None
    assert cluster._sonoff_trvzbl_editor_loaded_key == expected_key
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == expected_key
    assert cluster._sonoff_trvzbl_editor_dirty is not response_during_send
    assert cluster.get(temperature.id) == (2000 if response_during_send else 2150)
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch loaded" if response_during_send else "fetch unconfirmed"
    )
    if not response_during_send:
        with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
            await cluster.schedule_apply()


@pytest.mark.parametrize("response_during_send", [False, True])
async def test_fetch_retry_waits_for_transport_that_suppresses_cancellation(
    schedule_cluster, monkeypatch, response_during_send
):
    """Keep fetches serialized until a cancellation-suppressing send exits."""
    cluster = schedule_cluster
    started = asyncio.Event()
    cancellation_suppressed = asyncio.Event()
    release = asyncio.Event()
    order = []

    async def send(**kwargs):
        if not order:
            order.append("first started")
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellation_suppressed.set()
                await release.wait()
            finally:
                order.append("first stopped")
        else:
            order.append("second started")
        return foundation.Status.SUCCESS, None

    monkeypatch.setattr(cluster.endpoint.device.application, "request", send)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_FETCH_WINDOW_SECONDS", 0.1)
    first = asyncio.create_task(cluster.schedule_fetch())
    second = None
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        timer = cluster._sonoff_trvzbl_fetch_state["task"]
        if response_during_send:
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
        await asyncio.wait_for(cancellation_suppressed.wait(), timeout=1)
        await asyncio.gather(timer, return_exceptions=True)

        assert not first.done()
        assert cluster._sonoff_trvzbl_op_lock.locked()
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster._sonoff_trvzbl_fetch_request_key is None
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (
            (2, 0x02) if response_during_send else None
        )
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch loaded" if response_during_send else "fetch unconfirmed"
        )
        second = asyncio.create_task(cluster.schedule_fetch())
        await asyncio.sleep(0)
        assert not second.done()
        assert order == ["first started"]

        release.set()
        first_result, second_result = await asyncio.wait_for(
            asyncio.gather(first, second, return_exceptions=True), timeout=1
        )
        assert isinstance(first_result, TimeoutError)
        assert second_result is None
        assert order == ["first started", "first stopped", "second started"]
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    finally:
        release.set()
        first.cancel()
        if second is not None:
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)
        await asyncio.gather(first, return_exceptions=True)


@pytest.mark.parametrize("response_during_send", [False, True])
async def test_fetch_times_out_when_transport_suppresses_cancellation(
    schedule_cluster, monkeypatch, response_during_send
):
    """A late normal transport return cannot make an expired fetch successful."""
    cluster = schedule_cluster
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    await cluster.write_attributes({temperature.name: 2150})
    clock = mock.Mock(wraps=time)
    clock.monotonic.return_value = 1000.0
    monkeypatch.setattr(trvzbl, "time", clock)
    # Trigger the real timeout only after the simulated response has been handled.
    transport_timeout = asyncio.timeout(None)
    asyncio_proxy = SimpleNamespace(**vars(asyncio))
    asyncio_proxy.timeout = lambda delay: transport_timeout
    monkeypatch.setattr(trvzbl, "asyncio", asyncio_proxy)

    async def send(**kwargs):
        if response_during_send:
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
        transport_timeout.reschedule(asyncio.get_running_loop().time())
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            clock.monotonic.return_value = 1001.0
            return foundation.Status.SUCCESS, None

    async def delayed_expiry(state):
        await asyncio.Event().wait()

    monkeypatch.setattr(cluster.endpoint.device.application, "request", send)
    monkeypatch.setattr(cluster, "_sonoff_trvzbl_expire_fetch", delayed_expiry)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_FETCH_WINDOW_SECONDS", 0.01)

    with pytest.raises(TimeoutError, match="schedule fetch transport timed out"):
        await asyncio.wait_for(cluster.schedule_fetch(), timeout=1)

    assert not cluster._sonoff_trvzbl_op_lock.locked()
    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    expected_key = (2, 0x02) if response_during_send else None
    assert cluster._sonoff_trvzbl_editor_loaded_key == expected_key
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == expected_key
    assert cluster._sonoff_trvzbl_editor_dirty is not response_during_send
    assert cluster.get(temperature.id) == (2000 if response_during_send else 2150)
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch loaded" if response_during_send else "fetch unconfirmed"
    )


async def test_fetch_transport_timeout_before_deadline_is_failure(
    schedule_cluster, monkeypatch
):
    """An early transport timeout remains a fetch failure, not window expiry."""
    cluster = schedule_cluster
    monkeypatch.setattr(
        cluster,
        "schedule_group_raw",
        mock.AsyncMock(side_effect=TimeoutError("transport timed out")),
    )
    with pytest.raises(TimeoutError, match="transport timed out"):
        await cluster.schedule_fetch()
    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch failed"
    )


@pytest.mark.parametrize("outcome", ["cancel", "error"])
async def test_fetch_timeout_during_transport_is_terminal(
    schedule_cluster, monkeypatch, outcome
):
    """Late reports and transport errors cannot replace an expired result."""
    cluster = schedule_cluster
    started = asyncio.Event()
    release = asyncio.Event()
    expire = asyncio.Event()

    async def send(**kwargs):
        started.set()
        await release.wait()
        raise RuntimeError("transport failed")

    async def expire_fetch(state):
        await expire.wait()
        cluster._sonoff_trvzbl_finish_fetch(state, "fetch unconfirmed")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    monkeypatch.setattr(cluster, "_sonoff_trvzbl_expire_fetch", expire_fetch)
    fetch = asyncio.create_task(cluster.schedule_fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        timer = cluster._sonoff_trvzbl_fetch_state["task"]
        expire.set()
        await asyncio.wait_for(asyncio.shield(timer), timeout=1)
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
        assert cluster._sonoff_trvzbl_fetch_state is None
        if outcome == "cancel":
            fetch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await fetch
        else:
            release.set()
            with pytest.raises(RuntimeError, match="transport failed"):
                await fetch
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch unconfirmed"
        )
    finally:
        fetch.cancel()
        await asyncio.gather(fetch, return_exceptions=True)


async def test_device_removal_cancels_fetch_timeout(schedule_cluster, monkeypatch):
    """Device removal retires the timer even before its coroutine starts."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    timer = cluster._sonoff_trvzbl_fetch_state["task"]

    cluster.endpoint.device.on_remove()
    await asyncio.gather(timer, return_exceptions=True)

    assert timer.cancelled()
    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    assert cluster._sonoff_trvzbl_fetch_deadline == 0
    assert cluster._sonoff_trvzbl_fetch_editor_revision is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch unconfirmed"
    )


async def test_device_removal_cleans_fetch_during_transport(
    schedule_cluster, monkeypatch
):
    """Device removal clears fetch tracking while the transport is still pending."""
    cluster = schedule_cluster
    started = asyncio.Event()

    async def send(**kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    fetch = asyncio.create_task(cluster.schedule_fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        timer = cluster._sonoff_trvzbl_fetch_state["task"]
        cluster.endpoint.device.on_remove()
        await asyncio.gather(timer, return_exceptions=True)
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster._sonoff_trvzbl_fetch_request_key is None
        assert cluster._sonoff_trvzbl_fetch_deadline == 0
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch unconfirmed"
        )
    finally:
        fetch.cancel()
        await asyncio.gather(fetch, return_exceptions=True)


@pytest.mark.parametrize("selection", ["group", "day"])
async def test_schedule_selection_change_invalidates_confirmed_fetch(
    schedule_cluster, monkeypatch, selection
):
    """Changing away and back must not restore confirmation from cache."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(
        zigpy.zcl.Cluster,
        "write_attributes",
        mock.AsyncMock(
            return_value=[
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0)]
            ]
        ),
    )
    schedule = trvzbl.parse_sonoff_trvzbl_schedule_group(
        bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
    )
    trvzbl._sonoff_trvzbl_cache_schedule(cluster, schedule)
    _mark_editor_loaded(cluster)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    attr = getattr(cluster.AttributeDefs, f"schedule_editor_{selection}")
    other, original = (1, 2) if selection == "group" else (0x04, 0x02)
    await cluster.write_attributes({attr.name: other})
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    await cluster.write_attributes({attr.name: original})
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()


@pytest.mark.parametrize("selection", ["group", "day"])
async def test_same_schedule_selection_preserves_confirmed_fetch(
    schedule_cluster, monkeypatch, selection
):
    """Re-selecting the same group or day does not invalidate confirmation."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(
        zigpy.zcl.Cluster,
        "write_attributes",
        mock.AsyncMock(
            return_value=[
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0)]
            ]
        ),
    )
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    _mark_editor_loaded(cluster)
    attr = getattr(cluster.AttributeDefs, f"schedule_editor_{selection}")
    await cluster.write_attributes({attr.name: 2})
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)


@pytest.mark.parametrize("selection", ["group", "day"])
async def test_selection_change_invalidates_outstanding_fetch(
    schedule_cluster, monkeypatch, selection
):
    """A late response cannot confirm a fetch invalidated by a selection change."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(
        zigpy.zcl.Cluster,
        "write_attributes",
        mock.AsyncMock(
            return_value=[
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0)]
            ]
        ),
    )
    await cluster.schedule_fetch()
    timer = cluster._sonoff_trvzbl_fetch_state["task"]
    attr = getattr(cluster.AttributeDefs, f"schedule_editor_{selection}")
    other, original = (1, 2) if selection == "group" else (0x04, 0x02)
    await cluster.write_attributes({attr.name: other})
    await asyncio.gather(timer, return_exceptions=True)
    assert timer.cancelled()
    assert cluster._sonoff_trvzbl_fetch_state is None
    assert cluster._sonoff_trvzbl_fetch_request_key is None
    assert cluster._sonoff_trvzbl_fetch_deadline == 0
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    await cluster.write_attributes({attr.name: original})
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()


async def test_expired_fetch_response_does_not_confirm_fetch(
    schedule_cluster, monkeypatch
):
    """A response outside the fetch window cannot confirm a later apply."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    assert cluster._sonoff_trvzbl_fetch_request_key == (2, 0x02)
    events = []
    unsubscribe = cluster.on_event(
        zigpy.zcl.AttributeUpdatedEvent.event_type, events.append
    )
    try:
        with mock.patch.object(
            trvzbl.time,
            "monotonic",
            return_value=cluster._sonoff_trvzbl_fetch_deadline + 1,
        ):
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
            assert cluster._sonoff_trvzbl_fetch_request_key is None
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
    finally:
        unsubscribe()

    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == 2000
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch unconfirmed"
    )
    assert not any(
        event.attribute_id == trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR
        and event.value == "fetch loaded"
        for event in events
    )
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()


async def test_fetch_response_at_deadline_is_confirmed(schedule_cluster, monkeypatch):
    """The original fetch window includes its deadline."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    with mock.patch.object(
        trvzbl.time, "monotonic", return_value=cluster._sonoff_trvzbl_fetch_deadline
    ):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch loaded"
    )


@pytest.mark.parametrize("changed", [False, True])
async def test_expired_fetch_preserves_dirty_editor(
    schedule_cluster, monkeypatch, changed
):
    """Keep local edits and avoid a stale fetch status after an expired response."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    await cluster.schedule_fetch()
    value = 2150 if changed else cluster.get(temperature.id)
    await cluster.write_attributes({temperature.name: value})

    with mock.patch.object(
        trvzbl.time, "monotonic", return_value=cluster._sonoff_trvzbl_fetch_deadline + 1
    ):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )

    assert cluster.get(temperature.id) == value
    assert cluster._sonoff_trvzbl_editor_dirty is True
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch superseded" if changed else "fetch unconfirmed"
    )


async def test_expired_fetch_does_not_load_unsupported_times(
    schedule_cluster, monkeypatch
):
    """A late unsupported schedule is reported but cannot confirm the fetch."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    with mock.patch.object(
        trvzbl.time, "monotonic", return_value=cluster._sonoff_trvzbl_fetch_deadline + 1
    ):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 02 02 01 00 00 d0 07 2d 00 66 08")
        )
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "unsupported times (not 30 min steps)"
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key is None


async def test_schedule_fetch_superseded_by_editor_change(
    schedule_cluster, monkeypatch
):
    """Preserve newer editor values while caching a superseded fetch response."""
    cluster = schedule_cluster
    defs = cluster.AttributeDefs
    temperature = defs.schedule_period_1_temperature
    status = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    _mark_editor_loaded(cluster)

    await cluster.schedule_fetch()
    assert cluster.get(status) == "fetch sent"
    deadline = cluster._sonoff_trvzbl_fetch_deadline
    fetch_revision = cluster._sonoff_trvzbl_fetch_editor_revision

    await cluster.write_attributes({temperature.name: 2150})
    assert cluster.get(status) == "fetch superseded"
    assert cluster._sonoff_trvzbl_fetch_deadline == deadline
    assert cluster._sonoff_trvzbl_fetch_editor_revision == fetch_revision

    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))

    assert cluster.get(status) == "fetch superseded"
    assert cluster.get(temperature.id) == 2150
    assert cluster._sonoff_trvzbl_editor_dirty is True
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]


@pytest.mark.parametrize(
    "status", ["not fetched", "fetch loaded", "fetch failed", "apply sent", "applied"]
)
async def test_schedule_editor_change_preserves_other_statuses(
    schedule_cluster, status
):
    """Do not replace unrelated schedule statuses when editing a slot."""
    cluster = schedule_cluster
    cluster._update_attribute(
        trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, status
    )

    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_period_1_temperature.name: 2150}
    )

    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == status


@pytest.mark.parametrize(
    "response",
    [None, "01 00 01 01 02 01 00 00 d0 07", "01 00 02 01 04 01 00 00 d0 07"],
)
async def test_schedule_fetch_cancellation_before_matching_response(
    schedule_cluster, monkeypatch, response
):
    """Clear fetch tracking when an interrupted send has no matching response."""
    cluster = schedule_cluster
    started = asyncio.Event()
    release = asyncio.Event()

    async def send(**kwargs):
        if response is not None:
            _dispatch_schedule_response(cluster, bytes.fromhex(response))
        started.set()
        await release.wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert cluster._sonoff_trvzbl_fetch_state["response_received"] is False
        assert cluster._sonoff_trvzbl_fetch_deadline > 0
        assert cluster._sonoff_trvzbl_fetch_editor_revision == 0

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_fetch_deadline == 0.0
        assert cluster._sonoff_trvzbl_fetch_editor_revision is None
        assert cluster._sonoff_trvzbl_fetch_request_key is None
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch unconfirmed"
        )
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch unconfirmed"
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_schedule_fetch_cancellation_after_matching_response(
    schedule_cluster, monkeypatch
):
    """Preserve a confirmed response when cancellation follows its arrival."""
    cluster = schedule_cluster
    started = asyncio.Event()
    release = asyncio.Event()

    async def send(**kwargs):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
        started.set()
        await release.wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster._sonoff_trvzbl_fetch_deadline == 0
        assert cluster._sonoff_trvzbl_fetch_editor_revision is None

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_fetch_deadline == 0
        assert cluster._sonoff_trvzbl_fetch_editor_revision is None
        assert cluster._sonoff_trvzbl_fetch_state is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch loaded"
        )
        assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
        assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == (
            2000
        )
        assert (2, 0x02) in cluster._sonoff_trvzbl_schedule_cache
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("response", ["matching", "other_group", "other_day", "none"])
async def test_schedule_fetch_transport_error_respects_matching_response(
    schedule_cluster, monkeypatch, response
):
    """Only a matching response prevents transport failure from replacing its status."""
    cluster = schedule_cluster
    payloads = {
        "matching": "01 00 02 01 02 01 00 00 d0 07",
        "other_group": "01 00 01 01 02 01 00 00 d0 07",
        "other_day": "01 00 02 01 04 01 00 00 d0 07",
    }

    async def send(**kwargs):
        if response != "none":
            _dispatch_schedule_response(cluster, bytes.fromhex(payloads[response]))
        raise RuntimeError("transport failed")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_fetch()

    status = cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
    assert status == ("fetch loaded" if response == "matching" else "fetch failed")
    assert cluster._sonoff_trvzbl_fetch_deadline == 0
    assert cluster._sonoff_trvzbl_fetch_editor_revision is None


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
    assert 2 not in cluster._sonoff_trvzbl_uncertain_schedule_groups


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
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups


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
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups


@pytest.mark.parametrize("timeout_phase", ["transport", "ack"])
@pytest.mark.parametrize("status", [0, 1])
async def test_schedule_apply_ignores_ack_after_timeout(
    schedule_cluster, monkeypatch, timeout_phase, status
):
    """A late write response cannot confirm an expired apply."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    cluster._update_attribute(temperature.id, 2150)
    cluster._sonoff_trvzbl_editor_dirty = True

    async def send(**kwargs):
        if timeout_phase == "transport":
            await asyncio.Event().wait()

    send_mock = mock.AsyncMock(side_effect=send)
    monkeypatch.setattr(cluster, "schedule_group_raw", send_mock)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_TRANSPORT_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS", 0.02)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cluster.schedule_apply(), timeout=1)

    _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_editor_dirty
    assert cluster.get(temperature.id) == 2150
    assert (2, 0x02) not in cluster._sonoff_trvzbl_schedule_cache
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )
    with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
        await cluster.schedule_apply()
    send_mock.assert_awaited_once()


@pytest.mark.parametrize("stalled_call", [1, 2])
@pytest.mark.parametrize("suppress_cancellation", [False, True])
async def test_schedule_apply_transport_deadline(
    schedule_cluster, monkeypatch, stalled_call, suppress_cancellation
):
    """A stalled write or readback is unconfirmed and releases the operation lock."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    cluster._sonoff_trvzbl_editor_dirty = True
    if stalled_call == 2:
        cluster._sonoff_trvzbl_uncertain_schedule_groups.add(2)
    calls = 0

    async def send(**kwargs):
        nonlocal calls
        calls += 1
        if calls == stalled_call:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if not suppress_cancellation:
                    raise

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_TRANSPORT_TIMEOUT_SECONDS", 0.02)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cluster.schedule_apply(), timeout=1)

    assert calls == stalled_call
    assert not cluster._sonoff_trvzbl_op_lock.locked()
    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_editor_dirty
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )
    await asyncio.wait_for(cluster.schedule_fetch(), timeout=1)
    assert calls == stalled_call + 1


@pytest.mark.parametrize("status", [0, 1])
async def test_schedule_apply_transport_timeout_after_ack(
    schedule_cluster, monkeypatch, status
):
    """A transport deadline does not overwrite an already received ACK."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)

    async def send(**kwargs):
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))
        await asyncio.Event().wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_TRANSPORT_TIMEOUT_SECONDS", 0.02)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cluster.schedule_apply(), timeout=1)

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert 2 not in cluster._sonoff_trvzbl_uncertain_schedule_groups
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply failed" if status else "applied"
    )


@pytest.mark.parametrize("outcome", ["success", "failure"])
@pytest.mark.parametrize("uncertain", [False, True])
async def test_schedule_apply_transport_deadline_when_event_loop_blocked(
    schedule_cluster, monkeypatch, outcome, uncertain
):
    """A late write does not start readback or become a confirmed apply."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    if uncertain:
        cluster._sonoff_trvzbl_uncertain_schedule_groups.add(2)
    calls = 0

    async def send(**kwargs):
        nonlocal calls
        calls += 1
        time.sleep(0.02)
        if outcome == "failure":
            raise RuntimeError("transport failed")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_TRANSPORT_TIMEOUT_SECONDS", 0.005)
    with pytest.raises(RuntimeError if outcome == "failure" else TimeoutError):
        await cluster.schedule_apply()

    assert calls == 1
    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )


async def test_schedule_apply_transport_timeout_before_deadline(
    schedule_cluster, monkeypatch
):
    """An early transport timeout remains a send failure."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(
        cluster,
        "schedule_group_raw",
        mock.AsyncMock(side_effect=TimeoutError("transport timed out")),
    )
    with pytest.raises(TimeoutError, match="transport timed out"):
        await cluster.schedule_apply()

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply failed"
    )


@pytest.mark.parametrize("old_status", [0, 1])
@pytest.mark.parametrize("readback", ["matching", "mismatch", "missing"])
@pytest.mark.parametrize("days", [0x04, 0x06])
async def test_uncertain_schedule_apply_confirms_matching_readback(
    schedule_cluster, monkeypatch, old_status, readback, days
):
    """Ignore old ACKs and confirm an interrupted write only on matching readback."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS", 0)
    with pytest.raises(TimeoutError):
        await cluster.schedule_apply()
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups

    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_editor_day.name: 0x04}
    )
    await cluster.schedule_fetch()
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 04 01 00 00 d0 07"))
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x04)
    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_period_1_temperature.name: 2100}
    )
    monkeypatch.setattr(
        trvzbl,
        "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS",
        0 if readback == "missing" else 10,
    )
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    read_started = asyncio.Event()
    release_read = asyncio.Event()

    async def send(*, data, expect_reply):
        if data[1] == 1:
            write_started.set()
            await release_write.wait()
        else:
            assert data == bytes.fromhex("01 00 02")
            read_started.set()
            await release_read.wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.wait_for(write_started.wait(), timeout=1)
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, old_status)))
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 04 01 00 00 34 08")
        )
        assert cluster._sonoff_trvzbl_editor_dirty
        assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x04)][
            "editor_transitions"
        ] == [(0, 2000)]
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "apply sent"
        )

        release_write.set()
        await asyncio.wait_for(read_started.wait(), timeout=1)
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 34 08")
        )
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 01 01 04 01 00 00 34 08")
        )
        assert not cluster._sonoff_trvzbl_pending_apply["future"].done()
        if readback != "missing":
            temperature = "34 08" if readback == "matching" else "d0 07"
            padding = " 00 00 34 08" if readback == "matching" else ""
            count = "02" if readback == "matching" else "01"
            _dispatch_schedule_response(
                cluster,
                bytes.fromhex(
                    f"01 00 02 {count} {days:02x} 01 00 00 {temperature}{padding}"
                ),
            )
        release_read.set()

        if readback == "missing":
            with pytest.raises(TimeoutError):
                await task
        elif readback == "mismatch":
            with pytest.raises(
                ValueError, match="schedule readback cannot be confirmed"
            ):
                await task
        else:
            await task
        matched = readback == "matching"
        assert (2 in cluster._sonoff_trvzbl_uncertain_schedule_groups) is not matched
        assert cluster._sonoff_trvzbl_editor_dirty is not matched
        assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == (
            2100
        )
        assert cluster._sonoff_trvzbl_editor_loaded_key == (
            (2, 0x04) if matched else None
        )
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (
            (2, 0x04) if matched else None
        )
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "applied" if matched else "apply unconfirmed"
        )
        if matched:
            for day in (0x02, 0x04):
                if days & day:
                    cached = cluster._sonoff_trvzbl_schedule_cache[(2, day)]
                    assert cached["editor_transitions"] == [(0, 2100), (0, 2100)]
                else:
                    assert cluster._sonoff_trvzbl_schedule_cache[(2, day)][
                        "editor_transitions"
                    ] == [(0, 2100)]
            day_attr = cluster.AttributeDefs.schedule_editor_day
            for day in (0x02, 0x04):
                await cluster.write_attributes({day_attr.name: day})
                assert cluster._sonoff_trvzbl_editor_loaded_key == (2, day)
                assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
                assert (
                    cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id)
                    == 2100
                )
        else:
            assert (2, 0x04) not in cluster._sonoff_trvzbl_schedule_cache
        with pytest.raises(ZHAException, match="Schedule fetch cannot be confirmed"):
            await cluster.schedule_apply()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("matched", [False, True])
async def test_cancellation_after_readback_before_wait_resumes(
    schedule_cluster, monkeypatch, matched
):
    """Cancellation preserves the already completed readback result."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    cluster._sonoff_trvzbl_editor_dirty = True
    cluster._sonoff_trvzbl_uncertain_schedule_groups.add(2)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.sleep(0)
        pending = cluster._sonoff_trvzbl_pending_apply
        assert pending["readback_requested"]
        ack = pending["future"]
        assert not ack.done()
        temperature = "f4 01" if matched else "d0 07"
        _dispatch_schedule_response(
            cluster,
            bytes.fromhex(f"01 00 02 01 02 01 00 00 {temperature}"),
        )
        assert ack.done() and not ack.cancelled()
        assert ack.result() == (0 if matched else None)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_pending_apply is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "applied" if matched else "apply unconfirmed"
        )
        assert (2 in cluster._sonoff_trvzbl_uncertain_schedule_groups) is not matched
        assert cluster._sonoff_trvzbl_editor_dirty is not matched
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (
            (2, 0x02) if matched else None
        )
        assert ((2, 0x02) in cluster._sonoff_trvzbl_schedule_cache) is matched
        if matched:
            assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)][
                "editor_transitions"
            ] == [(0, 500)]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups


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
