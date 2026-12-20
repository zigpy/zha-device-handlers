"""Focused tests for Shelly Wi-Fi entity refreshes."""

import asyncio
from types import MethodType, SimpleNamespace

from zhaquirks.shelly import wifi


class _WeakrefableCluster:
    """Small key object for the per-cluster refresh lock."""

    def get(self, attribute_name):
        return False if attribute_name == "enable" else None


class _TestWiFiSwitch(wifi.ShellyWiFiEnableSwitch):
    """Switch with an injectable gateway for task-lifecycle tests."""

    @property
    def device(self):
        return self._test_device


async def test_delayed_refresh_uses_production_attribute_reader(monkeypatch):
    """The delayed refresh invokes the real read and state-notification path."""
    cluster = _WeakrefableCluster()
    delays = []
    reads = []
    state_changes = []

    async def sleep(delay):
        delays.append(delay)

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    entity = SimpleNamespace(
        _cluster=cluster,
        maybe_emit_state_changed_event=lambda: state_changes.append(True),
    )
    entity._refresh_wifi_attributes = MethodType(
        wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes, entity
    )

    await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(entity)

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    assert reads == [
        (
            cluster,
            ["enable", "status", "ip"],
            {"allow_cache": False, "only_cache": False},
        )
    ]
    assert state_changes == [True]


async def test_repeated_toggles_coalesce_and_release_refresh_tasks(monkeypatch):
    """Only the newest delayed refresh remains tracked and completed tasks are released."""
    cluster = _WeakrefableCluster()
    real_sleep = asyncio.sleep
    delays = []
    reads = []
    writes = []
    background_tasks = []

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    async def set_wifi_enabled(cluster_arg, enabled):
        writes.append((cluster_arg, enabled))

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi, "set_wifi_enabled", set_wifi_enabled)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "task-tracking-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(
        gateway=SimpleNamespace(async_create_background_task=create_background_task)
    )

    await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)
    first_task = switch._tracked_tasks[0]
    await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, False)
    await real_sleep(0)

    assert writes == [(cluster, True), (cluster, False)]
    assert first_task.cancelled()
    assert sum(not task.done() for task in switch._tracked_tasks) == 1
    second_task = next(task for task in switch._tracked_tasks if not task.done())
    assert second_task is not first_task

    await second_task
    await real_sleep(0)
    await real_sleep(0)

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    assert len(reads) == 3
    assert switch._tracked_tasks == []
    assert switch._wifi_status_refresh_task is None
    assert len(background_tasks) == 2
