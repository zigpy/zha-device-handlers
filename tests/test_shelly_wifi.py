"""Focused tests for Shelly Wi-Fi entity refreshes."""

import asyncio
from types import MethodType, SimpleNamespace

import pytest
from zha.zigbee.cluster_config import aggregate_cluster_configs

from zhaquirks.shelly import wifi


class _WeakrefableCluster:
    """Small key object for the per-cluster refresh lock."""

    def get(self, attribute_name):
        return False if attribute_name == "enable" else None

    def update_attribute(self, _attribute, value):
        self.enable = value


class _TestWiFiSwitch(wifi.ShellyWiFiEnableSwitch):
    """Switch with an injectable gateway for task-lifecycle tests."""

    @property
    def device(self):
        return self._test_device


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("connecting", True),
        ("connected", True),
        ("got ip", True),
        ("disconnected", False),
        ("", False),
    ],
)
def test_wifi_enable_switch_uses_active_status_when_enable_is_false(status, expected):
    """An active Wi-Fi connection must not display as disabled."""
    attributes = {"enable": False, "status": status}
    cluster = SimpleNamespace(get=attributes.get)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster

    assert switch.is_on is expected


@pytest.mark.parametrize(
    "schedule_initialization", [False, True], ids=["status-refresh", "startup"]
)
def test_wifi_scheduler_closes_coroutine_when_gateway_rejects_task(
    schedule_initialization,
):
    """A task-creation failure closes the coroutine instead of leaking it."""
    cluster = _WeakrefableCluster()
    scheduled_coroutines = []

    def reject_task(coroutine, name):
        scheduled_coroutines.append(coroutine)
        raise RuntimeError("gateway shutting down")

    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "scheduler-rejection-test"
    switch._test_device = SimpleNamespace(
        gateway=SimpleNamespace(async_create_background_task=reject_task)
    )

    with pytest.raises(RuntimeError, match="gateway shutting down"):
        if schedule_initialization:
            switch._schedule_wifi_initialization(cluster)
        else:
            switch._schedule_wifi_status_refresh()

    assert len(scheduled_coroutines) == 1
    assert scheduled_coroutines[0].cr_frame is None
    assert switch._tracked_tasks == []


def test_wifi_startup_hook_does_not_request_a_redundant_attribute_read():
    """The custom reset/readback hook owns Enable initialization."""
    cluster = _WeakrefableCluster()
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._endpoint = SimpleNamespace(
        id=239,
        zigpy_endpoint=SimpleNamespace(
            in_clusters={wifi.SHELLY_WIFI_SETUP_CLUSTER_ID: cluster},
            out_clusters={},
        ),
    )
    switch._device = SimpleNamespace()

    configs = aggregate_cluster_configs([switch])
    config = configs[(239, wifi.SHELLY_WIFI_SETUP_CLUSTER_ID, True)]

    assert config.entities == [switch]
    assert config.attributes == {}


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
        device=SimpleNamespace(available=True),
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
    switch._wifi_setup_initialized = True
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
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


async def test_cancelled_wifi_apply_recovers_before_propagating(monkeypatch):
    """A cancelled staged write reloads saved settings and propagates cancellation."""
    cluster = _WeakrefableCluster()
    writes = []
    reads = []

    async def cancel_apply(_cluster, enabled):
        writes.append({"enable": enabled})
        raise asyncio.CancelledError

    async def write_attributes_safe(_cluster, attributes):
        writes.append(attributes.copy())

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    monkeypatch.setattr(wifi, "set_wifi_enabled", cancel_apply)
    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch,
        "_schedule_wifi_status_refresh",
        lambda _switch: None,
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "cancelled-apply-test"
    switch._wifi_setup_initialized = True
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(available=True, gateway=SimpleNamespace())

    with pytest.raises(asyncio.CancelledError):
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert writes == [
        {"enable": True},
        {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0},
    ]
    assert reads == [
        (
            cluster,
            ["enable", "status", "ip"],
            {"allow_cache": False, "only_cache": False},
        )
    ]


async def test_failed_apply_keeps_switch_unavailable_until_recovery_confirms(
    monkeypatch,
):
    """Unconfirmed settings recovery gates the switch until Enable readback succeeds."""
    cluster = _WeakrefableCluster()
    apply_error = wifi.ZHAException("apply timed out")
    background_tasks = []
    writes = []
    reads = []
    read_count = 0

    async def fail_apply(_cluster, _enabled):
        raise apply_error

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))

    async def safe_read(cluster_arg, attributes, **kwargs):
        nonlocal read_count
        read_count += 1
        reads.append((cluster_arg, attributes, kwargs))
        if read_count == 1:
            return {}
        return {"enable": False, "status": "disconnected", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "recovery-readback-test"
    switch._wifi_setup_initialized = True
    switch.maybe_emit_state_changed_event = lambda: None
    switch.debug = lambda *_args: None
    switch._test_device = device

    monkeypatch.setattr(wifi, "set_wifi_enabled", fail_apply)
    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch,
        "_schedule_wifi_status_refresh",
        lambda _switch: None,
    )

    with pytest.raises(wifi.ZHAException) as err:
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert err.value is apply_error
    assert not getattr(switch, "_wifi_setup_initialized")
    initialization_task = getattr(switch, "_wifi_initialization_task", None)
    assert initialization_task is not None
    await initialization_task

    assert switch._wifi_setup_initialized
    assert len(writes) == 2
    assert len(reads) == 2
    assert switch._tracked_tasks == []


async def test_queued_switch_command_rechecks_readiness_after_recovery_failure(
    monkeypatch,
):
    """A command queued behind failed recovery is rejected before writing."""
    cluster = _WeakrefableCluster()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    apply_error = wifi.ZHAException("apply timed out")
    writes = []
    enable_calls = []

    async def set_wifi_enabled(_cluster, enabled):
        enable_calls.append(enabled)
        if len(enable_calls) == 1:
            first_started.set()
            await release_first.wait()
            raise apply_error

    async def write_attributes_safe(_cluster, attributes):
        writes.append(attributes.copy())
        raise TimeoutError("recovery reset failed")

    async def safe_read(_cluster, _attributes, **_kwargs):
        return {}

    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._wifi_setup_initialized = True
    switch._test_device = SimpleNamespace(available=False, gateway=SimpleNamespace())
    switch.maybe_emit_state_changed_event = lambda: None
    switch.debug = lambda *_args: None
    monkeypatch.setattr(wifi, "set_wifi_enabled", set_wifi_enabled)
    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch,
        "_schedule_wifi_status_refresh",
        lambda _switch: None,
    )

    first_task = asyncio.create_task(
        wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)
    )
    await first_started.wait()
    queued_task = asyncio.create_task(
        wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, False)
    )
    await asyncio.sleep(0)
    release_first.set()

    with pytest.raises(wifi.ZHAException, match="apply timed out") as err:
        await first_task
    assert err.value is apply_error
    with pytest.raises(wifi.ZHAException, match="still initializing"):
        await queued_task

    assert enable_calls == [True]
    assert writes == [{wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0}]
    assert not switch._wifi_setup_initialized


async def test_failed_apply_schedules_delayed_diagnostics_reconciliation(monkeypatch):
    """A timed-out apply gets a delayed status read even after Enable recovers."""
    cluster = _WeakrefableCluster()
    apply_error = wifi.ZHAException("apply timed out")
    reads = []
    delays = []
    background_tasks = []
    state_changes = []
    real_sleep = asyncio.sleep

    async def fail_apply(_cluster, _enabled):
        raise apply_error

    async def write_attributes_safe(_cluster, attributes):
        assert attributes == {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0}

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if len(reads) == 1:
            return {"enable": False, "status": "connecting", "ip": ""}
        return {"enable": False, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "failed-apply-diagnostics"
    switch._wifi_setup_initialized = True
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )
    switch.maybe_emit_state_changed_event = lambda: state_changes.append(True)
    switch.debug = lambda *_args: None
    monkeypatch.setattr(wifi, "set_wifi_enabled", fail_apply)
    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)

    with pytest.raises(wifi.ZHAException) as err:
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert err.value is apply_error
    assert switch._wifi_setup_initialized
    assert len(background_tasks) == 1
    await background_tasks[0]
    await real_sleep(0)

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    assert len(reads) == 2
    assert state_changes
    assert switch._tracked_tasks == []


async def test_recovery_retry_schedule_failure_preserves_apply_error(monkeypatch):
    """A retry-scheduler failure must not replace the original apply failure."""
    cluster = _WeakrefableCluster()
    apply_error = wifi.ZHAException("apply timed out")
    debug_messages = []

    async def fail_apply(_cluster, _enabled):
        raise apply_error

    async def write_attributes_safe(_cluster, _attributes):
        return None

    async def safe_read(_cluster, _attributes, **_kwargs):
        return {}

    def fail_schedule(_switch, _cluster):
        raise RuntimeError("gateway shutting down")

    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._wifi_setup_initialized = True
    switch._test_device = SimpleNamespace(available=True)
    switch.maybe_emit_state_changed_event = lambda: None
    switch.debug = lambda *args: debug_messages.append(args)
    monkeypatch.setattr(wifi, "set_wifi_enabled", fail_apply)
    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch,
        "_schedule_wifi_initialization",
        fail_schedule,
    )

    with pytest.raises(wifi.ZHAException) as err:
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert err.value is apply_error
    assert not switch._wifi_setup_initialized
    assert len(debug_messages) == 3
    assert "Shelly Wi-Fi Enable readback missing after recovery" in debug_messages[0][0]
    assert (
        "Could not schedule Shelly Wi-Fi initialization retry" in debug_messages[1][0]
    )
    assert "Could not schedule Shelly Wi-Fi status refresh" in debug_messages[2][0]


async def test_wifi_startup_initialization_is_backgrounded_and_gates_switch(
    monkeypatch,
):
    """Startup reset/readback runs in the background before the switch is available."""
    cluster = _WeakrefableCluster()
    writes = []
    reads = []
    background_tasks = []

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "startup-background-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)

    assert writes == []
    assert reads == []
    assert len(background_tasks) == 1
    assert not switch.available
    with pytest.raises(wifi.ZHAException, match="still initializing"):
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)
    assert writes == []
    assert reads == []

    await background_tasks[0]

    assert writes == [
        (cluster, {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0})
    ]
    assert reads == [
        (
            cluster,
            ["enable", "status", "ip"],
            {"allow_cache": False, "only_cache": False},
        )
    ]
    assert getattr(switch, "available")
    assert switch._tracked_tasks == []


async def test_rediscovery_initializes_registered_wifi_switch(monkeypatch):
    """A rediscovery worker marks the live entity available, not its candidate."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    state_changes = []

    async def write_attributes_safe(_cluster, _attributes):
        pass

    async def safe_read(_cluster, _attributes, **_kwargs):
        return {"enable": False, "status": "disconnected", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )
    registered = object.__new__(_TestWiFiSwitch)
    candidate = object.__new__(_TestWiFiSwitch)
    for switch in (registered, candidate):
        switch._cluster = cluster
        switch._tracked_tasks = []
        switch._unique_id = "rediscovered-wifi-switch"
        switch._wifi_setup_initialized = False
        switch.maybe_emit_state_changed_event = lambda current=switch: (
            state_changes.append(current)
        )
        switch._test_device = device

    device.get_platform_entity = lambda _platform, _unique_id: registered
    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(candidate, cluster)

    initialization_task = getattr(registered, "_wifi_initialization_task", None)
    assert initialization_task is not None
    await initialization_task

    assert registered.available
    assert not candidate.available
    assert registered in state_changes


async def test_wifi_startup_initialization_retries_when_device_becomes_available(
    monkeypatch,
):
    """An offline startup defers I/O until ZHA reinitializes the device."""
    cluster = _WeakrefableCluster()
    writes = []
    reads = []
    background_tasks = []
    write_started = asyncio.Event()
    release_write = asyncio.Event()

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))
        write_started.set()
        await release_write.wait()

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    device = SimpleNamespace(
        available=False,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "offline-startup-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = device

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)

    assert writes == []
    assert background_tasks == []
    assert not switch.available

    device.available = True
    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    first_task = background_tasks[0]
    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    second_task = background_tasks[1]
    await write_started.wait()

    assert first_task.cancelled()
    assert sum(not task.done() for task in switch._tracked_tasks) == 1
    release_write.set()
    await second_task

    assert writes == [
        (cluster, {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0})
    ]
    assert len(reads) == 1
    assert getattr(switch, "available")
    assert switch._tracked_tasks == []


async def test_wifi_startup_retries_when_enable_readback_is_missing(monkeypatch):
    """A missing readback is retried while the device remains available."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    reads = []
    writes = []
    real_sleep = asyncio.sleep
    read_count = 0

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))

    async def safe_read(cluster_arg, attributes, **kwargs):
        nonlocal read_count
        read_count += 1
        reads.append((cluster_arg, attributes, kwargs))
        if read_count <= 4:
            return {}
        return {"enable": False, "status": "disconnected", "ip": ""}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "missing-readback-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    await background_tasks[0]

    assert delays == [1, 2, 4, 8]
    assert writes == [
        (cluster, {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0})
    ]
    assert len(reads) == 5
    assert getattr(switch, "available")
    assert switch._tracked_tasks == []


async def test_wifi_startup_refreshes_transient_connection_status(monkeypatch):
    """A connecting startup read is reconciled until the connection completes."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    reads = []
    state_changes = []
    real_sleep = asyncio.sleep

    async def write_attributes_safe(_cluster, _attributes):
        pass

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if len(reads) < 3:
            return {"enable": True, "status": "connecting", "ip": ""}
        return {"enable": True, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "connecting-startup-refresh-test"
    switch.maybe_emit_state_changed_event = lambda: state_changes.append(True)
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    initialization_task = switch._wifi_initialization_task
    assert initialization_task is not None
    await initialization_task

    assert switch._wifi_setup_initialized
    assert len(background_tasks) == 2
    await asyncio.gather(*background_tasks)
    await real_sleep(0)

    assert delays == [
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY,
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY * 2,
    ]
    expected_read = (
        cluster,
        ["enable", "status", "ip"],
        {"allow_cache": False, "only_cache": False},
    )
    assert reads == [expected_read, expected_read, expected_read]
    assert state_changes
    assert switch._tracked_tasks == []


async def test_wifi_startup_reconciles_when_status_readback_is_missing(monkeypatch):
    """A partial startup readback triggers a delayed diagnostics refresh."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    reads = []
    state_changes = []
    real_sleep = asyncio.sleep

    async def write_attributes_safe(_cluster, _attributes):
        pass

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if len(reads) == 1:
            return {"enable": True, "ip": ""}
        return {"enable": True, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "partial-startup-refresh-test"
    switch.maybe_emit_state_changed_event = lambda: state_changes.append(True)
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    initialization_task = switch._wifi_initialization_task
    assert initialization_task is not None
    await initialization_task

    assert switch._wifi_setup_initialized
    assert len(background_tasks) == 2
    await asyncio.gather(*background_tasks)
    await real_sleep(0)

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    expected_read = (
        cluster,
        ["enable", "status", "ip"],
        {"allow_cache": False, "only_cache": False},
    )
    assert reads == [expected_read, expected_read]
    assert state_changes
    assert switch._tracked_tasks == []


async def test_delayed_status_refresh_stops_when_device_goes_offline(monkeypatch):
    """Connecting-status refresh retries stop when the device goes offline."""
    cluster = _WeakrefableCluster()
    device = SimpleNamespace(available=True)
    delays = []
    reads = []
    real_sleep = asyncio.sleep

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": True, "status": "connecting", "ip": ""}

    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 2:
            device.available = False
        await real_sleep(0)

    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._unique_id = "offline-status-refresh-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = device

    await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(switch)

    assert delays == [
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY,
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY * 2,
    ]
    assert len(reads) == 1


async def test_delayed_status_refresh_retries_missing_status(monkeypatch):
    """A missing Status readback is retried until diagnostics are available."""
    cluster = _WeakrefableCluster()
    delays = []
    reads = []
    state_changes = []
    real_sleep = asyncio.sleep

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if len(reads) == 1:
            return {"enable": True, "ip": ""}
        return {"enable": True, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._unique_id = "missing-status-refresh-test"
    switch.maybe_emit_state_changed_event = lambda: state_changes.append(True)
    switch._test_device = SimpleNamespace(available=True)

    await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(switch)

    assert delays == [
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY,
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY * 2,
    ]
    expected_read = (
        cluster,
        ["enable", "status", "ip"],
        {"allow_cache": False, "only_cache": False},
    )
    assert reads == [expected_read, expected_read]
    assert state_changes == [True, True]


async def test_delayed_status_refresh_retries_after_read_failure(monkeypatch):
    """Transient read errors are logged and retried with backoff."""
    cluster = _WeakrefableCluster()
    delays = []
    debug_messages = []
    read_count = 0
    real_sleep = asyncio.sleep

    async def refresh():
        nonlocal read_count
        read_count += 1
        if read_count == 1:
            raise TimeoutError("temporary read failure")
        return {"status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch.debug = lambda *args: debug_messages.append(args)
    switch._refresh_wifi_attributes = refresh
    switch._test_device = SimpleNamespace(available=True)

    await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(switch)

    assert read_count == 2
    assert delays == [
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY,
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY * 2,
    ]
    assert len(debug_messages) == 1
    assert (
        debug_messages[0][0]
        == "Could not refresh Shelly Wi-Fi diagnostics during delayed refresh: %s"
    )
    assert isinstance(debug_messages[0][1], TimeoutError)


async def test_delayed_status_refresh_propagates_cancellation(monkeypatch):
    """Cancellation interrupts delayed refresh instead of being retried."""
    cluster = _WeakrefableCluster()
    delays = []
    read_count = 0

    async def refresh():
        nonlocal read_count
        read_count += 1
        raise asyncio.CancelledError

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._refresh_wifi_attributes = refresh
    switch._test_device = SimpleNamespace(available=True)

    with pytest.raises(asyncio.CancelledError):
        await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(switch)

    assert read_count == 1
    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]


@pytest.mark.parametrize(
    ("initial_status", "initial_ip"),
    [
        ("got ip", None),
        ("connected", ""),
        ("connected", "0.0.0.0"),
        ("disconnected", ""),
        ("disconnected", "0.0.0.0"),
    ],
)
async def test_delayed_status_refresh_retries_incomplete_ip(
    monkeypatch, initial_status, initial_ip
):
    """A partial IP readback is retried until diagnostics are complete."""
    cluster = _WeakrefableCluster()
    delays = []
    reads = []
    state_changes = []
    real_sleep = asyncio.sleep

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if len(reads) == 1:
            if initial_ip is None:
                return {"enable": True, "status": initial_status}
            return {"enable": True, "status": initial_status, "ip": initial_ip}
        return {"enable": True, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._unique_id = "missing-ip-refresh-test"
    switch.maybe_emit_state_changed_event = lambda: state_changes.append(True)
    switch._test_device = SimpleNamespace(available=True)

    await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(switch)

    assert delays == [
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY,
        wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY * 2,
    ]
    expected_read = (
        cluster,
        ["enable", "status", "ip"],
        {"allow_cache": False, "only_cache": False},
    )
    assert reads == [expected_read, expected_read]
    assert state_changes == [True, True]


@pytest.mark.parametrize(
    ("initial_status", "initial_ip"),
    [
        ("got ip", None),
        ("connected", ""),
        ("connected", "0.0.0.0"),
        ("disconnected", ""),
        ("disconnected", "0.0.0.0"),
    ],
)
async def test_wifi_startup_reconciles_when_ip_readback_is_incomplete(
    monkeypatch, initial_status, initial_ip
):
    """A partial startup IP readback schedules diagnostics reconciliation."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    reads = []
    state_changes = []
    real_sleep = asyncio.sleep

    async def write_attributes_safe(_cluster, _attributes):
        pass

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if len(reads) == 1:
            if initial_ip is None:
                return {"enable": True, "status": initial_status}
            return {"enable": True, "status": initial_status, "ip": initial_ip}
        return {"enable": True, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "partial-ip-startup-refresh-test"
    switch.maybe_emit_state_changed_event = lambda: state_changes.append(True)
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    initialization_task = switch._wifi_initialization_task
    assert initialization_task is not None
    await initialization_task

    assert switch._wifi_setup_initialized
    assert len(background_tasks) == 2
    await asyncio.gather(*background_tasks)
    await real_sleep(0)

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    expected_read = (
        cluster,
        ["enable", "status", "ip"],
        {"allow_cache": False, "only_cache": False},
    )
    assert reads == [expected_read, expected_read]
    assert state_changes
    assert switch._tracked_tasks == []


async def test_wifi_startup_survives_status_refresh_schedule_failure(monkeypatch):
    """A refresh-scheduler shutdown does not undo successful initialization."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    debug_messages = []

    async def write_attributes_safe(_cluster, _attributes):
        pass

    async def safe_read(_cluster, _attributes, **_kwargs):
        return {"enable": True, "status": "connecting", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    def fail_schedule(_switch):
        raise RuntimeError("gateway shutting down")

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch,
        "_schedule_wifi_status_refresh",
        fail_schedule,
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "startup-refresh-schedule-failure"
    switch.maybe_emit_state_changed_event = lambda: None
    switch.debug = lambda *args: debug_messages.append(args)
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    await background_tasks[0]

    assert switch._wifi_setup_initialized
    assert len(background_tasks) == 1
    assert len(debug_messages) == 1
    assert debug_messages[0][0] == "Could not schedule Shelly Wi-Fi status refresh: %s"
    assert str(debug_messages[0][1]) == "gateway shutting down"
    assert switch._tracked_tasks == []


async def test_wifi_startup_retry_backoff_caps_at_maximum_delay(monkeypatch):
    """Startup retries grow only to the configured maximum delay."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    device = SimpleNamespace(available=True)
    real_sleep = asyncio.sleep

    async def write_attributes_safe(_cluster, _attributes):
        pass

    async def safe_read(_cluster, _attributes, **_kwargs):
        return {}

    async def sleep(delay):
        delays.append(delay)
        if len(delays) == 8:
            device.available = False
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    device.gateway = SimpleNamespace(
        async_create_background_task=create_background_task
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "retry-backoff-cap-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = device

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    await background_tasks[0]

    assert delays == [1, 2, 4, 8, 16, 32, 60, 60]
    assert not switch.available
    assert switch._tracked_tasks == []


async def test_wifi_startup_retries_reset_after_reset_write_fails(monkeypatch):
    """An uncertain reset write is retried before the Enable readback."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    reads = []
    writes = []
    real_sleep = asyncio.sleep

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))
        if len(writes) == 1:
            raise TimeoutError("reset timed out")

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "reset-retry-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch.debug = lambda *_args: None
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    await background_tasks[0]

    reset = {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0}
    assert writes == [(cluster, reset), (cluster, reset)]
    assert delays == [1]
    assert len(reads) == 1
    assert switch.available
    assert switch._tracked_tasks == []


async def test_wifi_startup_stops_retries_when_device_goes_offline(monkeypatch):
    """Initialization retries stop once ZHA marks the device unavailable."""
    cluster = _WeakrefableCluster()
    background_tasks = []
    delays = []
    reads = []
    writes = []
    device = SimpleNamespace(available=True)

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {}

    async def sleep(delay):
        delays.append(delay)
        device.available = False

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    device.gateway = SimpleNamespace(
        async_create_background_task=create_background_task
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "offline-retry-test"
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = device

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    await background_tasks[0]

    assert delays == [1]
    assert len(writes) == 1
    assert len(reads) == 1
    assert not switch.available
    assert switch._tracked_tasks == []


@pytest.mark.parametrize("exception_type", [RuntimeError, asyncio.CancelledError])
async def test_wifi_apply_schedules_delayed_refresh_if_immediate_read_fails(
    monkeypatch, exception_type
):
    """A successful apply still gets a delayed reconciliation after read failure."""
    cluster = _WeakrefableCluster()
    real_sleep = asyncio.sleep
    background_tasks = []
    delays = []
    refresh_calls = 0

    async def set_wifi_enabled(_cluster, _enabled):
        pass

    async def refresh():
        nonlocal refresh_calls
        refresh_calls += 1
        if refresh_calls == 1:
            raise exception_type("immediate readback failed")
        return {"enable": True, "status": "got ip", "ip": "192.0.2.1"}

    async def sleep(delay):
        delays.append(delay)
        await real_sleep(0)

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "set_wifi_enabled", set_wifi_enabled)
    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "apply-readback-failure"
    switch._wifi_setup_initialized = True
    switch._refresh_wifi_attributes = refresh
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(
        available=True,
        gateway=SimpleNamespace(async_create_background_task=create_background_task),
    )

    with pytest.raises(exception_type, match="immediate readback failed"):
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert len(background_tasks) == 1
    await background_tasks[0]
    await real_sleep(0)

    assert refresh_calls == 2
    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    assert switch._tracked_tasks == []


async def test_delayed_refresh_schedule_failure_preserves_readback_error(monkeypatch):
    """A task-manager shutdown does not mask the immediate readback failure."""
    cluster = _WeakrefableCluster()
    read_error = RuntimeError("immediate readback failed")
    debug_messages = []

    async def set_wifi_enabled(_cluster, _enabled):
        pass

    async def fail_refresh():
        raise read_error

    def fail_schedule(_switch):
        raise RuntimeError("task manager stopped")

    monkeypatch.setattr(wifi, "set_wifi_enabled", set_wifi_enabled)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch, "_schedule_wifi_status_refresh", fail_schedule
    )
    switch = object.__new__(_TestWiFiSwitch)
    switch._cluster = cluster
    switch._tracked_tasks = []
    switch._unique_id = "schedule-failure-test"
    switch._wifi_setup_initialized = True
    switch._refresh_wifi_attributes = fail_refresh
    switch.debug = lambda *args: debug_messages.append(args)
    switch.maybe_emit_state_changed_event = lambda: None
    switch._test_device = SimpleNamespace(available=True, gateway=SimpleNamespace())

    with pytest.raises(RuntimeError, match="immediate readback failed") as err:
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert err.value is read_error
    assert len(debug_messages) == 1
    assert "Could not schedule Shelly Wi-Fi status refresh" in debug_messages[0][0]
