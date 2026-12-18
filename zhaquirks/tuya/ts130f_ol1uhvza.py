"""Position fixes for Tuya TS130F _TZ3210_ol1uhvza firmware 0x81."""

import asyncio
from enum import IntEnum
import logging
import math
from typing import Any

from zigpy.exceptions import ZigbeeException
import zigpy.types as t
from zigpy.zcl import foundation

from zhaquirks.builder import QuirkBuilder
from zhaquirks.legacy import signature_matches
from zhaquirks.tuya.ts130f import (
    ATTR_CURRENT_POSITION_LIFT_PERCENTAGE,
    CMD_GO_TO_LIFT_PERCENTAGE,
    TuyaCoveringCluster,
    TuyaTS130FTOGP,
)

_LOGGER = logging.getLogger(__name__)

FIRMWARE_VERSION = 0x81
MOVING_STATE = TuyaCoveringCluster.AttributeDefs.tuya_moving_state.id
CALIBRATION_TIME = TuyaCoveringCluster.AttributeDefs.calibration_time.id
MOTOR_COMMANDS = (
    TuyaCoveringCluster.ServerCommandDefs.up_open.id,
    TuyaCoveringCluster.ServerCommandDefs.down_close.id,
    TuyaCoveringCluster.ServerCommandDefs.stop.id,
)
# The final lift report arrived up to 1.7 s after the idle report on 13 units.
STOP_SETTLE_SECONDS = 2.0
# Smallest accepted distance between the last in-motion report and the final one.
DEFAULT_FINAL_STEP = 7
DUPLICATE_POSITION_SECONDS = 1.0


class MotorState(IntEnum):
    """Motor states reported by the module."""

    OPENING = 0
    IDLE = 1
    CLOSING = 2


class TuyaTS130FOl1uhvzaCoveringCluster(TuyaCoveringCluster):
    """Persist the reported lift position and coalesce repeated targets."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Track position reports and recent commands for this endpoint."""
        super().__init__(*args, **kwargs)
        self._direction: int | None = None
        self._reported_position: int | None = None
        self._idle_position: int | None = None
        self._calibration_time_requested = False
        self._settle_timer: asyncio.TimerHandle | None = None
        self._recent_position_command: tuple[int, float, asyncio.Task[Any]] | None = (
            None
        )

    async def command(self, command_id: int, *args: Any, **kwargs: Any) -> Any:
        """Send a rapidly repeated intermediate target once."""
        # The target is positional from the cover entity and a keyword when it
        # comes from a cluster command service call.
        target = args[0] if args else kwargs.get("percentage_lift_value")
        if (
            command_id != CMD_GO_TO_LIFT_PERCENTAGE
            or not kwargs.get("expect_reply", True)
            or target is None
            or not 0 < target < 100
        ):
            if command_id in MOTOR_COMMANDS or command_id == CMD_GO_TO_LIFT_PERCENTAGE:
                self._recent_position_command = None
            return await super().command(command_id, *args, **kwargs)

        now = asyncio.get_running_loop().time()
        previous = self._recent_position_command
        if previous is not None:
            previous_target, sent_at, previous_task = previous
            if target == previous_target and now - sent_at < DUPLICATE_POSITION_SECONDS:
                return await asyncio.shield(previous_task)

        # Repeated intermediate commands can cause nearly full travel.
        # https://github.com/Koenkk/zigbee-herdsman-converters/pull/13286
        task = asyncio.create_task(super().command(command_id, *args, **kwargs))
        self._recent_position_command = (target, now, task)
        task.add_done_callback(self._on_position_command_done)
        return await asyncio.shield(task)

    def _on_position_command_done(self, task: asyncio.Task[Any]) -> None:
        success = (
            not task.cancelled()
            and task.exception() is None
            and task.result()[1] == foundation.Status.SUCCESS
        )
        previous = self._recent_position_command
        if not success and previous is not None and previous[2] is task:
            self._recent_position_command = None

    def handle_cluster_general_request(
        self,
        hdr: foundation.ZCLHeader,
        args: foundation.CommandSchema,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Track unsolicited position reports apart from read responses."""
        if hdr.command_id == foundation.GeneralCommand.Report_Attributes:
            attributes = {
                attr.attrid: attr.value.value for attr in args.attribute_reports
            }
            self._track_report(
                attributes.get(MOVING_STATE),
                attributes.get(ATTR_CURRENT_POSITION_LIFT_PERCENTAGE),
            )
        super().handle_cluster_general_request(hdr, args, dst_addressing=dst_addressing)

    def _track_report(self, motor_state: int | None, position: int | None) -> None:
        if motor_state in (MotorState.OPENING, MotorState.CLOSING):
            if self._direction != motor_state or self._settle_timer is not None:
                self._reported_position = None
                self._idle_position = None
            if self._settle_timer is not None:
                self._settle_timer.cancel()
                self._settle_timer = None
            self._direction = motor_state
            self._request_calibration_time()

        if self._direction is None:
            return

        if self._settle_timer is None and motor_state != MotorState.IDLE:
            if position is not None and 0 <= position <= 100:
                self._reported_position = position
            return

        plausible_position = None
        if (
            position is not None
            and 0 <= position <= 100
            and self._reported_position is not None
        ):
            change = position - self._reported_position
            if self._direction == MotorState.CLOSING:
                change = -change
            if 0 <= change <= self._max_final_step():
                plausible_position = position

        if self._settle_timer is None:
            # The idle frame can echo a stale position. Prefer a separate lift
            # report when one follows, using the idle value as a fallback.
            self._idle_position = plausible_position
            self._settle_timer = asyncio.get_running_loop().call_later(
                STOP_SETTLE_SECONDS, self._save_position_after_stop
            )
        elif plausible_position is not None:
            self._reported_position = plausible_position
            self._idle_position = None

    def _request_calibration_time(self) -> None:
        """Read the travel time once if nothing has cached it yet."""
        if self._calibration_time_requested or self.get(CALIBRATION_TIME) is not None:
            return
        self._calibration_time_requested = True
        self.create_catching_task(self._read_calibration_time())

    async def _read_calibration_time(self) -> None:
        try:
            await self.read_attributes([CALIBRATION_TIME])
        except (TimeoutError, ZigbeeException):
            # Let the next movement try again.
            self._calibration_time_requested = False
            raise

    def _max_final_step(self) -> int:
        """Return how far the final position may be from the last report."""
        travel_time = self.get(CALIBRATION_TIME)
        if not travel_time:
            return DEFAULT_FINAL_STEP
        # The stored travel time is in tenths of a second, so this is the
        # number of points covered in one second plus one point of rounding.
        return max(DEFAULT_FINAL_STEP, math.ceil(1000 / travel_time) + 1)

    def _save_position_after_stop(self) -> None:
        position = (
            self._idle_position
            if self._idle_position is not None
            else self._reported_position
        )
        self._settle_timer = None
        self._reported_position = None
        self._idle_position = None
        self._direction = None
        if position is not None:
            self.create_catching_task(self._write_position(position))

    async def _write_position(self, position: int) -> None:
        if self._direction is not None:
            return
        # The inherited cluster inverts the raw value when updating the ZCL cache.
        result = await self.write_attributes(
            {ATTR_CURRENT_POSITION_LIFT_PERCENTAGE: position}, update_cache=False
        )
        status = result[0][0].status
        if status != foundation.Status.SUCCESS:
            _LOGGER.warning("TS130F rejected the lift position write: %s", status)
            return
        if self._direction is None:
            await self.read_attributes(
                [ATTR_CURRENT_POSITION_LIFT_PERCENTAGE], allow_cache=False
            )


(
    QuirkBuilder("_TZ3210_ol1uhvza", "TS130F")
    .filter(signature_matches(TuyaTS130FTOGP.signature))
    .firmware_version_filter(
        min_version=FIRMWARE_VERSION,
        max_version=FIRMWARE_VERSION + 1,
        allow_missing=False,
    )
    .replaces(TuyaTS130FOl1uhvzaCoveringCluster)
    .add_to_registry()
)
