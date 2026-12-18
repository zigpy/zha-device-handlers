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

    sequence: int
    fields: dict[int, Any]


def _merge_record_fields(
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
    record and is only granted to confirmed command replies.
    """

    def __init__(self, publish: Callable[[int, Any, bool], None]) -> None:
        """Initialize with ``publish(attr_id, value, force)``, called for every reported field."""
        self.sequence = 0
        self._publish = publish
        self._observations: dict[RecordId, _Observation] = {}
        self._fresh_at: dict[RecordId, float] = {}
        self._changed = asyncio.Event()

    def observe(self, records: Mapping[RecordId, Mapping[int, Any]]) -> None:
        """Record a decoded device report and publish its fields."""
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
        """Re-emit the newest reported fields of ``record_id``; return True if any were cached."""
        if (observation := self._observations.get(record_id)) is not None:
            for attr_id, value in observation.fields.items():
                self._publish(attr_id, value, True)
            return True
        return False

    def fields_since(
        self, group_id: int, keys: Collection[int], after: int
    ) -> dict[int, Any] | None:
        """Return fields of ``keys`` in ``group_id`` observed after ``after``."""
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
        """Wait up to ``timeout`` for a report covering ``keys`` in ``group_id`` newer than ``after``."""
        async with asyncio.timeout(timeout):
            while (fields := self.fields_since(group_id, keys, after)) is None:
                await self._changed.wait()
        return fields

    def mark_fresh(self, group_id: int, *, after: int) -> None:
        """Mark records of ``group_id`` reported after ``after`` as fresh."""
        now = time.monotonic()
        for record_id, observation in self._observations.items():
            if record_id[0] == group_id and observation.sequence > after:
                self._fresh_at[record_id] = now

    def is_fresh(self, record_id: RecordId, cooldown: float) -> bool:
        """Return True if ``record_id`` was confirmed within ``cooldown`` seconds."""
        return (
            time.monotonic() - self._fresh_at.get(record_id, float("-inf")) < cooldown
        )

    def invalidate(self, record_id: RecordId) -> None:
        """Forget freshness of ``record_id`` after an indeterminate write."""
        self._fresh_at.pop(record_id, None)


class VerifiedCommandClusterMixin(CustomCluster):
    """Reusable mixin for clusters with command-backed ("virtual") attributes.

    Some devices expose settings through manufacturer-specific commands and
    reports instead of ZCL attributes, packing several fields into one wire
    *record* (``key``) inside a command *group* (``group_id``). This mixin maps
    those records onto cluster attributes; standard attributes go to ``super()``.

    Layers:
    - **Codec** (subclass): ``_record_for``, ``_fields_for``, ``_decode``,
      ``_encode_query``, ``_encode_write``, ``_send``. Pure protocol, no state.
    - **Mirror**: every device report goes through ``report_received()`` or a
      TSN-matched reply into ``_Mirror.observe()``, the only writer of virtual
      attributes in the cache. Freshness is per record, granted only by
      confirmed command replies and revoked on any indeterminate write.
    - **Exchange**: ``_exchange()`` sends one frame and returns the newest
      report of the wanted record observed *after* the frame was sent. A
      TSN-matched reply is authoritative; otherwise it waits for an
      asynchronous report matching the wanted record (which is correct for
      devices whose reports describe committed state, not mere echoes).
    - **Writes**: each write runs to completion under one lock (FIFO, no
      coalescing): query the record, optionally refuse on companion drift,
      skip if unchanged, write the merged record (falling back to a read-back
      query only if the write exchange fails), compare.

    Invariants:
    1. Only the Mirror writes virtual attributes to the cache, and it only
       ever writes the newest device report (no stashed or replayed values).
       After a rejected write it re-emits that report so listeners drop the
       rejected value.
    2. A record is fresh only after a confirmed command reply. A record being
       written is stale from the moment the write is requested until a
       confirmed post-write report arrives, and stays stale if the outcome is
       indeterminate.
    3. A write is confirmed only by a report observed after its frame was sent.
    4. No state outlives the call that created it, except the Mirror itself;
       cancellation therefore can't leave inconsistent state behind.
    """

    REFRESH_COOLDOWN: float = 30.0  # seconds a reply keeps a record fresh
    REPORT_TIMEOUT: float = 5.0  # seconds to wait for a report after a command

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

    def _require_unchanged_companions(
        self, record_id: RecordId, desired: dict[int, Any]
    ) -> bool:
        """Return True to refuse writing ``desired`` if an unwritten field drifted.

        Drift is checked against the attribute cache at lock entry, so it only
        catches unreported hardware changes. Defaults to False.
        """
        return False  # pragma: no cover

    # --- Mirror -----------------------------------------------------------------

    def _publish(self, attr_id: int, value: Any, force: bool) -> None:
        """Update the attribute cache; emit an event if the value changed or ``force``."""
        if force or self.get(attr_id) != value:
            self._update_attribute(attr_id, value)

    def _republish_record(self, record_id: RecordId) -> None:
        """Re-emit ``record_id`` from the mirror, falling back to the attribute cache if cold."""
        if not self._mirror.republish(record_id):
            for attr_id in self._fields_for(record_id):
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
    ) -> dict[int, Any]:
        """Send one frame and return the fields observed after sending.

        Caller must hold ``self._lock``. Raises transport errors,
        ``_CommandRejectedError``, or ``TimeoutError`` if no qualifying
        report arrives.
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
        """Query ``group_id``; if ``fresh``, mark every record in the reply fresh.

        Caller holds the lock.
        """
        return await self._exchange(
            group_id, self._encode_query(group_id), keys, mark_fresh=fresh
        )

    # --- Reads ------------------------------------------------------------------

    async def _refresh(self, record_ids: set[RecordId]) -> set[RecordId]:
        """Query each group that still has a stale record in ``record_ids``, returning failed records."""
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
        """Write ``desired`` fields of ``record_id`` and confirm them on the device.

        Raises ``ValueError`` if the record is incomplete, a guarded companion
        drifted, or the device reports different values afterwards; raises
        ``_CommandRejectedError``, transport errors, or ``TimeoutError`` if
        the device rejects the command or can't be reached.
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
        """Write attributes; virtual fields of one record are written as one frame.

        Each virtual record write is validated, verified, and reported as
        ``SUCCESS`` or ``FAILURE`` per attribute. Standard attributes are
        forwarded to ``super()``.
        """
        status_records: list[foundation.WriteAttributesStatusRecord] = []
        remote: dict[str | int | foundation.ZCLAttributeDef, Any] = {}
        by_record: dict[RecordId, list[tuple[ZCLAttributeDef, Any]]] = {}

        for attribute, value in attributes.items():
            attr_def = self.find_attribute(attribute, manufacturer_code=manufacturer)
            record_id = self._record_for(attr_def)
            if record_id is None:
                remote[attribute] = value
            else:
                by_record.setdefault(record_id, []).append((attr_def, value))

        for record_id, attribute_writes in by_record.items():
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

    def _require_unchanged_companions(
        self, record_id: RecordId, desired: dict[int, Any]
    ) -> bool:
        """Refuse enabling a protection whose threshold changed on the device."""
        setting = self._BY_SETTING_ID[record_id[1]]
        return desired.get(setting.enabled_attr.id) is True

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: Any,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Feed incoming settings reports into the mirror."""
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
