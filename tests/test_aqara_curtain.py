"""Tests for the Aqara ZNCLDJ11LM curtain motor."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.types import EUI64
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.closures import WindowCovering
from zigpy.zcl.clusters.general import AnalogOutput

from tests.common import wait_for_zigpy_tasks
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.xiaomi import LUMI
from zhaquirks.xiaomi.aqara.curtain import (
    LIFT,
    MOTOR_STATE,
    Motor,
    MotorState,
    has_curtain_clusters,
)

zhaquirks.setup()


@pytest.fixture
def curtain(zigpy_device_from_v2_quirk):
    """Provide an endpoint with the motor's physical clusters."""
    return make_endpoint(zigpy_device_from_v2_quirk)


def make_endpoint(factory, ieee=None):
    """Build an independent motor on the same controller."""
    return factory(
        LUMI,
        "lumi.curtain",
        ieee=ieee,
        cluster_ids={
            1: {
                AnalogOutput.cluster_id: ClusterType.Server,
                WindowCovering.cluster_id: ClusterType.Server,
            }
        },
    ).endpoints[1]


def report(cluster, payload):
    """Inject a ZCL report, including the frame header."""
    hdr, args = cluster.deserialize(bytes.fromhex(payload))
    cluster.handle_cluster_general_request(hdr, args)


async def test_position_through_gateway():
    """Verify HA's opening scale after restart, live reads and device reports."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "lumi-curtain-0x00000020.json", DEVICE_REGISTRY
        )
        ep = device.device.endpoints[1]
        cover = next(
            e for (p, _), e in device.platform_entities.items() if p == Platform.COVER
        )
        assert cover.current_cover_position == 0
        state = next(
            e
            for (p, key), e in device.platform_entities.items()
            if p == Platform.SENSOR and key.endswith("motor_state")
        )
        running = next(
            e
            for (p, key), e in device.platform_entities.items()
            if p == Platform.BINARY_SENSOR and key.endswith("motor_running")
        )
        report(ep.basic, "18 01 0a 04 04 20 01")
        assert state.native_value == "opening"
        assert running.is_on
        report(ep.analog_output, "18 01 0a 55 00 39 00 00 82 42")
        assert cover.current_cover_position == 65
        report(ep.window_covering, "18 01 0a 08 00 20 ff")
        assert cover.current_cover_position == 65
        report(ep.window_covering, "18 01 0a 08 00 20 64")
        assert cover.current_cover_position == 100
        report(ep.basic, "18 01 0a 04 04 20 00")
        await wait_for_zigpy_tasks()
        assert state.native_value == "stopped"
        assert not running.is_on
        assert cover.current_cover_position == 0


async def test_guard(curtain):
    """Avoid overwriting a real cluster or creating a missing analog output."""
    device = curtain.device
    assert not has_curtain_clusters(device)
    curtain.in_clusters.pop(Motor.cluster_id)
    assert has_curtain_clusters(device)
    curtain.in_clusters.pop(AnalogOutput.cluster_id)
    assert not has_curtain_clusters(device)


async def test_motion(curtain):
    """Repeated opens and reversal share one read, followed by a stop refresh."""
    basic, motor = curtain.basic, curtain.curtain_motor
    started, release = asyncio.Event(), asyncio.Event()

    async def read(attributes, *, allow_cache):
        assert attributes == ["present_value"]
        assert not allow_cache
        started.set()
        await release.wait()
        return {"present_value": 55}, {}

    curtain.analog_output.read_attributes = AsyncMock(side_effect=read)
    basic.POLL_SECONDS = 0.01
    basic.update_attribute(MOTOR_STATE, 1)
    report(basic, "18 01 0a 04 04 20 ff")
    assert motor.get("motor_state") is None
    report(basic, "1c 5f 11 01 0a 04 04 20 01")
    assert motor.get("motor_state") == MotorState.opening
    assert motor.get("motor_running")
    await asyncio.wait_for(started.wait(), timeout=2)
    report(basic, "18 01 0a 04 04 20 01")
    report(basic, "18 01 0a 04 04 20 02")
    assert motor.get("motor_state") == MotorState.closing
    report(basic, "18 01 0a 04 04 20 00")
    assert motor.get("motor_state") == MotorState.stopped
    assert not motor.get("motor_running")
    await asyncio.sleep(0)
    curtain.analog_output.read_attributes.assert_awaited_once()
    release.set()
    await wait_for_zigpy_tasks()
    assert curtain.analog_output.read_attributes.await_count == 2


async def test_lost_stop(curtain):
    """A missing stop stops polling without inventing a stopped report."""
    curtain.basic.MAX_SECONDS = 0.001
    curtain.analog_output.read_attributes = AsyncMock()
    report(curtain.basic, "18 01 0a 04 04 20 01")
    await wait_for_zigpy_tasks()
    curtain.analog_output.read_attributes.assert_not_awaited()
    assert curtain.curtain_motor.get("motor_running")


@pytest.mark.parametrize(
    "failure", [TimeoutError(), ({}, {"present_value": foundation.Status.FAILURE})]
)
async def test_failed_read(curtain, failure, caplog):
    """Preserve the previous position on transport and attribute errors."""
    wc = curtain.window_covering
    wc.update_attribute(LIFT, 65)
    curtain.analog_output.read_attributes = AsyncMock(side_effect=[failure])
    await curtain.basic.refresh_position()
    assert wc.get(LIFT) == 35
    assert "position" in caplog.text.lower()


@pytest.mark.parametrize(
    "status", [foundation.Status.SUCCESS, foundation.Status.FAILURE]
)
async def test_set_position(curtain, status):
    """Convert 35% closed to 65% open, returning the actual write status."""
    write = AsyncMock(
        return_value=[[foundation.WriteAttributesStatusRecord(status=status)]]
    )
    curtain.analog_output.write_attributes = write
    wc = curtain.window_covering
    response = await wc.go_to_lift_percentage(35)
    write.assert_awaited_once_with({"present_value": 65.0}, update_cache=False)
    assert response.status == status
    with pytest.raises(ValueError, match="Invalid lift"):
        await wc.go_to_lift_percentage(percentage_lift_value=101)
    with patch.object(WindowCovering, "command", new_callable=AsyncMock) as native:
        await wc.stop()
        assert native.await_args.args[0] == WindowCovering.ServerCommandDefs.stop.id


async def test_two_motors(curtain, zigpy_device_from_v2_quirk):
    """Stopping one motor must not stop another one's position updates."""
    other = make_endpoint(
        zigpy_device_from_v2_quirk, EUI64.convert("02:00:00:00:00:00:00:02")
    )
    for ep in (curtain, other):
        ep.analog_output.read_attributes = AsyncMock(
            return_value=({"present_value": 0}, {})
        )
    report(curtain.basic, "18 01 0a 04 04 20 01")
    report(other.basic, "18 01 0a 04 04 20 02")
    report(curtain.basic, "18 01 0a 04 04 20 00")
    assert other.curtain_motor.get("motor_state") == MotorState.closing
    assert not curtain.curtain_motor.get("motor_running")
    report(other.basic, "18 01 0a 04 04 20 00")
    await wait_for_zigpy_tasks()
    for ep in (curtain, other):
        ep.analog_output.read_attributes.assert_awaited_once()
