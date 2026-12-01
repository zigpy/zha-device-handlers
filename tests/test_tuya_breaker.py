"""Tests for TS011F smart circuit breaker quirks."""

import asyncio
from unittest import mock

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic, Groups, Identify, OnOff, Ota, Scenes, Time
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.clusters.smartenergy import Metering

from tests.common import ClusterListener
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.tuya import TuyaZBE000Cluster, TuyaZBExternalSwitchTypeCluster
import zhaquirks.tuya.ts011f_breaker as breaker_mod
from zhaquirks.tuya.ts011f_breaker import (
    SETTINGS_BY_NAME,
    TongouProtectionCluster,
    TongouThresholdCluster,
    decode_records,
    encode_record,
)

OPT_2_CMD = TongouThresholdCluster.ClientCommandDefs.options_2_report.id
OPT_3_CMD = TongouThresholdCluster.ClientCommandDefs.options_3_report.id

zhaquirks.setup()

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
    setting = SETTINGS_BY_NAME["over_voltage"]
    encoded = encode_record(setting, True, 260)
    assert encoded == bytes([3, 1, 0x01, 0x04])

    # Append an unknown setting ID (99) and 2 trailing partial bytes
    raw = encoded + bytes([99, 0, 0x00, 0x10, 0xFF, 0xFF])
    decoded = list(decode_records(raw))
    assert decoded == [(3, True, 260), (99, False, 16)]


def test_inbound_reports_update_attributes(breaker_device):
    """Test that incoming 0xE6 and 0xE7 cluster reports fire attribute updates on 0xFC70."""
    ep = breaker_device.endpoints[1]
    threshold_cluster = ep.tuya_external_switch_type
    protection_cluster = ep.tongou_protection
    listener = ClusterListener(protection_cluster)

    assert protection_cluster.get("over_current_threshold") is None
    assert protection_cluster.get("over_current_enabled") is None

    # Deliver 0xE7 report (plus an unknown sid=99 to test skipping)
    args_e7 = threshold_cluster.client_commands[OPT_3_CMD].schema(
        data=SAMPLE_E7_REPORT + bytes([99, 1, 0, 50])
    )
    threshold_cluster.handle_cluster_request(_make_report_hdr(OPT_3_CMD), args_e7)

    attr_defs = TongouProtectionCluster.AttributeDefs
    assert (attr_defs.over_current_enabled.id, True) in listener.attribute_updates
    assert (attr_defs.over_current_threshold.id, 32) in listener.attribute_updates
    assert (attr_defs.over_voltage_enabled.id, True) in listener.attribute_updates
    assert (attr_defs.over_voltage_threshold.id, 250) in listener.attribute_updates
    assert (attr_defs.under_voltage_enabled.id, False) in listener.attribute_updates
    assert (attr_defs.under_voltage_threshold.id, 180) in listener.attribute_updates

    # Deliver 0xE6 report
    args_e6 = threshold_cluster.client_commands[OPT_2_CMD].schema(data=SAMPLE_E6_REPORT)
    threshold_cluster.handle_cluster_request(_make_report_hdr(OPT_2_CMD), args_e6)

    assert (attr_defs.temperature_enabled.id, True) in listener.attribute_updates
    assert (attr_defs.temperature_threshold.id, 80) in listener.attribute_updates
    assert (attr_defs.power_enabled.id, False) in listener.attribute_updates
    assert (attr_defs.power_threshold.id, 10) in listener.attribute_updates


async def test_write_attribute_when_cached(breaker_device):
    """Test writing a threshold when current settings are already cached."""
    ep = breaker_device.endpoints[1]
    threshold_cluster = ep.tuya_external_switch_type
    protection_cluster = ep.tongou_protection

    # Seed initial state via report: over_current enabled=True, threshold=32A
    protection_cluster.report_received(OPT_3_CMD, SAMPLE_E7_REPORT)

    async def fake_command(command_id: int, payload: bytes):
        assert command_id == OPT_3_CMD
        assert payload == bytes([1, 1, 0x00, 40])
        protection_cluster.report_received(OPT_3_CMD, bytes([1, 1, 0x00, 40]))
        return foundation.Status.SUCCESS

    with mock.patch.object(
        threshold_cluster, "command", side_effect=fake_command
    ) as cmd_mock:
        res = await protection_cluster.write_attributes({"over_current_threshold": 40})

    assert cmd_mock.call_count == 1
    assert res == [
        [
            foundation.WriteAttributesStatusRecord(
                foundation.Status.SUCCESS,
                protection_cluster.AttributeDefs.over_current_threshold.id,
            )
        ]
    ]
    assert protection_cluster.get("over_current_threshold") == 40


async def test_write_attribute_fetches_when_unknown(breaker_device):
    """Test that writing an attribute first queries the group if state is unknown."""
    ep = breaker_device.endpoints[1]
    threshold_cluster = ep.tuya_external_switch_type
    protection_cluster = ep.tongou_protection

    calls = []

    async def fake_command(command_id: int, payload: bytes):
        calls.append((command_id, payload))
        if payload == b"":
            protection_cluster.report_received(OPT_2_CMD, SAMPLE_E6_REPORT)
        else:
            protection_cluster.report_received(OPT_2_CMD, bytes([5, 0, 0x00, 80]))
        return foundation.Status.SUCCESS

    with mock.patch.object(threshold_cluster, "command", side_effect=fake_command):
        res = await protection_cluster.write_attributes({"temperature_enabled": False})

    assert calls == [
        (OPT_2_CMD, b""),
        (OPT_2_CMD, bytes([5, 0, 0x00, 80])),
    ]
    assert res[0][0].status == foundation.Status.SUCCESS
    assert protection_cluster.get("temperature_enabled") is False
    assert protection_cluster.get("temperature_threshold") == 80


async def test_write_validation_and_rejection(breaker_device):
    """Test out-of-range values and hardware write rejection return Status.FAILURE."""
    ep = breaker_device.endpoints[1]
    threshold_cluster = ep.tuya_external_switch_type
    protection_cluster = ep.tongou_protection

    protection_cluster.report_received(OPT_3_CMD, SAMPLE_E7_REPORT)

    # 1. Out-of-bounds threshold (under_voltage max is 220V)
    with mock.patch.object(threshold_cluster, "command") as cmd_mock:
        res = await protection_cluster.write_attributes(
            {"under_voltage_threshold": 230}
        )
    assert cmd_mock.call_count == 0
    assert res[0][0].status == foundation.Status.FAILURE

    # 2. Breaker refuses the new value and reports back the old value (180V instead of 190V)
    async def fake_refuse(command_id: int, payload: bytes):
        protection_cluster.report_received(OPT_3_CMD, SAMPLE_E7_REPORT)
        return foundation.Status.SUCCESS

    with mock.patch.object(threshold_cluster, "command", side_effect=fake_refuse):
        res = await protection_cluster.write_attributes(
            {"under_voltage_threshold": 190}
        )
    assert res[0][0].status == foundation.Status.FAILURE


async def test_read_attributes_queries_and_caches(breaker_device):
    """Test that read_attributes respects cache flags, queries needed groups, and deduplicates."""
    ep = breaker_device.endpoints[1]
    threshold_cluster = ep.tuya_external_switch_type
    protection_cluster = ep.tongou_protection

    async def fake_query(command_id: int, payload: bytes):
        await asyncio.sleep(0)
        if command_id == OPT_3_CMD:
            return threshold_cluster.client_commands[OPT_3_CMD].schema(
                data=SAMPLE_E7_REPORT
            )
        return threshold_cluster.client_commands[OPT_2_CMD].schema(
            data=SAMPLE_E6_REPORT
        )

    with mock.patch.object(
        threshold_cluster, "command", side_effect=fake_query
    ) as cmd_mock:
        # only_cache=True must not send any Zigbee commands
        success, _ = await protection_cluster.read_attributes(
            ["over_current_threshold"], only_cache=True
        )
        assert cmd_mock.call_count == 0
        assert success == {}

        # Concurrent reads for the same group deduplicate into a single query
        (res1, _), (res2, _) = await asyncio.gather(
            protection_cluster.read_attributes(["over_current_threshold"]),
            protection_cluster.read_attributes(["over_voltage_threshold"]),
        )
        assert cmd_mock.call_count == 1
        assert res1 == {"over_current_threshold": 32}
        assert res2 == {"over_voltage_threshold": 250}

        # Subsequent read for the same group within REFRESH_COOLDOWN uses cache
        res3, _ = await protection_cluster.read_attributes(["under_voltage_threshold"])
        assert cmd_mock.call_count == 1
        assert res3 == {"under_voltage_threshold": 180}

        # Reading an attribute from the other group (0xE6) queries only that group
        res4, _ = await protection_cluster.read_attributes(["temperature_threshold"])
        assert cmd_mock.call_count == 2
        assert res4 == {"temperature_threshold": 80}

        # Unknown attributes are skipped during refresh and delegated to super()
        with pytest.raises(KeyError):
            await protection_cluster.read_attributes([0x9999])
        assert cmd_mock.call_count == 2


async def test_timeout_and_missing_setting_errors(breaker_device, monkeypatch):
    """Test timeout handling in _exchange/_refresh_groups and missing setting in _write."""
    monkeypatch.setattr(breaker_mod, "REPORT_TIMEOUT", 0.01)
    ep = breaker_device.endpoints[1]
    threshold_cluster = ep.tuya_external_switch_type
    protection_cluster = ep.tongou_protection

    async def silent_command(command_id: int, payload: bytes):
        return foundation.Status.SUCCESS

    with mock.patch.object(threshold_cluster, "command", side_effect=silent_command):
        res = await protection_cluster.write_attributes({"over_current_threshold": 30})
        assert res[0][0].status == foundation.Status.FAILURE

        await protection_cluster.read_attributes(["over_current_threshold"])
        assert protection_cluster._last_refresh[OPT_3_CMD] == float("-inf")

    async def empty_report_command(command_id: int, payload: bytes):
        protection_cluster.report_received(command_id, b"")
        return foundation.Status.SUCCESS

    with mock.patch.object(
        threshold_cluster, "command", side_effect=empty_report_command
    ):
        res = await protection_cluster.write_attributes({"over_current_threshold": 30})
        assert res[0][0].status == foundation.Status.FAILURE


@pytest.mark.parametrize(
    ("diagnostics_file", "ieee"),
    [
        ("tz3000-zrm3oxsh-ts011f-0x0000004b.json", "ab:cd:ef:12:34:56:78:9a"),
        ("tz3000-cayepv1a-ts011f-0x00000045.json", "ab:cd:ef:12:34:56:78:9b"),
    ],
)
async def test_breaker_end_to_end(monkeypatch, diagnostics_file, ieee):
    """Test protection settings end-to-end through ZHA number and switch entities."""
    monkeypatch.setattr(breaker_mod, "REPORT_TIMEOUT", 0.01)

    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, diagnostics_file, DEVICE_REGISTRY
        )
        ep = device.device.endpoints[1]
        threshold_cluster = ep.tuya_external_switch_type
        protection_cluster = ep.tongou_protection

        threshold_entity = device.get_platform_entity(
            Platform.NUMBER,
            unique_id=f"{ieee}-1-over_current_threshold",
        )
        enabled_entity = device.get_platform_entity(
            Platform.SWITCH,
            unique_id=f"{ieee}-1-over_current_enabled",
        )

        # Deliver an inbound 0xE7 report and verify entity states update
        args_e7 = threshold_cluster.client_commands[OPT_3_CMD].schema(
            data=SAMPLE_E7_REPORT
        )
        threshold_cluster.handle_cluster_request(_make_report_hdr(OPT_3_CMD), args_e7)

        assert threshold_entity.native_value == 32
        assert enabled_entity.is_on is True

        # Change threshold and toggle switch through ZHA entities
        sent: list[tuple[int, bytes]] = []

        async def fake_command(command_id: int, payload: bytes):
            sent.append((command_id, payload))
            protection_cluster.report_received(command_id, payload)
            return foundation.Status.SUCCESS

        with mock.patch.object(threshold_cluster, "command", side_effect=fake_command):
            await threshold_entity.async_set_native_value(40)
            await enabled_entity.async_turn_off()

        assert sent == [
            (OPT_3_CMD, bytes([1, 1, 0x00, 40])),
            (OPT_3_CMD, bytes([1, 0, 0x00, 40])),
        ]
        assert threshold_entity.native_value == 40
        assert enabled_entity.is_on is False
