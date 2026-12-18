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
  0xE6 = temperature, power (temperature_power_settings)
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
  with a different TSN (routed through ``handle_cluster_request``).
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

    sequence: int
    fields: dict[int, Any]


def _merge_record_fields(
    records: Mapping[RecordId, Mapping[int, Any]],
    group_id: int,
    keys: Collection[int],
) -> dict[int, Any] | None:
    """Return merged fields for ``keys`` in ``group_id``, or None if any key is missing."""
    if not all((group_id, key) in records for key in keys):
        return None
    return {
        attr_id: value
        for key in keys
        for attr_id, value in records[(group_id, key)].items()
    }


class _Mirror:
    """Ordered history of device-reported record fields and per-record freshness.

    Each non-empty call to :meth:`observe` advances ``sequence``, records the
    reported fields per ``RecordId``, clears freshness for any record whose
    fields changed, publishes fields via ``publish``, and wakes waiters.
    Freshness is tracked per record and only granted by :meth:`mark_fresh`.
    """

    def __init__(self, publish: Callable[[int, Any, bool], None]) -> None:
        """Initialize the mirror.

        Args:
            publish: Callback ``publish(attr_id, value, force)`` invoked for
                each reported field. When ``force`` is True, listeners should
                be notified even if the value is unchanged.

        """
        self.sequence = 0
        self._publish = publish
        self._observations: dict[RecordId, _Observation] = {}
        self._fresh_at: dict[RecordId, float] = {}
        self._changed = asyncio.Event()

    def observe(self, records: Mapping[RecordId, Mapping[int, Any]]) -> None:
        """Record a decoded device report and notify waiters.

        Args:
            records: Mapping of ``RecordId`` to ``{attr_id: value}`` fields.
                An empty mapping is a no-op (does not increment ``sequence`` or
                wake waiters).

        Side effects:
            Increments ``sequence``, invalidates freshness for any record whose
            fields changed, calls ``publish(attr_id, value, False)`` for each
            field, and wakes all current :meth:`wait_for` callers.

        """
        if not records:
            return
        self.sequence += 1
        for record_id, fields in records.items():
            previous = self._observations.get(record_id)
            if previous is not None and previous.fields != fields:
                self._fresh_at.pop(record_id, None)
            self._observations[record_id] = _Observation(self.sequence, dict(fields))
            for attr_id, value in fields.items():
                self._publish(attr_id, value, False)
        self._changed.set()
        self._changed = asyncio.Event()

    def republish(self, record_id: RecordId) -> bool:
        """Re-emit the latest observed fields of ``record_id`` with ``force=True``.

        Returns:
            True if ``record_id`` has been observed by this mirror, else False.

        """
        if (observation := self._observations.get(record_id)) is not None:
            for attr_id, value in observation.fields.items():
                self._publish(attr_id, value, True)
            return True
        return False

    def fields_since(
        self, group_id: int, keys: Collection[int], after: int
    ) -> dict[int, Any] | None:
        """Return merged fields for ``keys`` in ``group_id`` observed strictly after ``after``.

        Args:
            group_id: Command group identifier.
            keys: Record keys required to satisfy the lookup.
            after: Exclusive ``sequence`` number lower bound.

        Returns:
            Merged ``{attr_id: value}`` dict if every key in ``keys`` was
            observed after ``after``, otherwise ``None``.

        """
        newer = {
            record_id: observation.fields
            for record_id, observation in self._observations.items()
            if record_id[0] == group_id and observation.sequence > after
        }
        return _merge_record_fields(newer, group_id, keys)

    async def wait_for(
        self,
        group_id: int,
        keys: Collection[int],
        *,
        after: int,
        timeout: float,
    ) -> dict[int, Any]:
        """Wait for a report covering all ``keys`` in ``group_id`` newer than ``after``.

        Args:
            group_id: Command group identifier.
            keys: Record keys required to complete the wait.
            after: Exclusive ``sequence`` number lower bound.
            timeout: Maximum time in seconds to wait.

        Returns:
            Merged ``{attr_id: value}`` dict for the requested keys.

        Raises:
            TimeoutError: If no qualifying report arrives within ``timeout``.

        """
        async with asyncio.timeout(timeout):
            while (fields := self.fields_since(group_id, keys, after)) is None:
                await self._changed.wait()
        return fields

    def mark_fresh(self, group_id: int, *, after: int) -> None:
        """Mark records in ``group_id`` observed strictly after ``after`` as fresh.

        Args:
            group_id: Command group identifier; other groups are unaffected.
            after: Exclusive ``sequence`` number lower bound.

        """
        now = time.monotonic()
        for record_id, observation in self._observations.items():
            if record_id[0] == group_id and observation.sequence > after:
                self._fresh_at[record_id] = now

    def is_fresh(self, record_id: RecordId, cooldown: float) -> bool:
        """Return True if ``record_id`` was marked fresh less than ``cooldown`` seconds ago."""
        return (
            time.monotonic() - self._fresh_at.get(record_id, float("-inf")) < cooldown
        )

    def invalidate(self, record_id: RecordId) -> None:
        """Clear freshness for ``record_id`` (no-op if it is not currently fresh)."""
        self._fresh_at.pop(record_id, None)


class VerifiedCommandClusterMixin(CustomCluster):
    """Mixin for clusters exposing command-backed ("virtual") attributes.

    Devices covered by this mixin report multi-field wire *records* (identified
    by ``key``) inside command *groups* (identified by ``group_id``) rather than
    standard ZCL attributes. Subclasses supply the protocol codec hooks
    (``_record_for``, ``_fields_for``, ``_decode``, ``_encode_write``,
    ``_send``, and optionally ``_encode_query``) plus optional policy hooks
    (``_bounds_for``, ``_require_unchanged_companions``). Standard attributes
    are forwarded to ``super()``.

    Class attributes:
        REFRESH_COOLDOWN: Seconds a confirmed reply keeps a record fresh for
            cached reads (default ``30.0``).
        REPORT_TIMEOUT: Seconds to wait for an asynchronous report after
            sending a command (default ``5.0``).

    Guarantees:
    - Virtual attribute cache updates come strictly from device reports
      (never optimistically from write requests).
    - Reads and writes are serialized per cluster in FIFO order without
      coalescing.
    - Writes are confirmed only by a report observed after the write frame was
      sent; rejected writes re-emit the last confirmed value so listeners drop
      the rejected value.
    - A record being written is treated as stale until confirmed, and remains
      stale if the outcome is mismatched or indeterminate.
    """

    REFRESH_COOLDOWN: float = 30.0
    REPORT_TIMEOUT: float = 5.0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the exchange lock and the device-state mirror."""
        super().__init__(*args, **kwargs)
        self._lock = asyncio.Lock()
        self._mirror = _Mirror(self._publish)

    # --- Codec: implemented by the subclass ---------------------------------

    def _record_for(self, attr_def: ZCLAttributeDef) -> RecordId | None:
        """Return the record carrying ``attr_def``, or None for standard attributes."""
        raise NotImplementedError  # pragma: no cover

    def _fields_for(self, record_id: RecordId) -> tuple[int, ...]:
        """Return the attribute IDs that travel together in ``record_id``."""
        raise NotImplementedError  # pragma: no cover

    def _decode(self, group_id: int, data: bytes) -> dict[RecordId, dict[int, Any]]:
        """Decode a report payload for ``group_id`` into ``{record_id: {attr_id: value}}``."""
        raise NotImplementedError  # pragma: no cover

    def _encode_query(self, group_id: int) -> bytes:
        """Return the payload that asks the device to report ``group_id``."""
        return b""

    def _encode_write(self, record_id: RecordId, fields: dict[int, Any]) -> bytes:
        """Encode a complete record (all ``_fields_for(record_id)``) into a write payload."""
        raise NotImplementedError  # pragma: no cover

    async def _send(self, group_id: int, payload: bytes) -> bytes | None:
        """Send ``payload`` for ``group_id``; return a TSN-matched report payload, if any."""
        raise NotImplementedError  # pragma: no cover

    # --- Policy hooks ---------------------------------------------------------

    def _bounds_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Return optional inclusive ``(min, max)`` bounds for integer attributes."""
        return None  # pragma: no cover

    def _validate_value(self, attr_def: ZCLAttributeDef, value: Any) -> Any:
        """Validate and normalize ``value`` according to ``attr_def``.

        For ``t.Bool`` attributes, accepts ``bool`` or integer ``0``/``1`` and
        returns a ``bool``. For other attributes, accepts finite whole-number
        ``int`` or ``float`` (rejecting ``bool``), enforces optional inclusive
        bounds from ``_bounds_for(attr_def)``, and returns an ``int``.

        Raises:
            ValueError: If ``value`` has the wrong type, is non-finite or
                fractional, or falls outside ``_bounds_for(attr_def)``.

        """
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

    def _require_unchanged_companions(
        self, record_id: RecordId, desired: dict[int, Any]
    ) -> bool:
        """Return True to refuse writing ``desired`` if an unwritten field drifted.

        Drift is checked against the attribute cache as it was before the
        pre-write query, so only unreported hardware changes trigger a refusal.
        Defaults to False.
        """
        return False  # pragma: no cover

    # --- Mirror -----------------------------------------------------------------

    def _publish(self, attr_id: int, value: Any, force: bool) -> None:
        """Update ``attr_id`` in the attribute cache to ``value``.

        When ``force`` is False, emits an update only if ``value`` differs from
        the currently cached value; when True, emits unconditionally.
        """
        if force or self.get(attr_id) != value:
            self._update_attribute(attr_id, value)

    def _republish_record(self, record_id: RecordId) -> None:
        """Re-emit the last known non-``None`` values for ``record_id`` unconditionally."""
        if not self._mirror.republish(record_id):
            for attr_id in self._fields_for(record_id):
                if (value := self.get(attr_id)) is not None:
                    self._publish(attr_id, value, True)

    def report_received(self, group_id: int, data: bytes) -> None:
        """Process an asynchronous raw device report for ``group_id``.

        Args:
            group_id: Command group identifier for the report.
            data: Raw report payload bytes, decoded and filtered via ``_decode``.

        """
        self._mirror.observe(self._decode(group_id, data))

    # --- Exchange ---------------------------------------------------------------

    async def _exchange(
        self,
        group_id: int,
        payload: bytes,
        keys: Collection[int],
        *,
        mark_fresh: bool = False,
    ) -> dict[int, Any]:
        """Send one command frame and return the fields observed after sending.

        Caller must hold ``self._lock``.

        Args:
            group_id: Command group identifier.
            payload: Encoded command payload to transmit.
            keys: Record keys required in the response.
            mark_fresh: If True, mark all records in ``group_id`` observed
                after sending as fresh once the exchange succeeds.

        Returns:
            Merged ``{attr_id: value}`` dict for ``keys``.

        Raises:
            _CommandRejectedError: If the device rejects the command.
            TimeoutError: If a TSN-matched reply omits a requested key or no
                qualifying report arrives within ``REPORT_TIMEOUT``.
            Exception: Any transport error raised by ``_send``.

        """
        start_sequence = self._mirror.sequence
        reply = await self._send(group_id, payload)

        if reply is not None:
            records = self._decode(group_id, reply)
            self._mirror.observe(records)
            fields = _merge_record_fields(records, group_id, keys)
            if fields is None:
                raise TimeoutError(
                    f"TSN reply for group 0x{group_id:02X} omitted requested record"
                )
        else:
            fields = await self._mirror.wait_for(
                group_id, keys, after=start_sequence, timeout=self.REPORT_TIMEOUT
            )

        if mark_fresh:
            self._mirror.mark_fresh(group_id, after=start_sequence)
        return fields

    async def _query(
        self,
        group_id: int,
        keys: Collection[int],
        *,
        fresh: bool = True,
    ) -> dict[int, Any]:
        """Query ``group_id`` and return the merged fields for ``keys``.

        Caller must hold ``self._lock``.

        Args:
            group_id: Command group identifier to query.
            keys: Record keys required in the response.
            fresh: If True, mark all records in ``group_id`` observed after
                sending as fresh on success.

        Returns:
            Merged ``{attr_id: value}`` dict for ``keys``.

        Raises:
            _CommandRejectedError: If the device rejects the query.
            TimeoutError: If the reply omits a requested key or times out.
            Exception: Any transport error raised by ``_send``.

        """
        return await self._exchange(
            group_id, self._encode_query(group_id), keys, mark_fresh=fresh
        )

    # --- Reads ------------------------------------------------------------------

    async def _refresh(self, record_ids: set[RecordId]) -> set[RecordId]:
        """Query groups for any record in ``record_ids`` that is still stale.

        Records confirmed while waiting for the lock are skipped. Errors are
        logged and caught per group rather than raised.

        Args:
            record_ids: Records that need a fresh value from the device.

        Returns:
            The subset of ``record_ids`` whose group query failed.

        """
        failed_record_ids: set[RecordId] = set()
        async with self._lock:
            stale_by_group: dict[int, set[int]] = {}
            for group_id, key in record_ids:
                if not self._mirror.is_fresh((group_id, key), self.REFRESH_COOLDOWN):
                    stale_by_group.setdefault(group_id, set()).add(key)
            for group_id, keys in stale_by_group.items():
                try:
                    await self._query(group_id, keys)
                except Exception as error:  # noqa: BLE001
                    failed_record_ids.update((group_id, key) for key in keys)
                    _LOGGER.warning(
                        "%s: reading group 0x%02X failed: %r",
                        type(self).__name__,
                        group_id,
                        error,
                    )
        return failed_record_ids

    async def read_attributes(
        self,
        attributes: list[int | str | foundation.ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> Any:
        """Read attributes, refreshing stale virtual records and delegating others.

        Args:
            attributes: Attribute IDs, names, or definitions to read.
            allow_cache: If True, serve cached virtual attributes without
                re-querying even if their freshness cooldown expired.
            only_cache: If True, return cached values without sending any
                commands; uncached virtual attributes are omitted from both
                return dicts.
            manufacturer: Optional manufacturer code passed to attribute lookup
                and ``super().read_attributes()``.
            **kwargs: Extra keyword arguments forwarded to
                ``super().read_attributes()`` for standard attributes.

        Returns:
            A ``(success, failure)`` tuple matching zigpy's
            ``Cluster.read_attributes()`` contract. Virtual attributes whose
            refresh fails (with ``allow_cache=False``) or that have never been
            reported (with ``only_cache=False``) map to ``Status.FAILURE`` in
            ``failure``.

        Raises:
            KeyError: If any attribute cannot be resolved (raised before I/O).

        """
        # REFRESH_COOLDOWN avoids redundant group queries during ZHA init.
        virtual: list[
            tuple[int | str | ZCLAttributeDef, ZCLAttributeDef, RecordId]
        ] = []
        remote: list[int | str | ZCLAttributeDef] = []
        for attribute in attributes:
            attr_def = self.find_attribute(attribute, manufacturer_code=manufacturer)
            record_id = self._record_for(attr_def)
            if record_id is None:
                remote.append(attribute)
            else:
                virtual.append((attribute, attr_def, record_id))

        failed_record_ids: set[RecordId] = set()
        if virtual and not only_cache:
            stale_records = {
                record_id
                for _, attr_def, record_id in virtual
                if (not allow_cache or self.get(attr_def.id) is None)
                and not self._mirror.is_fresh(record_id, self.REFRESH_COOLDOWN)
            }
            if stale_records:
                failed_record_ids = await self._refresh(stale_records)

        success: dict[Any, Any] = {}
        failure: dict[Any, Any] = {}
        for attribute, attr_def, record_id in virtual:
            if record_id in failed_record_ids and not allow_cache:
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

    async def _write_record(self, record_id: RecordId, desired: dict[int, Any]) -> None:
        """Write ``desired`` fields of ``record_id`` and verify the resulting report.

        Marks ``record_id`` stale while in flight, fresh on confirmed success
        (including no-op writes), and leaves it stale on mismatch or
        indeterminate failure.

        Args:
            record_id: Target record to write.
            desired: Mapping of ``{attr_id: validated_value}`` to apply.

        Raises:
            ValueError: If the pre-write record is incomplete, a guarded
                companion drifted, or the post-write report disagrees with the
                target values.
            _CommandRejectedError: If the device rejects the pre-write query
                or write command.
            TimeoutError: If no complete post-write report is obtained.
            Exception: Any transport error from the pre-write query.

        """
        group_id, key = record_id
        field_ids = self._fields_for(record_id)
        # A record being written is stale until a post-write report confirms it, so
        # concurrent reads wait for the write instead of serving the old value.
        self._mirror.invalidate(record_id)
        async with self._lock:
            # Re-invalidate after acquiring the lock in case an earlier queued
            # write or refresh marked record_id fresh while we waited.
            self._mirror.invalidate(record_id)
            cached = {attr_id: self.get(attr_id) for attr_id in field_ids}

            start_sequence = self._mirror.sequence
            before = await self._query(group_id, {key}, fresh=False)
            if any(attr_id not in before for attr_id in field_ids):
                raise ValueError(f"device report for record {record_id} is incomplete")

            if self._require_unchanged_companions(record_id, desired):
                for attr_id in field_ids:
                    cached_value = cached[attr_id]
                    if (
                        attr_id not in desired
                        and cached_value is not None
                        and before[attr_id] != cached_value
                    ):
                        raise ValueError(
                            f"attr 0x{attr_id:04X} changed on the device "
                            f"(cached {cached_value!r}, device {before[attr_id]!r})"
                        )

            current = {attr_id: before[attr_id] for attr_id in field_ids}
            target = {**current, **desired}
            if target == current:
                self._mirror.mark_fresh(group_id, after=start_sequence)
                return

            payload = self._encode_write(record_id, target)
            try:
                after = await self._exchange(group_id, payload, {key}, mark_fresh=True)
            except _CommandRejectedError:
                raise
            except Exception:  # noqa: BLE001
                try:
                    after = await self._query(group_id, {key})
                except Exception as error:
                    # No post-write answer from the device: stop trusting the cache.
                    self._mirror.invalidate(record_id)
                    raise TimeoutError(
                        f"read-back for group 0x{group_id:02X} failed"
                    ) from error

            if any(attr_id not in after for attr_id in field_ids):
                self._mirror.invalidate(record_id)
                raise TimeoutError(
                    f"post-write report for record {record_id} is incomplete"
                )

            mismatched = {
                attr_id: after[attr_id]
                for attr_id in field_ids
                if after[attr_id] != target[attr_id]
            }
            if mismatched:
                self._mirror.invalidate(record_id)
                raise ValueError(f"device reports {mismatched!r}, expected {target!r}")

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Write attributes; fields sharing a virtual record are written as one frame.

        Args:
            attributes: Mapping of attribute IDs, names, or definitions to
                values to write.
            manufacturer: Optional manufacturer code passed to attribute lookup
                and ``super().write_attributes()``.
            **kwargs: Extra keyword arguments forwarded to
                ``super().write_attributes()`` for standard attributes.

        Returns:
            A single-element list containing ``WriteAttributesStatusRecord``
            entries matching zigpy's ``Cluster.write_attributes()`` contract,
            with ``Status.SUCCESS`` or ``Status.FAILURE`` per virtual
            attribute.

        Raises:
            KeyError: If any attribute cannot be resolved (raised before I/O).

        """
        status_records: list[foundation.WriteAttributesStatusRecord] = []
        remote: dict[str | int | foundation.ZCLAttributeDef, Any] = {}
        writes_by_record: dict[RecordId, list[tuple[ZCLAttributeDef, Any]]] = {}

        for attribute, value in attributes.items():
            attr_def = self.find_attribute(attribute, manufacturer_code=manufacturer)
            record_id = self._record_for(attr_def)
            if record_id is None:
                remote[attribute] = value
            else:
                writes_by_record.setdefault(record_id, []).append((attr_def, value))

        for record_id, attribute_writes in writes_by_record.items():
            status = foundation.Status.SUCCESS
            try:
                desired = {
                    attr_def.id: self._validate_value(attr_def, value)
                    for attr_def, value in attribute_writes
                }
                await self._write_record(record_id, desired)
            except Exception as error:  # noqa: BLE001
                _LOGGER.warning(
                    "%s: writing %s failed: %r",
                    type(self).__name__,
                    ", ".join(
                        f"{attr_def.name}={value!r}"
                        for attr_def, value in attribute_writes
                    ),
                    error,
                )
                status = foundation.Status.FAILURE
                if isinstance(error, (ValueError, _CommandRejectedError)):
                    # Re-emit confirmed state so listeners drop the rejected value.
                    self._republish_record(record_id)
            status_records.extend(
                foundation.WriteAttributesStatusRecord(status, attr_def.id)
                for attr_def, _ in attribute_writes
            )

        if remote:
            remote_response = await super().write_attributes(
                remote, manufacturer=manufacturer, **kwargs
            )
            if remote_response:
                status_records.extend(remote_response[0])

        return [status_records]


class _WireSetting(NamedTuple):
    """Explicit wire-protocol and range definition for one protection setting."""

    command_id: int
    setting_id: int
    enabled_attr: ZCLAttributeDef
    threshold_attr: ZCLAttributeDef
    min_value: int
    max_value: int


def encode_record(setting_id: int, enabled: bool, threshold: int) -> bytes:
    """Encode one protection setting as a 4-byte wire record.

    Args:
        setting_id: Wire setting identifier (0..255).
        enabled: Whether the protection is enabled.
        threshold: Unsigned 16-bit big-endian threshold value (0..65535).

    Returns:
        A 4-byte payload ``[setting_id, enabled, threshold_hi, threshold_lo]``.

    """
    return bytes([setting_id, enabled]) + threshold.to_bytes(2, "big")


def decode_records(data: bytes) -> Iterator[tuple[int, bool, int]]:
    """Decode consecutive 4-byte protection records from ``data``.

    Args:
        data: Raw report payload bytes. Any trailing bytes shorter than one
            4-byte record are ignored (and logged at debug level).

    Yields:
        ``(setting_id, enabled, threshold)`` tuples for each complete record.

    """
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

        temperature_power_settings: Final = ZCLCommandDef(id=0xE6, schema=RAW_PAYLOAD)
        current_voltage_settings: Final = ZCLCommandDef(id=0xE7, schema=RAW_PAYLOAD)

    class ClientCommandDefs(BaseCommandDefs):
        """Reports from the breaker: every record of the group."""

        temperature_power_settings_report: Final = ZCLCommandDef(
            id=0xE6, schema=RAW_PAYLOAD
        )
        current_voltage_settings_report: Final = ZCLCommandDef(
            id=0xE7, schema=RAW_PAYLOAD
        )

    # Hardware-enforced limits vary by manufacturer/firmware (verified live):
    #   _TZ3000_zrm3oxsh (EARU):   OC 0..82 A, OV 220..265 V, UV 76..240 V,
    #                              Temp 0..>=200 C, Power 1..26 kW
    #   _TZ3000_cayepv1a (Tongou): OC 0..82 A, OV 90..265 V,  UV 40..240 V,
    #                              Temp 0..>=200 C, Power 1..22 kW
    # Use the union across models (with practical safety floors for OC/Temp) so
    # 120 V and 240 V models are both supported; post-write verification rejects
    # any value outside a specific device's narrower firmware range.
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
        command_id=ServerCommandDefs.temperature_power_settings.id,
        setting_id=5,
        enabled_attr=AttributeDefs.temperature_enabled,
        threshold_attr=AttributeDefs.temperature_threshold,
        min_value=40,
        max_value=100,
    )
    POWER: Final = _WireSetting(
        command_id=ServerCommandDefs.temperature_power_settings.id,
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

    def _fields_for(self, record_id: RecordId) -> tuple[int, ...]:
        """Return the enabled flag and threshold attribute IDs of a setting."""
        setting = self._BY_SETTING_ID[record_id[1]]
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

    def _encode_write(self, record_id: RecordId, fields: dict[int, Any]) -> bytes:
        """Encode a setting's enabled flag and threshold into a 4-byte record."""
        setting = self._BY_SETTING_ID[record_id[1]]
        return encode_record(
            setting.setting_id,
            bool(fields[setting.enabled_attr.id]),
            int(fields[setting.threshold_attr.id]),
        )

    async def _send(self, group_id: int, payload: bytes) -> bytes | None:
        """Send a settings command for ``group_id`` with raw ``payload``.

        Returns:
            Raw report payload bytes if the device replied with a TSN-matched
            settings report, otherwise ``None``.

        Raises:
            _CommandRejectedError: If the device replied with a non-``SUCCESS``
                ZCL ``DefaultResponse``.

        """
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
        """Return inclusive ``(min_value, max_value)`` for threshold attributes, else ``None``."""
        setting = self._BY_ATTR_ID.get(attr_def.id)
        if setting is None or attr_def.id != setting.threshold_attr.id:
            return None
        return (setting.min_value, setting.max_value)

    def _require_unchanged_companions(
        self, record_id: RecordId, desired: dict[int, Any]
    ) -> bool:
        """Return True when ``desired`` sets ``record_id``'s enabled flag to True."""
        setting = self._BY_SETTING_ID[record_id[1]]
        return desired.get(setting.enabled_attr.id) is True

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: Any,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Handle incoming cluster commands, recording settings reports.

        Args:
            hdr: Decoded ZCL header of the incoming frame.
            args: Decoded command payload arguments.
            dst_addressing: Optional ZCL destination addressing mode forwarded
                to ``super().handle_cluster_request()``.

        """
        # Queue zigpy's DefaultResponse ACK before waking any waiting exchange.
        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)
        if hdr.command_id in (
            self.ClientCommandDefs.temperature_power_settings_report.id,
            self.ClientCommandDefs.current_voltage_settings_report.id,
        ):
            self.report_received(hdr.command_id, bytes(args.data))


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
