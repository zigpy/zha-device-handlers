"""Tests for the Aqara Multi-State Sensor P100 (lumi.vibration.agl002)."""

from types import SimpleNamespace
from unittest import mock

import pytest
from zha.application import Platform
from zigpy import types as t
from zigpy.profiles import zha
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.closures import DoorLock
from zigpy.zcl.clusters.general import OnOff, PowerConfiguration

from tests.common import ClusterListener
from tests.test_xiaomi import create_aqara_attr_report
import zhaquirks
from zhaquirks.xiaomi import XIAOMI_AQARA_ATTRIBUTE_E1
from zhaquirks.xiaomi.aqara.multi_sensor_p100 import (
    ACTION_FALL,
    ACTION_MOVEMENT,
    ACTION_ORIENTATION,
    ACTION_TRIPLE_TAP,
    ACTION_VIBRATION,
    P100ActionCluster,
    P100ManufacturerCluster,
    _is_default_switch,
)

zhaquirks.setup()


@pytest.fixture
def p100_device(zigpy_device_from_v2_quirk):
    """Create a P100 device with the manufacturer and action clusters present."""
    return zigpy_device_from_v2_quirk(
        "Aqara",
        "lumi.vibration.agl002",
        cluster_ids={
            1: {
                DoorLock.cluster_id: ClusterType.Server,
                OnOff.cluster_id: ClusterType.Server,
            }
        },
    )


@pytest.mark.parametrize(
    ("value", "expected_action"),
    [
        (0, ACTION_TRIPLE_TAP),
        (1, ACTION_MOVEMENT),
        (2, ACTION_VIBRATION),
        (3, ACTION_ORIENTATION),
        (4, ACTION_FALL),
    ],
)
def test_p100_action_events(p100_device, value, expected_action):
    """The DoorLock 0x0055 attribute is translated into action zha_events."""
    action_cluster = p100_device.endpoints[1].door_lock
    assert isinstance(action_cluster, P100ActionCluster)

    zha_listener = mock.MagicMock()
    action_cluster.add_listener(zha_listener)

    action_cluster.update_attribute(0x0055, value)

    assert zha_listener.zha_send_event.mock_calls == [mock.call(expected_action, {})]


async def test_p100_action_from_device_report(p100_device):
    """A triple tap frame captured from a real P100 emits and stores the action.

    The device reports 0x0055 without a manufacturer code.
    """
    action_cluster = p100_device.endpoints[1].door_lock
    zha_listener = mock.MagicMock()
    action_cluster.add_listener(zha_listener)

    p100_device.packet_received(
        t.ZigbeePacket(
            src=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=p100_device.nwk),
            src_ep=1,
            dst=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=0x0000),
            dst_ep=1,
            profile_id=zha.PROFILE_ID,
            cluster_id=DoorLock.cluster_id,
            data=t.SerializableBytes(bytes.fromhex("183a0a5500210000")),
        )
    )

    assert zha_listener.zha_send_event.mock_calls == [mock.call(ACTION_TRIPLE_TAP, {})]
    assert action_cluster.get(P100ActionCluster.AttributeDefs.action_status.name) == 0


def test_p100_unknown_action_is_ignored(p100_device):
    """Unknown action codes do not emit an event."""
    action_cluster = p100_device.endpoints[1].door_lock
    zha_listener = mock.MagicMock()
    action_cluster.add_listener(zha_listener)

    action_cluster.update_attribute(0x0055, 99)

    assert zha_listener.zha_send_event.mock_calls == []


def test_p100_no_synthetic_static_event(p100_device):
    """Repeated 0x01F3 reports must not emit any event.

    Upstream documents that this attribute fires true on every detection and
    never resets, so treating it as a transition would emit a spurious extra
    event alongside each real action, duplicated on every repeat report.
    """
    opple_cluster = p100_device.endpoints[1].opple_cluster
    assert isinstance(opple_cluster, P100ManufacturerCluster)

    zha_listener = mock.MagicMock()
    opple_cluster.add_listener(zha_listener)

    static_state_id = P100ManufacturerCluster.AttributeDefs.static_state.id
    opple_cluster.update_attribute(static_state_id, 1)
    opple_cluster.update_attribute(static_state_id, 1)
    opple_cluster.update_attribute(static_state_id, 0)

    assert zha_listener.zha_send_event.mock_calls == []


def test_p100_battery_from_heartbeat(p100_device):
    """Battery tags in the Aqara heartbeat (0x00F7) feed the power cluster.

    The P100 reports battery data in the periodic Aqara blob, using tag 23 for
    voltage in mV and tag 24 for percentage. This exercises the heartbeat parsing
    path observed on real hardware.
    """
    opple_cluster = p100_device.endpoints[1].opple_cluster
    power_cluster = p100_device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    voltage_id = PowerConfiguration.AttributeDefs.battery_voltage.id
    percent_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    # Values taken from a real P100 heartbeat: 2903 mV, 100 %.
    opple_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE_E1,
        create_aqara_attr_report({12: 10, 13: 24, 23: 2903, 24: 100, 101: 3}),
    )

    # Voltage in mV is stored as deci-volts on the voltage attribute.
    assert (voltage_id, 29.0) in power_listener.attribute_updates
    # The 0-100 percentage is stored as 0-200 (ZCL half-percent) and, because
    # XiaomiPowerConfigurationPercent is used, is taken from tag 24 rather than
    # being derived from the voltage.
    assert (percent_id, 200) in power_listener.attribute_updates


def test_p100_default_switch_filter():
    """The OnOff prevent-default filter removes the switch but not the contact sensor."""
    # entity.PLATFORM is ZHA's Platform enum.
    assert _is_default_switch(SimpleNamespace(PLATFORM=Platform.SWITCH)) is True
    assert _is_default_switch(SimpleNamespace(PLATFORM=Platform.BINARY_SENSOR)) is False
