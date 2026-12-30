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
    CurtainBasic,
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
    basic.FIRST_POLL_SECONDS = 0.01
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
    assert curtain.curtain_motor.get("motor_state") is None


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


async def test_setpoint_echo_during_close():
    """Replay 100 -> target echo 65 -> 90 -> 73 -> stop at 65."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "lumi-curtain-0x00000020.json", DEVICE_REGISTRY
        )
        ep = device.device.endpoints[1]
        cover = next(
            e for (p, _), e in device.platform_entities.items() if p == Platform.COVER
        )
        ao = ep.analog_output
        report(ao, "18 01 0a 55 00 39 00 00 c8 42")
        ao.write_attributes = AsyncMock(
            return_value=[
                [
                    foundation.WriteAttributesStatusRecord(
                        status=foundation.Status.SUCCESS
                    )
                ]
            ]
        )
        await cover.async_set_cover_position(65)
        report(ep.basic, "18 01 0a 04 04 20 02")
        for sample, expected in (
            ("82", 100),
            ("82", 100),
            ("b4", 90),
            ("82", 90),
            ("92", 73),
        ):
            report(ao, f"18 01 0a 55 00 39 00 00 {sample} 42")
            assert cover.current_cover_position == expected
            assert cover.is_closing and not cover.is_opening
            assert cover.state.is_closing
        ao.read_attributes = AsyncMock(return_value=({"present_value": 65}, {}))
        report(ep.basic, "18 01 0a 04 04 20 00")
        report(ao, "18 01 0a 55 00 39 00 00 82 42")
        await wait_for_zigpy_tasks()
        assert cover.current_cover_position == 65
        assert not cover.is_closing and not cover.is_opening and not cover.is_closed


def startup_reply(value):
    """Build a Basic status response."""
    return [
        [
            foundation.ReadAttributeRecord(
                MOTOR_STATE,
                foundation.Status.SUCCESS,
                foundation.TypeValue(type=0x20, value=value),
            )
        ]
    ]


@pytest.mark.parametrize("value", [0, 1, 2])
async def test_startup_basic(curtain, value):
    """Direct reads restore stopped or active motion without control writes."""
    b = curtain.basic
    b.START_DELAY = 0
    b.read_attributes_raw = AsyncMock(return_value=startup_reply(value))
    curtain.analog_output.read_attributes = AsyncMock(
        return_value=({"present_value": 0}, {})
    )
    await b.initialize_motor()
    assert curtain.curtain_motor.get("motor_state") == value
    assert bool(curtain.curtain_motor.get("motor_running")) == bool(value)
    report(b, "18 01 0a 04 04 20 00")
    await wait_for_zigpy_tasks()


@pytest.mark.parametrize(
    ("positions", "expected"),
    [
        ([0, 0, 0], 0),
        ([65, 65, 65], 0),
        ([100, 100, 100], 0),
        ([65, 48, 35, 35, 35], 0),
        ([5, 12, 22, 22, 22], 0),
        ([255, 255, 255], None),
    ],
)
async def test_startup_samples(curtain, positions, expected):
    """Only stable, valid, uncached measurements can establish rest."""
    b = curtain.basic
    b.START_DELAY = b.SAMPLE_SECONDS = 0
    b.read_attributes_raw = AsyncMock(
        side_effect=[TimeoutError(), [foundation.Status.FAILURE]]
    )
    reads = AsyncMock(side_effect=[({"present_value": v}, {}) for v in positions])
    curtain.analog_output.read_attributes = reads
    await b.initialize_motor()
    assert curtain.curtain_motor.get("motor_state") == expected
    assert reads.await_count == len(positions)
    assert all(not call.kwargs["allow_cache"] for call in reads.await_args_list)


@pytest.mark.parametrize("fallback", [True, False])
async def test_startup_race(curtain, fallback):
    """A report takes precedence over a delayed reply."""
    b = curtain.basic
    b.START_DELAY = b.SAMPLE_SECONDS = 0

    async def late(*args, **kwargs):
        report(b, "18 01 0a 04 04 20 02")
        return ({"present_value": 0}, {}) if fallback else startup_reply(0)

    if fallback:
        b.read_attributes_raw = AsyncMock(return_value=[])
        curtain.analog_output.read_attributes = late
    else:
        b.read_attributes_raw = late
    await b.initialize_motor()
    assert b.live_state == MotorState.closing
    curtain.analog_output.read_attributes = AsyncMock(
        return_value=({"present_value": 0}, {})
    )
    report(b, "18 01 0a 04 04 20 00")
    await wait_for_zigpy_tasks()


async def test_startup_gateway(monkeypatch):
    """The startup probe runs on a gateway without any motor report."""

    monkeypatch.setattr(CurtainBasic, "START_DELAY", 0.05)
    monkeypatch.setattr(CurtainBasic, "SAMPLE_SECONDS", 0.01)
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "lumi-curtain-0x00000020.json", DEVICE_REGISTRY
        )
        motor = device.device.endpoints[1].curtain_motor
        async with asyncio.timeout(3):
            while motor.get("motor_state") is None:
                await asyncio.sleep(0.01)
        assert motor.get("motor_state") == MotorState.stopped


async def test_boot_no_response(curtain):
    """A missing device is not evidence that it is stopped."""
    b = curtain.basic
    b.START_DELAY = b.SAMPLE_SECONDS = 0
    b.read_attributes_raw = AsyncMock(side_effect=TimeoutError)
    curtain.analog_output.read_attributes = AsyncMock(side_effect=TimeoutError)
    await b.initialize_motor()
    assert b.live_state is None
    assert curtain.curtain_motor.get("motor_state") is None
    report(b, "18 01 0a 04 04 20 00")
    await b.initialize_motor()
    await wait_for_zigpy_tasks()
    assert b.read_attributes_raw.await_count == 2


@pytest.mark.parametrize(("start", "direction", "middle"), [(0, 1, 41), (100, 2, 90)])
async def test_repeated_target_reads(curtain, start, direction, middle):
    """Filter echoes before and during motion but accept the final read."""
    ao, wc = curtain.analog_output, curtain.window_covering
    ao.write_attributes = AsyncMock(
        return_value=[
            [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
        ]
    )
    ao.update_attribute(0x55, start)
    wc.update_attribute(LIFT, start)
    await wc.go_to_lift_percentage(35)
    report(ao, "18 01 0a 55 00 39 00 00 82 42")
    assert ao.get(0x55) == start
    report(curtain.basic, f"18 01 0a 04 04 20 {direction:02x}")
    report(wc, "18 01 0a 08 00 20 41")
    assert wc.get(LIFT) == 100 - start
    ao.read_attributes_raw = AsyncMock(
        side_effect=[
            [
                [
                    foundation.ReadAttributeRecord(
                        attrid=0x55,
                        status=foundation.Status.SUCCESS,
                        value=foundation.TypeValue(type=0x39, value=float(pos)),
                    )
                ]
            ]
            for pos in (start, 65, 65, middle, 65, 65)
        ]
    )
    for expected in (start, start, start, middle, middle):
        await curtain.basic.refresh_position()
        assert ao.get(0x55) == expected
        assert wc.get(LIFT) == 100 - expected
    report(curtain.basic, "18 01 0a 04 04 20 00")
    await wait_for_zigpy_tasks()
    assert ao.get(0x55) == 65
    assert wc.get(LIFT) == 35


async def test_target_cleanup(curtain):
    """A failed write or absent motion report must not mask future positions."""
    ao, wc = curtain.analog_output, curtain.window_covering
    ao.write_attributes = AsyncMock(
        side_effect=[
            TimeoutError(),
            [
                [
                    foundation.WriteAttributesStatusRecord(
                        status=foundation.Status.SUCCESS
                    )
                ]
            ],
        ]
    )
    with pytest.raises(TimeoutError):
        await wc.go_to_lift_percentage(35)
    assert ao.pending_target is None
    await wc.go_to_lift_percentage(35)
    ao.pending_target.expires = 0
    report(ao, "18 01 0a 55 00 39 00 00 82 42")
    assert wc.get(LIFT) == 35


async def test_position_poll_schedule(curtain):
    """Check first, subsequent and final reads without waiting for wall time."""
    basic = curtain.basic
    clock = asyncio.get_running_loop()
    read = AsyncMock(return_value=({"present_value": 55}, {}))
    curtain.analog_output.read_attributes = read
    with patch.object(clock, "time", return_value=100.0) as now:
        report(basic, "18 01 0a 04 04 20 01")
        await asyncio.sleep(0)
        assert basic._next_read == 101
        for elapsed, count in ((0.5, 0), (1, 1), (2, 1), (3, 2), (4, 2), (5, 3)):
            now.return_value = 100 + elapsed
            report(basic, "18 01 0a 04 04 20 01")
            await asyncio.sleep(0)
            assert read.await_count == count
        now.return_value = 105.3
        report(basic, "18 01 0a 04 04 20 00")
        await asyncio.sleep(0)
        assert read.await_count == 4
        assert not basic._worker_active
    await wait_for_zigpy_tasks()


async def test_startup_timeout_clears_inferred_motion(curtain):
    """Discard estimated motion if the startup probe times out before a report."""
    basic = curtain.basic
    basic.START_DELAY = 0
    basic._publish_motion(MotorState.opening)
    assert curtain.curtain_motor.get("motor_running")
    with patch.object(basic, "_probe_motor", side_effect=TimeoutError):
        await basic.initialize_motor()
    assert basic.live_state is None
    assert curtain.curtain_motor.get("motor_state") is None
    assert curtain.curtain_motor.get("motor_running") is None


async def test_motor_report_between_startup_samples(curtain):
    """A live report during the sampling delay prevents another startup read."""
    basic = curtain.basic
    basic.START_DELAY = basic.SAMPLE_SECONDS = 0
    basic.read_attributes_raw = AsyncMock(return_value=[])

    async def first_sample(*args, **kwargs):
        asyncio.get_running_loop().call_soon(report, basic, "18 01 0a 04 04 20 02")
        return {"present_value": 65}, {}

    read = curtain.analog_output.read_attributes = AsyncMock(side_effect=first_sample)
    await basic.initialize_motor()
    read.assert_awaited_once_with(["present_value"], allow_cache=False)
    assert basic.live_state == MotorState.closing
    read.side_effect = None
    read.return_value = ({"present_value": 60}, {})
    report(basic, "18 01 0a 04 04 20 00")
    await wait_for_zigpy_tasks()


@pytest.mark.parametrize("command", ["up_open", "down_close"])
async def test_direction_supersedes_target_during_motion(curtain, command):
    """Ignore late setpoint echoes until a direction command replaces the target."""
    ao, wc = curtain.analog_output, curtain.window_covering
    ao.write_attributes = AsyncMock(
        return_value=[
            [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
        ]
    )
    ao.read_attributes = AsyncMock(return_value=({"present_value": 65}, {}))
    report(ao, "18 01 0a 55 00 39 00 00 c8 42")
    report(curtain.basic, "18 01 0a 04 04 20 02")
    await wc.go_to_lift_percentage(35)
    loop = asyncio.get_running_loop()
    # Past the four-second guard for unconfirmed motion, still before the watchdog.
    with patch.object(loop, "time", return_value=loop.time() + 5):
        report(ao, "18 01 0a 55 00 39 00 00 82 42")
        assert wc.get(LIFT) == 0
        with patch.object(WindowCovering, "command", new_callable=AsyncMock) as native:
            await getattr(wc, command)()
            assert (
                native.await_args.args[0]
                == getattr(WindowCovering.ServerCommandDefs, command).id
            )
        report(ao, "18 01 0a 55 00 39 00 00 82 42")
        assert wc.get(LIFT) == 35
    report(curtain.basic, "18 01 0a 04 04 20 00")
    await wait_for_zigpy_tasks()
