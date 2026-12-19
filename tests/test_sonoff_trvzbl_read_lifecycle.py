"""Tests for Sonoff TRV-ZBL background reads and thermostat setpoint handling."""

import asyncio
import logging
from types import SimpleNamespace
from unittest import mock

import pytest
from zigpy.exceptions import ControllerException
import zigpy.zcl
from zigpy.zcl import ClusterType, foundation

from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import (
    CustomSonoffCluster,
    SonoffSystemMode,
    SonoffTemporaryMode,
    SonoffThermostat,
)

PRIVATE = CustomSonoffCluster.AttributeDefs
THERMOSTAT = SonoffThermostat.AttributeDefs


def _write_result(status=foundation.Status.SUCCESS):
    """Return a ZCL write result containing one status record."""
    return [[foundation.WriteAttributesStatusRecord(status, 0)]]


@pytest.fixture
async def clusters(zigpy_device_from_v2_quirk):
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
    endpoint = device.endpoints[1]
    private = endpoint.in_clusters[CustomSonoffCluster.cluster_id]
    thermostat = endpoint.in_clusters[SonoffThermostat.cluster_id]

    yield private, thermostat

    private.sonoff_trvzbl_cancel_tasks()


async def _cancel_startup_temporary_mode_read(private):
    """Cancel only the independent temporary-mode startup read."""
    task = private._sonoff_trvzbl_read_tasks.pop("temporary mode", None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_read_coordinator_skips_when_cluster_is_gone(caplog):
    """Stop the coordinator when the cluster reference no longer resolves."""
    caplog.set_level(logging.DEBUG, logger=trvzbl.LOGGER.name)
    state = {
        "label": "temporary mode",
        "attr_name": PRIVATE.temporary_mode.name,
        "priority": False,
        "priority_write_generation": 0,
        "wake_event": asyncio.Event(),
        "due_at": 0,
    }

    await asyncio.wait_for(
        trvzbl._sonoff_trvzbl_read_coordinator(lambda: None, state), timeout=1
    )

    assert not state["read_in_progress"]
    assert "temporary mode read skipped: device is gone" in caplog.text


async def test_read_coordinator_skips_when_device_is_not_alive(clusters, monkeypatch):
    """Stop without reading after the device has left the controller."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    is_alive = mock.Mock(return_value=False)
    read = mock.AsyncMock()
    monkeypatch.setattr(private, "_sonoff_trvzbl_is_alive", is_alive)
    monkeypatch.setattr(private, "read_attributes", read)
    state["due_at"] = 0
    state["wake_event"].set()

    await asyncio.wait_for(task, timeout=1)

    is_alive.assert_called_once_with()
    read.assert_not_awaited()
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_read_coordinator_records_temporary_mode_verification(
    clusters, monkeypatch
):
    """A successful scheduled temporary-mode read records its verification time."""
    private, _ = clusters
    state = private._sonoff_trvzbl_temporary_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["temporary mode"]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: 123.0))
    read = mock.AsyncMock(
        return_value=({PRIVATE.temporary_mode.name: SonoffTemporaryMode.Boost}, {})
    )
    monkeypatch.setattr(private, "read_attributes", read)
    state["due_at"] = 123.0
    state["wake_event"].set()

    await asyncio.wait_for(task, timeout=1)

    read.assert_awaited_once_with([PRIVATE.temporary_mode.name], allow_cache=False)
    assert private._sonoff_trvzbl_mode_verified_at == 123.0
    assert private._sonoff_trvzbl_temporary_mode_read_state is None


async def test_active_schedule_group_refresh_waits_for_operation_lock(
    clusters, monkeypatch
):
    """Do not overlap the uncached active-group read with a schedule operation."""
    private, _ = clusters
    read = mock.AsyncMock(
        return_value=({PRIVATE.weekly_schedule_active_num.name: 2}, {})
    )
    monkeypatch.setattr(private, "read_attributes", read)

    async with private._sonoff_trvzbl_op_lock:
        private._sonoff_trvzbl_schedule_read(
            "active schedule group", PRIVATE.weekly_schedule_active_num, delay=0
        )
        task = private._sonoff_trvzbl_read_tasks["active schedule group"]
        await asyncio.sleep(0)
        assert private._sonoff_trvzbl_active_schedule_group_read_state[
            "read_in_progress"
        ]
        read.assert_not_awaited()

    await asyncio.wait_for(task, timeout=1)
    read.assert_awaited_once_with(
        [PRIVATE.weekly_schedule_active_num.name], allow_cache=False
    )
    assert private._sonoff_trvzbl_active_schedule_group_read_state is None


async def test_read_coordinator_retries_after_transient_exception(
    clusters, monkeypatch, caplog
):
    """Retry an ordinary failed read at its deadline and stop after success."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    caplog.set_level(logging.DEBUG, logger=trvzbl.LOGGER.name)
    first_read = asyncio.Event()
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        calls.append((attributes, allow_cache))
        if len(calls) == 1:
            first_read.set()
            raise RuntimeError("temporary radio error")
        return {PRIVATE.device_work_mode.name: 4}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0]
    state["wake_event"].set()
    await asyncio.wait_for(first_read.wait(), timeout=1)
    assert state["due_at"] == 160.0
    assert not task.done()

    clock[0] = 160.0
    state["wake_event"].set()
    await asyncio.wait_for(task, timeout=1)

    assert calls == [([PRIVATE.device_work_mode.name], False)] * 2
    assert "read attempt 1 failed" in caplog.text
    assert "read success on attempt 2" in caplog.text
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_read_coordinator_stops_ordinary_read_when_controller_unavailable(
    clusters, monkeypatch, caplog
):
    """An ordinary read stops immediately when the controller is unavailable."""
    private, _ = clusters
    state = private._sonoff_trvzbl_temporary_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["temporary mode"]
    read = mock.AsyncMock(side_effect=ControllerException("controller stopped"))
    monkeypatch.setattr(private, "read_attributes", read)
    caplog.set_level(logging.DEBUG, logger=trvzbl.LOGGER.name)
    state["due_at"] = 0
    state["wake_event"].set()

    await asyncio.wait_for(task, timeout=1)

    read.assert_awaited_once_with([PRIVATE.temporary_mode.name], allow_cache=False)
    assert "ApplicationController is not running" in caplog.text
    assert private._sonoff_trvzbl_temporary_mode_read_state is None


async def test_read_coordinator_warns_after_ordinary_reads_return_no_value(
    clusters, monkeypatch, caplog
):
    """Three missing values exhaust ordinary retries without changing the cache."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    caplog.set_level(logging.INFO, logger=trvzbl.LOGGER.name)
    private._update_attribute(PRIVATE.device_work_mode.id, 4)
    read_events = [asyncio.Event() for _ in range(3)]
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        calls.append((attributes, allow_cache))
        read_events[len(calls) - 1].set()
        return {}, {
            PRIVATE.device_work_mode.name: foundation.Status.UNSUPPORTED_ATTRIBUTE
        }

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0]
    for index, read_time in enumerate((100.0, 160.0, 220.0)):
        clock[0] = read_time
        state["wake_event"].set()
        await asyncio.wait_for(read_events[index].wait(), timeout=1)
        if index < 2:
            assert state["due_at"] == read_time + 60.0

    await asyncio.wait_for(task, timeout=1)

    assert calls == [([PRIVATE.device_work_mode.name], False)] * 3
    assert private.get(PRIVATE.device_work_mode.id) == 4
    assert "read failed after 3 attempts; keeping current value" in caplog.text
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


def test_is_alive_requires_device_and_application():
    """Return false when the cluster has no owning device or application."""
    assert not trvzbl.CustomSonoffCluster._sonoff_trvzbl_is_alive(
        SimpleNamespace(endpoint=None)
    )

    device = SimpleNamespace(ieee="device-ieee", application=None)
    cluster = SimpleNamespace(endpoint=SimpleNamespace(device=device))
    assert not trvzbl.CustomSonoffCluster._sonoff_trvzbl_is_alive(cluster)

    device.application = SimpleNamespace(devices={})
    assert not trvzbl.CustomSonoffCluster._sonoff_trvzbl_is_alive(cluster)


def test_is_alive_checks_controller_device_registry():
    """Use the application's device registry to establish liveness."""
    ieee = "device-ieee"
    device = SimpleNamespace(ieee=ieee)
    device.application = SimpleNamespace(devices={ieee: device})
    cluster = SimpleNamespace(endpoint=SimpleNamespace(device=device))

    assert trvzbl.CustomSonoffCluster._sonoff_trvzbl_is_alive(cluster)


def test_is_alive_fails_open_when_registry_lookup_raises():
    """Do not let an exceptional registry lookup break the liveness probe."""

    class BrokenRegistry:
        def __contains__(self, value):
            raise RuntimeError("registry unavailable")

    device = SimpleNamespace(
        ieee="device-ieee", application=SimpleNamespace(devices=BrokenRegistry())
    )
    cluster = SimpleNamespace(endpoint=SimpleNamespace(device=device))

    assert trvzbl.CustomSonoffCluster._sonoff_trvzbl_is_alive(cluster)


def test_start_task_closes_coroutine_without_running_loop(monkeypatch):
    """Close the coroutine and return None when no event loop is available."""
    coroutine = asyncio.sleep(0)
    monkeypatch.setattr(
        trvzbl.asyncio,
        "get_running_loop",
        mock.Mock(side_effect=RuntimeError("no running loop")),
    )

    assert (
        trvzbl.CustomSonoffCluster._sonoff_trvzbl_start_task(
            SimpleNamespace(), coroutine
        )
        is None
    )
    assert coroutine.cr_frame is None


async def test_device_removal_cancels_both_startup_reads(zigpy_device_from_v2_quirk):
    """Cancel both delayed startup reads when the zigpy device is removed."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    private = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    tasks = tuple(private._sonoff_trvzbl_tasks)

    try:
        assert set(private._sonoff_trvzbl_read_tasks) == {
            "temporary mode",
            "device work mode",
        }
        startup_tasks = tuple(private._sonoff_trvzbl_read_tasks.values())
        assert len(startup_tasks) == 2
        await asyncio.sleep(0)
        assert all(not task.done() for task in startup_tasks)

        device.on_remove()

        assert all(task.cancelling() for task in startup_tasks)
        await asyncio.gather(*startup_tasks, return_exceptions=True)
        assert all(task.cancelled() for task in startup_tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_start_task_tracks_and_cancels_pending_task(clusters):
    """Track a background task and cancel it during cluster cleanup."""
    private, _ = clusters
    task = private._sonoff_trvzbl_start_task(asyncio.sleep(3600))

    assert task in private._sonoff_trvzbl_tasks

    private.sonoff_trvzbl_cancel_tasks()
    await asyncio.sleep(0)

    assert task.cancelled()
    assert private._sonoff_trvzbl_tasks == set()
    assert private._sonoff_trvzbl_read_tasks == {}


def test_schedule_read_skips_an_existing_pending_read(clusters, monkeypatch):
    """Do not create a duplicate delayed read for the same kind."""
    private, _ = clusters
    pending = mock.Mock()
    pending.done.return_value = False
    private._sonoff_trvzbl_read_tasks["temporary mode"] = pending
    start_task = mock.Mock()
    monkeypatch.setattr(private, "_sonoff_trvzbl_start_task", start_task)

    private._sonoff_trvzbl_schedule_read(
        "temporary mode", PRIVATE.temporary_mode, delay=1
    )

    start_task.assert_not_called()


def test_schedule_read_respects_minimum_interval(clusters, monkeypatch):
    """Throttle repeated reads of the same kind within the minimum interval."""
    private, _ = clusters
    private.sonoff_trvzbl_cancel_tasks()
    private._sonoff_trvzbl_last_read_scheduled["temporary mode"] = 100.0
    start_task = mock.Mock()
    monkeypatch.setattr(private, "_sonoff_trvzbl_start_task", start_task)
    monkeypatch.setattr(trvzbl.time, "monotonic", mock.Mock(return_value=105.0))

    private._sonoff_trvzbl_schedule_read(
        "temporary mode", PRIVATE.temporary_mode, delay=1, min_interval=10
    )

    start_task.assert_not_called()


def test_schedule_read_tracks_new_read_task(clusters, monkeypatch):
    """Register a newly scheduled read and remember its scheduling time."""
    private, _ = clusters
    private.sonoff_trvzbl_cancel_tasks()
    private._sonoff_trvzbl_last_read_scheduled.clear()
    task = object()
    created = []

    def start_task(coroutine):
        created.append(coroutine)
        coroutine.close()
        return task

    monkeypatch.setattr(private, "_sonoff_trvzbl_start_task", start_task)
    monkeypatch.setattr(trvzbl.time, "monotonic", mock.Mock(return_value=100.0))

    private._sonoff_trvzbl_schedule_read(
        "temporary mode", PRIVATE.temporary_mode, delay=5, min_interval=10
    )

    assert len(created) == 1
    assert private._sonoff_trvzbl_read_tasks["temporary mode"] is task
    assert private._sonoff_trvzbl_last_read_scheduled["temporary mode"] == 100.0


async def test_priority_work_mode_read_preempts_startup_deadline(clusters, monkeypatch):
    """Wake the existing startup coordinator and read at the new deadline."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    state = private._sonoff_trvzbl_device_work_mode_read_state
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    state["due_at"] = clock[0] + 60
    read_started = asyncio.Event()
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        reads.append((attributes, allow_cache))
        read_started.set()
        return {PRIVATE.device_work_mode.name: 3}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)

    private._sonoff_trvzbl_schedule_device_work_mode_read(
        delay=trvzbl.SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS,
        priority=True,
    )

    assert private._sonoff_trvzbl_read_tasks["device work mode"] is task
    assert not task.cancelled()
    assert state["due_at"] == 105.0
    assert state["priority"]

    clock[0] = 105.0
    state["wake_event"].set()
    await asyncio.wait_for(read_started.wait(), timeout=1)
    await task

    assert reads == [([PRIVATE.device_work_mode.name], False)]
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_setpoint_writes_advance_and_coalesce_both_startup_reads(
    clusters, monkeypatch
):
    """Reuse both startup tasks and read after the last write without overlap."""
    private, thermostat = clusters
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    states = [
        private._sonoff_trvzbl_temporary_mode_read_state,
        private._sonoff_trvzbl_device_work_mode_read_state,
    ]
    tasks = dict(private._sonoff_trvzbl_read_tasks)
    for state in states:
        state["due_at"] = 160.0
    events = {
        PRIVATE.temporary_mode.name: asyncio.Event(),
        PRIVATE.device_work_mode.name: asyncio.Event(),
    }
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        name = attributes[0]
        reads.append((name, clock[0]))
        events[name].set()
        return {name: 1}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    monkeypatch.setattr(
        thermostat, "_is_boost_mode_active", mock.AsyncMock(return_value=False)
    )
    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(),
    ):
        await thermostat.write_attributes(
            {THERMOSTAT.occupied_heating_setpoint.name: 2100}
        )
        clock[0] = 102.0
        await thermostat.write_attributes(
            {THERMOSTAT.occupied_heating_setpoint.name: 2200}
        )

    assert private._sonoff_trvzbl_read_tasks == tasks
    assert [state["due_at"] for state in states] == [105.0, 105.0]
    clock[0] = 105.0
    for state in states:
        state["wake_event"].set()
    for event in events.values():
        await asyncio.wait_for(event.wait(), timeout=1)
        event.clear()
    assert [state["due_at"] for state in states] == [107.0, 107.0]
    clock[0] = 107.0
    for state in states:
        state["wake_event"].set()
    await asyncio.gather(*tasks.values())
    assert sorted(reads) == sorted(
        (name, when) for name in events for when in (105.0, 107.0)
    )


@pytest.mark.parametrize(
    ("kind", "state_attr", "attr_name"),
    [
        (
            "temporary mode",
            "_sonoff_trvzbl_temporary_mode_read_state",
            PRIVATE.temporary_mode.name,
        ),
        (
            "device work mode",
            "_sonoff_trvzbl_device_work_mode_read_state",
            PRIVATE.device_work_mode.name,
        ),
    ],
)
async def test_setpoint_write_during_read_queues_nonoverlapping_followup(
    clusters, monkeypatch, kind, state_attr, attr_name
):
    """Keep an in-flight read and issue a later refresh after a setpoint write."""
    private, _ = clusters
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    state = getattr(private, state_attr)
    task = private._sonoff_trvzbl_read_tasks[kind]
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    followup_started = asyncio.Event()
    active = 0
    max_active = 0
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        nonlocal active, max_active
        if attributes[0] != attr_name:
            return {attributes[0]: 1}, {}
        active += 1
        max_active = max(max_active, active)
        calls.append(clock[0])
        try:
            if len(calls) == 1:
                first_started.set()
                await release_first.wait()
            else:
                followup_started.set()
            return {attr_name: 1}, {}
        finally:
            active -= 1

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0]
    state["wake_event"].set()
    await asyncio.wait_for(first_started.wait(), timeout=1)
    private.sonoff_trvzbl_on_setpoint_written()
    private.sonoff_trvzbl_on_setpoint_written()
    assert private._sonoff_trvzbl_read_tasks[kind] is task
    assert calls == [100.0]

    clock[0] = 105.0
    release_first.set()
    await asyncio.wait_for(followup_started.wait(), timeout=1)
    await task
    assert calls == [100.0, 105.0]
    assert max_active == 1


async def test_device_removal_cancels_both_inflight_priority_reads(
    clusters, monkeypatch
):
    """Device teardown cancels both reads and any queued post-write refreshes."""
    private, _ = clusters
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    states = [
        private._sonoff_trvzbl_temporary_mode_read_state,
        private._sonoff_trvzbl_device_work_mode_read_state,
    ]
    tasks = tuple(private._sonoff_trvzbl_read_tasks.values())
    events = {
        PRIVATE.temporary_mode.name: asyncio.Event(),
        PRIVATE.device_work_mode.name: asyncio.Event(),
    }
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        calls.append(attributes[0])
        events[attributes[0]].set()
        await asyncio.Event().wait()

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    for state in states:
        state["due_at"] = 100.0
        state["wake_event"].set()
    for event in events.values():
        await asyncio.wait_for(event.wait(), timeout=1)
    private.sonoff_trvzbl_on_setpoint_written()
    private.endpoint.device.on_remove()
    await asyncio.gather(*tasks, return_exceptions=True)

    assert all(task.cancelled() for task in tasks)
    assert sorted(calls) == sorted(events)
    assert private._sonoff_trvzbl_read_tasks == {}
    assert private._sonoff_trvzbl_temporary_mode_read_state is None
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_failed_work_mode_retry_is_not_pulled_into_the_past(
    clusters, monkeypatch
):
    """A later write keeps a scheduled retry rather than using an expired bound."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    state["due_at"] = 160.0
    events = [asyncio.Event() for _ in range(3)]
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        calls.append(clock[0])
        events[len(calls) - 1].set()
        return ({PRIVATE.device_work_mode.name: 1}, {}) if len(calls) > 1 else ({}, {})

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)
    clock[0] = 105.0
    state["wake_event"].set()
    await asyncio.wait_for(events[0].wait(), timeout=1)
    assert state["due_at"] == state["next_bounded_read_at"] == 110.0

    clock[0] = 106.0
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)
    assert state["due_at"] == state["next_bounded_read_at"] == 110.0
    assert calls == [105.0]
    for index, when in enumerate((110.0, 111.0), start=1):
        clock[0] = when
        state["wake_event"].set()
        await asyncio.wait_for(events[index].wait(), timeout=1)
    await task
    assert calls == [105.0, 110.0, 111.0]


async def test_startup_work_mode_read_checks_liveness_after_its_delay(
    clusters, monkeypatch
):
    """Wait for the startup deadline before deciding whether the device is alive."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl.time, "monotonic", lambda: clock[0])
    alive = [False]
    is_alive = mock.Mock(side_effect=lambda: alive[0])
    monkeypatch.setattr(private, "_sonoff_trvzbl_is_alive", is_alive)
    read_started = asyncio.Event()
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        reads.append((tuple(attributes), allow_cache))
        read_started.set()
        return {PRIVATE.device_work_mode.name: 3}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = 105.0
    state["wake_event"].set()
    await asyncio.sleep(0)
    assert not is_alive.called

    alive[0] = True
    clock[0] = 105.0
    state["wake_event"].set()
    await asyncio.wait_for(read_started.wait(), timeout=1)
    await task

    is_alive.assert_called_once_with()
    assert reads == [((PRIVATE.device_work_mode.name,), False)]
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_priority_work_mode_reads_are_bounded_and_follow_final_write(
    clusters, monkeypatch
):
    """Keep refreshing through a write burst, then read after its final write."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    state["due_at"] = clock[0] + 60
    read_events = [asyncio.Event() for _ in range(4)]
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        reads.append((attributes, allow_cache))
        read_events[len(reads) - 1].set()
        return {PRIVATE.device_work_mode.name: 3}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)
    clock[0] = 104.0
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)

    assert state["next_bounded_read_at"] == 105.0
    assert state["last_priority_write_at"] == 104.0
    assert state["due_at"] == 105.0

    for read_index, (read_time, write_time, next_deadline) in enumerate(
        [
            (105.0, None, 109.0),
            (109.0, 108.0, 113.0),
            (113.0, 112.0, 117.0),
            (117.0, None, None),
        ]
    ):
        if write_time is not None:
            clock[0] = write_time
            private._sonoff_trvzbl_schedule_device_work_mode_read(
                delay=5, priority=True
            )
        clock[0] = read_time
        state["wake_event"].set()
        await asyncio.wait_for(read_events[read_index].wait(), timeout=1)
        if next_deadline is not None:
            assert state["due_at"] == next_deadline

    await task

    assert reads == [([PRIVATE.device_work_mode.name], False)] * 4
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_controller_exception_keeps_pending_priority_work_mode_read(
    clusters, monkeypatch
):
    """Retry a priority read after an in-flight read loses its controller."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [200.0]
    monkeypatch.setattr(trvzbl.time, "monotonic", lambda: clock[0])
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    retry_started = asyncio.Event()
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        calls.append((tuple(attributes), allow_cache))
        if len(calls) == 1:
            first_started.set()
            await release_first.wait()
            raise ControllerException("controller stopped")
        retry_started.set()
        return {PRIVATE.device_work_mode.name: 3}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0]
    state["wake_event"].set()
    await asyncio.wait_for(first_started.wait(), timeout=1)

    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)
    release_first.set()
    await asyncio.sleep(0)

    assert not task.done()
    assert private._sonoff_trvzbl_device_work_mode_read_state is state
    assert state["due_at"] == 205.0
    assert not state["read_in_progress"]

    clock[0] = 205.0
    state["wake_event"].set()
    await asyncio.wait_for(retry_started.wait(), timeout=1)
    await task

    assert calls == [
        ((PRIVATE.device_work_mode.name,), False),
        ((PRIVATE.device_work_mode.name,), False),
    ]
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_controller_retry_resets_after_new_system_mode_write(
    clusters, monkeypatch
):
    """A new successful mode write gets a fresh delayed retry cycle."""
    private, thermostat = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    read_events = [asyncio.Event() for _ in range(4)]
    read_times = []

    async def read_attributes(attributes, *, allow_cache):
        read_times.append(clock[0])
        read_events[len(read_times) - 1].set()
        raise ControllerException("controller stopped")

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0] + 60
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)

    clock[0] = 105.0
    state["wake_event"].set()
    await asyncio.wait_for(read_events[0].wait(), timeout=1)
    await asyncio.sleep(0)

    assert state["due_at"] == 110.0
    assert state["next_bounded_read_at"] == 110.0

    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(),
    ):
        result = await thermostat.write_attributes(
            {THERMOSTAT.system_mode.name: SonoffSystemMode.Auto}
        )

    assert result[0][0].status == foundation.Status.SUCCESS
    assert state["due_at"] == 110.0
    await asyncio.sleep(0)
    assert read_times == [105.0]
    assert not task.done()

    for read_index, read_time, next_deadline in (
        (1, 110.0, 115.0),
        (2, 115.0, 120.0),
    ):
        clock[0] = read_time
        state["wake_event"].set()
        await asyncio.wait_for(read_events[read_index].wait(), timeout=1)
        await asyncio.sleep(0)
        assert state["due_at"] == next_deadline
        assert not task.done()

    clock[0] = 120.0
    state["wake_event"].set()
    await asyncio.wait_for(read_events[3].wait(), timeout=1)
    await task

    assert read_times == [105.0, 110.0, 115.0, 120.0]
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_priority_work_mode_read_stops_after_three_controller_exceptions(
    clusters, monkeypatch
):
    """Clear coordinator state after its three controller-unavailable attempts."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl.time, "monotonic", lambda: clock[0])
    read_events = [asyncio.Event() for _ in range(3)]
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        reads.append((tuple(attributes), allow_cache))
        read_events[len(reads) - 1].set()
        raise ControllerException("controller stopped")

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)

    for attempt, read_time in enumerate((105.0, 110.0, 115.0)):
        clock[0] = read_time
        state["wake_event"].set()
        await asyncio.wait_for(read_events[attempt].wait(), timeout=1)
        if attempt < 2:
            assert state["due_at"] == read_time + 5.0
            assert private._sonoff_trvzbl_device_work_mode_read_state is state

    await task

    assert reads == [((PRIVATE.device_work_mode.name,), False)] * 3
    assert task.done()
    assert private._sonoff_trvzbl_device_work_mode_read_state is None
    assert "device work mode" not in private._sonoff_trvzbl_read_tasks


async def test_priority_work_mode_write_during_read_queues_one_followup(
    clusters, monkeypatch
):
    """Do not cancel or overlap a read; coalesce writes into one follow-up."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [200.0]
    monkeypatch.setattr(trvzbl.time, "monotonic", lambda: clock[0])
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()
    active_reads = 0
    max_active_reads = 0
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        nonlocal active_reads, max_active_reads
        reads.append((tuple(attributes), allow_cache))
        active_reads += 1
        max_active_reads = max(max_active_reads, active_reads)
        try:
            if len(reads) == 1:
                first_started.set()
                await release_first.wait()
            else:
                second_started.set()
            return {PRIVATE.device_work_mode.name: 3}, {}
        finally:
            active_reads -= 1

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0]
    state["wake_event"].set()
    await asyncio.wait_for(first_started.wait(), timeout=1)

    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)

    assert len(reads) == 1
    assert state["read_in_progress"]
    release_first.set()
    clock[0] = 205.0
    await asyncio.wait_for(second_started.wait(), timeout=1)
    await task

    assert reads == [
        ((PRIVATE.device_work_mode.name,), False),
        ((PRIVATE.device_work_mode.name,), False),
    ]
    assert max_active_reads == 1
    assert not state["read_in_progress"]
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_work_mode_coordinator_cancellation_while_waiting_allows_reschedule(
    clusters,
):
    """Clear coordinator state on cancellation and safely schedule it again."""
    private, _ = clusters
    old_task = private._sonoff_trvzbl_read_tasks["device work mode"]

    private.sonoff_trvzbl_cancel_tasks()
    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=3600)
    new_coordinator = private._sonoff_trvzbl_read_tasks["device work mode"]
    new_state = private._sonoff_trvzbl_device_work_mode_read_state
    await asyncio.gather(old_task, return_exceptions=True)
    await asyncio.sleep(0)

    assert new_coordinator is not old_task
    assert private._sonoff_trvzbl_device_work_mode_read_state is new_state

    private.sonoff_trvzbl_cancel_tasks()
    await asyncio.gather(new_coordinator, return_exceptions=True)
    await asyncio.sleep(0)
    assert private._sonoff_trvzbl_device_work_mode_read_state is None
    assert private._sonoff_trvzbl_read_tasks == {}
    assert private._sonoff_trvzbl_tasks == set()


async def test_work_mode_coordinator_cancellation_during_read_allows_reschedule(
    clusters, monkeypatch
):
    """Cancel an in-flight coordinator cleanly without blocking its replacement."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    old_task = private._sonoff_trvzbl_read_tasks["device work mode"]
    read_started = asyncio.Event()
    read_cancelled = asyncio.Event()
    replacement_read_started = asyncio.Event()
    calls = []

    async def read_attributes(attributes, *, allow_cache):
        calls.append((tuple(attributes), allow_cache))
        if len(calls) == 1:
            read_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                read_cancelled.set()
        replacement_read_started.set()
        return {PRIVATE.device_work_mode.name: 3}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = trvzbl.time.monotonic()
    state["wake_event"].set()
    await asyncio.wait_for(read_started.wait(), timeout=1)

    private.sonoff_trvzbl_cancel_tasks()
    await asyncio.gather(old_task, return_exceptions=True)
    await asyncio.sleep(0)

    assert read_cancelled.is_set()
    assert private._sonoff_trvzbl_device_work_mode_read_state is None
    assert private._sonoff_trvzbl_read_tasks == {}
    assert private._sonoff_trvzbl_tasks == set()

    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=3600)
    replacement = private._sonoff_trvzbl_read_tasks["device work mode"]
    replacement_state = private._sonoff_trvzbl_device_work_mode_read_state
    replacement_state["due_at"] = trvzbl.time.monotonic()
    replacement_state["wake_event"].set()
    await asyncio.wait_for(replacement_read_started.wait(), timeout=1)
    await replacement

    assert calls == [
        ((PRIVATE.device_work_mode.name,), False),
        ((PRIVATE.device_work_mode.name,), False),
    ]
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_work_mode_coordinator_retries_ordinary_read_failures(
    clusters, monkeypatch
):
    """Retain startup retry count and delay in the shared coordinator."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    state = private._sonoff_trvzbl_device_work_mode_read_state
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    clock = [100.0]
    monkeypatch.setattr(trvzbl.time, "monotonic", lambda: clock[0])
    read_events = [asyncio.Event() for _ in range(3)]
    reads = []

    async def read_attributes(attributes, *, allow_cache):
        reads.append((tuple(attributes), allow_cache))
        read_events[len(reads) - 1].set()
        if len(reads) < 3:
            return {}, {}
        return {PRIVATE.device_work_mode.name: 3}, {}

    monkeypatch.setattr(private, "read_attributes", read_attributes)
    state["due_at"] = clock[0]
    state["wake_event"].set()
    await asyncio.wait_for(read_events[0].wait(), timeout=1)
    assert state["due_at"] == 160.0

    clock[0] = 160.0
    state["wake_event"].set()
    await asyncio.wait_for(read_events[1].wait(), timeout=1)
    assert state["due_at"] == 220.0

    clock[0] = 220.0
    state["wake_event"].set()
    await asyncio.wait_for(read_events[2].wait(), timeout=1)
    await task

    assert reads == [((PRIVATE.device_work_mode.name,), False)] * 3
    assert private._sonoff_trvzbl_device_work_mode_read_state is None


async def test_priority_work_mode_read_bypasses_throttle_but_ordinary_read_does_not(
    clusters, monkeypatch
):
    """Only a successful-write priority request bypasses the refresh throttle."""
    private, _ = clusters
    private.sonoff_trvzbl_cancel_tasks()
    private._sonoff_trvzbl_last_read_scheduled["device work mode"] = 99.0
    monkeypatch.setattr(trvzbl.time, "monotonic", mock.Mock(return_value=100.0))

    private._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, min_interval=30)
    assert "device work mode" not in private._sonoff_trvzbl_read_tasks

    private._sonoff_trvzbl_schedule_device_work_mode_read(
        delay=5, min_interval=30, priority=True
    )
    task = private._sonoff_trvzbl_read_tasks["device work mode"]
    assert not task.done()
    assert private._sonoff_trvzbl_device_work_mode_read_state["due_at"] == 105.0


async def test_system_mode_write_schedules_priority_read_only_on_success(
    clusters, monkeypatch
):
    """Schedule the device-confirmed refresh only after a successful ZCL write."""
    private, thermostat = clusters
    attr = THERMOSTAT.system_mode
    refresh = mock.Mock()
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_device_work_mode_read", refresh
    )

    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(),
    ):
        result = await thermostat.write_attributes({attr.name: SonoffSystemMode.Auto})

    assert result[0][0].status == foundation.Status.SUCCESS
    refresh.assert_called_once_with(delay=5, priority=True)

    refresh.reset_mock()
    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(foundation.Status.FAILURE),
    ):
        result = await thermostat.write_attributes({attr.id: SonoffSystemMode.Manual})

    assert result[0][0].status == foundation.Status.FAILURE
    refresh.assert_not_called()

    with (
        mock.patch.object(
            zigpy.zcl.Cluster,
            "write_attributes",
            autospec=True,
            side_effect=RuntimeError("write failed"),
        ),
        pytest.raises(RuntimeError, match="write failed"),
    ):
        await thermostat.write_attributes({attr.name: SonoffSystemMode.Off})

    refresh.assert_not_called()


def test_on_setpoint_written_clears_pre_temporary_state_and_schedules_refresh(
    clusters, monkeypatch
):
    """Clear the restoration snapshot and refresh both reported operating modes."""
    private, _ = clusters
    private._sonoff_trvzbl_pre_temporary_state = {
        "occupied_heating_setpoint": 2100,
        "system_mode": SonoffSystemMode.Auto,
    }
    temporary_read = mock.Mock()
    work_mode_read = mock.Mock()
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_temporary_mode_read", temporary_read
    )
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_device_work_mode_read", work_mode_read
    )

    private.sonoff_trvzbl_on_setpoint_written()

    assert private._sonoff_trvzbl_pre_temporary_state is None
    temporary_read.assert_called_once_with(delay=5, priority=True)
    work_mode_read.assert_called_once_with(delay=5, priority=True)


async def test_is_boost_active_uses_recent_verified_cache(clusters, monkeypatch):
    """Use a recently verified mode without issuing another Zigbee read."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    attr = PRIVATE.temporary_mode
    private._update_attribute(attr.id, SonoffTemporaryMode.Boost)
    private._sonoff_trvzbl_mode_verified_at = 100.0
    read = mock.AsyncMock()
    monkeypatch.setattr(private, "read_attributes", read)
    monkeypatch.setattr(trvzbl.time, "monotonic", mock.Mock(return_value=101.0))

    assert await private.sonoff_trvzbl_is_boost_active() is True
    read.assert_not_awaited()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (SonoffTemporaryMode.Boost, True),
        (SonoffTemporaryMode.Timer, False),
    ],
)
async def test_is_boost_active_refreshes_stale_mode(
    clusters, monkeypatch, mode, expected
):
    """Read and cache the actual mode after the verification TTL expires."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    attr = PRIVATE.temporary_mode
    read = mock.AsyncMock(return_value=({attr.name: mode}, {}))
    monkeypatch.setattr(private, "read_attributes", read)
    monkeypatch.setattr(trvzbl.time, "monotonic", mock.Mock(return_value=500.0))

    assert await private.sonoff_trvzbl_is_boost_active() is expected

    read.assert_awaited_once_with([attr.name], allow_cache=False)
    assert private.get(attr.id) == mode
    assert private._sonoff_trvzbl_mode_verified_at == 500.0


async def test_is_boost_active_returns_unknown_on_read_exception(
    clusters, monkeypatch, caplog
):
    """Return an unknown state when the mode read itself fails."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    attr = PRIVATE.temporary_mode
    read = mock.AsyncMock(side_effect=RuntimeError("radio unavailable"))
    monkeypatch.setattr(private, "read_attributes", read)

    assert await private.sonoff_trvzbl_is_boost_active() is None
    read.assert_awaited_once_with([attr.name], allow_cache=False)
    assert "radio unavailable" in caplog.text


async def test_is_boost_active_returns_unknown_on_missing_read_value(
    clusters, monkeypatch, caplog
):
    """Return an unknown state when the device returns no value."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    attr = PRIVATE.temporary_mode
    read = mock.AsyncMock(return_value=({}, {}))
    monkeypatch.setattr(private, "read_attributes", read)

    assert await private.sonoff_trvzbl_is_boost_active() is None
    read.assert_awaited_once_with([attr.name], allow_cache=False)
    assert "read returned no value" in caplog.text


async def test_capture_pre_temporary_state_keeps_cached_state_on_mode_read_error(
    clusters, monkeypatch, caplog
):
    """Continue with cached thermostat values when temporary-mode verification fails."""
    caplog.set_level(logging.DEBUG)
    private, thermostat = clusters
    await _cancel_startup_temporary_mode_read(private)
    private._update_attribute(PRIVATE.temporary_mode.id, SonoffTemporaryMode.None_)
    thermostat._update_attribute(THERMOSTAT.occupied_heating_setpoint.id, 2050)
    thermostat._update_attribute(THERMOSTAT.system_mode.id, SonoffSystemMode.Auto)
    read = mock.AsyncMock(side_effect=RuntimeError("read timeout"))
    monkeypatch.setattr(private, "read_attributes", read)

    await private._sonoff_trvzbl_capture_pre_temporary_state()

    read.assert_awaited_once_with(
        [PRIVATE.temporary_mode.name], allow_cache=False, manufacturer=None
    )
    assert private._sonoff_trvzbl_pre_temporary_state == {
        "occupied_heating_setpoint": 2050,
        "system_mode": SonoffSystemMode.Auto,
    }
    assert "temporary mode verification read failed" in caplog.text


async def test_capture_pre_temporary_state_skips_snapshot_when_already_temporary(
    clusters, monkeypatch
):
    """Keep the restoration snapshot when Boost or Timer is already active."""
    private, thermostat = clusters
    await _cancel_startup_temporary_mode_read(private)
    private._sonoff_trvzbl_pre_temporary_state = {"occupied_heating_setpoint": 2000}
    read = mock.AsyncMock(
        return_value=({PRIVATE.temporary_mode.name: SonoffTemporaryMode.Boost}, {})
    )
    thermostat_read = mock.AsyncMock()
    monkeypatch.setattr(private, "read_attributes", read)
    monkeypatch.setattr(thermostat, "read_attributes", thermostat_read)

    await private._sonoff_trvzbl_capture_pre_temporary_state()

    assert private._sonoff_trvzbl_pre_temporary_state == {
        "occupied_heating_setpoint": 2000
    }
    read.assert_awaited_once_with(
        [PRIVATE.temporary_mode.name], allow_cache=False, manufacturer=None
    )
    thermostat_read.assert_not_awaited()


async def test_capture_pre_temporary_state_returns_without_thermostat_cluster(
    clusters, monkeypatch
):
    """Leave the restoration snapshot untouched when Thermostat is unavailable."""
    private, _ = clusters
    await _cancel_startup_temporary_mode_read(private)
    private.endpoint.in_clusters.pop(SonoffThermostat.cluster_id)
    private._sonoff_trvzbl_pre_temporary_state = {"existing": True}
    monkeypatch.setattr(
        private,
        "read_attributes",
        mock.AsyncMock(
            return_value=({PRIVATE.temporary_mode.name: SonoffTemporaryMode.None_}, {})
        ),
    )

    await private._sonoff_trvzbl_capture_pre_temporary_state()

    private.read_attributes.assert_awaited_once_with(
        [PRIVATE.temporary_mode.name], allow_cache=False, manufacturer=None
    )
    assert private._sonoff_trvzbl_pre_temporary_state == {"existing": True}


async def test_capture_pre_temporary_state_reads_missing_thermostat_values(
    clusters, monkeypatch
):
    """Read missing setpoint and system mode before storing the restoration snapshot."""
    private, thermostat = clusters
    await _cancel_startup_temporary_mode_read(private)
    thermostat._attr_cache.remove(THERMOSTAT.occupied_heating_setpoint)
    thermostat._attr_cache.remove(THERMOSTAT.system_mode)
    read = mock.AsyncMock(
        return_value=(
            {
                THERMOSTAT.occupied_heating_setpoint.name: 2125,
                THERMOSTAT.system_mode.name: SonoffSystemMode.Manual,
            },
            {},
        )
    )
    monkeypatch.setattr(thermostat, "read_attributes", read)
    monkeypatch.setattr(
        private,
        "read_attributes",
        mock.AsyncMock(
            return_value=({PRIVATE.temporary_mode.name: SonoffTemporaryMode.None_}, {})
        ),
    )

    await private._sonoff_trvzbl_capture_pre_temporary_state(manufacturer=0x1234)

    private.read_attributes.assert_awaited_once_with(
        [PRIVATE.temporary_mode.name],
        allow_cache=False,
        manufacturer=0x1234,
    )
    read.assert_awaited_once_with(
        [
            THERMOSTAT.occupied_heating_setpoint.name,
            THERMOSTAT.system_mode.name,
        ],
        allow_cache=False,
        manufacturer=0x1234,
    )
    assert private._sonoff_trvzbl_pre_temporary_state == {
        "occupied_heating_setpoint": 2125,
        "system_mode": SonoffSystemMode.Manual,
    }


async def test_capture_pre_temporary_state_handles_thermostat_read_error(
    clusters, monkeypatch, caplog
):
    """Store unknown restoration values when the thermostat read fails."""
    private, thermostat = clusters
    await _cancel_startup_temporary_mode_read(private)
    thermostat._attr_cache.remove(THERMOSTAT.occupied_heating_setpoint)
    thermostat._attr_cache.remove(THERMOSTAT.system_mode)
    monkeypatch.setattr(
        thermostat,
        "read_attributes",
        mock.AsyncMock(side_effect=RuntimeError("radio timeout")),
    )
    monkeypatch.setattr(
        private,
        "read_attributes",
        mock.AsyncMock(
            return_value=({PRIVATE.temporary_mode.name: SonoffTemporaryMode.None_}, {})
        ),
    )

    await private._sonoff_trvzbl_capture_pre_temporary_state()

    private.read_attributes.assert_awaited_once_with(
        [PRIVATE.temporary_mode.name], allow_cache=False, manufacturer=None
    )
    assert private._sonoff_trvzbl_pre_temporary_state == {
        "occupied_heating_setpoint": None,
        "system_mode": None,
    }
    assert "pre-temporary state read failed" in caplog.text


async def test_thermostat_boost_check_returns_unknown_without_private_cluster(
    clusters, caplog
):
    """Return an unknown state when the private cluster is unavailable."""
    _, thermostat = clusters
    thermostat.endpoint.in_clusters.pop(CustomSonoffCluster.cluster_id)

    assert await thermostat._is_boost_mode_active() is None
    assert "private cluster 0xFC11 is not available" in caplog.text


async def test_send_setpoint_signal_uses_cached_setpoint(clusters):
    """Send the cached setpoint and mirror it after a successful write."""
    _, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    thermostat._update_attribute(attr.id, 2150)

    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(),
    ) as write:
        result = await thermostat.sonoff_trvzbl_send_setpoint_signal()

    assert result == 2150
    assert thermostat.get(attr.id) == 2150
    write.assert_awaited_once()
    assert write.await_args.args[1] == {attr.name: 2150}


async def test_send_setpoint_signal_reads_setpoint_when_cache_is_empty(clusters):
    """Fetch the setpoint when the cluster has no cached value."""
    _, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    read = mock.AsyncMock(return_value=({attr.name: 2200}, {}))

    with (
        mock.patch.object(thermostat, "read_attributes", read),
        mock.patch.object(
            zigpy.zcl.Cluster,
            "write_attributes",
            autospec=True,
            return_value=_write_result(),
        ),
    ):
        result = await thermostat.sonoff_trvzbl_send_setpoint_signal(
            manufacturer=0x1234
        )

    assert result == 2200
    read.assert_awaited_once_with([attr.name], allow_cache=False, manufacturer=0x1234)


async def test_send_setpoint_signal_fails_when_setpoint_cannot_be_read(
    clusters, monkeypatch
):
    """Refuse to send an exit signal when no current setpoint can be determined."""
    _, thermostat = clusters
    read = mock.AsyncMock(return_value=({}, {}))
    monkeypatch.setattr(thermostat, "read_attributes", read)

    with pytest.raises(
        ValueError, match="cannot determine the current occupied_heating_setpoint"
    ):
        await thermostat.sonoff_trvzbl_send_setpoint_signal()


async def test_send_setpoint_signal_raises_when_device_rejects_write(clusters):
    """Raise an error rather than pretending a rejected setpoint write succeeded."""
    _, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    thermostat._update_attribute(attr.id, 2100)

    with (
        mock.patch.object(
            zigpy.zcl.Cluster,
            "write_attributes",
            autospec=True,
            return_value=_write_result(foundation.Status.FAILURE),
        ),
        pytest.raises(
            ValueError, match="device rejected occupied_heating_setpoint write"
        ),
    ):
        await thermostat.sonoff_trvzbl_send_setpoint_signal()


async def test_thermostat_setpoint_write_is_blocked_during_boost(clusters, monkeypatch):
    """Block target-temperature changes while Boost is active."""
    _, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    monkeypatch.setattr(
        thermostat, "_is_boost_mode_active", mock.AsyncMock(return_value=True)
    )

    with (
        mock.patch.object(
            zigpy.zcl.Cluster, "write_attributes", autospec=True
        ) as write,
        pytest.raises(ValueError, match="cannot be changed while Boost mode is active"),
    ):
        await thermostat.write_attributes({attr.name: 2210})

    write.assert_not_awaited()


async def test_definition_keyed_setpoint_is_blocked_during_boost(clusters, monkeypatch):
    """Definition-keyed setpoints must pass the same Boost guard."""
    _, thermostat = clusters
    monkeypatch.setattr(
        thermostat, "_is_boost_mode_active", mock.AsyncMock(return_value=True)
    )
    with (
        mock.patch.object(
            zigpy.zcl.Cluster, "write_attributes", autospec=True
        ) as write,
        pytest.raises(ValueError, match="cannot be changed while Boost mode is active"),
    ):
        await thermostat.write_attributes({THERMOSTAT.occupied_heating_setpoint: 2210})
    write.assert_not_awaited()


@pytest.mark.parametrize(
    "status", [foundation.Status.SUCCESS, foundation.Status.FAILURE]
)
async def test_definition_keyed_thermostat_writes_schedule_only_on_success(
    clusters, monkeypatch, status
):
    """Refresh both modes for a successful setpoint and work mode for a mode write."""
    private, thermostat = clusters
    monkeypatch.setattr(
        thermostat, "_is_boost_mode_active", mock.AsyncMock(return_value=False)
    )
    temporary = mock.Mock()
    work = mock.Mock()
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_temporary_mode_read", temporary
    )
    monkeypatch.setattr(private, "_sonoff_trvzbl_schedule_device_work_mode_read", work)
    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(status),
    ):
        await thermostat.write_attributes({THERMOSTAT.occupied_heating_setpoint: 2210})
        await thermostat.write_attributes(
            {THERMOSTAT.system_mode: SonoffSystemMode.Auto}
        )

    if status == foundation.Status.SUCCESS:
        temporary.assert_called_once_with(delay=5, priority=True)
        assert work.call_args_list == [
            mock.call(delay=5, priority=True),
            mock.call(delay=5, priority=True),
        ]
    else:
        temporary.assert_not_called()
        work.assert_not_called()


async def test_thermostat_setpoint_write_notifies_private_cluster_on_success(
    clusters, monkeypatch
):
    """Schedule state refresh after a successful standard setpoint write."""
    private, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    boost_check = mock.AsyncMock(return_value=False)
    notify = mock.Mock()
    monkeypatch.setattr(thermostat, "_is_boost_mode_active", boost_check)
    monkeypatch.setattr(private, "sonoff_trvzbl_on_setpoint_written", notify)

    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(),
    ) as write:
        result = await thermostat.write_attributes({attr.name: 2210})

    assert result[0][0].status == foundation.Status.SUCCESS
    write.assert_awaited_once()
    assert write.await_args.args[1] == {attr.name: 2210}
    notify.assert_called_once_with()


async def test_thermostat_setpoint_write_does_not_notify_after_rejection(
    clusters, monkeypatch
):
    """Do not trigger state refresh after a rejected standard setpoint write."""
    private, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    monkeypatch.setattr(
        thermostat, "_is_boost_mode_active", mock.AsyncMock(return_value=False)
    )
    notify = mock.Mock()
    monkeypatch.setattr(private, "sonoff_trvzbl_on_setpoint_written", notify)

    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        return_value=_write_result(foundation.Status.FAILURE),
    ):
        result = await thermostat.write_attributes({attr.name: 2200})

    assert result[0][0].status == foundation.Status.FAILURE
    notify.assert_not_called()
