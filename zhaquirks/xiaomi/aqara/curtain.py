"""Aqara curtain motor ZNCLDJ11LM."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from zigpy import types as t
from zigpy.device import Device
from zigpy.exceptions import ZigbeeException
from zigpy.zcl import AttributeReadEvent, AttributeReportedEvent, foundation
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

    POLL_SECONDS = 1.0
    MAX_SECONDS = 30.0  # full travel measured at 14 s; bound a lost stop report

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Subscribe to device events."""
        super().__init__(*args, **kwargs)
        self._wake = asyncio.Event()
        self._worker_active = False
        self._motion = 0
        self._deadline = self._next_read = 0.0
        self._final_read = False

        # Cached values restored at startup must not start a polling loop.
        self.on_event(AttributeReportedEvent.event_type, self._motor_report)

    def _motor_report(self, event: AttributeReportedEvent) -> None:
        value = event.value
        if event.attribute_id != MOTOR_STATE or value not in (0, 1, 2):
            return
        motor = self.endpoint.curtain_motor
        motor.update_attribute(Motor.AttributeDefs.motor_state.id, MotorState(value))
        motor.update_attribute(
            Motor.AttributeDefs.motor_running.id, t.Bool(bool(value))
        )
        now = asyncio.get_running_loop().time()
        if value == MotorState.stopped:
            self._final_read = True
        else:
            if not self._motion or now >= self._deadline:
                self._next_read = now + self.POLL_SECONDS
            if value != self._motion or now >= self._deadline:
                self._deadline = now + self.MAX_SECONDS
            self._final_read = False
        self._motion = int(value)
        self._wake.set()
        if not self._worker_active:
            self._worker_active = True
            self.create_catching_task(self._poll_position())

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
        for event in (AttributeReadEvent, AttributeReportedEvent):
            self.on_event(event.event_type, self.position)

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
            if not 0 <= value <= 100:
                return
            value = t.uint8_t(100 - value)
        super()._update_attribute(attrid, value)

    async def command(self, command_id: int, *args: Any, **kwargs: Any) -> Any:
        """Map ZCL lift percentages to the motor native scale."""
        # Preserve native open, close and stop. Route only percentage through AO.
        if command_id != self.ServerCommandDefs.go_to_lift_percentage.id:
            return await super().command(command_id, *args, **kwargs)
        pct = args[0] if args else kwargs["percentage_lift_value"]
        if not 0 <= pct <= 100:
            raise ValueError("Invalid lift percentage")
        (records,) = await self.endpoint.analog_output.write_attributes(
            {AnalogOutput.AttributeDefs.present_value.name: float(100 - pct)},
            update_cache=False,
        )
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(command_id=command_id, status=records[0].status)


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
