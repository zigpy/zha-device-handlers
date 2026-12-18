"""Tests for TS011F smart circuit breaker quirks."""

import asyncio
import time
from unittest import mock

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic, Groups, Identify, OnOff, Ota, Scenes, Time
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.clusters.smartenergy import Metering

from tests.common import ClusterListener
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.tuya import TuyaZBE000Cluster, TuyaZBExternalSwitchTypeCluster
from zhaquirks.tuya.ts011f_breaker import (
    TongouProtectionCluster,
    decode_records,
    encode_record,
)

TEMP_POWER_CMD = TongouProtectionCluster.ClientCommandDefs.temp_power_settings_report.id
CURR_VOLT_CMD = (
    TongouProtectionCluster.ClientCommandDefs.current_voltage_settings_report.id
)

zhaquirks.setup()


OC_RECORD = (CURR_VOLT_CMD, TongouProtectionCluster.OVER_CURRENT.setting_id)
OV_RECORD = (CURR_VOLT_CMD, TongouProtectionCluster.OVER_VOLTAGE.setting_id)
POWER_RECORD = (TEMP_POWER_CMD, TongouProtectionCluster.POWER.setting_id)


def _is_fresh(cluster, rid) -> bool:
    """Return True if the record was confirmed by a query within the cooldown."""
    return cluster._mirror.is_fresh(rid, cluster.REFRESH_COOLDOWN)


def _mark_fresh(cluster, rid) -> None:
    """Force a record fresh, as if a query reply had just confirmed it."""
    cluster._mirror._fresh_at[rid] = time.monotonic()


CLUSTER_IDS = {
    1: {
        Basic.cluster_id: ClusterType.Server,
        Identify.cluster_id: ClusterType.Server,
        Groups.cluster_id: ClusterType.Server,
        Scenes.cluster_id: ClusterType.Server,
        OnOff.cluster_id: ClusterType.Server,
        Metering.cluster_id: ClusterType.Server,
        ElectricalMeasurement.cluster_id: ClusterType.Server,
        TemperatureMeasurement.cluster_id: ClusterType.Server,
        TuyaZBE000Cluster.cluster_id: ClusterType.Server,
        TuyaZBExternalSwitchTypeCluster.cluster_id: ClusterType.Server,
        Ota.cluster_id: ClusterType.Client,
        Time.cluster_id: ClusterType.Client,
    }
}

# Sample group reports:
# 0xE7: over_current (1) = ON, 32A; over_voltage (3) = ON, 250V; under_voltage (4) = OFF, 180V
SAMPLE_E7_REPORT = (
    bytes([1, 1, 0x00, 32]) + bytes([3, 1, 0x00, 250]) + bytes([4, 0, 0x00, 180])
)
# 0xE6: temperature (5) = ON, 80C; power (7) = OFF, 10kW
SAMPLE_E6_REPORT = bytes([5, 1, 0x00, 80]) + bytes([7, 0, 0x00, 10])


def _make_report_hdr(command_id: int, tsn: int = 1) -> foundation.ZCLHeader:
    """Create a Server_to_Client ZCL cluster command header."""
    return foundation.ZCLHeader.cluster(
        tsn=tsn,
        command_id=command_id,
        direction=foundation.Direction.Server_to_Client,
    )


def _deliver_async_report(cluster, command_id: int, data: bytes) -> None:
    """Deliver a non-TSN-matched async report via handle_cluster_request."""
    args = cluster.client_commands[command_id].schema(data=data)
    cluster.handle_cluster_request(_make_report_hdr(command_id, tsn=200), args)


def _default_response(
    command_id: int, status: foundation.Status
) -> foundation.CommandSchema:
    """Build a zigpy ZCL DefaultResponse for command_id and status."""
    return foundation.GENERAL_COMMANDS[
        foundation.GeneralCommand.Default_Response
    ].schema(command_id=command_id, status=status)


@pytest.fixture
def breaker_device(zigpy_device_from_v2_quirk):
    """Return a quirked TS011F breaker device."""
    return zigpy_device_from_v2_quirk(
        "_TZ3000_cayepv1a",
        "TS011F",
        cluster_ids=CLUSTER_IDS,
    )


def test_encode_decode_records():
    """Test 4-byte record encoding and decoding, including unknown IDs and trailing bytes."""
    encoded = encode_record(3, True, 260)
    assert encoded == bytes([3, 1, 0x01, 0x04])

    # Append an unknown setting ID (99) and 2 trailing partial bytes
    raw = encoded + bytes([99, 0, 0x00, 0x10, 0xFF, 0xFF])
    decoded = list(decode_records(raw))
    assert decoded == [(3, True, 260), (99, False, 16)]


def test_inbound_reports_update_attributes_and_filter_mismatched_group(breaker_device):
    """Test that incoming 0xE6/0xE7 reports update attributes and reject wrong-group IDs."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    listener = ClusterListener(cluster)

    assert cluster.get("over_current_threshold") is None
    assert cluster.get("over_current_enabled") is None

    # Deliver 0xE7 report with an unknown sid=99 and a wrong-group sid=5 (temperature)
    args_e7 = cluster.client_commands[CURR_VOLT_CMD].schema(
        data=SAMPLE_E7_REPORT + bytes([99, 1, 0, 50]) + bytes([5, 1, 0, 77])
    )
    cluster.handle_cluster_request(_make_report_hdr(CURR_VOLT_CMD), args_e7)

    attr_defs = TongouProtectionCluster.AttributeDefs
    assert (attr_defs.over_current_enabled.id, True) in listener.attribute_updates
    assert (attr_defs.over_current_threshold.id, 32) in listener.attribute_updates
    assert (attr_defs.over_voltage_enabled.id, True) in listener.attribute_updates
    assert (attr_defs.over_voltage_threshold.id, 250) in listener.attribute_updates
    assert (attr_defs.under_voltage_enabled.id, False) in listener.attribute_updates
    assert (attr_defs.under_voltage_threshold.id, 180) in listener.attribute_updates
    # Temperature (sid=5) belongs to 0xE6, so it must be ignored in a 0xE7 report
    assert cluster.get("temperature_threshold") is None

    # Deliver 0xE6 report
    args_e6 = cluster.client_commands[TEMP_POWER_CMD].schema(data=SAMPLE_E6_REPORT)
    cluster.handle_cluster_request(_make_report_hdr(TEMP_POWER_CMD), args_e6)

    assert (attr_defs.temperature_enabled.id, True) in listener.attribute_updates
    assert (attr_defs.temperature_threshold.id, 80) in listener.attribute_updates
    assert (attr_defs.power_enabled.id, False) in listener.attribute_updates
    assert (attr_defs.power_threshold.id, 10) in listener.attribute_updates

    # Unrelated command IDs must pass through without touching the mirror
    seq_before = cluster._mirror.seq
    cluster.handle_cluster_request(_make_report_hdr(0x01), mock.MagicMock())
    assert cluster._mirror.seq == seq_before


async def test_write_refuses_when_companion_drifted_from_cache(breaker_device):
    """Test that enabling a protection refuses if cached threshold drifted, while disabling succeeds."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    # Seed stale cache: over_current enabled=False, threshold=32A
    cluster.report_received(CURR_VOLT_CMD, bytes([1, 0, 0x00, 32]))

    # On the actual breaker, threshold was changed externally to 50A
    live_record = bytes([1, 0, 0x00, 50])
    calls: list[tuple[int, bytes]] = []

    async def fake_command(command_id: int, payload: bytes):
        nonlocal live_record
        calls.append((command_id, payload))
        if payload == b"":
            cluster.report_received(CURR_VOLT_CMD, live_record)
        else:
            live_record = payload
            cluster.report_received(command_id, payload)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        # First attempt to enable must refuse because cached threshold (32A) != live (50A)
        res_refused = await cluster.write_attributes(
            {"over_current_enabled": t.Bool.true}
        )

    assert calls == [(CURR_VOLT_CMD, b"")]
    assert res_refused == [
        [
            foundation.WriteAttributesStatusRecord(
                foundation.Status.FAILURE,
                cluster.AttributeDefs.over_current_enabled.id,
            )
        ]
    ]
    # Cache is now synced with the device's real state
    assert cluster.get("over_current_enabled") is False
    assert cluster.get("over_current_threshold") == 50

    # Retrying now that cache matches hardware succeeds with the 50A threshold
    calls.clear()
    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res_ok = await cluster.write_attributes({"over_current_enabled": t.Bool.true})

    assert calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 50])),
        (CURR_VOLT_CMD, b""),
    ]
    assert res_ok == [
        [
            foundation.WriteAttributesStatusRecord(
                foundation.Status.SUCCESS,
                cluster.AttributeDefs.over_current_enabled.id,
            )
        ]
    ]
    assert cluster.get("over_current_enabled") is True
    assert cluster.get("over_current_threshold") == 50

    # Disabling a protection must succeed even if threshold drifted (50A -> 60A), keeping 60A
    live_record = bytes([1, 1, 0x00, 60])
    calls.clear()
    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res_disable = await cluster.write_attributes(
            {"over_current_enabled": t.Bool.false}
        )
    assert res_disable[0][0].status == foundation.Status.SUCCESS
    assert calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 0, 0x00, 60])),
        (CURR_VOLT_CMD, b""),
    ]
    assert cluster.get("over_current_enabled") is False
    assert cluster.get("over_current_threshold") == 60


async def test_write_idempotent_noop_and_whole_float(breaker_device):
    """Test that unchanged writes skip the write frame and whole-number floats work."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    live_e7 = bytearray(SAMPLE_E7_REPORT)
    calls: list[tuple[int, bytes]] = []

    async def fake_command(command_id: int, payload: bytes):
        calls.append((command_id, payload))
        if payload == b"":
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        else:
            live_e7[:4] = payload
            cluster.report_received(command_id, payload)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        # Writing the already-active value (32.0 as ZHA Number sends) only queries
        res_noop = await cluster.write_attributes({"over_current_threshold": 32.0})
        assert _is_fresh(cluster, OC_RECORD)
        # Writing a new whole-number float (40.0) queries, writes, and reads back
        res_write = await cluster.write_attributes({"over_current_threshold": 40.0})

    assert res_noop[0][0].status == foundation.Status.SUCCESS
    assert res_write[0][0].status == foundation.Status.SUCCESS
    assert calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 40])),
        (CURR_VOLT_CMD, b""),
    ]
    assert cluster.get("over_current_threshold") == 40


async def test_write_validation_rejects_bad_types_and_ranges(breaker_device):
    """Test cluster-level validation rejects invalid types and out-of-range values."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    invalid_writes = [
        {"under_voltage_threshold": 39},  # below 40V min
        {"under_voltage_threshold": 241},  # above 240V max
        {"over_voltage_threshold": 89},  # below 90V min
        {"over_current_threshold": True},  # bool is not a valid threshold
        {"over_current_threshold": 32.5},  # fractional float
        {"over_current_enabled": 2},  # invalid bool int
        {"over_current_enabled": "yes"},  # invalid bool string
    ]

    with mock.patch.object(cluster, "command") as cmd_mock:
        for attrs in invalid_writes:
            res = await cluster.write_attributes(attrs)
            assert res[0][0].status == foundation.Status.FAILURE

    assert cmd_mock.call_count == 0


async def test_write_rejection_and_readback_recovery(breaker_device, monkeypatch):
    """Test write rejection, fallback read-back on timeout, and VERIFY_WITH_READBACK."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    # 1. Breaker refuses the new value and reports back the old value (180V instead of 190V);
    #    cluster must re-emit the confirmed 180V even when 180V was already cached.
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
    listener = ClusterListener(cluster)

    async def fake_refuse(command_id: int, payload: bytes):
        cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_refuse):
        res = await cluster.write_attributes({"under_voltage_threshold": 190})
    assert res[0][0].status == foundation.Status.FAILURE
    assert cluster.get("under_voltage_threshold") == 180
    assert (
        cluster.AttributeDefs.under_voltage_threshold.id,
        180,
    ) in listener.attribute_updates

    # 2. Write reply is dropped (timeout), but fallback read-back confirms hardware applied 40A
    calls: list[tuple[int, bytes]] = []

    async def fake_dropped_write_reply(command_id: int, payload: bytes):
        calls.append((command_id, payload))
        if len(calls) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        elif len(calls) == 2:
            # Write reply dropped — send unrelated/partial report without sid=1
            cluster.report_received(CURR_VOLT_CMD, bytes([3, 1, 0x00, 250]))
        else:
            # Fallback read-back confirms 40A was applied
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_dropped_write_reply):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 40])),
        (CURR_VOLT_CMD, b""),
    ]

    # 3. Skipping unconditional read-back when VERIFY_WITH_READBACK = False
    monkeypatch.setattr(TongouProtectionCluster, "VERIFY_WITH_READBACK", False)
    no_rb_calls: list[tuple[int, bytes]] = []

    async def fake_no_readback(command_id: int, payload: bytes):
        no_rb_calls.append((command_id, payload))
        if len(no_rb_calls) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        else:
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 45]))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_no_readback):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert no_rb_calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 45])),
    ]


async def test_read_attributes_queries_and_caches(breaker_device):
    """Test that read_attributes respects cache flags, queries needed groups, and deduplicates."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    async def fake_query(command_id: int, payload: bytes):
        await asyncio.sleep(0)
        if command_id == CURR_VOLT_CMD:
            return cluster.client_commands[CURR_VOLT_CMD].schema(data=SAMPLE_E7_REPORT)
        return cluster.client_commands[TEMP_POWER_CMD].schema(data=SAMPLE_E6_REPORT)

    with mock.patch.object(cluster, "command", side_effect=fake_query) as cmd_mock:
        # only_cache=True must not send any Zigbee commands or report uncached attrs as failure
        success, failure = await cluster.read_attributes(
            ["over_current_threshold"], only_cache=True
        )
        assert cmd_mock.call_count == 0
        assert success == {}
        assert failure == {}

        # Concurrent reads for the same group deduplicate into a single query
        (res1, fail1), (res2, fail2) = await asyncio.gather(
            cluster.read_attributes(["over_current_threshold"]),
            cluster.read_attributes(["over_voltage_threshold"]),
        )
        assert cmd_mock.call_count == 1
        assert res1 == {"over_current_threshold": 32}
        assert fail1 == {}
        assert res2 == {"over_voltage_threshold": 250}
        assert fail2 == {}

        # Subsequent read for the same group within REFRESH_COOLDOWN uses cache
        res3, fail3 = await cluster.read_attributes(["under_voltage_threshold"])
        assert cmd_mock.call_count == 1
        assert res3 == {"under_voltage_threshold": 180}
        assert fail3 == {}

        # Reading an attribute from the other group (0xE6) queries only that group
        res4, fail4 = await cluster.read_attributes(["temperature_threshold"])
        assert cmd_mock.call_count == 2
        assert res4 == {"temperature_threshold": 80}
        assert fail4 == {}

        # Unknown attributes are delegated to super()
        with pytest.raises(KeyError):
            await cluster.read_attributes([0x9999])
        assert cmd_mock.call_count == 2


async def test_partial_report_does_not_suppress_group_refresh(breaker_device):
    """Test that an unsolicited partial report does not mark the whole group fresh."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    # Unsolicited partial 0xE7 report containing only over_voltage (sid=3)
    cluster.report_received(CURR_VOLT_CMD, bytes([3, 1, 0x00, 250]))
    assert cluster.get("over_voltage_threshold") == 250
    assert cluster.get("over_current_threshold") is None

    async def fake_query(command_id: int, payload: bytes):
        return cluster.client_commands[CURR_VOLT_CMD].schema(data=SAMPLE_E7_REPORT)

    with mock.patch.object(cluster, "command", side_effect=fake_query) as cmd_mock:
        res, _ = await cluster.read_attributes(["over_current_threshold"])
    assert cmd_mock.call_count == 1
    assert res == {"over_current_threshold": 32}


async def test_write_fails_if_post_write_report_omits_attribute(
    breaker_device, monkeypatch
):
    """Test that a write fails if no post-write report carries the written record."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    calls: list[bytes] = []

    async def fake_command(command_id: int, payload: bytes):
        calls.append(payload)
        if len(calls) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        else:
            # Write echo and read-backs only carry over_voltage (sid=3)
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT[4:8])
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_enabled": False})
    assert res[0][0].status == foundation.Status.FAILURE
    assert calls == [b"", bytes([1, 0, 0x00, 32]), b""]
    assert not _is_fresh(cluster, OC_RECORD)


async def test_write_aborts_if_pre_write_report_omits_attribute(
    breaker_device, monkeypatch
):
    """Test that no write is sent if the pre-write report lacks the target record."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    calls: list[bytes] = []

    async def fake_command(command_id: int, payload: bytes):
        calls.append(payload)
        cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT[4:])  # no sid=1
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert calls == [b""]

    # A decoded record missing one of its required fields also aborts before writing
    async def fake_incomplete_record(group_id: int, payload: bytes):
        cluster._mirror.observe(
            {OC_RECORD: {cluster.AttributeDefs.over_current_enabled.id: True}}
        )

    with mock.patch.object(cluster, "_send", side_effect=fake_incomplete_record):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE


async def test_write_fails_if_companion_changes_in_post_write_report(breaker_device):
    """Test that Step 4 fails if the companion attribute in the report doesn't match."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    live_record = bytes([1, 1, 0x00, 32])

    async def fake_command(command_id: int, payload: bytes):
        nonlocal live_record
        if payload:
            # Breaker applies enabled=False, but unexpectedly mutates companion threshold 32 -> 16
            live_record = bytes([1, 0, 0x00, 16])
        cluster.report_received(CURR_VOLT_CMD, live_record)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_enabled": False})
    assert res[0][0].status == foundation.Status.FAILURE
    assert cluster.get("over_current_enabled") is False
    assert cluster.get("over_current_threshold") == 16


async def test_allow_cache_after_cooldown_expires(breaker_device, monkeypatch):
    """Test allow_cache=True skips stale cached groups but queries uncached attributes."""
    monkeypatch.setattr(TongouProtectionCluster, "REFRESH_COOLDOWN", 0.0)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    async def fake_query(command_id: int, payload: bytes):
        if command_id == CURR_VOLT_CMD:
            return cluster.client_commands[CURR_VOLT_CMD].schema(data=SAMPLE_E7_REPORT)
        return cluster.client_commands[TEMP_POWER_CMD].schema(data=SAMPLE_E6_REPORT)

    with mock.patch.object(cluster, "command", side_effect=fake_query) as cmd_mock:
        # Uncached attribute must query even with allow_cache=True
        res1, _ = await cluster.read_attributes(
            ["over_current_threshold"], allow_cache=True
        )
        assert cmd_mock.call_count == 1
        assert res1 == {"over_current_threshold": 32}

        # Now cached (and stale since REFRESH_COOLDOWN=0): allow_cache=True skips query
        res2, _ = await cluster.read_attributes(
            ["over_current_threshold"], allow_cache=True
        )
        assert cmd_mock.call_count == 1
        assert res2 == {"over_current_threshold": 32}

        # With allow_cache=False, stale group is queried again
        res3, _ = await cluster.read_attributes(
            ["over_current_threshold"], allow_cache=False
        )
        assert cmd_mock.call_count == 2
        assert res3 == {"over_current_threshold": 32}


async def test_allow_cache_queries_only_groups_with_uncached_attributes(
    breaker_device,
):
    """Test allow_cache=True does not re-query cached stale groups when mixed with uncached."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)  # 0xE7 cached, stale
    assert cluster.get("power_threshold") is None  # 0xE6 uncached

    queried_cmds: list[int] = []

    async def fake_query(command_id: int, payload: bytes):
        queried_cmds.append(command_id)
        data = SAMPLE_E7_REPORT if command_id == CURR_VOLT_CMD else SAMPLE_E6_REPORT
        return cluster.client_commands[command_id].schema(data=data)

    with mock.patch.object(cluster, "command", side_effect=fake_query):
        success, _ = await cluster.read_attributes(
            ["over_current_threshold", "power_threshold"], allow_cache=True
        )

    assert success == {"over_current_threshold": 32, "power_threshold": 10}
    assert queried_cmds == [TEMP_POWER_CMD]


async def test_cross_group_report_mid_write_updates_cache_without_waking_waiter(
    breaker_device,
):
    """Test that a 0xE6 report during a 0xE7 write updates 0xE6 cache without resolving 0xE7."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    loop = asyncio.get_running_loop()
    live_e7 = bytearray(SAMPLE_E7_REPORT)

    async def fake_command(command_id: int, payload: bytes):
        if payload == b"":
            snapshot = bytes(live_e7)
            loop.call_soon(_deliver_async_report, cluster, CURR_VOLT_CMD, snapshot)
        else:
            # Unrelated 0xE6 report arrives while wait_for() is awaiting; must not resolve 0xE7
            loop.call_soon(
                _deliver_async_report, cluster, TEMP_POWER_CMD, SAMPLE_E6_REPORT
            )
            live_e7[:4] = payload
            snapshot = bytes(live_e7)
            loop.call_later(
                0.01, _deliver_async_report, cluster, CURR_VOLT_CMD, snapshot
            )
        return _default_response(command_id, foundation.Status.SUCCESS)

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 42})

    assert res[0][0].status == foundation.Status.SUCCESS
    assert cluster.get("over_current_threshold") == 42
    assert cluster.get("temperature_threshold") == 80


async def test_fallback_readback_failures(breaker_device, monkeypatch):
    """Test fallback read-back returning old value or timing out yields Status.FAILURE."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    # 1. Write reply times out, fallback read-back returns old value (32A instead of 40A)
    calls1: list[tuple[int, bytes]] = []

    async def fake_readback_old(command_id: int, payload: bytes):
        calls1.append((command_id, payload))
        if len(calls1) in (1, 3):
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_readback_old):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls1) == 3
    assert cluster.get("over_current_threshold") == 32

    # 2. Write reply times out AND fallback read-back also times out
    calls2: list[tuple[int, bytes]] = []

    async def fake_readback_timeout(command_id: int, payload: bytes):
        calls2.append((command_id, payload))
        if len(calls2) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_readback_timeout):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls2) == 3
    assert cluster.get("over_current_threshold") == 32

    # 3. Write reply arrives (45A), then VERIFY_WITH_READBACK query times out
    calls3: list[tuple[int, bytes]] = []

    async def fake_verify_readback_timeout(command_id: int, payload: bytes):
        calls3.append((command_id, payload))
        if len(calls3) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        elif len(calls3) == 2:
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 45]))
        # 3rd call (VERIFY_WITH_READBACK query) gets no response
        return foundation.Status.SUCCESS

    with mock.patch.object(
        cluster, "command", side_effect=fake_verify_readback_timeout
    ):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls3) == 3
    # Cache shows the newest device report (the write echo); freshness is revoked
    assert cluster.get("over_current_threshold") == 45
    assert not _is_fresh(cluster, OC_RECORD)


async def test_multi_attribute_write_in_single_call(breaker_device):
    """Test writing both threshold and enabled in one write_attributes call."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    state = bytearray(SAMPLE_E7_REPORT)

    async def fake_command(command_id: int, payload: bytes):
        if payload == b"":
            cluster.report_received(command_id, bytes(state))
        else:
            state[:4] = payload
            cluster.report_received(command_id, bytes(state))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes(
            {"over_current_threshold": 45, "over_current_enabled": False}
        )

    assert [r.status for r in res[0]] == [
        foundation.Status.SUCCESS,
        foundation.Status.SUCCESS,
    ]
    assert cluster.get("over_current_threshold") == 45
    assert cluster.get("over_current_enabled") is False


async def test_failed_write_invalidates_refresh_and_publishes_live_value(
    breaker_device, monkeypatch
):
    """Test F1, F4, F5: DeliveryError fallback, refresh invalidation, and cold-cache publish."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    # 1. Cold cache + indeterminate write failure still publishes live pre-write value (F5)
    calls1: list[tuple[int, bytes]] = []

    async def fake_cold_fail(command_id: int, payload: bytes):
        calls1.append((command_id, payload))
        if len(calls1) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        elif len(calls1) == 2:
            raise OSError("DeliveryError simulated")
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_cold_fail):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls1) == 3  # pre-write query, failed write, fallback read-back (F4)
    assert cluster.get("over_current_threshold") == 32  # published from before (F5)

    # 2. DeliveryError on write frame recovers via fallback read-back (F4)
    calls2: list[tuple[int, bytes]] = []

    async def fake_delivery_error_recovers(command_id: int, payload: bytes):
        calls2.append((command_id, payload))
        if len(calls2) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        elif len(calls2) == 2:
            raise OSError("DeliveryError after ACK lost")
        else:
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
        return foundation.Status.SUCCESS

    with mock.patch.object(
        cluster, "command", side_effect=fake_delivery_error_recovers
    ):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert len(calls2) == 3
    assert cluster.get("over_current_threshold") == 40

    # 3. Indeterminate write failure invalidates record freshness so next read re-queries (F1)
    async def fake_refresh(command_id: int, payload: bytes):
        cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_refresh):
        await cluster.read_attributes(["over_current_threshold"])
    assert _is_fresh(cluster, OC_RECORD)

    calls3: list[tuple[int, bytes]] = []

    async def fake_indeterminate_fail(command_id: int, payload: bytes):
        calls3.append((command_id, payload))
        if len(calls3) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_indeterminate_fail):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.FAILURE
    assert not _is_fresh(cluster, OC_RECORD)


async def test_queued_writes_run_in_order_and_failure_keeps_newest_report(
    breaker_device, monkeypatch
):
    """Test FIFO writes: each queued write runs; a failure leaves the newest report cached."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)

    live_e7 = bytearray(SAMPLE_E7_REPORT)
    writes_sent: list[int] = []
    first_write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    fail_queries = False

    async def fake_command(command_id: int, payload: bytes):
        nonlocal fail_queries
        if payload == b"":
            if not fail_queries:
                cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
                if live_e7[3] == 34:
                    fail_queries = True  # device goes quiet after 34 is confirmed
        else:
            threshold = int.from_bytes(payload[2:4], "big")
            writes_sent.append(threshold)
            if threshold == 33:
                first_write_started.set()
                await release_first_write.wait()
            live_e7[:4] = payload
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        task_33 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 33})
        )
        await first_write_started.wait()
        task_34 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 34})
        )
        task_35 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 35})
        )
        release_first_write.set()
        res_33, res_34, res_35 = await asyncio.gather(task_33, task_34, task_35)

    assert writes_sent == [33, 34]  # 35 never got past its pre-write query
    assert res_33[0][0].status == foundation.Status.SUCCESS
    assert res_34[0][0].status == foundation.Status.SUCCESS
    assert res_35[0][0].status == foundation.Status.FAILURE
    assert cluster.get("over_current_threshold") == 34  # newest device report


async def test_cancelled_queued_write_does_not_block_others(breaker_device):
    """Test that cancelling a queued write affects only its own caller."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    live_e7 = bytearray(SAMPLE_E7_REPORT)
    started, release = asyncio.Event(), asyncio.Event()

    async def fake_command(command_id: int, payload: bytes):
        if payload:
            if payload[3] == 33:
                started.set()
                await release.wait()
            live_e7[:4] = payload
        cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        task_33 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 33})
        )
        await started.wait()
        task_34 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 34})
        )
        task_35 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 35})
        )
        await asyncio.sleep(0)
        task_35.cancel()
        release.set()
        res_33, res_34 = await asyncio.wait_for(asyncio.gather(task_33, task_34), 1)
        with pytest.raises(asyncio.CancelledError):
            await task_35

    assert res_33[0][0].status == foundation.Status.SUCCESS
    assert res_34[0][0].status == foundation.Status.SUCCESS
    assert cluster.get("over_current_threshold") == 34


async def test_partial_refresh_reply_marks_only_reported_records_fresh(
    breaker_device, monkeypatch
):
    """Test F6: a partial 0xE7 reply only marks the records it contains fresh."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    calls = 0

    async def fake_partial_query(command_id: int, payload: bytes):
        nonlocal calls
        calls += 1
        # Reply contains only over_voltage (sid=3), missing over_current (1) and under_voltage (4)
        cluster.report_received(CURR_VOLT_CMD, bytes([3, 1, 0x00, 250]))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_partial_query):
        await cluster.read_attributes(["over_voltage_threshold"])
        assert _is_fresh(cluster, OV_RECORD)
        assert not _is_fresh(cluster, OC_RECORD)
        # over_voltage is served from cache; over_current still triggers a query
        await cluster.read_attributes(["over_voltage_threshold"])
        assert calls == 1
        await cluster.read_attributes(["over_current_threshold"])
        assert calls == 2


async def test_tsn_matched_reply_and_transport_error_after_report(
    breaker_device, monkeypatch
):
    """Test F7 and F8: TSN-matched reply wins over stray async report; transport error after report."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    report_schema = cluster.client_commands[CURR_VOLT_CMD].schema

    # 1. TSN-matched command() reply overrides a stray async report during read-back (F7)
    live_e7 = bytearray(SAMPLE_E7_REPORT)
    call_num = 0

    async def fake_tsn_command(command_id: int, payload: bytes):
        nonlocal call_num
        call_num += 1
        if payload == b"":
            if call_num == 3:
                # Stray async echo with stale value arrives before TSN-matched read-back
                cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
            return report_schema(data=bytes(live_e7))
        # Device echoes write payload but does NOT persist it in live_e7
        return report_schema(data=payload)

    with mock.patch.object(cluster, "command", side_effect=fake_tsn_command):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert cluster.get("over_current_threshold") == 32

    # 2. Transport error from command() after matching report already arrived (F8)
    async def fake_report_then_error(command_id: int, payload: bytes):
        if payload == b"":
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
            raise OSError("missing Default Response after report already arrived")
        live_e7[:4] = payload
        cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_report_then_error):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert cluster.get("over_current_threshold") == 40

    # 3. REQUIRE_TSN_REPLY=True rejects async-only replies and transport errors
    monkeypatch.setattr(TongouProtectionCluster, "REQUIRE_TSN_REPLY", True)

    async def fake_async_only(command_id: int, payload: bytes):
        cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_async_only):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.FAILURE

    with mock.patch.object(cluster, "command", side_effect=fake_report_then_error):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.FAILURE


async def test_atomic_multi_attr_write_and_narrowed_drift_check(breaker_device):
    """Test F9 and narrowed drift check: atomic record write; threshold write ignores enabled drift."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)

    # 1. Multi-attr write to same record sends ONE atomic write frame (F9)
    live_e7 = bytearray(SAMPLE_E7_REPORT)
    writes: list[bytes] = []

    async def fake_command(command_id: int, payload: bytes):
        if payload == b"":
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        else:
            writes.append(payload)
            live_e7[:4] = payload
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes(
            {"over_current_threshold": 10, "over_current_enabled": False}
        )
    assert [r.status for r in res[0]] == [
        foundation.Status.SUCCESS,
        foundation.Status.SUCCESS,
    ]
    assert writes == [bytes([1, 0, 0x00, 10])]

    # 2. Writing threshold succeeds even when enabled drifted on hardware (keeps live enabled)
    live_e7[:4] = bytes([1, 1, 0x00, 10])  # hardware enabled=True, cache still False
    writes.clear()
    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 25})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert writes == [bytes([1, 1, 0x00, 25])]
    assert cluster.get("over_current_enabled") is True
    assert cluster.get("over_current_threshold") == 25


async def test_read_network_failures_and_partial_isolation(breaker_device, monkeypatch):
    """Test read-path failures: transport error, truncated frame, wrong group, and group isolation."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    # 1. Transport error during read leaves the record stale and reports FAILURE
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)

    async def fake_read_transport_error(command_id: int, payload: bytes):
        raise OSError("DeliveryError during query")

    with mock.patch.object(cluster, "command", side_effect=fake_read_transport_error):
        success, failure = await cluster.read_attributes(["over_current_threshold"])
    assert success == {}
    assert failure == {"over_current_threshold": foundation.Status.FAILURE}
    assert not _is_fresh(cluster, OC_RECORD)

    # 2. Truncated frame (< 4 bytes) does not satisfy waiter or mark the record fresh;
    #    valid prefix + trailing bytes decodes the valid record and logs debug
    assert list(decode_records(bytes([1, 1, 0x00, 32, 0xFF, 0xAA]))) == [(1, True, 32)]

    async def fake_truncated(command_id: int, payload: bytes):
        cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00]))  # only 3 bytes
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_truncated):
        success, failure = await cluster.read_attributes(["over_current_threshold"])
    assert success == {}
    assert failure == {"over_current_threshold": foundation.Status.FAILURE}
    assert not _is_fresh(cluster, OC_RECORD)

    # 3. Wrong-group report during 0xE7 query updates 0xE6 cache without stamping 0xE7 fresh
    async def fake_wrong_group(command_id: int, payload: bytes):
        cluster.report_received(TEMP_POWER_CMD, SAMPLE_E6_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_wrong_group):
        success, failure = await cluster.read_attributes(["over_current_threshold"])
    assert success == {}
    assert failure == {"over_current_threshold": foundation.Status.FAILURE}
    assert not _is_fresh(cluster, OC_RECORD)
    assert cluster.get("power_threshold") == 10

    # 4. Reading both groups when 0xE7 fails and 0xE6 succeeds isolates the failure
    async def fake_one_group_fails(command_id: int, payload: bytes):
        if command_id == CURR_VOLT_CMD:
            raise OSError("0xE7 unreachable")
        cluster.report_received(TEMP_POWER_CMD, SAMPLE_E6_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_one_group_fails):
        success, failure = await cluster.read_attributes(
            ["over_current_threshold", "power_threshold"]
        )
    assert not _is_fresh(cluster, OC_RECORD)
    assert _is_fresh(cluster, POWER_RECORD)
    assert success == {"power_threshold": 10}
    assert failure == {"over_current_threshold": foundation.Status.FAILURE}


async def test_write_transport_error_matrix(breaker_device, monkeypatch):
    """Test all write-path transport errors: pre-write, write+fallback, report-then-error, read-back."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)

    # 1. Transport error on pre-write query aborts before sending write
    calls1: list[tuple[int, bytes]] = []

    async def fake_prewrite_error(command_id: int, payload: bytes):
        calls1.append((command_id, payload))
        raise OSError("DeliveryError on pre-write query")

    with mock.patch.object(cluster, "command", side_effect=fake_prewrite_error):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert calls1 == [(CURR_VOLT_CMD, b"")]
    assert cluster.get("over_current_threshold") == 32

    # 2. Transport error on write, fallback read-back returns old value -> FAILURE
    calls2: list[tuple[int, bytes]] = []

    async def fake_write_err_fallback_old(command_id: int, payload: bytes):
        calls2.append((command_id, payload))
        if len(calls2) in (1, 3):
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        else:
            raise OSError("DeliveryError on write")
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_write_err_fallback_old):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls2) == 3
    assert cluster.get("over_current_threshold") == 32

    # 3. Transport error on write AND transport error on fallback read-back -> invalidates record freshness
    _mark_fresh(cluster, OC_RECORD)
    calls3: list[tuple[int, bytes]] = []

    async def fake_write_and_fallback_err(command_id: int, payload: bytes):
        calls3.append((command_id, payload))
        if len(calls3) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
            return foundation.Status.SUCCESS
        raise OSError("DeliveryError on write and fallback")

    with mock.patch.object(cluster, "command", side_effect=fake_write_and_fallback_err):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls3) == 3
    assert not _is_fresh(cluster, OC_RECORD)
    assert cluster.get("over_current_threshold") == 32

    # 4. Transport error on write AFTER matching write reply already arrived -> proceeds to read-back
    calls4: list[tuple[int, bytes]] = []

    async def fake_write_report_then_err(command_id: int, payload: bytes):
        calls4.append((command_id, payload))
        if len(calls4) == 1:
            cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
            return foundation.Status.SUCCESS
        if len(calls4) == 2:
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
            raise OSError("missing Default Response after write reply arrived")
        cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_write_report_then_err):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert len(calls4) == 3
    assert cluster.get("over_current_threshold") == 40

    # 5. Write reply arrives, then VERIFY_WITH_READBACK raises transport error -> FAILURE & invalidates refresh
    _mark_fresh(cluster, OC_RECORD)
    calls5: list[tuple[int, bytes]] = []

    async def fake_readback_transport_err(command_id: int, payload: bytes):
        calls5.append((command_id, payload))
        if len(calls5) == 1:
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
            return foundation.Status.SUCCESS
        if len(calls5) == 2:
            cluster.report_received(CURR_VOLT_CMD, bytes([1, 1, 0x00, 45]))
            return foundation.Status.SUCCESS
        raise OSError("DeliveryError on VERIFY_WITH_READBACK")

    with mock.patch.object(cluster, "command", side_effect=fake_readback_transport_err):
        res = await cluster.write_attributes({"over_current_threshold": 45})
    assert res[0][0].status == foundation.Status.FAILURE
    assert len(calls5) == 3
    assert not _is_fresh(cluster, OC_RECORD)
    # Newest device report (write echo, 45) stays cached; freshness is revoked
    assert cluster.get("over_current_threshold") == 45


async def test_cancellation_mid_write_cleans_up_and_unblocks_cluster(breaker_device):
    """Test CancelledError mid-write releases lock, clears state, and leaves cluster usable."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)

    in_flight = asyncio.Event()
    never = asyncio.Event()

    async def fake_hanging(command_id: int, payload: bytes):
        in_flight.set()
        await never.wait()
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_hanging):
        task = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 40})
        )
        await in_flight.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not cluster._lock.locked()

    # Subsequent write must work normally after cancellation
    live_e7 = bytearray(SAMPLE_E7_REPORT)

    async def fake_ok(command_id: int, payload: bytes):
        if payload == b"":
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        else:
            live_e7[:4] = payload
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_ok):
        res = await cluster.write_attributes({"over_current_threshold": 40})
    assert res[0][0].status == foundation.Status.SUCCESS
    assert cluster.get("over_current_threshold") == 40


async def test_mixed_group_and_concurrent_read_write_isolation(
    breaker_device, monkeypatch
):
    """Test multi-group partial failure, mixed virtual+standard failure, and read/write concurrency."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    ext_attr = TuyaZBExternalSwitchTypeCluster.AttributeDefs.external_switch_type

    # 1. Writing two different groups in one call: 0xE7 fails, 0xE6 succeeds independently
    live_e6 = bytearray(SAMPLE_E6_REPORT)

    async def fake_e7_fails_e6_ok(command_id: int, payload: bytes):
        if command_id == CURR_VOLT_CMD:
            raise OSError("0xE7 failed")
        if payload == b"":
            cluster.report_received(TEMP_POWER_CMD, bytes(live_e6))
        else:
            live_e6[4:8] = payload
            cluster.report_received(TEMP_POWER_CMD, bytes(live_e6))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_e7_fails_e6_ok):
        res = await cluster.write_attributes(
            {"over_current_threshold": 40, "power_threshold": 12}
        )
    status_by_id = {r.attrid: r.status for r in res[0]}
    assert status_by_id == {
        cluster.AttributeDefs.over_current_threshold.id: foundation.Status.FAILURE,
        cluster.AttributeDefs.power_threshold.id: foundation.Status.SUCCESS,
    }
    assert cluster.get("power_threshold") == 12

    # 2. Mixed virtual + standard write: virtual failure does not block standard write
    remote_record = foundation.WriteAttributesStatusRecord(
        foundation.Status.SUCCESS, ext_attr.id
    )
    with (
        mock.patch.object(cluster, "command", side_effect=OSError("virtual failed")),
        mock.patch.object(
            TuyaZBExternalSwitchTypeCluster,
            "write_attributes",
            new_callable=mock.AsyncMock,
            return_value=[[remote_record]],
        ),
    ):
        res = await cluster.write_attributes(
            {"over_current_threshold": 40, ext_attr.name: 1}
        )
    assert [(r.attrid, r.status) for r in res[0]] == [
        (cluster.AttributeDefs.over_current_threshold.id, foundation.Status.FAILURE),
        (ext_attr.id, foundation.Status.SUCCESS),
    ]

    # 3. Concurrent read_attributes waits behind in-flight write and sees new value
    live_e7 = bytearray(SAMPLE_E7_REPORT)
    write_in_flight = asyncio.Event()
    release_write = asyncio.Event()

    async def fake_concurrent(command_id: int, payload: bytes):
        if payload == b"":
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        else:
            write_in_flight.set()
            await release_write.wait()
            live_e7[:4] = payload
            cluster.report_received(CURR_VOLT_CMD, bytes(live_e7))
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=fake_concurrent):
        write_task = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 55})
        )
        await write_in_flight.wait()
        read_task = asyncio.create_task(
            cluster.read_attributes(["over_current_threshold"])
        )
        release_write.set()
        write_res, (read_success, read_failure) = await asyncio.gather(
            write_task, read_task
        )

    assert write_res[0][0].status == foundation.Status.SUCCESS
    assert read_success == {"over_current_threshold": 55}
    assert read_failure == {}


async def test_concurrent_read_waits_for_second_queued_write(breaker_device):
    """Test that a concurrent read waits for a queued second write after the first completes."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    state = bytearray(SAMPLE_E7_REPORT)
    w1_writing = asyncio.Event()
    w1_release = asyncio.Event()
    w2_writing = asyncio.Event()
    w2_release = asyncio.Event()

    async def fake_command(command_id: int, payload: bytes):
        if payload:
            if payload[3] == 33:
                w1_writing.set()
                await w1_release.wait()
            elif payload[3] == 34:
                w2_writing.set()
                await w2_release.wait()
            state[:4] = payload
        return cluster.client_commands[command_id].schema(data=bytes(state))

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        w1 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 33})
        )
        await w1_writing.wait()
        w2 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 34})
        )
        await asyncio.sleep(0)
        w1_release.set()
        await w1
        await w2_writing.wait()

        read_task = asyncio.create_task(
            cluster.read_attributes(["over_current_threshold"])
        )
        try:
            await asyncio.sleep(0)
            assert not read_task.done()
        finally:
            w2_release.set()
            await w2
            read_success, read_failure = await read_task

    assert read_success == {"over_current_threshold": 34}
    assert read_failure == {}


async def test_cancelled_second_queued_write_leaves_record_stale(breaker_device):
    """Test that cancelling a second queued write mid-flight leaves the record stale."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    state = bytearray(SAMPLE_E7_REPORT)
    w1_writing = asyncio.Event()
    w1_release = asyncio.Event()
    w2_applied = asyncio.Event()
    w2_hang = asyncio.Event()

    async def fake_command(command_id: int, payload: bytes):
        if payload:
            if payload[3] == 33:
                w1_writing.set()
                await w1_release.wait()
            elif payload[3] == 34:
                state[:4] = payload
                w2_applied.set()
                await w2_hang.wait()
            state[:4] = payload
        return cluster.client_commands[command_id].schema(data=bytes(state))

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        w1 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 33})
        )
        await w1_writing.wait()
        w2 = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 34})
        )
        await asyncio.sleep(0)
        w1_release.set()
        await w1
        await w2_applied.wait()
        w2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await w2

    assert not _is_fresh(cluster, OC_RECORD)


async def test_write_queued_behind_refresh_reinvalidates_on_lock_entry(breaker_device):
    """Test that a write queued behind _refresh() re-invalidates rid inside _lock."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    state = bytearray(SAMPLE_E7_REPORT)
    refresh_in_flight = asyncio.Event()
    refresh_release = asyncio.Event()
    write_in_flight = asyncio.Event()
    write_release = asyncio.Event()

    async def fake_command(command_id: int, payload: bytes):
        if payload == b"" and not refresh_in_flight.is_set():
            refresh_in_flight.set()
            await refresh_release.wait()
        elif payload:
            write_in_flight.set()
            await write_release.wait()
            state[:4] = payload
        return cluster.client_commands[command_id].schema(data=bytes(state))

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        refresh_task = asyncio.create_task(
            cluster.read_attributes(["over_current_threshold"])
        )
        await refresh_in_flight.wait()

        write_task = asyncio.create_task(
            cluster.write_attributes({"over_current_threshold": 40})
        )
        await asyncio.sleep(0)
        refresh_release.set()
        await refresh_task
        await write_in_flight.wait()

        read2 = asyncio.create_task(cluster.read_attributes(["over_current_threshold"]))
        try:
            await asyncio.sleep(0)
            assert not read2.done()
        finally:
            write_release.set()
            await write_task
            read2_success, read2_failure = await read2

    assert read2_success == {"over_current_threshold": 40}
    assert read2_failure == {}


async def test_non_protection_attributes_delegate_to_super(breaker_device):
    """Test that stock 0xE001 attributes (external_switch_type) delegate to super()."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    ext_attr = TuyaZBExternalSwitchTypeCluster.AttributeDefs.external_switch_type

    with mock.patch.object(
        TuyaZBExternalSwitchTypeCluster,
        "read_attributes",
        new_callable=mock.AsyncMock,
        return_value=({ext_attr.name: 1}, {}),
    ) as read_mock:
        success, failure = await cluster.read_attributes([ext_attr.name])
    assert read_mock.call_count == 1
    assert success == {ext_attr.name: 1}
    assert failure == {}

    remote_record = foundation.WriteAttributesStatusRecord(
        foundation.Status.SUCCESS, ext_attr.id
    )
    with mock.patch.object(
        TuyaZBExternalSwitchTypeCluster,
        "write_attributes",
        new_callable=mock.AsyncMock,
        return_value=[[remote_record]],
    ) as write_mock:
        res = await cluster.write_attributes({ext_attr.name: 1})
    assert write_mock.call_count == 1
    assert res == [[remote_record]]


async def test_mixed_virtual_and_unknown_write_does_not_mutate_hardware(
    breaker_device,
):
    """Test that write_attributes with an unknown attribute fails before writing virtual attrs."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    async def fake_command(command_id: int, payload: bytes):
        return cluster.client_commands[command_id].schema(data=SAMPLE_E7_REPORT)

    with (
        mock.patch.object(cluster, "command", side_effect=fake_command) as cmd_mock,
        pytest.raises(KeyError),
    ):
        await cluster.write_attributes({"over_current_threshold": 40, 0x9999: 1})

    assert cmd_mock.call_count == 0


async def test_encode_write_error_does_not_trigger_fallback_query(breaker_device):
    """Test that an _encode_write() error does not trigger a fallback query."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    sent: list[bytes] = []

    async def fake_command(command_id: int, payload: bytes):
        sent.append(payload)
        return cluster.client_commands[command_id].schema(data=SAMPLE_E7_REPORT)

    with (
        mock.patch.object(cluster, "command", side_effect=fake_command),
        mock.patch.object(
            cluster, "_encode_write", side_effect=ValueError("bad encoding")
        ),
    ):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert sent == [b""]


async def test_timeout_and_missing_setting_errors(breaker_device, monkeypatch):
    """Test timeout handling on silent or empty reports."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    async def silent_command(command_id: int, payload: bytes):
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=silent_command):
        res = await cluster.write_attributes({"over_current_threshold": 30})
        assert res[0][0].status == foundation.Status.FAILURE

        success, failure = await cluster.read_attributes(["over_current_threshold"])
        assert success == {}
        assert failure == {"over_current_threshold": foundation.Status.FAILURE}
        assert not _is_fresh(cluster, OC_RECORD)

    async def empty_report_command(command_id: int, payload: bytes):
        cluster.report_received(command_id, b"")
        return foundation.Status.SUCCESS

    with mock.patch.object(cluster, "command", side_effect=empty_report_command):
        res = await cluster.write_attributes({"over_current_threshold": 30})
        assert res[0][0].status == foundation.Status.FAILURE


async def test_default_response_error_fails_fast(breaker_device, monkeypatch):
    """Test that a non-SUCCESS ZCL DefaultResponse fails without waiting for REPORT_TIMEOUT."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.25)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    err_resp = foundation.GENERAL_COMMANDS[
        foundation.GeneralCommand.Default_Response
    ].schema(
        command_id=CURR_VOLT_CMD,
        status=foundation.Status.UNSUP_CLUSTER_COMMAND,
    )

    with mock.patch.object(
        cluster, "command", new=mock.AsyncMock(return_value=err_resp)
    ):
        t0 = time.monotonic()
        success, failure = await cluster.read_attributes(["over_current_threshold"])
        elapsed = time.monotonic() - t0

    assert elapsed < 0.1
    assert success == {}
    assert failure == {"over_current_threshold": foundation.Status.FAILURE}
    assert not _is_fresh(cluster, OC_RECORD)


async def test_unchanged_report_suppresses_redundant_events_and_failed_write_reemits(
    breaker_device,
):
    """Test redundant report events are suppressed and a rejected write re-emits state."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    listener = ClusterListener(cluster)

    # First report populates cache and emits updates
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
    initial_event_count = len(listener.attribute_updates)
    assert initial_event_count == 6

    # Identical repeat report must not emit redundant attribute update events
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
    assert len(listener.attribute_updates) == initial_event_count

    # An invalid value is rejected without radio traffic, and the device's last
    # reported record is re-emitted so the UI drops the rejected value
    with mock.patch.object(cluster, "command") as cmd_mock:
        res_bad = await cluster.write_attributes({"over_current_threshold": 999})
    assert res_bad[0][0].status == foundation.Status.FAILURE
    assert cmd_mock.call_count == 0
    assert listener.attribute_updates[initial_event_count:] == [
        (cluster.AttributeDefs.over_current_enabled.id, True),
        (cluster.AttributeDefs.over_current_threshold.id, 32),
    ]


async def test_partial_tsn_reply_does_not_fall_back_to_stray_async_report(
    breaker_device, monkeypatch
):
    """Test that a partial TSN reply missing the requested key fails instead of accepting a stray report."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.02)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    schema = cluster.client_commands[CURR_VOLT_CMD].schema
    call_num = 0

    async def fake_command(command_id: int, payload: bytes):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return schema(data=SAMPLE_E7_REPORT)
        if call_num == 2:
            return schema(data=payload)
        # Stray async echo for key 1 arrives, then TSN reply omits key 1 (OV only)
        _deliver_async_report(cluster, CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
        return schema(data=bytes([3, 1, 0x00, 250]))

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE


async def test_refresh_waits_for_requested_key_despite_unrelated_partial_report(
    breaker_device, monkeypatch
):
    """Test that _refresh() waits for the requested key rather than returning on another key."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.2)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)  # stale OC=32
    loop = asyncio.get_running_loop()

    async def fake_command(command_id: int, payload: bytes):
        # Unrelated partial report (OV only) arrives first; real full report (OC=50) follows
        loop.call_soon(
            _deliver_async_report, cluster, CURR_VOLT_CMD, bytes([3, 1, 0, 250])
        )
        loop.call_later(
            0.01,
            _deliver_async_report,
            cluster,
            CURR_VOLT_CMD,
            bytes([1, 1, 0x00, 50]) + SAMPLE_E7_REPORT[4:],
        )
        return _default_response(command_id, foundation.Status.SUCCESS)

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res, _ = await cluster.read_attributes(
            ["over_current_threshold"], allow_cache=False
        )

    assert res == {"over_current_threshold": 50}
    assert _is_fresh(cluster, OC_RECORD)


async def test_failed_write_republishes_db_restored_cache_when_mirror_cold(
    breaker_device,
):
    """Test that a failed write re-emits DB-restored cached state when _mirror is cold."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    # Simulate zigpy.appdb.load_attribute_cache() restoring cache without _Mirror.observe()
    cluster._attr_cache.set_value(cluster.AttributeDefs.over_current_threshold, 32)
    listener = ClusterListener(cluster)

    res = await cluster.write_attributes({"over_current_threshold": 999})

    assert res[0][0].status == foundation.Status.FAILURE
    assert (
        cluster.AttributeDefs.over_current_threshold.id,
        32,
    ) in listener.attribute_updates


async def test_incomplete_post_write_report_leaves_record_stale(
    breaker_device, monkeypatch
):
    """Test that an incomplete post-write report leaves the record stale."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.02)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    enabled_id = TongouProtectionCluster.AttributeDefs.over_current_enabled.id
    call_num = 0

    async def fake_send(group_id: int, payload: bytes):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return SAMPLE_E7_REPORT
        if call_num == 2:
            return payload + SAMPLE_E7_REPORT[4:]
        # Post-write read-back emits an incomplete record (missing threshold)
        cluster._mirror.observe({OC_RECORD: {enabled_id: True}})
        return None

    with mock.patch.object(cluster, "_send", side_effect=fake_send):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert not _is_fresh(cluster, OC_RECORD)


async def test_stale_async_report_before_readback_transport_error_not_marked_fresh(
    breaker_device, monkeypatch
):
    """Test that a stale async report before read-back transport failure does not mark record fresh."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.02)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    call_num = 0

    async def fake_command(command_id: int, payload: bytes):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            _deliver_async_report(cluster, CURR_VOLT_CMD, SAMPLE_E7_REPORT)
            return foundation.Status.SUCCESS
        if call_num == 2:
            # Device actually applied 40 A
            _deliver_async_report(
                cluster, CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]) + SAMPLE_E7_REPORT[4:]
            )
            return foundation.Status.SUCCESS
        # Delayed stale report (32 A) arrives before read-back raises DeliveryError
        _deliver_async_report(cluster, CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        raise OSError("DeliveryError on read-back")

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert not _is_fresh(cluster, OC_RECORD)


async def test_validate_value_large_int_raises_value_error_not_overflow(
    breaker_device,
):
    """Test that passing a huge int to _validate_value raises ValueError instead of OverflowError."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    with pytest.raises(ValueError):
        cluster._validate_value(cluster.AttributeDefs.over_current_threshold, 10**400)


async def test_unconfirmed_prewrite_fallback_does_not_skip_write_or_mark_fresh(
    breaker_device, monkeypatch
):
    """Test C1: transport error + stray report matching target does not shortcut as no-op."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    calls: list[tuple[int, bytes]] = []

    async def fake_command(command_id: int, payload: bytes):
        calls.append((command_id, payload))
        if len(calls) == 1:
            # Stray report matches target (32 A), but pre-write query transport fails
            _deliver_async_report(cluster, CURR_VOLT_CMD, SAMPLE_E7_REPORT)
            raise OSError("DeliveryError on pre-write query")
        raise OSError("device unreachable")

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 32})

    assert res[0][0].status == foundation.Status.FAILURE
    # Must have attempted the write frame and fallback read-back, not skipped as a no-op
    assert calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 32])),
        (CURR_VOLT_CMD, b""),
    ]
    assert not _is_fresh(cluster, OC_RECORD)


async def test_confirmed_write_not_overridden_as_mismatch_by_unconfirmed_readback(
    breaker_device,
):
    """Test C2: stale fallback report on failed read-back raises TimeoutError, not mismatch."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    schema = cluster.client_commands[CURR_VOLT_CMD].schema
    call_num = 0

    async def fake_command(command_id: int, payload: bytes):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return schema(data=SAMPLE_E7_REPORT)
        if call_num == 2:
            # Authoritative TSN-matched write reply confirms 40 A
            return schema(data=bytes([1, 1, 0x00, 40]) + SAMPLE_E7_REPORT[4:])
        # Stray stale 32 A report arrives before read-back transport fails
        _deliver_async_report(cluster, CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        raise OSError("DeliveryError on read-back")

    with (
        mock.patch.object(cluster, "command", side_effect=fake_command),
        pytest.raises(TimeoutError, match="unconfirmed"),
    ):
        await cluster._write_record(
            OC_RECORD, {cluster.AttributeDefs.over_current_threshold.id: 40}
        )

    assert not _is_fresh(cluster, OC_RECORD)

    # Via write_attributes(): returns FAILURE and does not call _republish_record()
    call_num = 0
    with (
        mock.patch.object(cluster, "command", side_effect=fake_command),
        mock.patch.object(cluster, "_republish_record") as republish_mock,
    ):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert republish_mock.call_count == 0
    assert not _is_fresh(cluster, OC_RECORD)


async def test_default_response_rejection_fails_fast_without_fallback(breaker_device):
    """Test C3: non-SUCCESS DefaultResponse fails fast without fallback query or stray report."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    schema = cluster.client_commands[CURR_VOLT_CMD].schema
    err_resp = _default_response(CURR_VOLT_CMD, foundation.Status.UNSUP_CLUSTER_COMMAND)

    # 1. Rejection on write frame must not run a fallback read-back query
    calls_write: list[tuple[int, bytes]] = []

    async def fake_write_rejected(command_id: int, payload: bytes):
        calls_write.append((command_id, payload))
        if len(calls_write) == 1:
            return schema(data=SAMPLE_E7_REPORT)
        _deliver_async_report(cluster, CURR_VOLT_CMD, bytes([1, 1, 0x00, 40]))
        return err_resp

    with mock.patch.object(cluster, "command", side_effect=fake_write_rejected):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert calls_write == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 40])),
    ]

    # 2. Rejection on query must not fall back to a stray report observed during _send
    calls_query: list[tuple[int, bytes]] = []

    async def fake_query_rejected(command_id: int, payload: bytes):
        calls_query.append((command_id, payload))
        _deliver_async_report(cluster, CURR_VOLT_CMD, SAMPLE_E7_REPORT)
        return err_resp

    with mock.patch.object(cluster, "command", side_effect=fake_query_rejected):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert calls_query == [(CURR_VOLT_CMD, b"")]

    # 3. Clean write rejection (without a stray report) republishes pre-write 32 A to UI
    cluster.report_received(CURR_VOLT_CMD, SAMPLE_E7_REPORT)
    listener = ClusterListener(cluster)
    clean_calls: list[tuple[int, bytes]] = []

    async def fake_clean_write_rejected(command_id: int, payload: bytes):
        clean_calls.append((command_id, payload))
        if len(clean_calls) == 1:
            return schema(data=SAMPLE_E7_REPORT)
        return err_resp

    with mock.patch.object(cluster, "command", side_effect=fake_clean_write_rejected):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert clean_calls == [
        (CURR_VOLT_CMD, b""),
        (CURR_VOLT_CMD, bytes([1, 1, 0x00, 40])),
    ]
    assert listener.attribute_updates == [
        (cluster.AttributeDefs.over_current_enabled.id, True),
        (cluster.AttributeDefs.over_current_threshold.id, 32),
    ]


async def test_undetermined_write_failure_does_not_republish_stale_state(
    breaker_device, monkeypatch
):
    """Test C4: undetermined write + read-back timeout revokes freshness without republishing."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    schema = cluster.client_commands[CURR_VOLT_CMD].schema

    # Warm and fresh cache with 32 A
    with mock.patch.object(
        cluster,
        "command",
        new=mock.AsyncMock(return_value=schema(data=SAMPLE_E7_REPORT)),
    ):
        await cluster.read_attributes(["over_current_threshold"])
    assert _is_fresh(cluster, OC_RECORD)

    listener = ClusterListener(cluster)
    call_num = 0

    async def fake_command(command_id: int, payload: bytes):
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return schema(data=SAMPLE_E7_REPORT)
        # Both write reply and fallback read-back time out / fail
        raise OSError("DeliveryError")

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_threshold": 40})

    assert res[0][0].status == foundation.Status.FAILURE
    assert not _is_fresh(cluster, OC_RECORD)
    assert listener.attribute_updates == []


async def test_contradicting_async_report_invalidates_freshness(breaker_device):
    """Test C5: a late report changing a fresh record drops freshness so next read re-queries."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    schema = cluster.client_commands[CURR_VOLT_CMD].schema
    live_e7 = bytes([1, 1, 0x00, 40]) + SAMPLE_E7_REPORT[4:]

    with mock.patch.object(
        cluster, "command", new=mock.AsyncMock(return_value=schema(data=live_e7))
    ):
        res, _ = await cluster.read_attributes(["over_current_threshold"])
    assert res == {"over_current_threshold": 40}
    assert _is_fresh(cluster, OC_RECORD)

    # Identical report keeps freshness intact
    _deliver_async_report(cluster, CURR_VOLT_CMD, live_e7)
    assert _is_fresh(cluster, OC_RECORD)

    # Delayed out-of-order report with older value (32 A) revokes freshness
    _deliver_async_report(cluster, CURR_VOLT_CMD, SAMPLE_E7_REPORT)
    assert not _is_fresh(cluster, OC_RECORD)

    # Next read_attributes(..., allow_cache=False) re-queries the device and recovers 40 A
    with mock.patch.object(
        cluster, "command", new=mock.AsyncMock(return_value=schema(data=live_e7))
    ) as cmd_mock:
        res, _ = await cluster.read_attributes(
            ["over_current_threshold"], allow_cache=False
        )
    assert cmd_mock.call_count == 1
    assert res == {"over_current_threshold": 40}
    assert _is_fresh(cluster, OC_RECORD)


async def test_read_mixed_virtual_and_unknown_raises_before_io(breaker_device):
    """Test p6: read_attributes with an unknown attribute raises KeyError before any I/O."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    with (
        mock.patch.object(cluster, "command") as cmd_mock,
        pytest.raises(KeyError),
    ):
        await cluster.read_attributes(["over_current_threshold", 0x9999])

    assert cmd_mock.call_count == 0


async def test_read_unreported_virtual_attribute_appears_in_failure(
    breaker_device, monkeypatch
):
    """Test p7: unreported virtual attribute is returned in failure, not omitted."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    schema = cluster.client_commands[CURR_VOLT_CMD].schema

    # Report omits over_current (sid=1) and only returns over_voltage (sid=3)
    with mock.patch.object(
        cluster,
        "command",
        new=mock.AsyncMock(return_value=schema(data=SAMPLE_E7_REPORT[4:8])),
    ):
        success, failure = await cluster.read_attributes(
            ["over_current_threshold"], allow_cache=True
        )

    assert success == {}
    assert failure == {"over_current_threshold": foundation.Status.FAILURE}


async def test_zigpy_request_and_packet_received_transport(breaker_device):
    """Test real Device.request -> Device.packet_received for TSN reply and DefaultResponse + async report."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    loop = asyncio.get_running_loop()

    def _make_packet(zcl_bytes: bytes) -> t.ZigbeePacket:
        return t.ZigbeePacket(
            src=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=breaker_device.nwk),
            src_ep=1,
            dst=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=0x0000),
            dst_ep=1,
            profile_id=260,
            cluster_id=cluster.cluster_id,
            data=t.SerializableBytes(zcl_bytes),
        )

    # 1. TSN-matched cluster report resolved directly by Device.request
    async def fake_app_request_tsn(*, sequence, data, **kwargs):
        hdr, _ = foundation.ZCLHeader.deserialize(data)
        reply_hdr = _make_report_hdr(hdr.command_id, tsn=sequence)
        reply_args = cluster.client_commands[hdr.command_id].schema(
            data=SAMPLE_E7_REPORT
        )
        loop.call_soon(
            breaker_device.packet_received,
            _make_packet(reply_hdr.serialize() + reply_args.serialize()),
        )

    with mock.patch.object(
        breaker_device._application, "request", side_effect=fake_app_request_tsn
    ):
        success, failure = await cluster.read_attributes(["over_current_threshold"])

    assert success == {"over_current_threshold": 32}
    assert failure == {}
    assert _is_fresh(cluster, OC_RECORD)

    # 2. DefaultResponse(SUCCESS) + async report with different TSN routed via handle_cluster_request
    async def fake_app_request_default_plus_async(*, sequence, data, **kwargs):
        hdr, _ = foundation.ZCLHeader.deserialize(data)
        dr_hdr = foundation.ZCLHeader.general(
            tsn=sequence,
            command_id=foundation.GeneralCommand.Default_Response,
            direction=foundation.Direction.Server_to_Client,
        )
        dr_args = _default_response(hdr.command_id, foundation.Status.SUCCESS)
        rep_hdr = _make_report_hdr(hdr.command_id, tsn=(sequence + 1) & 0xFF)
        rep_args = cluster.client_commands[hdr.command_id].schema(data=SAMPLE_E6_REPORT)
        loop.call_soon(
            breaker_device.packet_received,
            _make_packet(dr_hdr.serialize() + dr_args.serialize()),
        )
        loop.call_soon(
            breaker_device.packet_received,
            _make_packet(rep_hdr.serialize() + rep_args.serialize()),
        )

    with mock.patch.object(
        breaker_device._application,
        "request",
        side_effect=fake_app_request_default_plus_async,
    ):
        success, failure = await cluster.read_attributes(["power_threshold"])

    assert success == {"power_threshold": 10}
    assert failure == {}
    assert _is_fresh(cluster, POWER_RECORD)

    # 3. Full write round-trip (pre-write query, write, read-back) over Device.request
    live_e7 = bytearray(SAMPLE_E7_REPORT)
    wire_payloads: list[bytes] = []

    async def fake_app_request_write(*, sequence, data, **kwargs):
        hdr, payload = foundation.ZCLHeader.deserialize(data)
        wire_payloads.append(payload)
        if payload:
            live_e7[:4] = payload
        reply_hdr = _make_report_hdr(hdr.command_id, tsn=sequence)
        reply_args = cluster.client_commands[hdr.command_id].schema(data=bytes(live_e7))
        loop.call_soon(
            breaker_device.packet_received,
            _make_packet(reply_hdr.serialize() + reply_args.serialize()),
        )

    with mock.patch.object(
        breaker_device._application, "request", side_effect=fake_app_request_write
    ):
        res = await cluster.write_attributes({"over_current_threshold": 45})

    assert res[0][0].status == foundation.Status.SUCCESS
    assert wire_payloads == [b"", bytes([1, 1, 0x00, 45]), b""]
    assert cluster.get("over_current_threshold") == 45
    assert _is_fresh(cluster, OC_RECORD)

    # 4. DefaultResponse(UNSUP_CLUSTER_COMMAND) over Device.request fails fast on write
    rej_payloads: list[bytes] = []

    async def fake_app_request_reject(*, sequence, data, **kwargs):
        hdr, payload = foundation.ZCLHeader.deserialize(data)
        rej_payloads.append(payload)
        if not payload:
            reply_hdr = _make_report_hdr(hdr.command_id, tsn=sequence)
            reply_args = cluster.client_commands[hdr.command_id].schema(
                data=bytes(live_e7)
            )
            pkt = _make_packet(reply_hdr.serialize() + reply_args.serialize())
        else:
            dr_hdr = foundation.ZCLHeader.general(
                tsn=sequence,
                command_id=foundation.GeneralCommand.Default_Response,
                direction=foundation.Direction.Server_to_Client,
            )
            dr_args = _default_response(
                hdr.command_id, foundation.Status.UNSUP_CLUSTER_COMMAND
            )
            pkt = _make_packet(dr_hdr.serialize() + dr_args.serialize())
        loop.call_soon(breaker_device.packet_received, pkt)

    with mock.patch.object(
        breaker_device._application, "request", side_effect=fake_app_request_reject
    ):
        res = await cluster.write_attributes({"over_current_threshold": 50})

    assert res[0][0].status == foundation.Status.FAILURE
    assert rej_payloads == [b"", bytes([1, 1, 0x00, 50])]


async def test_write_end_to_end_with_tsn_matched_replies(breaker_device):
    """Test full write lifecycle using TSN-matched command() return schemas."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    state = bytearray(SAMPLE_E7_REPORT)
    sent: list[bytes] = []
    reject_writes = False

    async def fake_tsn_command(command_id: int, payload: bytes):
        sent.append(payload)
        if payload and not reject_writes:
            state[:4] = payload
        return cluster.client_commands[command_id].schema(data=bytes(state))

    with mock.patch.object(cluster, "command", side_effect=fake_tsn_command):
        # 1. Normal write: pre-write query, write(40), read-back query
        res_ok = await cluster.write_attributes({"over_current_threshold": 40})
        assert res_ok[0][0].status == foundation.Status.SUCCESS
        assert sent == [b"", bytes([1, 1, 0x00, 40]), b""]
        assert cluster.get("over_current_threshold") == 40
        assert _is_fresh(cluster, OC_RECORD)

        # 2. Idempotent no-op write: pre-write query only, stays fresh
        sent.clear()
        res_noop = await cluster.write_attributes({"over_current_threshold": 40})
        assert res_noop[0][0].status == foundation.Status.SUCCESS
        assert sent == [b""]
        assert _is_fresh(cluster, OC_RECORD)

        # 3. Hardware-rejected write: device keeps 40 in reply/read-back
        sent.clear()
        reject_writes = True
        res_refused = await cluster.write_attributes({"over_current_threshold": 50})
        assert res_refused[0][0].status == foundation.Status.FAILURE
        assert cluster.get("over_current_threshold") == 40


async def test_write_end_to_end_with_default_response_and_async_reports(
    breaker_device,
):
    """Test write lifecycle using DefaultResponse + event-loop async reports."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    loop = asyncio.get_running_loop()
    state = bytearray(SAMPLE_E7_REPORT)
    sent: list[bytes] = []

    async def fake_async_command(command_id: int, payload: bytes):
        sent.append(payload)
        if payload:
            state[:4] = payload
        snapshot = bytes(state)
        loop.call_soon(_deliver_async_report, cluster, command_id, snapshot)
        return _default_response(command_id, foundation.Status.SUCCESS)

    with mock.patch.object(cluster, "command", side_effect=fake_async_command):
        res = await cluster.write_attributes({"over_current_threshold": 42})

    assert res[0][0].status == foundation.Status.SUCCESS
    assert sent == [b"", bytes([1, 1, 0x00, 42]), b""]
    assert cluster.get("over_current_threshold") == 42


async def test_validate_value_rejects_non_finite_floats(breaker_device):
    """Test cluster validation rejects inf, -inf, and nan without sending."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type

    with mock.patch.object(cluster, "command") as cmd_mock:
        for bad_value in (float("inf"), float("-inf"), float("nan")):
            res = await cluster.write_attributes({"over_current_threshold": bad_value})
            assert res[0][0].status == foundation.Status.FAILURE

    assert cmd_mock.call_count == 0


async def test_cold_cache_enable_proceeds_using_live_threshold(breaker_device):
    """Test enabling a protection on cold cache uses the live device threshold."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    assert cluster.get("over_current_threshold") is None
    assert cluster.get("over_current_enabled") is None

    live_state = bytearray(bytes([1, 0, 0x00, 50]) + SAMPLE_E7_REPORT[4:])
    writes: list[bytes] = []

    async def fake_command(command_id: int, payload: bytes):
        if payload:
            writes.append(payload)
            live_state[:4] = payload
        return cluster.client_commands[command_id].schema(data=bytes(live_state))

    with mock.patch.object(cluster, "command", side_effect=fake_command):
        res = await cluster.write_attributes({"over_current_enabled": True})

    assert res[0][0].status == foundation.Status.SUCCESS
    assert writes == [bytes([1, 1, 0x00, 50])]
    assert cluster.get("over_current_enabled") is True
    assert cluster.get("over_current_threshold") == 50


async def test_mixed_virtual_and_standard_read_and_attr_identifier_types(
    breaker_device,
):
    """Test mixed virtual+standard read_attributes and int/ZCLAttributeDef identifiers."""
    cluster = breaker_device.endpoints[1].tuya_external_switch_type
    ext_attr = TuyaZBExternalSwitchTypeCluster.AttributeDefs.external_switch_type
    ov_attr = TongouProtectionCluster.AttributeDefs.over_voltage_threshold
    oc_enabled_attr = TongouProtectionCluster.AttributeDefs.over_current_enabled
    schema = cluster.client_commands[CURR_VOLT_CMD].schema

    # 1. Mixed virtual (int ID + ZCLAttributeDef) and standard read_attributes
    with (
        mock.patch.object(
            cluster,
            "command",
            new=mock.AsyncMock(return_value=schema(data=SAMPLE_E7_REPORT)),
        ),
        mock.patch.object(
            TuyaZBExternalSwitchTypeCluster,
            "read_attributes",
            new_callable=mock.AsyncMock,
            return_value=({ext_attr.name: 1}, {}),
        ) as super_read,
    ):
        success, failure = await cluster.read_attributes(
            [0x0001, ov_attr, ext_attr.name]
        )

    assert super_read.call_count == 1
    assert success == {0x0001: 32, ov_attr: 250, ext_attr.name: 1}
    assert failure == {}

    # 2. Writing virtual attributes by int ID and ZCLAttributeDef
    state = bytearray(SAMPLE_E7_REPORT)

    async def fake_write(command_id: int, payload: bytes):
        if payload:
            state[:4] = payload
        return schema(data=bytes(state))

    with mock.patch.object(cluster, "command", side_effect=fake_write):
        res = await cluster.write_attributes({0x0001: 40, oc_enabled_attr: False})

    assert [(r.attrid, r.status) for r in res[0]] == [
        (0x0001, foundation.Status.SUCCESS),
        (oc_enabled_attr.id, foundation.Status.SUCCESS),
    ]
    assert cluster.get("over_current_threshold") == 40
    assert cluster.get("over_current_enabled") is False


@pytest.mark.parametrize(
    ("manufacturer", "has_temperature"),
    [
        ("_TZ3000_303avxxt", False),
        ("_TZ3000_ibefeicf", False),
        ("_TZ3000_h22yyzcz", False),
        ("_TZ3000_cayepv1a", True),
        ("_TZ3000_lepzuhto", True),
        ("_TZ3000_zrm3oxsh", True),
        ("_TZ3000_qystbcjg", True),
        ("_TZ3000_zjchz7pd", True),
        ("_TZ3000_zv6x8bt2", True),
    ],
)
async def test_all_registered_models_and_non_temp_variant(
    zigpy_device_from_v2_quirk, manufacturer, has_temperature
):
    """Test all 9 models match TongouProtectionCluster with expected temperature entities."""
    device = zigpy_device_from_v2_quirk(
        manufacturer,
        "TS011F",
        cluster_ids=CLUSTER_IDS,
    )
    cluster = device.endpoints[1].tuya_external_switch_type
    assert isinstance(cluster, TongouProtectionCluster)

    entity_keys = [
        meta.translation_key
        for meta in device._quirk_registry_entry.zha_device_factory.quirk_definition.entity_metadata
    ]
    assert ("temperature_threshold" in entity_keys) is has_temperature
    assert ("temperature_breaker" in entity_keys) is has_temperature
    assert len(entity_keys) == (10 if has_temperature else 8)

    if not has_temperature:
        # Non-temperature breakers may report only power (sid=7) in 0xE6 without sid=5
        power_only = bytearray(bytes([7, 0, 0x00, 10]))
        schema = cluster.client_commands[TEMP_POWER_CMD].schema

        async def fake_power_only(command_id: int, payload: bytes):
            if payload:
                power_only[:] = payload
            return schema(data=bytes(power_only))

        with mock.patch.object(cluster, "command", side_effect=fake_power_only):
            success, failure = await cluster.read_attributes(
                ["power_threshold", "power_enabled"]
            )
            assert success == {"power_threshold": 10, "power_enabled": False}
            assert failure == {}

            res = await cluster.write_attributes({"power_threshold": 15})
            assert res[0][0].status == foundation.Status.SUCCESS
            assert cluster.get("power_threshold") == 15


@pytest.mark.parametrize(
    ("diagnostics_file", "ieee"),
    [
        ("tz3000-zrm3oxsh-ts011f-0x0000004b.json", "ab:cd:ef:12:34:56:78:9a"),
        ("tz3000-cayepv1a-ts011f-0x00000045.json", "ab:cd:ef:12:34:56:78:9b"),
    ],
)
async def test_breaker_end_to_end(monkeypatch, diagnostics_file, ieee):
    """Test protection settings end-to-end through ZHA number and switch entities."""
    monkeypatch.setattr(TongouProtectionCluster, "REPORT_TIMEOUT", 0.01)

    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, diagnostics_file, DEVICE_REGISTRY
        )
        cluster = device.device.endpoints[1].tuya_external_switch_type

        threshold_entity = device.get_platform_entity(
            Platform.NUMBER,
            unique_id=f"{ieee}-1-over_current_threshold",
        )
        enabled_entity = device.get_platform_entity(
            Platform.SWITCH,
            unique_id=f"{ieee}-1-over_current_enabled",
        )

        # Deliver an inbound 0xE7 report and verify entity states update
        args_e7 = cluster.client_commands[CURR_VOLT_CMD].schema(data=SAMPLE_E7_REPORT)
        cluster.handle_cluster_request(_make_report_hdr(CURR_VOLT_CMD), args_e7)

        assert threshold_entity.native_value == 32
        assert enabled_entity.is_on is True

        # Change threshold and toggle switch through ZHA entities
        current_e7 = bytearray(SAMPLE_E7_REPORT)
        sent: list[tuple[int, bytes]] = []

        async def fake_command(command_id: int, payload: bytes):
            sent.append((command_id, payload))
            if payload == b"":
                cluster.report_received(command_id, bytes(current_e7))
            else:
                current_e7[:4] = payload
                cluster.report_received(command_id, bytes(current_e7))
            return foundation.Status.SUCCESS

        with mock.patch.object(cluster, "command", side_effect=fake_command):
            await threshold_entity.async_set_native_value(40)
            await enabled_entity.async_turn_off()

        assert sent == [
            (CURR_VOLT_CMD, b""),
            (CURR_VOLT_CMD, bytes([1, 1, 0x00, 40])),
            (CURR_VOLT_CMD, b""),
            (CURR_VOLT_CMD, b""),
            (CURR_VOLT_CMD, bytes([1, 0, 0x00, 40])),
            (CURR_VOLT_CMD, b""),
        ]
        assert threshold_entity.native_value == 40
        assert enabled_entity.is_on is False
