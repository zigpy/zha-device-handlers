"""Aqara curtain motor ZNCLDJ11LM."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import Any, cast

from zha.application.platforms.cover import Cover
from zigpy import types as t
from zigpy.device import Device
from zigpy.exceptions import ZigbeeException
from zigpy.zcl import (
    AttributeClearedEvent,
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    foundation,
)
from zigpy.zcl.clusters.closures import WindowCovering
from zigpy.zcl.clusters.general import AnalogOutput, Basic

from zhaquirks import CustomCluster, LocalDataCluster
from zhaquirks.builder import EntityPlatform, EntityType, QuirkBuilder
from zhaquirks.xiaomi import LUMI
from zhaquirks.xiaomi.aqara.roller_curtain_e1 import RedirectAttributesCluster

_LOG = logging.getLogger(__name__)
MOTOR_STATE = 0x0404
LIFT = WindowCovering.AttributeDefs.current_position_lift_percentage.id
PV = AnalogOutput.AttributeDefs.present_value.id


@dataclass
class PendingTarget:
    """A commanded position that may be echoed before arrival."""

    position: int
    expires: float


class MotorState(t.enum8):
    """Values reported by the Basic cluster."""

    stopped = 0
    opening = 1
    closing = 2


class Motor(LocalDataCluster):
    """Local only. No polling, binding or reporting requests to this cluster."""

    cluster_id = 0xFCED
    _VALID_ATTRIBUTES = {1, 2}
    ep_attribute = "curtain_motor"

    class AttributeDefs(foundation.BaseAttributeDefs):
        """Local motor state and motion flag."""

        motor_state = foundation.ZCLAttributeDef(id=1, type=MotorState, access="r")
        motor_running = foundation.ZCLAttributeDef(id=2, type=t.Bool, access="r")


class CurtainBasic(CustomCluster, Basic):
    """Read live positions while Basic reports motion."""

    FIRST_POLL_SECONDS = 1.0
    POLL_SECONDS = 2.0  # Consecutive 1 s reads returned duplicate positions.
    MAX_SECONDS = 30.0  # full travel measured at 14 s; bound a lost stop report

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Subscribe to device events."""
        super().__init__(*args, **kwargs)
        self._wake = asyncio.Event()
        self._received_motor_report = asyncio.Event()
        self._worker_active = False
        self._motion = 0
        self.live_state: MotorState | None = None
        self._deadline = self._next_read = 0.0
        self._final_read = False

        # Cached values restored at startup must not start a polling loop.
        self.on_event(AttributeReportedEvent.event_type, self._motor_report)

    def _motor_report(self, event: AttributeReportedEvent) -> None:
        value = event.value
        if event.attribute_id != MOTOR_STATE or value not in (0, 1, 2):
            return
        self._received_motor_report.set()
        self._apply_motion(MotorState(value))

    def _publish_motion(self, value: MotorState) -> None:
        self.live_state = value
        motor = self.endpoint.curtain_motor
        motor.update_attribute(Motor.AttributeDefs.motor_state.id, value)
        motor.update_attribute(
            Motor.AttributeDefs.motor_running.id, t.Bool(bool(value))
        )

    def _apply_motion(self, value: MotorState) -> None:
        self._publish_motion(value)
        if value == MotorState.stopped:
            self.endpoint.analog_output.pending_target = None
        now = asyncio.get_running_loop().time()
        if value == MotorState.stopped:
            self._final_read = True
        else:
            if not self._motion or now >= self._deadline:
                self._next_read = now + self.FIRST_POLL_SECONDS
            if value != self._motion or now >= self._deadline:
                self._deadline = now + self.MAX_SECONDS
            analog = cast(CurtainAnalog, self.endpoint.analog_output)
            if (
                analog.pending_target is not None
                and now < analog.pending_target.expires
            ):
                analog.pending_target.expires = self._deadline
            self._final_read = False
        self._motion = int(value)
        self._wake.set()
        if not self._worker_active:
            self._worker_active = True
            self.create_catching_task(self._poll_position())

    START_DELAY = 3.0
    SAMPLE_SECONDS = 1.25

    async def initialize_motor(self) -> None:
        """Prefer a live motion report over any in-flight startup probe."""
        await asyncio.sleep(self.START_DELAY)
        if self._received_motor_report.is_set():
            return
        try:
            async with asyncio.timeout(35):
                await self._probe_motor()
        except (TimeoutError, ZigbeeException):
            _LOG.debug("Curtain startup read failed", exc_info=True)
        if (
            not self._received_motor_report.is_set()
            and self.live_state != MotorState.stopped
        ):
            self._clear_motion()

    async def _probe_motor(self) -> None:
        for manufacturer in (0x115F, None):
            try:
                async with asyncio.timeout(3):
                    result = await self.read_attributes_raw(
                        [MOTOR_STATE], manufacturer=manufacturer
                    )
            except (TimeoutError, ZigbeeException):
                continue
            if self._received_motor_report.is_set():
                return
            if not result or not isinstance(result[0], list):
                continue
            for record in result[0]:
                if (
                    record.attrid == MOTOR_STATE
                    and record.status == foundation.Status.SUCCESS
                    and record.value is not None
                    and record.value.value in (0, 1, 2)
                ):
                    state = MotorState(record.value.value)
                    _LOG.info("Curtain startup: Basic 0x0404 = %s", state.name)
                    self._received_motor_report.set()
                    self._apply_motion(state)
                    return

        # No readable motion attribute. Require three consecutive *live* samples.
        last = None
        stable = 0
        for index in range(22):
            if index:
                await asyncio.sleep(self.SAMPLE_SECONDS)
            if self._received_motor_report.is_set():
                return
            try:
                async with asyncio.timeout(3):
                    ok, _ = await self.endpoint.analog_output.read_attributes(
                        [AnalogOutput.AttributeDefs.present_value.name],
                        allow_cache=False,
                    )
                position = ok.get(AnalogOutput.AttributeDefs.present_value.name)
            except (TimeoutError, ZigbeeException):
                position = None
            if self._received_motor_report.is_set():
                return
            if position is None or not 0 <= position <= 100:
                last, stable = None, 0
                if index >= 2:
                    return
                continue
            if last is not None and position != last:
                self._publish_motion(
                    MotorState.opening if position > last else MotorState.closing
                )
            stable = stable + 1 if position == last else 1
            last = position
            if stable >= 3:
                _LOG.info("Curtain startup: inferred stopped from three position reads")
                self._publish_motion(MotorState.stopped)
                return

    def _clear_motion(self) -> None:
        self.live_state = None
        self.endpoint.analog_output.pending_target = None
        self.endpoint.curtain_motor.update_attribute(
            Motor.AttributeDefs.motor_state.id, None
        )
        self.endpoint.curtain_motor.update_attribute(
            Motor.AttributeDefs.motor_running.id, None
        )

    async def _poll_position(self) -> None:
        # Serialize all reads. A stop wakes the sleeper or waits for the
        # outstanding request before the final read. Never queue missed ticks.
        loop = asyncio.get_running_loop()
        try:
            while True:
                self._wake.clear()
                if not self._motion:
                    if not self._final_read:
                        return
                    self._final_read = False
                    await self.refresh_position()
                    continue
                now = loop.time()
                if now >= self._deadline:
                    self._clear_motion()
                    _LOG.debug(
                        "No stop report for %.1fs, suspending position reads",
                        self.MAX_SECONDS,
                    )
                    return
                delay = min(self._next_read, self._deadline) - now
                if delay > 0:
                    try:
                        async with asyncio.timeout(delay):
                            await self._wake.wait()
                    except TimeoutError:
                        pass
                    continue
                self._next_read = now + self.POLL_SECONDS
                await self.refresh_position()
        finally:
            self._worker_active = False

    async def refresh_position(self) -> None:
        """Fetch the actual position even when a cached value exists."""
        try:
            ok, _ = await self.endpoint.analog_output.read_attributes(
                [AnalogOutput.AttributeDefs.present_value.name], allow_cache=False
            )
            if AnalogOutput.AttributeDefs.present_value.name not in ok:
                _LOG.warning("No AnalogOutput position")
        except (TimeoutError, ZigbeeException):
            _LOG.warning("Position read failed", exc_info=True)


class CurtainAnalog(CustomCluster, AnalogOutput):
    """Forward measured opening percentages to Window Covering."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Subscribe to device events."""
        super().__init__(*args, **kwargs)
        self.pending_target: PendingTarget | None = None
        for event in (AttributeReadEvent, AttributeReportedEvent):
            self.on_event(event.event_type, self.position)

    def is_target_echo(self, value: Any) -> bool:
        """Ignore repeated setpoints until stop, allowing for delayed motor reports."""
        if self.pending_target is None:
            return False
        if asyncio.get_running_loop().time() >= self.pending_target.expires:
            self.pending_target = None
            return False
        return bool(value == self.pending_target.position)

    def _update_attribute(self, attrid: int, value: Any) -> None:
        if attrid == PV and self.is_target_echo(value):
            return
        super()._update_attribute(attrid, value)

    def position(self, event: AttributeReadEvent | AttributeReportedEvent) -> None:
        """Forward valid reads and reports, never optimistic target writes."""
        if (
            event.attribute_id == PV
            and event.value is not None
            and 0 <= event.value <= 100
        ):
            _LOG.debug("AnalogOutput position %s", event.value)
            self.endpoint.window_covering.update_attribute(LIFT, round(event.value))


class CurtainCover(RedirectAttributesCluster, WindowCovering):
    """Use Analog Output for reads and setpoints, keeping native direction commands."""

    _REDIRECT_ATTRIBUTES = {
        WindowCovering.AttributeDefs.current_position_lift_percentage: (
            AnalogOutput.AttributeDefs.present_value,
            AnalogOutput,
            lambda value: t.uint8_t(100 - round(value)) if 0 <= value <= 100 else 255,
        ),
    }

    def _update_attribute(self, attrid: int, value: Any) -> None:
        # Both raw WC and AO use 100=open. ZHA expects ZCL 0=open.
        if attrid == LIFT and value is not None:
            if not 0 <= value <= 100 or cast(
                CurtainAnalog, self.endpoint.analog_output
            ).is_target_echo(value):
                return
            value = t.uint8_t(100 - value)
        super()._update_attribute(attrid, value)

    async def command(self, command_id: int, *args: Any, **kwargs: Any) -> Any:
        """Map ZCL lift percentages to the motor native scale."""
        # Preserve native open, close and stop. Route only percentage through AO.
        analog = cast(CurtainAnalog, self.endpoint.analog_output)
        if command_id in (
            self.ServerCommandDefs.up_open.id,
            self.ServerCommandDefs.down_close.id,
        ):
            analog.pending_target = None
        if command_id != self.ServerCommandDefs.go_to_lift_percentage.id:
            return await super().command(command_id, *args, **kwargs)
        pct = args[0] if args else kwargs["percentage_lift_value"]
        if not 0 <= pct <= 100:
            raise ValueError("Invalid lift percentage")
        # Expire the guard quickly if no motor report follows the write.
        basic = cast(CurtainBasic, self.endpoint.basic)
        expires = asyncio.get_running_loop().time() + 4
        if basic.live_state in (MotorState.opening, MotorState.closing):
            expires = max(expires, basic._deadline)
        pending = PendingTarget(100 - pct, expires)
        analog.pending_target = pending
        success = False
        try:
            (records,) = await analog.write_attributes(
                {AnalogOutput.AttributeDefs.present_value.name: float(100 - pct)},
                update_cache=False,
            )
            success = records[0].status == foundation.Status.SUCCESS
        finally:
            if not success and analog.pending_target is pending:
                analog.pending_target = None
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(command_id=command_id, status=records[0].status)


class MotorAwareCover(Cover):
    """Use motor reports even when consecutive samples have the same position."""

    def on_add(self) -> None:
        """Observe motor changes independently of position changes."""
        super().on_add()
        basic = cast(CurtainBasic, self._cluster.endpoint.basic)
        if not basic._received_motor_report.is_set():
            basic._clear_motion()
        self._tracked_tasks.append(asyncio.create_task(basic.initialize_motor()))
        for event in (AttributeUpdatedEvent, AttributeClearedEvent):
            self._on_remove_callbacks.append(
                self._cluster.endpoint.curtain_motor.on_event(
                    event.event_type, self._motor_changed
                )
            )

    def _motor_changed(
        self, event: AttributeUpdatedEvent | AttributeClearedEvent
    ) -> None:
        if event.attribute_id == Motor.AttributeDefs.motor_state.id:
            self.maybe_emit_state_changed_event()

    @property
    def is_opening(self) -> bool | None:
        """Return opening status using live Basic reports when available."""
        state = self._cluster.endpoint.basic.live_state
        return super().is_opening if state is None else state == MotorState.opening

    @property
    def is_closing(self) -> bool | None:
        """Return closing status using live Basic reports when available."""
        state = self._cluster.endpoint.basic.live_state
        return super().is_closing if state is None else state == MotorState.closing

    @property
    def is_closed(self) -> bool | None:
        """Report closed only when stationary at zero."""
        state = self._cluster.endpoint.basic.live_state
        if state is None or self.current_cover_position is None:
            return super().is_closed
        return state == MotorState.stopped and self.current_cover_position == 0


def has_curtain_clusters(device: Device) -> bool:
    """Require the physical server clusters and a free virtual cluster ID."""
    ep = device.endpoints.get(1)
    return (
        ep is not None
        and {
            Basic.cluster_id,
            AnalogOutput.cluster_id,
            WindowCovering.cluster_id,
        }.issubset(ep.in_clusters)
        and Motor.cluster_id not in ep.in_clusters
    )


(
    QuirkBuilder(LUMI, "lumi.curtain")
    .filter(has_curtain_clusters)
    .replaces(CurtainBasic)
    .replaces(CurtainAnalog)
    .replaces(CurtainCover)
    .adds(Motor)
    .replaces_entity(
        Cover, MotorAwareCover, endpoint_id=1, cluster_id=WindowCovering.cluster_id
    )
    .enum(
        "motor_state",
        MotorState,
        Motor.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="motor_state",
        fallback_name="Motor state",
    )
    .binary_sensor(
        "motor_running",
        Motor.cluster_id,
        entity_type=EntityType.STANDARD,
        translation_key="motor_running",
        fallback_name="Motor running",
    )
    .add_to_registry()
)
