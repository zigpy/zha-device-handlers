"""TS011F smart circuit breaker for ZHA.

This DIN-rail format contactor/switch is sold as a white-label product under various
brand names (Tongou, EARU, TOMZN, Manhot, UNSH, Chayo). It is a contactor rated at up to 63A,
and provides secondary protections for over-current, over-power, under- and
over-voltage situations.

Matches the following DIN rail smart circuit breakers:
- _TZ3000_cayepv1a TS011F (Tongou TO-Q-SY2-163JZT)
- _TZ3000_lepzuhto TS011F (EARU EAKCB-T-M-Z 1P 63A)
- _TZ3000_zrm3oxsh TS011F (EARU EAYCBM 2P)
- _TZ3000_303avxxt TS011F (TOMZN TOB9Z-VAP)
- _TZ3000_ibefeicf TS011F (TOMZN TOB9Z-VAP)
- _TZ3000_h22yyzcz TS011F (Manhot)
- _TZ3000_qystbcjg TS011F (UNSH SMKG-1KNL-EU-Z)
- _TZ3000_zjchz7pd TS011F (Immax NEO 07573L)
- _TZ3000_zv6x8bt2 TS011F (Tuya DIN rail smart circuit breaker)

See also: https://github.com/Koenkk/zigbee-herdsman-converters/issues/10204


This ZHA quirk exposes the contactor's protection settings:
a threshold and an on/off "breaker" flag each for over-current, over-voltage,
under-voltage, temperature, and power.

The TOMZN TOB9Z-VAP and Manhot contactors do not support temperature sensing.

Protocol details:
The protocol runs on cluster 0xE001 of endpoint 1 (verified on hardware):
- Settings are grouped under two command IDs:
  0xE7 = over-current, over-voltage, under-voltage (current_voltage_settings)
  0xE6 = temperature, power (temp_power_settings)
- Each setting is a 4-byte record:
  [setting_id, enabled, threshold high byte, threshold low byte]
- Writing a setting sends its group's command ID with a 4-byte record. The enabled
  flag and threshold always travel together.
- Querying a group sends its command ID with an empty payload.
- In both cases, the contactor responds with a report using the same command ID
  carrying all records in that group. Settings are not exposed as standard ZCL
  attributes, so these reports are the only source of truth.
- Over zigpy's ``Device.request`` / ``Device.packet_received`` transport, the
  breaker may answer either with a TSN-matched cluster report (resolved
  directly by ``Device.request`` without invoking ``handle_cluster_request``)
  or with a ZCL ``DefaultResponse(SUCCESS)`` followed by an asynchronous report
  with a different TSN (routed through ``handle_cluster_request``). Both paths
  feed ``_Mirror.observe()`` exactly once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Iterator, Mapping
import logging
import time
from typing import Any, Final, NamedTuple

from zha.quirks import TUYA_PLUG_ONOFF
import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import foundation
from zigpy.zcl.foundation import BaseCommandDefs, ZCLAttributeDef, ZCLCommandDef

from zhaquirks.builder import (
    NumberDeviceClass,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfPower,
    UnitOfTemperature,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.tuya import (
    TuyaZBE000Cluster,
    TuyaZBElectricalMeasurement,
    TuyaZBExternalSwitchTypeCluster,
    TuyaZBMeteringCluster,
    TuyaZBOnOffAttributeCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder

_LOGGER = logging.getLogger(__name__)

RAW_PAYLOAD: Final = {"data": t.Bytes}


RecordId = tuple[int, int]
"""``(group_id, key)``: one wire record (e.g. one protection setting) in a command group."""


class _CommandRejectedError(RuntimeError):
    """Raised when the device explicitly rejects a command via DefaultResponse."""


class _Observation(NamedTuple):
    """The latest device-reported fields of one record, tagged with arrival order."""

    seq: int
    fields: dict[int, Any]


def _select(
    records: Mapping[RecordId, Mapping[int, Any]],
    group_id: int,
    keys: Collection[int],
) -> dict[int, Any] | None:
    """Return merged fields for ``keys`` in ``group_id``, or None if any key is absent."""
    if not all((group_id, key) in records for key in keys):
        return None
    return {
        attr_id: value
        for key in keys
        for attr_id, value in records[(group_id, key)].items()
    }


class _Mirror:
    """Ordered record of what the device has reported, and the only cache writer.

    Every device report (TSN-matched command reply or asynchronous cluster
    command) enters through :meth:`observe`, which publishes changed values to
    the zigpy attribute cache. Each report gets an increasing sequence number,
    so an exchange can ask for "the newest report since I sent my frame"
    instead of trying to pair responses with requests. Freshness is tracked per
    record and is only granted to query replies.
    """

    def __init__(self, publish: Callable[[int, Any, bool], None]) -> None:
        """Initialize with ``publish(attr_id, value, force)``, called for every reported field."""
        self.seq = 0
        self._publish = publish
        self._latest: dict[RecordId, _Observation] = {}
        self._fresh_at: dict[RecordId, float] = {}
        self._changed = asyncio.Event()

    def observe(self, records: Mapping[RecordId, Mapping[int, Any]]) -> None:
        """Record a decoded device report and publish its fields."""
        if not records:
            return
        self.seq += 1
        for rid, fields in records.items():
            prev = self._latest.get(rid)
            if prev is not None and prev.fields != fields:
                self._fresh_at.pop(rid, None)
            self._latest[rid] = _Observation(self.seq, dict(fields))
            for attr_id, value in fields.items():
                self._publish(attr_id, value, False)
        self._changed.set()
        self._changed = asyncio.Event()

    def republish(self, rid: RecordId) -> bool:
        """Re-emit the newest reported fields of ``rid``; return True if any were cached."""
        if (obs := self._latest.get(rid)) is not None:
            for attr_id, value in obs.fields.items():
                self._publish(attr_id, value, True)
            return True
        return False

    def since(
        self, group_id: int, keys: Collection[int], after: int
    ) -> dict[int, Any] | None:
        """Return fields of ``keys`` in ``group_id`` observed after ``after``."""
        newer = {
            rid: obs.fields
            for rid, obs in self._latest.items()
            if rid[0] == group_id and obs.seq > after
        }
        return _select(newer, group_id, keys)

    async def wait_for(
        self,
        group_id: int,
        keys: Collection[int],
        *,
        after: int,
        timeout: float,
    ) -> dict[int, Any]:
        """Wait up to ``timeout`` for a report covering ``keys`` in ``group_id`` newer than ``after``."""
        async with asyncio.timeout(timeout):
            while (fields := self.since(group_id, keys, after)) is None:
                await self._changed.wait()
        return fields

    def mark_fresh(self, group_id: int, *, after: int) -> None:
        """Mark records of ``group_id`` reported after ``after`` as fresh (query replies only)."""
        now = time.monotonic()
        for rid, obs in self._latest.items():
            if rid[0] == group_id and obs.seq > after:
                self._fresh_at[rid] = now

    def is_fresh(self, rid: RecordId, cooldown: float) -> bool:
        """Return True if ``rid`` was confirmed by a query within ``cooldown`` seconds."""
        return time.monotonic() - self._fresh_at.get(rid, float("-inf")) < cooldown

    def invalidate(self, rid: RecordId) -> None:
        """Forget freshness of ``rid`` after an indeterminate write."""
        self._fresh_at.pop(rid, None)


class VerifiedCommandClusterMixin(CustomCluster):
    """Reusable mixin for clusters with command-backed ("virtual") attributes.

    Some devices expose settings through manufacturer-specific commands and
    reports instead of ZCL attributes, packing several fields into one wire
    *record* (``key``) inside a command *group* (``group_id``). This mixin maps
    those records onto cluster attributes; standard attributes go to ``super()``.

    Layers:
    - **Codec** (subclass): ``_record_for``, ``_fields_of``, ``_decode``,
      ``_encode_query``, ``_encode_write``, ``_send``. Pure protocol, no state.
    - **Mirror**: every device report goes through ``report_received()`` or a
      TSN-matched reply into ``_Mirror.observe()``, the only writer of virtual
      attributes in the cache. Freshness is per record, granted only by query
      replies and revoked on any indeterminate write.
    - **Exchange**: ``_exchange()`` sends one frame and returns the newest
      report of the wanted record observed *after* the frame was sent. A
      TSN-matched reply is authoritative. If ``REQUIRE_TSN_REPLY`` is False
      (default), asynchronous reports also count, which is correct for devices
      whose reports describe committed state (not mere echoes of the command).
    - **Writes**: each write runs to completion under one lock (FIFO, no
      coalescing): query the record, optionally refuse on companion drift,
      skip if unchanged, write the merged record, read back, compare.

    Invariants:
    1. Only the Mirror writes virtual attributes to the cache, and it only
       ever writes the newest device report (no stashed or replayed values).
       After a failed write it re-emits that report so UIs drop the rejected
       value.
    2. A record is fresh only after a query reply. A record being written is
       stale from the moment the write is requested until a read-back
       confirms it, and stays stale if the outcome is indeterminate.
    3. A write is confirmed only by a report observed after its frame was sent.
    4. No state outlives the call that created it, except the Mirror itself;
       cancellation therefore can't leave inconsistent state behind.
    """

    REFRESH_COOLDOWN: float = 30.0  # seconds a query reply keeps a record fresh
    REPORT_TIMEOUT: float = 5.0  # seconds to wait for a report after a command
    VERIFY_WITH_READBACK: bool = True  # always query again after a write
    REQUIRE_TSN_REPLY: bool = False  # only accept TSN-matched replies as evidence

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the exchange lock and the device-state mirror."""
        super().__init__(*args, **kwargs)
        self._lock = asyncio.Lock()
        self._mirror = _Mirror(self._publish)

    # --- Codec: implemented by the subclass ---------------------------------

    def _record_for(self, attr_def: ZCLAttributeDef) -> RecordId | None:
        """Return the record carrying ``attr_def``, or None for standard attributes."""
        raise NotImplementedError  # pragma: no cover

    def _fields_of(self, rid: RecordId) -> tuple[int, ...]:
        """Return the attribute IDs that travel together in record ``rid``."""
        raise NotImplementedError  # pragma: no cover

    def _decode(self, group_id: int, data: bytes) -> dict[RecordId, dict[int, Any]]:
        """Decode a report payload for ``group_id`` into ``{rid: {attr_id: value}}``."""
        raise NotImplementedError  # pragma: no cover

    def _encode_query(self, group_id: int) -> bytes:
        """Return the payload that asks the device to report ``group_id``."""
        return b""

    def _encode_write(self, rid: RecordId, fields: dict[int, Any]) -> bytes:
        """Encode a complete record (all ``_fields_of(rid)``) into a write payload."""
        raise NotImplementedError  # pragma: no cover

    async def _send(self, group_id: int, payload: bytes) -> bytes | None:
        """Send ``payload`` for ``group_id``; return a TSN-matched report payload, if any."""
        raise NotImplementedError  # pragma: no cover

    # --- Policy hooks ---------------------------------------------------------

    def _bounds_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Return optional inclusive ``(min, max)`` bounds for integer attributes."""
        return None  # pragma: no cover

    def _validate_value(self, attr_def: ZCLAttributeDef, value: Any) -> Any:
        """Validate and normalize ``value``; raise ``ValueError`` if invalid."""
        if attr_def.type is t.Bool:
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            raise ValueError(f"{value!r} is not a valid boolean for {attr_def.name}")

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (isinstance(value, float) and not value.is_integer())
        ):
            raise ValueError(f"{value!r} is not an integer for {attr_def.name}")
        int_value = int(value)
        bounds = self._bounds_for(attr_def)
        if bounds is not None and not bounds[0] <= int_value <= bounds[1]:
            raise ValueError(f"{int_value} is outside {bounds[0]}..{bounds[1]}")
        return int_value

    def _guards_companions(self, rid: RecordId, desired: dict[int, Any]) -> bool:
        """Return True to refuse writing ``desired`` if an unwritten field drifted.

        Drift is checked against the attribute cache at lock entry (not when
        the caller originally read the UI), so it only catches unreported
        hardware changes. Defaults to False.
        """
        return False  # pragma: no cover

    # --- Mirror -----------------------------------------------------------------

    def _publish(self, attr_id: int, value: Any, force: bool) -> None:
        """Update the attribute cache; emit an event if the value changed or ``force``."""
        if force or self.get(attr_id) != value:
            self._update_attribute(attr_id, value)

    def _republish_record(self, rid: RecordId) -> None:
        """Re-emit ``rid`` from the mirror, falling back to the attribute cache if cold."""
        if not self._mirror.republish(rid):
            for attr_id in self._fields_of(rid):
                if (value := self.get(attr_id)) is not None:
                    self._publish(attr_id, value, True)

    def report_received(self, group_id: int, data: bytes) -> None:
        """Feed an asynchronous device report into the mirror."""
        self._mirror.observe(self._decode(group_id, data))

    # --- Exchange ---------------------------------------------------------------

    async def _exchange(
        self,
        group_id: int,
        payload: bytes,
        keys: Collection[int],
        *,
        mark_fresh: bool = False,
    ) -> tuple[dict[int, Any], bool]:
        """Send one frame; return ``(fields, confirmed)`` observed after sending.

        ``confirmed`` is True for a TSN-matched reply or an awaited report after
        a successful send, and False when falling back to an async report after
        a transport error. Caller must hold ``self._lock``. Raises the transport
        error, ``_CommandRejectedError``, or ``TimeoutError`` if no qualifying
        report arrives.
        """
        mark = self._mirror.seq
        try:
            reply = await self._send(group_id, payload)
        except _CommandRejectedError:
            raise
        except Exception:
            if not self.REQUIRE_TSN_REPLY:
                fields = self._mirror.since(group_id, keys, mark)
                if fields is not None:
                    return fields, False
            raise

        if reply is not None:
            records = self._decode(group_id, reply)
            self._mirror.observe(records)
            fields = _select(records, group_id, keys)
            if fields is None:
                raise TimeoutError(
                    f"TSN reply for group 0x{group_id:02X} omitted requested record"
                )
        elif self.REQUIRE_TSN_REPLY:
            raise TimeoutError(f"no TSN-matched report for group 0x{group_id:02X}")
        else:
            fields = await self._mirror.wait_for(
                group_id, keys, after=mark, timeout=self.REPORT_TIMEOUT
            )

        if mark_fresh:
            self._mirror.mark_fresh(group_id, after=mark)
        return fields, True

    async def _query(
        self,
        group_id: int,
        keys: Collection[int],
        *,
        fresh: bool = True,
    ) -> tuple[dict[int, Any], bool]:
        """Query ``group_id``; if ``fresh``, mark every record in the reply fresh.

        Caller holds the lock.
        """
        return await self._exchange(
            group_id, self._encode_query(group_id), keys, mark_fresh=fresh
        )

    # --- Reads ------------------------------------------------------------------

    async def _refresh(self, rids: set[RecordId]) -> set[int]:
        """Query each group that still has a stale record in ``rids``, returning failed groups."""
        failed_groups: set[int] = set()
        async with self._lock:
            stale_by_group: dict[int, set[int]] = {}
            for group_id, key in rids:
                if not self._mirror.is_fresh((group_id, key), self.REFRESH_COOLDOWN):
                    stale_by_group.setdefault(group_id, set()).add(key)
            for group_id, keys in stale_by_group.items():
                try:
                    await self._query(group_id, keys)
                except Exception as exc:  # noqa: BLE001
                    failed_groups.add(group_id)
                    _LOGGER.warning(
                        "%s: reading group 0x%02X failed: %r",
                        type(self).__name__,
                        group_id,
                        exc,
                    )
        return failed_groups

    async def read_attributes(
        self,
        attributes: list[int | str | foundation.ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> Any:
        """Read attributes, querying stale virtual records and delegating others.

        Virtual attributes are served from the cache after querying records not
        confirmed within ``REFRESH_COOLDOWN`` (intentional cooldown to avoid
        redundant group queries during init; skipped with ``only_cache``, or
        with ``allow_cache`` when every requested value is cached). When a
        query fails with ``allow_cache=False``, or a requested virtual
        attribute has never been reported (and ``only_cache=False``), it is
        reported in ``failure`` with ``Status.FAILURE``. Unknown attributes
        raise ``KeyError`` before any I/O; standard attributes are forwarded
        to ``super()``.
        """
        virtual: list[
            tuple[int | str | ZCLAttributeDef, ZCLAttributeDef, RecordId]
        ] = []
        remote: list[int | str | ZCLAttributeDef] = []
        for attribute in attributes:
            attr_def = self.find_attribute(attribute, manufacturer_code=manufacturer)
            rid = self._record_for(attr_def)
            if rid is None:
                remote.append(attribute)
            else:
                virtual.append((attribute, attr_def, rid))

        failed_groups: set[int] = set()
        if virtual and not only_cache:
            stale_records = {
                rid
                for _, attr_def, rid in virtual
                if (not allow_cache or self.get(attr_def.id) is None)
                and not self._mirror.is_fresh(rid, self.REFRESH_COOLDOWN)
            }
            if stale_records:
                failed_groups = await self._refresh(stale_records)

        success: dict[Any, Any] = {}
        failure: dict[Any, Any] = {}
        for attribute, attr_def, rid in virtual:
            if rid[0] in failed_groups and not allow_cache:
                failure[attribute] = foundation.Status.FAILURE
            elif (value := self.get(attr_def.id)) is not None:
                success[attribute] = value
            elif not only_cache:
                failure[attribute] = foundation.Status.FAILURE

        if remote:
            remote_success, remote_failure = await super().read_attributes(
                remote,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
            success.update(remote_success)
            failure.update(remote_failure)
        return success, failure

    # --- Writes -----------------------------------------------------------------

    async def _write_record(self, rid: RecordId, desired: dict[int, Any]) -> None:
        """Write ``desired`` fields of record ``rid`` and confirm them on the device.

        Raises ``ValueError`` if the record is incomplete, a guarded companion
        drifted, or the device reports different values afterwards; raises the
        transport error or ``TimeoutError`` if the device can't be reached.
        """
        group_id, key = rid
        field_ids = self._fields_of(rid)
        # A record being written is stale until a read-back confirms it, so
        # concurrent reads wait for the write instead of serving the old value.
        self._mirror.invalidate(rid)
        async with self._lock:
            # Re-invalidate after acquiring the lock in case an earlier queued
            # write or refresh marked rid fresh while we waited.
            self._mirror.invalidate(rid)
            displayed = {attr_id: self.get(attr_id) for attr_id in field_ids}

            mark = self._mirror.seq
            before, before_confirmed = await self._query(group_id, {key}, fresh=False)
            if any(attr_id not in before for attr_id in field_ids):
                raise ValueError(f"device report for record {rid} is incomplete")

            if self._guards_companions(rid, desired):
                for attr_id in field_ids:
                    shown = displayed[attr_id]
                    if (
                        attr_id not in desired
                        and shown is not None
                        and before[attr_id] != shown
                    ):
                        raise ValueError(
                            f"attr 0x{attr_id:04X} changed on the device "
                            f"(shown {shown!r}, device {before[attr_id]!r})"
                        )

            current = {attr_id: before[attr_id] for attr_id in field_ids}
            target = {**current, **desired}
            if before_confirmed and target == current:
                self._mirror.mark_fresh(group_id, after=mark)
                return

            payload = self._encode_write(rid, target)
            try:
                after, after_confirmed = await self._exchange(group_id, payload, {key})
            except _CommandRejectedError:
                raise
            except Exception:  # noqa: BLE001
                after, after_confirmed = {}, False
                need_readback = True
            else:
                need_readback = self.VERIFY_WITH_READBACK

            if need_readback:
                try:
                    rb_after, rb_confirmed = await self._query(group_id, {key})
                except Exception:
                    # No post-write answer from the device: stop trusting the cache.
                    self._mirror.invalidate(rid)
                    raise
                if not rb_confirmed and after_confirmed and rb_after != after:
                    self._mirror.invalidate(rid)
                    raise TimeoutError(
                        f"read-back for group 0x{group_id:02X} unconfirmed"
                    )
                after = rb_after

            if any(attr_id not in after for attr_id in field_ids):
                self._mirror.invalidate(rid)
                raise ValueError(f"post-write report for record {rid} is incomplete")

            mismatched = {a: after[a] for a in field_ids if after[a] != target[a]}
            if mismatched:
                raise ValueError(f"device reports {mismatched!r}, expected {target!r}")

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Write attributes; virtual fields of one record are written as one frame.

        Each virtual record write is validated, verified, and reported as
        ``SUCCESS`` or ``FAILURE`` per attribute. Standard attributes are
        forwarded to ``super()``.
        """
        records: list[foundation.WriteAttributesStatusRecord] = []
        remote: dict[str | int | foundation.ZCLAttributeDef, Any] = {}
        by_record: dict[RecordId, list[tuple[ZCLAttributeDef, Any]]] = {}

        for attribute, value in attributes.items():
            attr_def = self.find_attribute(attribute, manufacturer_code=manufacturer)
            rid = self._record_for(attr_def)
            if rid is None:
                remote[attribute] = value
            else:
                by_record.setdefault(rid, []).append((attr_def, value))

        for rid, items in by_record.items():
            status = foundation.Status.SUCCESS
            try:
                desired = {d.id: self._validate_value(d, v) for d, v in items}
                await self._write_record(rid, desired)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning(
                    "%s: writing %s failed: %r",
                    type(self).__name__,
                    ", ".join(f"{d.name}={v!r}" for d, v in items),
                    exc,
                )
                status = foundation.Status.FAILURE
                if isinstance(exc, (ValueError, _CommandRejectedError)):
                    # Re-emit confirmed state so UIs drop the rejected value.
                    self._republish_record(rid)
            records.extend(
                foundation.WriteAttributesStatusRecord(status, d.id) for d, _ in items
            )

        if remote:
            remote_res = await super().write_attributes(
                remote, manufacturer=manufacturer, **kwargs
            )
            if remote_res:
                records.extend(remote_res[0])

        return [records]


class _WireSetting(NamedTuple):
    """Explicit wire-protocol and range definition for one protection setting."""

    command_id: int
    setting_id: int
    enabled_attr: ZCLAttributeDef
    threshold_attr: ZCLAttributeDef
    min_value: int
    max_value: int


def encode_record(setting_id: int, enabled: bool, threshold: int) -> bytes:
    """Build the 4-byte record that writes one setting."""
    return bytes([setting_id, enabled]) + threshold.to_bytes(2, "big")


def decode_records(data: bytes) -> Iterator[tuple[int, bool, int]]:
    """Yield (setting_id, enabled, threshold) for each 4-byte record in a report."""
    if len(data) % 4 != 0:
        _LOGGER.debug(
            "Tongou breaker report has %d trailing byte(s): %s",
            len(data) % 4,
            data.hex(),
        )
    for offset in range(0, len(data) - 3, 4):
        setting_id, enabled = data[offset], data[offset + 1]
        threshold = int.from_bytes(data[offset + 2 : offset + 4], "big")
        yield setting_id, bool(enabled), threshold


class TongouProtectionCluster(
    VerifiedCommandClusterMixin, TuyaZBExternalSwitchTypeCluster
):
    """Cluster 0xE001: external switch type plus command-backed protection settings.

    Protection attribute values are populated strictly from the breaker's own reports,
    never optimistically from writes, so entities reflect confirmed hardware state.
    """

    class AttributeDefs(TuyaZBExternalSwitchTypeCluster.AttributeDefs):
        """Stock external switch type plus one threshold and enabled flag per setting."""

        over_current_threshold: Final = ZCLAttributeDef(id=0x0001, type=t.uint16_t)
        over_current_enabled: Final = ZCLAttributeDef(id=0x0002, type=t.Bool)
        over_voltage_threshold: Final = ZCLAttributeDef(id=0x0003, type=t.uint16_t)
        over_voltage_enabled: Final = ZCLAttributeDef(id=0x0004, type=t.Bool)
        under_voltage_threshold: Final = ZCLAttributeDef(id=0x0005, type=t.uint16_t)
        under_voltage_enabled: Final = ZCLAttributeDef(id=0x0006, type=t.Bool)
        temperature_threshold: Final = ZCLAttributeDef(id=0x0007, type=t.uint16_t)
        temperature_enabled: Final = ZCLAttributeDef(id=0x0008, type=t.Bool)
        power_threshold: Final = ZCLAttributeDef(id=0x0009, type=t.uint16_t)
        power_enabled: Final = ZCLAttributeDef(id=0x000A, type=t.Bool)

    class ServerCommandDefs(BaseCommandDefs):
        """Commands to the breaker: one record to write, empty payload to query."""

        temp_power_settings: Final = ZCLCommandDef(id=0xE6, schema=RAW_PAYLOAD)
        current_voltage_settings: Final = ZCLCommandDef(id=0xE7, schema=RAW_PAYLOAD)

    class ClientCommandDefs(BaseCommandDefs):
        """Reports from the breaker: every record of the group."""

        temp_power_settings_report: Final = ZCLCommandDef(id=0xE6, schema=RAW_PAYLOAD)
        current_voltage_settings_report: Final = ZCLCommandDef(
            id=0xE7, schema=RAW_PAYLOAD
        )

    # Hardware-enforced limits vary by manufacturer/firmware (verified live):
    #   _TZ3000_zrm3oxsh (EARU):   OC 0..82 A, OV 220..265 V, UV 76..240 V,
    #                              Temp 0..>=200 C, Power 1..26 kW
    #   _TZ3000_cayepv1a (Tongou): OC 0..82 A, OV 90..265 V,  UV 40..240 V,
    #                              Temp 0..>=200 C, Power 1..22 kW
    # Use the union across models (with practical safety floors for OC/Temp) so
    # 120 V and 240 V models are both supported; verified read-back rejects any
    # value outside a specific device's narrower firmware range.
    OVER_CURRENT: Final = _WireSetting(
        command_id=ServerCommandDefs.current_voltage_settings.id,
        setting_id=1,
        enabled_attr=AttributeDefs.over_current_enabled,
        threshold_attr=AttributeDefs.over_current_threshold,
        min_value=1,
        max_value=82,
    )
    OVER_VOLTAGE: Final = _WireSetting(
        command_id=ServerCommandDefs.current_voltage_settings.id,
        setting_id=3,
        enabled_attr=AttributeDefs.over_voltage_enabled,
        threshold_attr=AttributeDefs.over_voltage_threshold,
        min_value=90,
        max_value=265,
    )
    UNDER_VOLTAGE: Final = _WireSetting(
        command_id=ServerCommandDefs.current_voltage_settings.id,
        setting_id=4,
        enabled_attr=AttributeDefs.under_voltage_enabled,
        threshold_attr=AttributeDefs.under_voltage_threshold,
        min_value=40,
        max_value=240,
    )
    TEMPERATURE: Final = _WireSetting(
        command_id=ServerCommandDefs.temp_power_settings.id,
        setting_id=5,
        enabled_attr=AttributeDefs.temperature_enabled,
        threshold_attr=AttributeDefs.temperature_threshold,
        min_value=40,
        max_value=100,
    )
    POWER: Final = _WireSetting(
        command_id=ServerCommandDefs.temp_power_settings.id,
        setting_id=7,
        enabled_attr=AttributeDefs.power_enabled,
        threshold_attr=AttributeDefs.power_threshold,
        min_value=1,
        max_value=26,
    )

    _SETTINGS: Final = (OVER_CURRENT, OVER_VOLTAGE, UNDER_VOLTAGE, TEMPERATURE, POWER)
    _BY_SETTING_ID: Final = {setting.setting_id: setting for setting in _SETTINGS}
    _BY_ATTR_ID: Final = {
        attr.id: setting
        for setting in _SETTINGS
        for attr in (setting.enabled_attr, setting.threshold_attr)
    }

    def _record_for(self, attr_def: ZCLAttributeDef) -> RecordId | None:
        """Return ``(command_id, setting_id)`` for protection attributes, else None."""
        setting = self._BY_ATTR_ID.get(attr_def.id)
        if setting is None:
            return None
        return setting.command_id, setting.setting_id

    def _fields_of(self, rid: RecordId) -> tuple[int, ...]:
        """Return the enabled flag and threshold attribute IDs of a setting."""
        setting = self._BY_SETTING_ID[rid[1]]
        return (setting.enabled_attr.id, setting.threshold_attr.id)

    def _decode(self, group_id: int, data: bytes) -> dict[RecordId, dict[int, Any]]:
        """Decode a settings report, ignoring records from other command groups."""
        records: dict[RecordId, dict[int, Any]] = {}
        for setting_id, enabled, threshold in decode_records(data):
            setting = self._BY_SETTING_ID.get(setting_id)
            _LOGGER.debug(
                "Tongou breaker report: cmd=0x%02X setting_id=%s (%s) "
                "enabled=%s threshold=%s",
                group_id,
                setting_id,
                setting.enabled_attr.name if setting else "unknown",
                enabled,
                threshold,
            )
            if setting is None or setting.command_id != group_id:
                continue
            records[(group_id, setting_id)] = {
                setting.enabled_attr.id: enabled,
                setting.threshold_attr.id: threshold,
            }
        return records

    def _encode_write(self, rid: RecordId, fields: dict[int, Any]) -> bytes:
        """Encode a setting's enabled flag and threshold into a 4-byte record."""
        setting = self._BY_SETTING_ID[rid[1]]
        return encode_record(
            setting.setting_id,
            bool(fields[setting.enabled_attr.id]),
            int(fields[setting.threshold_attr.id]),
        )

    async def _send(self, group_id: int, payload: bytes) -> bytes | None:
        """Send a settings command; return the TSN-matched settings report, if any."""
        reply = await self.command(group_id, payload)
        if isinstance(reply, self.client_commands[group_id].schema):
            return bytes(reply.data)
        if (
            isinstance(reply, foundation.DefaultResponse)
            and reply.status != foundation.Status.SUCCESS
        ):
            raise _CommandRejectedError(
                f"command 0x{group_id:02X} rejected with status {reply.status!r}"
            )
        return None

    def _bounds_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Return (min_value, max_value) for threshold attributes."""
        setting = self._BY_ATTR_ID[attr_def.id]
        return (setting.min_value, setting.max_value)

    def _guards_companions(self, rid: RecordId, desired: dict[int, Any]) -> bool:
        """Refuse enabling a protection whose threshold changed on the device."""
        setting = self._BY_SETTING_ID[rid[1]]
        return desired.get(setting.enabled_attr.id) is True

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: Any,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Feed incoming settings reports into the mirror."""
        if hdr.command_id in (
            self.ClientCommandDefs.temp_power_settings_report.id,
            self.ClientCommandDefs.current_voltage_settings_report.id,
        ):
            self.report_received(hdr.command_id, bytes(args.data))
        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)


base_breaker = (
    TuyaQuirkBuilder()
    .tuya_enchantment()
    .replaces(TuyaZBOnOffAttributeCluster)
    .replaces(TuyaZBMeteringCluster)
    .replaces(TuyaZBElectricalMeasurement)
    .replaces(TuyaZBE000Cluster)
    .replaces(TongouProtectionCluster)
    .exposes_feature(TUYA_PLUG_ONOFF)
    .number(
        attribute_name=TongouProtectionCluster.OVER_CURRENT.threshold_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        min_value=TongouProtectionCluster.OVER_CURRENT.min_value,
        max_value=TongouProtectionCluster.OVER_CURRENT.max_value,
        step=1,
        unit=UnitOfElectricCurrent.AMPERE,
        mode="slider",
        device_class=NumberDeviceClass.CURRENT,
        translation_key="over_current_threshold",
        fallback_name="Over-current threshold",
    )
    .switch(
        attribute_name=TongouProtectionCluster.OVER_CURRENT.enabled_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        translation_key="over_current_breaker",
        fallback_name="Over-current breaker",
    )
    .number(
        attribute_name=TongouProtectionCluster.OVER_VOLTAGE.threshold_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        min_value=TongouProtectionCluster.OVER_VOLTAGE.min_value,
        max_value=TongouProtectionCluster.OVER_VOLTAGE.max_value,
        step=1,
        unit=UnitOfElectricPotential.VOLT,
        mode="slider",
        device_class=NumberDeviceClass.VOLTAGE,
        translation_key="over_voltage_threshold",
        fallback_name="Over-voltage threshold",
    )
    .switch(
        attribute_name=TongouProtectionCluster.OVER_VOLTAGE.enabled_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        translation_key="over_voltage_breaker",
        fallback_name="Over-voltage breaker",
    )
    .number(
        attribute_name=TongouProtectionCluster.UNDER_VOLTAGE.threshold_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        min_value=TongouProtectionCluster.UNDER_VOLTAGE.min_value,
        max_value=TongouProtectionCluster.UNDER_VOLTAGE.max_value,
        step=1,
        unit=UnitOfElectricPotential.VOLT,
        mode="slider",
        device_class=NumberDeviceClass.VOLTAGE,
        translation_key="under_voltage_threshold",
        fallback_name="Under-voltage threshold",
    )
    .switch(
        attribute_name=TongouProtectionCluster.UNDER_VOLTAGE.enabled_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        translation_key="under_voltage_breaker",
        fallback_name="Under-voltage breaker",
    )
    .number(
        attribute_name=TongouProtectionCluster.POWER.threshold_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        min_value=TongouProtectionCluster.POWER.min_value,
        max_value=TongouProtectionCluster.POWER.max_value,
        step=1,
        unit=UnitOfPower.KILO_WATT,
        mode="slider",
        device_class=NumberDeviceClass.POWER,
        translation_key="power_threshold",
        fallback_name="Power threshold",
    )
    .switch(
        attribute_name=TongouProtectionCluster.POWER.enabled_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        translation_key="power_breaker",
        fallback_name="Power breaker",
    )
)

# Variants without temperature sensing (no 0x0402 cluster)
(
    base_breaker.clone()
    .applies_to("_TZ3000_303avxxt", "TS011F")
    .applies_to("_TZ3000_ibefeicf", "TS011F")
    .applies_to("_TZ3000_h22yyzcz", "TS011F")
    .add_to_registry()
)

# Breakers with full protection settings including temperature
(
    base_breaker.clone()
    .number(
        attribute_name=TongouProtectionCluster.TEMPERATURE.threshold_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        min_value=TongouProtectionCluster.TEMPERATURE.min_value,
        max_value=TongouProtectionCluster.TEMPERATURE.max_value,
        step=1,
        unit=UnitOfTemperature.CELSIUS,
        mode="slider",
        device_class=NumberDeviceClass.TEMPERATURE,
        translation_key="temperature_threshold",
        fallback_name="Temperature threshold",
    )
    .switch(
        attribute_name=TongouProtectionCluster.TEMPERATURE.enabled_attr.name,
        cluster_id=TongouProtectionCluster.cluster_id,
        translation_key="temperature_breaker",
        fallback_name="Temperature breaker",
    )
    .applies_to("_TZ3000_cayepv1a", "TS011F")
    .applies_to("_TZ3000_lepzuhto", "TS011F")
    .applies_to("_TZ3000_zrm3oxsh", "TS011F")
    .applies_to("_TZ3000_qystbcjg", "TS011F")
    .applies_to("_TZ3000_zjchz7pd", "TS011F")
    .applies_to("_TZ3000_zv6x8bt2", "TS011F")
    .add_to_registry()
)
