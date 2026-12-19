"""Livolo manufacturer cluster and state polling.

Every Livolo frame that the device sends on cluster 0x0001 is intercepted by
:class:`~zhaquirks.livolo.device.LivoloDevice`; the parsed state is stored in
the virtual attributes below and the entities of the quirk read them from the
attribute cache.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Final

import zigpy.profiles.zha
import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import PowerConfiguration
from zigpy.zdo import types as zdo_t
import zigpy_znp.commands as znp_commands
import zigpy_znp.types as znp_types

from zhaquirks.clusters import CustomCluster

from . import (
    ATTR_DEVICE_TYPE,
    ATTR_LEFT,
    ATTR_LIVOLO_SWITCH,
    ATTR_RIGHT,
    CLUSTER_LEVEL_CONTROL,
    CLUSTER_ON_OFF,
    CLUSTER_POWER_CONFIGURATION,
    COMMAND_WRITE_ATTRIBUTES,
    GANG_BITS,
    GANG_BITS_MASK,
    GANG_SELECTORS,
    LIVOLO_CONTROL_SOURCE_ENDPOINT,
    LIVOLO_ENDPOINT_ID,
    LIVOLO_POLL_INTERVAL,
    LIVOLO_POLL_SOURCE_ENDPOINT,
    LIVOLO_REPLY_GRACE,
    LIVOLO_REPORT_MAX_INTERVAL,
    LIVOLO_REPORT_MIN_INTERVAL,
    LIVOLO_REQUEST_TIMEOUT,
    LIVOLO_STATE_TIMEOUT,
    LIVOLO_TSN,
    LIVOLO_WRITE_SETTLE,
    ONOFF_ATTRIBUTE_ID,
    VIRTUAL_ATTRIBUTE_IDS,
    ZCL_PROFILE_ID,
    ZNP_STATUS_APS_DUPLICATE_ENTRY,
    FrameKind,
    LivoloDeviceType,
    LivoloFrame,
    level_move_frame,
    manufacturer_write_frame,
    parse_frame,
    read_response_frame,
    toggle_frame,
)

_LOGGER = logging.getLogger(__name__)


class LivoloPowerConfiguration(CustomCluster):
    """Livolo manufacturer cluster, exposed on PowerConfiguration (0x0001)."""

    cluster_id = CLUSTER_POWER_CONFIGURATION
    name = "Livolo power configuration"
    ep_attribute = "livolo_power"

    class AttributeDefs(PowerConfiguration.AttributeDefs):
        """Virtual attributes holding the Livolo state."""

        left: Final = foundation.ZCLAttributeDef(id=ATTR_LEFT, type=t.Bool, access="rw")
        right: Final = foundation.ZCLAttributeDef(
            id=ATTR_RIGHT, type=t.Bool, access="rw"
        )
        device_type: Final = foundation.ZCLAttributeDef(
            id=ATTR_DEVICE_TYPE, type=t.uint8_t, access="r"
        )

    #: Cache defaults.  Entities are only created if the attribute has a cached
    #: value, so every attribute must be initialized.
    _DEFAULTS: dict[str, Any] = {
        "left": False,
        "right": False,
        "device_type": int(LivoloDeviceType.UNKNOWN),
    }

    def __init__(self, endpoint: Any, is_server: bool = True) -> None:
        """Initialize the cluster and its attribute cache."""
        super().__init__(endpoint, is_server=is_server)
        self._device_type: LivoloDeviceType | None = None
        self._poll_task: asyncio.Task[None] | None = None
        #: Futures of the state reads waiting for a reply.
        self._state_waiters: list[asyncio.Future[int]] = []
        #: Whether coordinator endpoint 8 has been registered on the radio.
        self._source_endpoint_ready: bool | None = None
        #: Monotonic time of the last gang command (used to drop stale reads).
        self._last_gang_write: float | None = None
        #: Monotonic time of the last proprietary frame carrying the gang state.
        self._last_state_frame: float | None = None
        #: Monotonic time of the last state query sent to the device.
        self._last_query: float | None = None
        #: Number of gang commands currently being sent.
        self._commands_in_flight = 0

        for name, value in self._DEFAULTS.items():
            self._update_attribute(self.find_attribute(name), value)

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def device_type(self) -> LivoloDeviceType | None:
        """Return the detected device type, if known."""
        return self._device_type

    def _set_attribute(self, name: str, value: Any) -> None:
        """Update a virtual attribute in the cache."""
        self._update_attribute(self.find_attribute(name), value)

    def apply_onoff_bits(self, status: int, *, from_read: bool = False) -> bool:
        """Apply a standard OnOff bitfield to the gang attributes.

        The byte carries the real gang state: ``0x01`` left, ``0x02`` right,
        ``0x04`` bottom left and ``0x08`` bottom right.  The tested firmware
        answers the read with that bitfield typed as a ZCL bool, which zigpy
        refuses to decode, so the reply is applied here.

        A read that was already in flight when a gang command was sent
        describes the state *before* the command; applying it would undo the
        optimistic update of the entity, so it is dropped.  Return True when
        the gang attributes were updated.
        """
        status = int(status)

        # Wake up any state read that is waiting for this reply.
        for waiter in self._state_waiters:
            if not waiter.done():
                waiter.set_result(status)

        if status & ~GANG_BITS_MASK:
            # Some firmwares answer the OnOff read with extra high bits set
            # (the 2 gang unit replies 0xe0); that byte is not a gang state.
            _LOGGER.debug(
                "Livolo: OnOff value 0x%02x is not a gang bitfield, ignored", status
            )
            return False

        if (
            from_read
            and self._last_gang_write is not None
            and time.monotonic() - self._last_gang_write < LIVOLO_WRITE_SETTLE
        ):
            _LOGGER.debug(
                "Livolo: OnOff read 0x%02x ignored (a command was just sent)",
                status,
            )
            return False

        for name, bit in GANG_BITS.items():
            self._set_attribute(name, bool(status & bit))
        return True

    def handle_livolo_frame(self, data: bytes) -> bool:
        """Handle a raw Livolo frame.  Return True if it was consumed."""
        frame = parse_frame(data)
        if frame is None:
            return False

        _LOGGER.debug("Livolo %s frame: %s", frame.kind.value, data.hex())

        if frame.kind is FrameKind.INFO:
            self._handle_info_frame(frame, data)
            # The 2 gang firmware answers the state query with an information
            # frame, so any proprietary frame proves the device is answering.
            self._last_state_frame = time.monotonic()
            return True

        if frame.kind in (FrameKind.STATE, FrameKind.LEGACY_STATE):
            if self._commands_in_flight:
                # The wake-up toggle sent before a command makes the device
                # answer with the *previous* state; that frame would undo the
                # command in Home Assistant for a moment.
                _LOGGER.debug(
                    "Livolo: state frame during a command ignored: %s", data.hex()
                )
                return True

            # The device is pushing its state: from now on the poll can rely
            # on these frames instead of reading the OnOff attribute.  Old
            # firmwares use the legacy header, new ones the 7a d1 one.
            self._last_state_frame = time.monotonic()

        for attrid, value in frame.attributes.items():
            self._update_attribute(self.find_attribute(attrid), value)

        if frame.prevent_disconnect:
            self.create_catching_task(self._prevent_disconnect(frame))

        return True

    def _handle_info_frame(self, frame: LivoloFrame, data: bytes) -> None:
        """Handle the information frame sent after joining."""
        if frame.device_type is not None and frame.device_type is not self._device_type:
            self._device_type = frame.device_type
            self._set_attribute("device_type", int(frame.device_type))

        _LOGGER.debug(
            "Livolo information frame: device type %s (raw %s)",
            self._device_type,
            data.hex(),
        )

    async def _prevent_disconnect(self, frame: LivoloFrame) -> None:
        """Answer the pairing frame so the device does not leave the network.

        Zigbee2MQTT answers data point 1 with a one byte ``0x2002`` read
        response; that is the handshake the tested switches expect.
        """
        if frame.dp != 1:
            return

        _LOGGER.debug("Sending Livolo keep-alive read response (dp 1)")
        await self._send_read_response()

    # ------------------------------------------------------------------
    # Attribute access: virtual attributes never hit the device
    # ------------------------------------------------------------------

    async def read_attributes(
        self,
        attributes: list[int | str | foundation.ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> Any:
        """Serve the virtual attributes from the cache."""
        virtual: dict[Any, Any] = {}
        remaining: list[int | str | foundation.ZCLAttributeDef] = []

        for attribute in attributes:
            try:
                attr_def = self.find_attribute(
                    attribute, manufacturer_code=manufacturer
                )
            except KeyError:
                remaining.append(attribute)
                continue

            if attr_def.id in VIRTUAL_ATTRIBUTE_IDS:
                virtual[attribute] = self.get(attr_def.id)
            else:
                remaining.append(attribute)

        success = dict(virtual)
        failure: dict[Any, Any] = {}
        if remaining:
            sub_success, sub_failure = await super().read_attributes(
                remaining,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
            success.update(sub_success)
            failure.update(sub_failure)

        return success, failure

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        *,
        update_cache: bool = True,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Translate writes of virtual attributes into Livolo vendor frames."""
        virtual: dict[str, Any] = {}
        passthrough: dict[Any, Any] = {}

        for attr, value in attributes.items():
            try:
                attr_def = self.find_attribute(attr, manufacturer_code=manufacturer)
            except KeyError:
                passthrough[attr] = value
                continue

            if attr_def.id in VIRTUAL_ATTRIBUTE_IDS:
                virtual[attr_def.name] = value
            else:
                passthrough[attr] = value

        records: list[foundation.WriteAttributesStatusRecord] = []
        for name, value in virtual.items():
            attr_def = self.find_attribute(name)
            if name in GANG_BITS:
                self._last_gang_write = time.monotonic()
            await self._write_virtual_attribute(name, value)
            if update_cache:
                if name in GANG_BITS:
                    value = bool(value)
                self._update_attribute(attr_def, value)
            records.append(
                foundation.WriteAttributesStatusRecord(
                    status=foundation.Status.SUCCESS, attrid=attr_def.id
                )
            )

        if passthrough:
            result = await super().write_attributes(
                passthrough,
                manufacturer=manufacturer,
                update_cache=update_cache,
                **kwargs,
            )
            if records:
                return [records + [rec for group in result for rec in group]]
            return result

        return [records]

    async def apply_custom_configuration(self, *args: Any, **kwargs: Any) -> None:
        """Send the pairing handshake and poll the device once after configuration."""
        # The device's pairing data point usually arrives before zigpy applies
        # the quirk, so the event-driven handshake may have been missed.  Send
        # it explicitly as soon as the quirk is active.
        try:
            await self.send_keepalive()
        except Exception:  # noqa: BLE001 - a failed handshake must not break setup
            _LOGGER.debug("Livolo keep-alive failed", exc_info=True)

        # The state poll has to leave from coordinator endpoint 8, so make sure
        # the radio knows that endpoint before the first poll.
        await self.ensure_source_endpoint()

        # Refresh the state before the first entity update.
        try:
            await self.poll()
        except Exception:  # noqa: BLE001 - a failed poll must not break setup
            _LOGGER.debug("Livolo poll failed", exc_info=True)

        self.start_polling()

        # Best effort: standard reporting would give us physical button presses
        # without polling.  Not every Livolo firmware supports it, and a
        # failure here must never delay or break the configuration.
        try:
            await self.configure_standard_reporting()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Livolo reporting setup failed", exc_info=True)

    async def configure_standard_reporting(self) -> None:
        """Bind ``genOnOff`` and ask the device to report changes.

        Some Livolo firmwares fully implement the standard OnOff cluster (they
        answer commands with a ``DefaultResponse``), so this is the cheapest way
        to receive the physical button presses.  Devices that ignore the
        request simply keep using the poll.
        """
        onoff = self._onoff_cluster()
        if onoff is None:
            return

        device = self.endpoint.device
        zdo = getattr(device, "zdo", None)
        if zdo is not None:
            try:
                async with asyncio.timeout(LIVOLO_REQUEST_TIMEOUT):
                    await zdo.bind(onoff)
                _LOGGER.debug("Livolo: bound genOnOff to the coordinator")
            except Exception:  # noqa: BLE001 - binding is optional
                _LOGGER.debug("Livolo: binding genOnOff failed", exc_info=True)

        try:
            async with asyncio.timeout(LIVOLO_REQUEST_TIMEOUT):
                await onoff.configure_reporting(
                    ONOFF_ATTRIBUTE_ID,
                    min_interval=LIVOLO_REPORT_MIN_INTERVAL,
                    max_interval=LIVOLO_REPORT_MAX_INTERVAL,
                    reportable_change=1,
                )
            _LOGGER.debug("Livolo: OnOff reporting configured")
        except Exception:  # noqa: BLE001 - reporting is optional
            _LOGGER.debug("Livolo: configuring OnOff reporting failed", exc_info=True)

    # ------------------------------------------------------------------
    # Periodic state poll
    # ------------------------------------------------------------------

    def start_polling(self, *, poll_now: bool = False) -> None:
        """Start asking the device for its state periodically (idempotent).

        Livolo devices do not report every physical button press on their own,
        so the state is queried with the same ``genOnOff.toggle`` frame that
        Zigbee2MQTT sends from endpoint 8.  The device answers it with a
        proprietary state frame and, from then on, pushes one on every press.

        ``poll_now`` sends the first query right away instead of waiting a full
        interval (used when traffic from the device proves it is alive).
        """
        if self._poll_task is not None and not self._poll_task.done():
            return

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - no event loop in sync tests
            return

        _LOGGER.debug(
            "Livolo: starting the state poll every %s s", LIVOLO_POLL_INTERVAL
        )
        self._poll_task = loop.create_task(self._poll_loop(), name="livolo_poll")

        if poll_now:
            self.create_catching_task(self.poll())

    async def stop_polling(self) -> None:
        """Cancel the periodic poll."""
        task, self._poll_task = self._poll_task, None
        if task is None or task.done():
            return

        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _poll_loop(self) -> None:
        """Poll the device until the cluster is detached."""
        while True:
            await asyncio.sleep(LIVOLO_POLL_INTERVAL)
            try:
                if not self._is_attached():
                    _LOGGER.debug("Livolo device gone, stopping the state poll")
                    return
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - keep polling
                _LOGGER.debug("Livolo periodic poll failed", exc_info=True)

    def _is_attached(self) -> bool:
        """Return True while the device is still part of the application."""
        device = self.endpoint.device
        application = getattr(device, "application", None)
        if application is None:
            # Not a real zigpy device (tests), assume it is alive.
            return True

        try:
            application.get_device(device.ieee)
        except KeyError:
            return False
        return True

    async def send_keepalive(self) -> None:
        """Send the read response that keeps the device on the network.

        The payload mirrors the frame Zigbee2MQTT returns when the device
        announces itself.
        """
        await self._send_read_response()

    async def poll(self) -> None:
        """Ask the device for its state.

        Zigbee2MQTT sends a ``genOnOff.toggle`` **from coordinator endpoint 8**
        and treats the reply as a state query: the device answers with a
        proprietary ``7a d1`` frame and, from then on, pushes one on every
        physical button press.  That is the only mechanism that gives us the
        real state without waiting for the next poll.

        The source endpoint matters, so the frame is sent through the raw
        transport below (``zigpy-znp`` would otherwise force endpoint 1).

        Devices that never answer with a proprietary frame are polled with a
        standard OnOff read instead (from the second poll on, so the first
        reply has time to arrive).
        """
        previous_query = self._last_query
        _LOGGER.debug(
            "Livolo poll: state query from endpoint %s", LIVOLO_POLL_SOURCE_ENDPOINT
        )
        answered = await self._send_toggle(LIVOLO_POLL_SOURCE_ENDPOINT)
        self._last_query = time.monotonic()

        if answered:
            # The answer is a separate frame that arrives right after the
            # toggle; wait for it before deciding to read the OnOff attribute.
            await asyncio.sleep(LIVOLO_REPLY_GRACE)
            if self._query_was_answered(previous_query):
                return

        if await self.read_onoff_state():
            _LOGGER.debug(
                "Livolo poll: read answered, gangs left=%s right=%s",
                self.get("left"),
                self.get("right"),
            )

    def _query_was_answered(self, previous_query: float | None) -> bool:
        """Whether the device pushed its state since the previous query."""
        if previous_query is None:
            # First query: give the device time to answer with its frame.
            return True

        return (
            self._last_state_frame is not None
            and self._last_state_frame > previous_query
        )

    def _onoff_cluster(self) -> Any:
        """Return the standard OnOff cluster of the device, if present."""
        in_clusters = getattr(self.endpoint, "in_clusters", None)
        if not in_clusters:
            return None
        return in_clusters.get(CLUSTER_ON_OFF)

    async def read_onoff_state(self) -> bool:
        """Read the standard OnOff attribute.  Return True when it was answered.

        The read is sent as a raw frame (rather than through zigpy's cluster
        API) because the firmware answers with the *gang bitfield* typed as a
        boolean, which zigpy rejects as an invalid value.  The raw reply is
        decoded by :meth:`LivoloDevice._handle_onoff_frame`, which resolves the
        waiter below.
        """
        if self._onoff_cluster() is None:
            return False

        waiter: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._state_waiters.append(waiter)

        tsn = self.endpoint.device.get_sequence()
        frame = bytes([0x00, tsn, 0x00]) + ONOFF_ATTRIBUTE_ID.to_bytes(2, "little")

        try:
            await self._send(CLUSTER_ON_OFF, frame, tsn=tsn)
            async with asyncio.timeout(LIVOLO_STATE_TIMEOUT):
                value = await waiter
        except TimeoutError:
            _LOGGER.debug("Livolo: reading OnOff timed out")
            return False
        except Exception:  # noqa: BLE001 - the read is only a state source
            _LOGGER.debug("Livolo: reading OnOff failed", exc_info=True)
            return False
        finally:
            with contextlib.suppress(ValueError):
                self._state_waiters.remove(waiter)

        _LOGGER.debug("Livolo: OnOff read returned 0x%02x", value)
        return True

    # ------------------------------------------------------------------
    # Virtual attribute writes
    # ------------------------------------------------------------------

    async def _write_virtual_attribute(self, name: str, value: Any) -> None:
        """Send the vendor frame matching a virtual attribute write."""
        if name in GANG_BITS:
            await self._set_gang(name, bool(value))
        else:
            _LOGGER.debug("Ignoring write to read-only Livolo attribute %s", name)

    async def _set_gang(self, name: str, value: bool) -> None:
        """Switch one gang on or off."""
        self._commands_in_flight += 1
        try:
            # Zigbee2MQTT wakes the switch up with a toggle and a level
            # command (level 0x6c to turn on, 0x01 to turn off) before the
            # vendor write, and the tested units need it.
            await self._send_toggle()
            await self._send_level_move(
                0x6C if value else 0x01, 0x01 if name == "left" else 0x02
            )
            await self._send_manufacturer_write(
                COMMAND_WRITE_ATTRIBUTES,
                ATTR_LIVOLO_SWITCH,
                GANG_SELECTORS[name],
                bytes([GANG_BITS[name] if value else 0x00]),
            )
        finally:
            self._commands_in_flight -= 1

    async def refresh(self) -> None:
        """Read the device state right now (the Refresh button)."""
        _LOGGER.debug("Livolo: manual state refresh requested")
        await self.poll()

    # ------------------------------------------------------------------
    # Raw frame transport
    # ------------------------------------------------------------------

    async def _send_toggle(
        self, source_endpoint: int = LIVOLO_CONTROL_SOURCE_ENDPOINT
    ) -> bool:
        """Send the ``genOnOff.toggle`` wake-up/poll frame.

        Return True when it left from coordinator endpoint 8.
        """
        return await self._send(
            CLUSTER_ON_OFF,
            toggle_frame(),
            source_endpoint=source_endpoint,
            tsn=0,
        )

    async def _send_level_move(self, level: int, transition: int) -> None:
        """Send ``genLevelCtrl.moveToLevelWithOnOff``."""
        device = self.endpoint.device
        tsn = device.get_sequence()
        await self._send(
            CLUSTER_LEVEL_CONTROL,
            level_move_frame(level, transition, tsn),
            source_endpoint=LIVOLO_CONTROL_SOURCE_ENDPOINT,
            tsn=tsn,
        )

    async def _send_manufacturer_write(
        self,
        command_id: int,
        attr_id: int,
        selector: int,
        value: bytes,
        source_endpoint: int = LIVOLO_CONTROL_SOURCE_ENDPOINT,
    ) -> None:
        """Send a Livolo vendor write on cluster 0x0001."""
        await self._send(
            CLUSTER_POWER_CONFIGURATION,
            manufacturer_write_frame(command_id, attr_id, selector, value),
            source_endpoint=source_endpoint,
            tsn=LIVOLO_TSN,
        )

    async def _send_read_response(
        self, source_endpoint: int = LIVOLO_CONTROL_SOURCE_ENDPOINT
    ) -> None:
        """Send a Livolo Read Attributes Response frame."""
        await self._send(
            CLUSTER_POWER_CONFIGURATION,
            read_response_frame(),
            source_endpoint=source_endpoint,
            tsn=LIVOLO_TSN,
        )

    async def _send(
        self,
        cluster_id: int,
        data: bytes,
        source_endpoint: int = LIVOLO_CONTROL_SOURCE_ENDPOINT,
        tsn: int | None = None,
    ) -> bool:
        """Send a raw ZCL frame to endpoint 6 of the device.

        Return True when the frame left from coordinator endpoint 8.
        """
        device = self.endpoint.device
        if tsn is None:
            tsn = device.get_sequence()

        _LOGGER.debug(
            "Sending Livolo frame from ep %s: cluster 0x%04x tsn 0x%02x %s",
            source_endpoint,
            cluster_id,
            tsn,
            bytes(data).hex(),
        )

        if source_endpoint == LIVOLO_POLL_SOURCE_ENDPOINT:
            # zigpy-znp rewrites the source endpoint to 1, so frames that must
            # leave from endpoint 8 need the raw Z-Stack transport.
            await self.ensure_source_endpoint()
            if await self._send_from_state_endpoint(cluster_id, data, tsn):
                return True

        await device.request(
            profile=ZCL_PROFILE_ID,
            cluster=cluster_id,
            src_ep=source_endpoint,
            dst_ep=LIVOLO_ENDPOINT_ID,
            sequence=tsn,
            data=data,
            expect_reply=False,
            # Livolo switches are sleepy end devices.  Their parent buffers the
            # frame and delivers it on the next poll, but the device only sends
            # the APS ACK if it is already awake.  Asking for one makes a valid
            # command fail with APS_NO_ACK.
            ask_for_ack=False,
        )
        return False

    # ------------------------------------------------------------------
    # Coordinator endpoint 8
    # ------------------------------------------------------------------

    async def ensure_source_endpoint(self) -> bool:
        """Register coordinator endpoint 8 on the radio.

        Z-Stack refuses to send a frame from an endpoint that has not been
        registered with ``AF.Register`` (the request fails with
        ``INVALID_PARAMETER``), so the poll endpoint used by Zigbee2MQTT has to
        be created first.  Radios that cannot register endpoints simply keep
        using endpoint 1.
        """
        if self._source_endpoint_ready is not None:
            return self._source_endpoint_ready

        application = getattr(self.endpoint.device, "application", None)
        add_endpoint = getattr(application, "add_endpoint", None)
        if add_endpoint is None:
            self._source_endpoint_ready = False
            return False

        descriptor = zdo_t.SimpleDescriptor(
            endpoint=LIVOLO_POLL_SOURCE_ENDPOINT,
            profile=ZCL_PROFILE_ID,
            device_type=zigpy.profiles.zha.DeviceType.ON_OFF_SWITCH,
            device_version=1,
            input_clusters=[CLUSTER_ON_OFF, CLUSTER_LEVEL_CONTROL],
            output_clusters=[CLUSTER_ON_OFF],
        )

        try:
            await add_endpoint(descriptor)
        except Exception as err:  # noqa: BLE001 - the raw send below may still work
            # The endpoint is registered per radio, not per device: the second
            # Livolo device gets APS_DUPLICATE_ENTRY, which means it is ready.
            status = getattr(getattr(err, "response", None), "Status", None)
            if status is not None and int(status) == ZNP_STATUS_APS_DUPLICATE_ENTRY:
                _LOGGER.debug(
                    "Livolo: coordinator endpoint %s was already registered",
                    LIVOLO_POLL_SOURCE_ENDPOINT,
                )
                self._source_endpoint_ready = True
                return True

            _LOGGER.debug(
                "Livolo: could not register coordinator endpoint %s",
                LIVOLO_POLL_SOURCE_ENDPOINT,
                exc_info=True,
            )
            self._source_endpoint_ready = False
        else:
            _LOGGER.debug(
                "Livolo: coordinator endpoint %s registered",
                LIVOLO_POLL_SOURCE_ENDPOINT,
            )
            self._source_endpoint_ready = True

        return self._source_endpoint_ready

    async def _send_from_state_endpoint(
        self, cluster_id: int, data: bytes, tsn: int
    ) -> bool:
        """Send a frame from coordinator endpoint 8 through Z-Stack.

        Return True when the frame was accepted by the radio.  This bypasses
        zigpy on purpose: ``zigpy-znp`` ignores the requested source endpoint
        and always uses endpoint 1.
        """
        application = getattr(self.endpoint.device, "application", None)
        znp = getattr(application, "_znp", None)
        if znp is None:
            return False

        request = znp_commands.AF.DataRequestExt.Req(
            DstAddrModeAddress=znp_types.AddrModeAddress.from_zigpy_type(
                t.AddrModeAddress(
                    addr_mode=t.AddrMode.NWK, address=self.endpoint.device.nwk
                )
            ),
            DstEndpoint=LIVOLO_ENDPOINT_ID,
            DstPanId=0x0000,
            SrcEndpoint=LIVOLO_POLL_SOURCE_ENDPOINT,
            ClusterId=cluster_id,
            TSN=tsn,
            Options=znp_commands.af.TransmitOptions(0),
            Radius=30,
            Data=bytes(data),
        )

        try:
            response = await znp.request(request)
        except Exception:  # noqa: BLE001 - fall back to the zigpy transport
            _LOGGER.debug(
                "Livolo: raw send from endpoint %s failed",
                LIVOLO_POLL_SOURCE_ENDPOINT,
                exc_info=True,
            )
            return False

        status = getattr(response, "Status", None)
        if status is not None and status is not znp_types.Status.SUCCESS:
            _LOGGER.debug("Livolo: raw send rejected by the radio: %s", response)
            return False

        return True


__all__ = ["LivoloPowerConfiguration"]
