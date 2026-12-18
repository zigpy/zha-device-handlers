"""Test position handling for TS130F _TZ3210_ol1uhvza firmware 0x81."""

import asyncio
from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.exceptions import ZigbeeException
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import WindowCovering
from zigpy.zcl.clusters.general import Ota

from zhaquirks.tuya import ts130f_ol1uhvza
from zhaquirks.tuya.ts130f import (
    ATTR_CURRENT_POSITION_LIFT_PERCENTAGE,
    CMD_GO_TO_LIFT_PERCENTAGE,
    TuyaCoveringCluster,
    TuyaTS130FTOGP,
)
from zhaquirks.tuya.ts130f_ol1uhvza import CALIBRATION_TIME, MOVING_STATE, MotorState


@pytest.fixture
def cover_cluster(zigpy_device_from_quirk):
    """Create a cover with the tested model and OTA version."""
    device = zigpy_device_from_quirk(TuyaTS130FTOGP, apply_quirk=False)
    device.manufacturer = "_TZ3210_ol1uhvza"
    device.model = "TS130F"
    device.endpoints[1].out_clusters[Ota.cluster_id].update_attribute(
        Ota.AttributeDefs.current_file_version.id, 0x81
    )
    cover = DEVICE_REGISTRY.resolve(device).endpoints[1].window_covering
    cover.send_default_rsp = mock.MagicMock()
    return cover


@pytest.fixture
def writeback(cover_cluster, monkeypatch):
    """Capture attribute writes and signal when the follow-up read finishes."""
    monkeypatch.setattr(ts130f_ol1uhvza, "STOP_SETTLE_SECONDS", 0.01)
    # A cached travel time (17 s) keeps the cluster from reading it on movement.
    cover_cluster.update_attribute(CALIBRATION_TIME, 170)
    written = foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)
    cover_cluster.write_attributes = mock.AsyncMock(return_value=[[written]])
    complete = asyncio.Event()

    async def read(*args, **kwargs):
        complete.set()
        return {}, {}

    cover_cluster.read_attributes = mock.AsyncMock(side_effect=read)
    return complete


def _report(cluster, *, motor: MotorState | None = None, position: int | None = None):
    # Server-to-client Report Attributes frame with enum8 motor state and uint8 lift.
    frame = bytes((0x08, 0x01, foundation.GeneralCommand.Report_Attributes))
    if motor is not None:
        frame += MOVING_STATE.to_bytes(2, "little") + bytes((0x30, motor))
    if position is not None:
        frame += ATTR_CURRENT_POSITION_LIFT_PERCENTAGE.to_bytes(2, "little") + bytes(
            (0x20, position)
        )
    header, args = cluster.deserialize(frame)
    cluster.handle_cluster_general_request(header, args)


async def test_writeback_uses_late_final_position_instead_of_stale_value(
    cover_cluster, writeback
):
    """Use the final movement report even when idle and reads contain stale values."""
    _report(cover_cluster, motor=MotorState.CLOSING, position=77)
    _report(cover_cluster, position=71)
    _report(cover_cluster, motor=MotorState.IDLE, position=100)
    _report(cover_cluster, position=69)
    cover_cluster.update_attribute(ATTR_CURRENT_POSITION_LIFT_PERCENTAGE, 100)
    _report(cover_cluster, motor=MotorState.IDLE)
    await asyncio.wait_for(writeback.wait(), timeout=2)

    cover_cluster.write_attributes.assert_awaited_once_with(
        {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: 69}, update_cache=False
    )
    cover_cluster.read_attributes.assert_awaited_once_with(
        [ATTR_CURRENT_POSITION_LIFT_PERCENTAGE], allow_cache=False
    )


async def test_idle_without_movement_does_not_write_position(cover_cluster, writeback):
    """A stale unsolicited report while idle must not schedule a write."""
    _report(cover_cluster, motor=MotorState.IDLE, position=100)
    _report(cover_cluster, position=48)
    _report(cover_cluster, motor=MotorState.IDLE)

    assert cover_cluster._settle_timer is None
    cover_cluster.write_attributes.assert_not_awaited()


async def test_restart_of_motion_cancels_previous_position_write(
    cover_cluster, writeback
):
    """A second movement before the delay expires replaces the pending position."""
    _report(cover_cluster, motor=MotorState.CLOSING, position=69)
    _report(cover_cluster, motor=MotorState.IDLE)
    pending = cover_cluster._settle_timer
    assert pending is not None

    _report(cover_cluster, motor=MotorState.OPENING, position=72)
    assert pending.cancelled()
    _report(cover_cluster, motor=MotorState.IDLE, position=75)
    await asyncio.wait_for(writeback.wait(), timeout=2)

    cover_cluster.write_attributes.assert_awaited_once_with(
        {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: 75}, update_cache=False
    )


async def test_final_report_wins_over_stale_idle_value_near_open(
    cover_cluster, writeback
):
    """Prefer a separate 97% report over 100% carried by the idle frame."""
    _report(cover_cluster, motor=MotorState.OPENING, position=95)
    _report(cover_cluster, position=97)
    _report(cover_cluster, motor=MotorState.IDLE, position=100)
    _report(cover_cluster, position=97)
    await asyncio.wait_for(writeback.wait(), timeout=2)

    cover_cluster.write_attributes.assert_awaited_once_with(
        {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: 97}, update_cache=False
    )


@pytest.mark.parametrize(
    ("travel_time", "expected"),
    [(None, 7), (0, 7), (600, 7), (250, 7), (170, 7), (140, 9), (90, 13)],
)
def test_final_step_follows_travel_time(cover_cluster, travel_time, expected):
    """Faster covers need a wider bound, and the default is the lower limit."""
    if travel_time is not None:
        cover_cluster.update_attribute(CALIBRATION_TIME, travel_time)

    assert cover_cluster._max_final_step() == expected


async def test_large_final_step_of_fast_cover_is_written(cover_cluster, writeback):
    """Accept a 12 point last step when the travel time is 9 seconds."""
    cover_cluster.update_attribute(CALIBRATION_TIME, 90)
    _report(cover_cluster, motor=MotorState.CLOSING, position=24)
    _report(cover_cluster, position=12)
    _report(cover_cluster, motor=MotorState.IDLE, position=35)
    _report(cover_cluster, position=0)
    await asyncio.wait_for(writeback.wait(), timeout=2)

    cover_cluster.write_attributes.assert_awaited_once_with(
        {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: 0}, update_cache=False
    )


async def test_large_final_step_in_idle_frame_is_written(cover_cluster, writeback):
    """Accept an 8 point last step carried by the idle frame at 14 seconds."""
    cover_cluster.update_attribute(CALIBRATION_TIME, 140)
    _report(cover_cluster, motor=MotorState.OPENING, position=84)
    _report(cover_cluster, position=92)
    _report(cover_cluster, motor=MotorState.IDLE, position=100)
    await asyncio.wait_for(writeback.wait(), timeout=2)

    cover_cluster.write_attributes.assert_awaited_once_with(
        {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: 100}, update_cache=False
    )


async def test_stale_idle_value_beyond_bound_is_still_ignored(cover_cluster, writeback):
    """A stale 35% in the idle frame stays out even with a wide bound."""
    cover_cluster.update_attribute(CALIBRATION_TIME, 90)
    _report(cover_cluster, motor=MotorState.CLOSING, position=24)
    _report(cover_cluster, position=12)
    _report(cover_cluster, motor=MotorState.IDLE, position=35)
    await asyncio.wait_for(writeback.wait(), timeout=2)

    cover_cluster.write_attributes.assert_awaited_once_with(
        {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: 12}, update_cache=False
    )


async def test_stop_waits_two_seconds_for_the_final_report(cover_cluster):
    """The final lift report came up to 1.7 s after the idle frame."""
    cover_cluster.update_attribute(CALIBRATION_TIME, 170)
    _report(cover_cluster, motor=MotorState.CLOSING, position=30)
    _report(cover_cluster, motor=MotorState.IDLE)

    timer = cover_cluster._settle_timer
    assert timer is not None
    try:
        assert timer.when() - asyncio.get_running_loop().time() > 1.8
    finally:
        timer.cancel()


async def test_travel_time_is_read_once_when_it_is_not_cached(cover_cluster):
    """Read the travel time on the first movement and do not ask again."""
    cover_cluster.read_attributes = mock.AsyncMock(return_value=({}, {}))

    _report(cover_cluster, motor=MotorState.CLOSING, position=50)
    _report(cover_cluster, motor=MotorState.OPENING, position=45)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    cover_cluster.read_attributes.assert_awaited_once_with([CALIBRATION_TIME])


@pytest.mark.parametrize("error", [TimeoutError, ZigbeeException])
async def test_failed_travel_time_read_is_retried_on_next_movement(
    cover_cluster, error
):
    """A failed travel time read must not stop later movements from retrying."""
    cover_cluster.read_attributes = mock.AsyncMock(
        side_effect=[error("no answer"), ({}, {})]
    )

    _report(cover_cluster, motor=MotorState.CLOSING, position=50)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert cover_cluster.read_attributes.await_count == 1

    _report(cover_cluster, motor=MotorState.OPENING, position=45)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert cover_cluster.read_attributes.await_count == 2

    # The retry succeeded, so a third movement does not read again.
    _report(cover_cluster, motor=MotorState.CLOSING, position=40)
    await asyncio.sleep(0)
    assert cover_cluster.read_attributes.await_count == 2


async def test_keyword_target_is_handled_like_a_positional_one(cover_cluster):
    """Cluster command service calls pass the target as a keyword."""
    command = CMD_GO_TO_LIFT_PERCENTAGE
    response = (command, foundation.Status.SUCCESS)
    with mock.patch.object(
        TuyaCoveringCluster, "command", new=mock.AsyncMock(return_value=response)
    ) as send:
        first, second = await asyncio.gather(
            cover_cluster.command(command, percentage_lift_value=80),
            cover_cluster.command(command, percentage_lift_value=80),
        )
        assert first == second == response
        # The same target as a positional value shares the same transmission.
        assert await cover_cluster.command(command, 80) == response
        send.assert_awaited_once()
        assert send.await_args.kwargs["percentage_lift_value"] == 80

        # Fully open and fully closed targets are always sent.
        assert await cover_cluster.command(command, percentage_lift_value=100) == (
            response
        )
        assert await cover_cluster.command(command, percentage_lift_value=0) == (
            response
        )
        assert send.await_count == 3


async def test_cached_travel_time_is_not_read(cover_cluster):
    """Do not read the travel time when it is already cached."""
    cover_cluster.update_attribute(CALIBRATION_TIME, 170)
    cover_cluster.read_attributes = mock.AsyncMock(return_value=({}, {}))

    _report(cover_cluster, motor=MotorState.CLOSING, position=50)
    await asyncio.sleep(0)

    cover_cluster.read_attributes.assert_not_awaited()


async def test_new_motion_prevents_already_scheduled_write(cover_cluster, writeback):
    """Skip a pending position write if movement restarted before it ran."""
    _report(cover_cluster, motor=MotorState.OPENING, position=75)
    await cover_cluster._write_position(69)
    cover_cluster.write_attributes.assert_not_awaited()
    cover_cluster.read_attributes.assert_not_awaited()


async def test_failed_write_does_not_read_position(cover_cluster, writeback, caplog):
    """Report a rejected lift write and keep the reported position."""
    rejected = foundation.WriteAttributesStatusRecord(status=foundation.Status.FAILURE)
    cover_cluster.write_attributes.return_value = [[rejected]]

    await cover_cluster._write_position(69)

    cover_cluster.write_attributes.assert_awaited_once()
    cover_cluster.read_attributes.assert_not_awaited()
    assert "TS130F rejected the lift position write" in caplog.text


async def test_repeated_intermediate_position_shares_one_transmission(cover_cluster):
    """Coalesce duplicates during and immediately after a Zigbee exchange."""
    command = CMD_GO_TO_LIFT_PERCENTAGE
    response = (command, foundation.Status.SUCCESS)
    sent = asyncio.Event()
    release_response = asyncio.Event()

    async def transmit(*args, **kwargs):
        sent.set()
        await release_response.wait()
        return response

    with mock.patch.object(
        WindowCovering, "command", new=mock.AsyncMock(side_effect=transmit)
    ) as send:
        first = asyncio.create_task(cover_cluster.command(command, 80))
        await asyncio.wait_for(sent.wait(), timeout=2)
        duplicate = asyncio.create_task(cover_cluster.command(command, 80))
        await asyncio.sleep(0)
        release_response.set()
        first_response, duplicate_response = await asyncio.gather(first, duplicate)
        assert first_response == duplicate_response == response
        assert await cover_cluster.command(command, 80) == response
        send.assert_awaited_once()
        assert send.await_args.args == (command, 20)


async def test_cancelled_first_caller_keeps_shared_position_transmission(cover_cluster):
    """Cancelling the first caller leaves its send available to other callers."""
    command = CMD_GO_TO_LIFT_PERCENTAGE
    response = (command, foundation.Status.SUCCESS)
    started = asyncio.Event()
    release_response = asyncio.Event()

    async def transmit(*args, **kwargs):
        started.set()
        await release_response.wait()
        return response

    with mock.patch.object(
        WindowCovering, "command", new=mock.AsyncMock(side_effect=transmit)
    ) as send:
        first = asyncio.create_task(cover_cluster.command(command, 80))
        await asyncio.wait_for(started.wait(), timeout=2)
        duplicate = asyncio.create_task(cover_cluster.command(command, 80))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

        third = asyncio.create_task(cover_cluster.command(command, 80))
        await asyncio.sleep(0)
        release_response.set()
        duplicate_response, third_response = await asyncio.gather(duplicate, third)
        assert duplicate_response == third_response == response
        send.assert_awaited_once()
        assert send.await_args.args == (command, 20)


async def test_different_targets_and_stop_reach_device(cover_cluster):
    """Forward new targets and stop commands, and reset the duplicate guard."""
    command = CMD_GO_TO_LIFT_PERCENTAGE
    stop = WindowCovering.ServerCommandDefs.stop.id
    response = (command, foundation.Status.SUCCESS)
    with mock.patch.object(
        WindowCovering, "command", new=mock.AsyncMock(return_value=response)
    ) as send:
        await cover_cluster.command(command, 80)
        await cover_cluster.command(command, 65)
        await cover_cluster.command(stop)
        await cover_cluster.command(command, 65)
        await cover_cluster.command(command, 0)
        await cover_cluster.command(command, 0)

        assert [call.args for call in send.await_args_list] == [
            (command, 20),
            (command, 35),
            (stop,),
            (command, 35),
            (command, 100),
            (command, 100),
        ]


async def test_failed_and_expired_targets_can_be_sent_again(cover_cluster, monkeypatch):
    """A failed send or an old request must not eat a later target."""
    command = CMD_GO_TO_LIFT_PERCENTAGE
    failure = (command, foundation.Status.FAILURE)
    success = (command, foundation.Status.SUCCESS)
    with mock.patch.object(
        WindowCovering,
        "command",
        new=mock.AsyncMock(side_effect=[failure, success, success]),
    ) as send:
        assert await cover_cluster.command(command, 80) == failure
        assert await cover_cluster.command(command, 80) == success
        monkeypatch.setattr(ts130f_ol1uhvza, "DUPLICATE_POSITION_SECONDS", 0.0)
        assert await cover_cluster.command(command, 80) == success
        assert send.await_count == 3
