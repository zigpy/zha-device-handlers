"""Tests for Shelly quirks."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
import zigpy.device
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic
from zigpy.zdo.types import LogicalType, NodeDescriptor

from tests.zha_helpers import _patch_cluster, zha_gateway
import zhaquirks
from zhaquirks.builder import EntityType
from zhaquirks.shelly import SHELLY_MANUFACTURER_CODE, wifi
from zhaquirks.shelly.wifi import (
    SHELLY_WIFI_SETUP_CLUSTER_ID,
    SHELLY_WIFI_SETUP_ENDPOINT_ID,
    SHELLY_WIFI_SETUP_PROFILE_ID,
)

zhaquirks.setup()


class _FakeCluster:
    """Weak-referenceable stand-in for a Zigbee cluster in unit tests."""

    def __init__(self, enable=False):
        self.enable = enable
        self.cache_updates = []
        self.fail_cache_update = False

    def get(self, attribute_name):
        return self.enable if attribute_name == "enable" else None

    def update_attribute(self, attribute, value):
        if self.fail_cache_update:
            raise RuntimeError("cache update failed")
        self.cache_updates.append((attribute, value))
        self.enable = value


def _attribute_report_data(
    attribute: foundation.ZCLAttributeDef, value: object
) -> bytes:
    """Build a typed ZCL attribute report payload for Shelly WiFi attributes."""

    header = foundation.ZCLHeader.general(
        tsn=1,
        command_id=foundation.GeneralCommand.Report_Attributes,
        manufacturer=SHELLY_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    ).serialize()
    response = foundation.Attribute(
        attrid=attribute.id,
        value=foundation.TypeValue(type=attribute.zcl_type, value=value),
    )
    command = (
        foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Report_Attributes]
        .schema([response])
        .serialize()
    )
    return t.SerializableBytes(header + command).serialize()


@pytest.mark.parametrize("model", ["1PM", "2PM"])
def test_shelly_wifi_custom_profile_packet_processed(
    zigpy_device_from_v2_quirk, model
) -> None:
    """Ensure Shelly custom profile packets are processed as ZCL for WiFi reads."""

    quirked = zigpy_device_from_v2_quirk(
        "Shelly",
        model,
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids={
            SHELLY_WIFI_SETUP_ENDPOINT_ID: {
                SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
            }
        },
    )

    cluster = quirked.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters[
        SHELLY_WIFI_SETUP_CLUSTER_ID
    ]

    async def deliver_packet() -> None:
        quirked.packet_received(
            t.ZigbeePacket(
                profile_id=SHELLY_WIFI_SETUP_PROFILE_ID,
                cluster_id=SHELLY_WIFI_SETUP_CLUSTER_ID,
                src_ep=SHELLY_WIFI_SETUP_ENDPOINT_ID,
                dst_ep=SHELLY_WIFI_SETUP_ENDPOINT_ID,
                data=t.SerializableBytes(
                    _attribute_report_data(
                        cluster.AttributeDefs.status,
                        t.CharacterString("got ip"),
                    )
                ),
            )
        )

    asyncio.run(deliver_packet())

    assert cluster.get("status") == "got ip"


@pytest.mark.parametrize("model", ["1PM", "2PM"])
def test_shelly_wifi_standard_profile_packet_delegated(
    zigpy_device_from_v2_quirk, model
) -> None:
    """Ensure standard ZHA profile packets fall through to normal zigpy parsing."""

    quirked = zigpy_device_from_v2_quirk(
        "Shelly",
        model,
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids={
            SHELLY_WIFI_SETUP_ENDPOINT_ID: {
                SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
            }
        },
    )

    # Standard ZHA profile packet should delegate to super()
    zha_packet = t.ZigbeePacket(
        profile_id=zha.PROFILE_ID,
        cluster_id=Basic.cluster_id,
        src_ep=1,
        dst_ep=1,
        data=t.SerializableBytes(
            _attribute_report_data(
                Basic.AttributeDefs.model,
                t.CharacterString("1PM"),
            )
        ),
    )

    hdr, rsp_key = quirked._parse_packet_header(zha_packet)

    assert hdr is not None
    assert rsp_key is not None
    assert rsp_key.endpoint_id == 1
    assert rsp_key.cluster_id == Basic.cluster_id


@pytest.mark.parametrize("enabled", [False, True])
async def test_set_wifi_enabled_applies_staged_configuration(monkeypatch, enabled):
    """WiFi Enable writes reset, set the value, then apply the configuration."""
    writes = []

    async def write_attributes_safe(cluster, attributes):
        writes.append(attributes.copy())

    monkeypatch.setattr(
        wifi, "write_attributes_safe", write_attributes_safe, raising=False
    )
    setter = getattr(wifi, "set_wifi_enabled", None)
    assert setter is not None

    await setter(object(), enabled)

    assert writes == [
        {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0},
        {wifi.ShellyWiFiSetupCluster.AttributeDefs.enable.name: enabled},
        {wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 1},
    ]


@pytest.mark.parametrize("enabled", [False, True])
async def test_wifi_enable_switch_refreshes_status(monkeypatch, enabled):
    """The config switch reads back WiFi status and IP after applying a change."""
    switch_cls = getattr(wifi, "ShellyWiFiEnableSwitch", None)
    assert switch_cls is not None

    cluster = _FakeCluster()
    writes = []
    reads = []
    state_changes = []
    tasks = []

    async def set_enabled(cluster_arg, enabled_arg):
        writes.append((cluster_arg, enabled_arg))

    async def read_attributes(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))

    async def no_sleep(_delay):
        pass

    async def refresh_wifi_attributes():
        await read_attributes(
            cluster,
            ["enable", "status", "ip"],
            allow_cache=False,
            only_cache=False,
        )
        state_changes.append(True)

    async def refresh_wifi_attributes_after_delay():
        await no_sleep(wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY)
        await refresh_wifi_attributes()

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "set_wifi_enabled", set_enabled)
    monkeypatch.setattr(wifi, "safe_read", read_attributes)
    switch = SimpleNamespace(
        _cluster=cluster,
        _tracked_tasks=[],
        unique_id="test-shelly-wifi",
        _refresh_wifi_attributes=refresh_wifi_attributes,
        _refresh_wifi_attributes_after_delay=refresh_wifi_attributes_after_delay,
        device=SimpleNamespace(
            gateway=SimpleNamespace(async_create_background_task=create_background_task)
        ),
    )

    await switch_cls.async_turn_on_off(switch, enabled)
    if tasks:
        await asyncio.gather(*tasks)

    assert writes == [(cluster, enabled)]
    assert reads == [
        (
            cluster,
            ["enable", "status", "ip"],
            {"allow_cache": False, "only_cache": False},
        ),
        (
            cluster,
            ["enable", "status", "ip"],
            {"allow_cache": False, "only_cache": False},
        ),
    ]
    assert state_changes == [True, True]


async def test_wifi_switch_transactions_serialize_per_cluster(monkeypatch):
    """Concurrent Wi-Fi switch operations do not interleave staged writes."""
    cluster = _FakeCluster()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    operations = []
    background_tasks = []

    async def set_enabled(_cluster, enabled):
        operations.append(("start", enabled))
        if enabled:
            first_started.set()
            await release_first.wait()
        operations.append(("end", enabled))

    async def refresh():
        pass

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "set_wifi_enabled", set_enabled)

    def make_switch(unique_id):
        return SimpleNamespace(
            _cluster=cluster,
            _tracked_tasks=[],
            unique_id=unique_id,
            _wifi_setup_initialized=True,
            maybe_emit_state_changed_event=lambda: None,
            _refresh_wifi_attributes=refresh,
            _refresh_wifi_attributes_after_delay=refresh,
            device=SimpleNamespace(
                available=True,
                gateway=SimpleNamespace(
                    async_create_background_task=create_background_task
                ),
            ),
        )

    switch_on = make_switch("on")
    switch_off = make_switch("off")
    on_task = asyncio.create_task(
        wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch_on, True)
    )
    await first_started.wait()
    off_task = asyncio.create_task(
        wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch_off, False)
    )
    await asyncio.sleep(0)
    operations_while_on_is_blocked = operations.copy()

    release_first.set()
    await asyncio.gather(on_task, off_task)
    if background_tasks:
        await asyncio.gather(*background_tasks)

    assert operations_while_on_is_blocked == [("start", True)]
    assert operations == [
        ("start", True),
        ("end", True),
        ("start", False),
        ("end", False),
    ]


def test_wifi_setup_locks_are_scoped_to_cluster_instances(
    zigpy_device_from_v2_quirk,
):
    """Actual Shelly cluster instances share only their own transaction lock."""
    cluster_ids = {
        SHELLY_WIFI_SETUP_ENDPOINT_ID: {
            0xFC01: ClusterType.Server,
            SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
        }
    }
    quirked_one = zigpy_device_from_v2_quirk(
        "Shelly",
        "1PM",
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids=cluster_ids,
    )
    quirked_two = zigpy_device_from_v2_quirk(
        "Shelly",
        "2PM",
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids=cluster_ids,
    )
    cluster_one = quirked_one.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters[
        SHELLY_WIFI_SETUP_CLUSTER_ID
    ]
    cluster_two = quirked_two.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters[
        SHELLY_WIFI_SETUP_CLUSTER_ID
    ]

    assert wifi._get_wifi_setup_lock(cluster_one) is wifi._get_wifi_setup_lock(
        cluster_one
    )
    assert wifi._get_wifi_setup_lock(cluster_one) is not wifi._get_wifi_setup_lock(
        cluster_two
    )


async def test_wifi_startup_reload_serializes_with_switch_changes(monkeypatch):
    """Startup Action=0 shares the per-cluster lock with switch transactions."""
    cluster = _FakeCluster()
    reset_started = asyncio.Event()
    release_reset = asyncio.Event()
    operations = []
    background_tasks = []

    async def write_attributes_safe(_cluster, _attributes):
        operations.append("startup reset start")
        reset_started.set()
        await release_reset.wait()
        operations.append("startup reset end")

    async def set_enabled(_cluster, _enabled):
        operations.append("switch transaction")

    async def refresh():
        return {"enable": False, "status": "disconnected", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "set_wifi_enabled", set_enabled)

    def make_switch(unique_id):
        return SimpleNamespace(
            _cluster=cluster,
            _tracked_tasks=[],
            unique_id=unique_id,
            _wifi_setup_initialized=True,
            maybe_emit_state_changed_event=lambda: None,
            _refresh_wifi_attributes=refresh,
            _refresh_wifi_attributes_after_delay=refresh,
            device=SimpleNamespace(
                available=True,
                gateway=SimpleNamespace(
                    async_create_background_task=create_background_task
                ),
            ),
        )

    init_switch = make_switch("init")
    control_switch = make_switch("control")
    init_task = asyncio.create_task(
        wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(init_switch, cluster)
    )
    await reset_started.wait()
    control_task = asyncio.create_task(
        wifi.ShellyWiFiEnableSwitch.async_turn_on_off(control_switch, True)
    )
    await asyncio.sleep(0)
    operations_while_reset_is_blocked = operations.copy()

    release_reset.set()
    await asyncio.gather(init_task, control_task)
    if background_tasks:
        await asyncio.gather(*background_tasks)

    assert operations_while_reset_is_blocked == ["startup reset start"]
    assert operations == [
        "startup reset start",
        "startup reset end",
        "switch transaction",
    ]


async def test_wifi_enable_switch_initialization_handles_write_failure(monkeypatch):
    """A failed background Action=0 write is logged and does not read back."""
    debug_messages = []
    refresh = AsyncMock()
    cluster = _FakeCluster()
    background_tasks = []
    device = SimpleNamespace(available=True)

    async def fail_write(_cluster, _attributes):
        device.available = False
        raise TimeoutError("request timed out")

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", fail_write)
    switch = SimpleNamespace(
        debug=lambda *args: debug_messages.append(args),
        _tracked_tasks=[],
        unique_id="initialization-write-failure",
        maybe_emit_state_changed_event=lambda: None,
        _refresh_wifi_attributes=refresh,
        device=device,
    )
    device.gateway = SimpleNamespace(
        async_create_background_task=create_background_task
    )

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)
    assert not debug_messages
    assert len(background_tasks) == 1
    await background_tasks[0]

    assert len(debug_messages) == 1
    assert debug_messages[0][0] == "Could not refresh staged Shelly Wi-Fi settings: %s"
    assert str(debug_messages[0][1]) == "request timed out"
    refresh.assert_not_awaited()


async def test_delayed_wifi_refresh_waits_for_cluster_transaction_lock(monkeypatch):
    """A delayed refresh cannot race a later switch transaction."""
    cluster = _FakeCluster()
    lock = wifi._get_wifi_setup_lock(cluster)
    delays = []
    refresh_started = asyncio.Event()

    async def no_sleep(delay):
        delays.append(delay)

    async def refresh():
        refresh_started.set()
        return {"status": "disconnected"}

    monkeypatch.setattr(wifi, "asyncio", SimpleNamespace(sleep=no_sleep), raising=False)
    switch = SimpleNamespace(
        _cluster=cluster,
        device=SimpleNamespace(available=True),
        _refresh_wifi_attributes=refresh,
    )

    async with lock:
        refresh_task = asyncio.create_task(
            wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(switch)
        )
        await asyncio.sleep(0)
        refreshed_while_locked = refresh_started.is_set()

    await refresh_task

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    assert not refreshed_while_locked
    assert refresh_started.is_set()


@pytest.mark.parametrize("recovery_fails", [False, True])
@pytest.mark.parametrize("readback_fails", [False, True])
@pytest.mark.parametrize("previous_enabled", [False, None])
async def test_wifi_enable_switch_recovers_staged_settings_on_apply_failure(
    monkeypatch, recovery_fails, readback_fails, previous_enabled
):
    """A failed apply reloads staged values without masking the write error."""
    cluster = _FakeCluster(enable=previous_enabled)
    action_attribute = wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name
    enable_attribute = wifi.ShellyWiFiSetupCluster.AttributeDefs.enable.name
    apply_error = wifi.ZHAException("apply failed")
    writes = []
    reads = []
    debug_messages = []
    background_tasks = []

    async def write_attributes_safe(_cluster, attributes):
        writes.append(attributes.copy())
        if attributes == {enable_attribute: True}:
            cluster.enable = True
        if attributes == {action_attribute: 1}:
            raise apply_error
        if recovery_fails and len(writes) == 4:
            raise TimeoutError("recovery failed")

    async def read_attributes(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        if readback_fails:
            return {}
        cluster.enable = False
        return {"enable": False, "status": "disconnected", "ip": ""}

    async def refresh_wifi_attributes():
        return await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes(switch)

    async def refresh_after_delay():
        pass

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", read_attributes)
    monkeypatch.setattr(
        wifi.ShellyWiFiEnableSwitch,
        "_schedule_wifi_status_refresh",
        lambda _switch: None,
    )
    switch = SimpleNamespace(
        _cluster=cluster,
        _tracked_tasks=[],
        unique_id="apply-failure",
        _wifi_setup_initialized=True,
        maybe_emit_state_changed_event=lambda: None,
        debug=lambda *args: debug_messages.append(args),
        device=SimpleNamespace(
            available=False,
            gateway=SimpleNamespace(
                async_create_background_task=create_background_task
            ),
        ),
        _refresh_wifi_attributes_after_delay=refresh_after_delay,
    )
    switch._refresh_wifi_attributes = refresh_wifi_attributes

    async def recover_wifi_settings(previous_enabled):
        return await wifi.ShellyWiFiEnableSwitch._recover_wifi_settings(
            switch, previous_enabled
        )

    def restore_cached_wifi_enabled(previous_enabled):
        return wifi.ShellyWiFiEnableSwitch._restore_cached_wifi_enabled(
            switch, previous_enabled
        )

    switch._recover_wifi_settings = recover_wifi_settings
    switch._restore_cached_wifi_enabled = restore_cached_wifi_enabled

    with pytest.raises(wifi.ZHAException, match="apply failed") as err:
        await wifi.ShellyWiFiEnableSwitch.async_turn_on_off(switch, True)

    assert err.value is apply_error
    assert writes == [
        {action_attribute: 0},
        {enable_attribute: True},
        {action_attribute: 1},
        {action_attribute: 0},
    ]
    assert len(reads) == 1
    if recovery_fails or readback_fails:
        assert not switch._wifi_setup_initialized
        assert cluster.enable is previous_enabled
        assert cluster.cache_updates[-1] == (
            wifi.ShellyWiFiSetupCluster.AttributeDefs.enable,
            previous_enabled,
        )
        assert debug_messages
    else:
        assert switch._wifi_setup_initialized
        assert cluster.enable is False
        assert cluster.cache_updates == []
        assert debug_messages == []
    assert background_tasks == []


@pytest.mark.parametrize("cache_update_fails", [False, True])
async def test_wifi_recovery_reports_readback_and_cache_failures(
    monkeypatch, cache_update_fails
):
    """Recovery logs readback failures and preserves errors from cache restoration."""
    cluster = _FakeCluster(enable=True)
    cluster.fail_cache_update = cache_update_fails
    writes = []
    debug_messages = []

    async def write_attributes_safe(_cluster, attributes):
        writes.append(attributes.copy())

    async def fail_readback():
        raise RuntimeError("readback failed")

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    switch = SimpleNamespace(
        _cluster=cluster,
        debug=lambda *args: debug_messages.append(args),
        _refresh_wifi_attributes=fail_readback,
    )

    def restore_cached_wifi_enabled(previous_enabled):
        return wifi.ShellyWiFiEnableSwitch._restore_cached_wifi_enabled(
            switch, previous_enabled
        )

    switch._restore_cached_wifi_enabled = restore_cached_wifi_enabled

    await wifi.ShellyWiFiEnableSwitch._recover_wifi_settings(switch, False)

    assert writes == [{wifi.ShellyWiFiSetupCluster.AttributeDefs.action.name: 0}]
    assert any(
        "Could not read back Shelly Wi-Fi settings" in args[0]
        for args in debug_messages
    )
    assert any(
        "Enable readback missing after recovery" in args[0] for args in debug_messages
    )
    if cache_update_fails:
        assert cluster.enable is True
        assert any(
            "Could not restore cached Shelly Wi-Fi Enable" in args[0]
            for args in debug_messages
        )
    else:
        assert cluster.enable is False
        assert cluster.cache_updates == [
            (wifi.ShellyWiFiSetupCluster.AttributeDefs.enable, False)
        ]


async def test_wifi_enable_switch_initializes_from_device_config(monkeypatch):
    """Refresh staged cluster values asynchronously before enabling the switch."""
    writes = []
    reads = []
    background_tasks = []
    cluster = _FakeCluster()

    async def write_attributes_safe(cluster_arg, attributes):
        writes.append((cluster_arg, attributes.copy()))

    async def read_attributes(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    def create_background_task(coroutine, name):
        task = asyncio.create_task(coroutine, name=name)
        background_tasks.append(task)
        return task

    monkeypatch.setattr(wifi, "write_attributes_safe", write_attributes_safe)
    monkeypatch.setattr(wifi, "safe_read", read_attributes)
    switch = SimpleNamespace(
        _cluster=cluster,
        _tracked_tasks=[],
        unique_id="device-config-initialization",
        maybe_emit_state_changed_event=lambda: None,
        device=SimpleNamespace(
            available=True,
            gateway=SimpleNamespace(
                async_create_background_task=create_background_task
            ),
        ),
    )

    async def refresh_wifi_attributes():
        return await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes(switch)

    switch._refresh_wifi_attributes = refresh_wifi_attributes

    await wifi.ShellyWiFiEnableSwitch.async_initialize_cluster(switch, cluster)

    assert writes == []
    assert reads == []
    assert len(background_tasks) == 1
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


@pytest.mark.parametrize(
    "model",
    [
        "1PM",
        "1",
        "1L",
        "2L",
        "2PM",
        "Dimmer",
        "Dimmer 0-1/10",
        "Dimmer US",
        "EM",
        "EM Mini",
        "Fil Pilote",
        "I4",
        "I4 Mini",
        "Mini1",
        "Mini1PM",
        "Plug C",
        "Plug C PM",
        "Plug US",
        "Power Strip",
        "Power Strip US",
    ],
)
def test_shelly_wifi_entities_registered(zigpy_device_from_v2_quirk, model):
    """Expose WiFi configuration and diagnostics on supported Shelly models."""
    quirked = zigpy_device_from_v2_quirk(
        "Shelly",
        model,
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids={
            SHELLY_WIFI_SETUP_ENDPOINT_ID: {
                0xFC01: ClusterType.Server,
                SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
            }
        },
    )
    definition = quirked._quirk_registry_entry.zha_device_factory.quirk_definition

    assert any(
        entity.entity_cls.__name__ == "ShellyWiFiEnableSwitch"
        for entity in definition.added_entities
    )
    assert {
        (entity.attribute_name, entity.entity_type)
        for entity in definition.entity_metadata
        if hasattr(entity, "attribute_name")
    } >= {
        ("status", EntityType.DIAGNOSTIC),
        ("ip", EntityType.DIAGNOSTIC),
    }


def test_shelly_presence_wifi_entities_registered(zigpy_device_from_v2_quirk):
    """The separate Shelly Presence quirk also exposes WiFi entities."""
    quirked = zigpy_device_from_v2_quirk(
        "Shelly",
        "Presence",
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids={
            1: {0xFC21: ClusterType.Server},
            SHELLY_WIFI_SETUP_ENDPOINT_ID: {
                0xFC01: ClusterType.Server,
                SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
            },
        },
    )
    definition = quirked._quirk_registry_entry.zha_device_factory.quirk_definition

    assert any(
        entity.entity_cls.__name__ == "ShellyWiFiEnableSwitch"
        for entity in definition.added_entities
    )
    assert {
        (entity.attribute_name, entity.entity_type)
        for entity in definition.entity_metadata
        if hasattr(entity, "attribute_name")
    } >= {
        ("status", EntityType.DIAGNOSTIC),
        ("ip", EntityType.DIAGNOSTIC),
    }


async def test_shelly_wifi_entities_discovered_in_zha():
    """The Shelly WiFi switch is created even without an Enable cache value."""
    async with zha_gateway() as gateway:
        ieee = t.EUI64.convert("00:12:4b:00:00:00:00:01")
        device = zigpy.device.Device(
            gateway.application_controller, ieee, t.NWK(0x1234)
        )
        device.manufacturer = "Shelly"
        device.model = "1L"
        device.node_desc = NodeDescriptor(
            logical_type=LogicalType.Router, manufacturer_code=SHELLY_MANUFACTURER_CODE
        )

        endpoints = {
            1: (0x0104, 0x010A, [0, 3, 4, 5, 6], [0x19]),
            2: (0x0104, 0x0000, [7], [3, 4, 5, 6]),
            3: (0x0104, 0x0000, [7], [3, 4, 5, 6]),
            239: (
                0xC001,
                0x2001,
                [0xFC01, SHELLY_WIFI_SETUP_CLUSTER_ID],
                [],
            ),
            242: (0xA1E0, 0x0061, [], [0x21]),
        }
        for endpoint_id, (
            profile_id,
            device_type,
            in_clusters,
            out_clusters,
        ) in endpoints.items():
            endpoint = device.add_endpoint(endpoint_id)
            endpoint.profile_id = profile_id
            endpoint.device_type = device_type
            for cluster_id in in_clusters:
                endpoint.add_input_cluster(cluster_id)
            for cluster_id in out_clusters:
                endpoint.add_output_cluster(cluster_id)

        device = DEVICE_REGISTRY.resolve(device)
        for endpoint in device.endpoints.values():
            endpoint.request = AsyncMock(return_value=[0])

        wifi_cluster = device.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters[
            SHELLY_WIFI_SETUP_CLUSTER_ID
        ]
        _patch_cluster(
            wifi_cluster,
            {0: t.CharacterString("disconnected"), 1: t.CharacterString("")},
        )
        gateway.application_controller.devices[ieee] = device
        await gateway.async_device_initialized(device)
        await gateway.async_block_till_done()

        zha_device = gateway.get_device(ieee)
        wifi_switch = zha_device.get_platform_entity(
            Platform.SWITCH, unique_id=f"{ieee}-239-wifi_enabled"
        )
        wifi_status = zha_device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{ieee}-239-status"
        )
        wifi_ip = zha_device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{ieee}-239-ip"
        )
        assert isinstance(wifi_switch, wifi.ShellyWiFiEnableSwitch)
        assert wifi_switch.is_on is False
        assert not wifi_switch.available
        assert wifi_status.native_value == "disconnected"
        assert wifi_ip.native_value == ""


async def test_shelly_presence_wifi_entities_discovered_in_zha():
    """The Presence quirk exposes Wi-Fi entities through ZHA discovery."""
    async with zha_gateway() as gateway:
        ieee = t.EUI64.convert("00:12:4b:00:00:00:00:02")
        device = zigpy.device.Device(
            gateway.application_controller, ieee, t.NWK(0x1235)
        )
        device.manufacturer = "Shelly"
        device.model = "Presence"
        device.node_desc = NodeDescriptor(
            logical_type=LogicalType.Router, manufacturer_code=SHELLY_MANUFACTURER_CODE
        )

        endpoints = {
            1: (0x0104, 0x010A, [0xFC21], []),
            SHELLY_WIFI_SETUP_ENDPOINT_ID: (
                SHELLY_WIFI_SETUP_PROFILE_ID,
                0x2001,
                [0xFC01, SHELLY_WIFI_SETUP_CLUSTER_ID],
                [],
            ),
        }
        for endpoint_id, (
            profile_id,
            device_type,
            in_clusters,
            out_clusters,
        ) in endpoints.items():
            endpoint = device.add_endpoint(endpoint_id)
            endpoint.profile_id = profile_id
            endpoint.device_type = device_type
            for cluster_id in in_clusters:
                endpoint.add_input_cluster(cluster_id)
            for cluster_id in out_clusters:
                endpoint.add_output_cluster(cluster_id)

        device = DEVICE_REGISTRY.resolve(device)
        for endpoint in device.endpoints.values():
            endpoint.request = AsyncMock(return_value=[0])

        wifi_cluster = device.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters[
            SHELLY_WIFI_SETUP_CLUSTER_ID
        ]
        _patch_cluster(
            wifi_cluster,
            {0: t.CharacterString("disconnected"), 1: t.CharacterString("")},
        )
        gateway.application_controller.devices[ieee] = device
        await gateway.async_device_initialized(device)
        await gateway.async_block_till_done()

        zha_device = gateway.get_device(ieee)
        wifi_switch = zha_device.get_platform_entity(
            Platform.SWITCH, unique_id=f"{ieee}-239-wifi_enabled"
        )
        wifi_status = zha_device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{ieee}-239-status"
        )
        wifi_ip = zha_device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{ieee}-239-ip"
        )
        assert isinstance(wifi_switch, wifi.ShellyWiFiEnableSwitch)
        assert wifi_switch.is_on is False
        assert not wifi_switch.available
        assert wifi_status.native_value == "disconnected"
        assert wifi_ip.native_value == ""
