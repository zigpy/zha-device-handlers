"""TS011F smart circuit breaker for ZHA.

This DIN-rail format contactor/switch is sold as a white-label product under various
brand names (Tongou, EARU, TOMZN, UNSH, Chayo). It is a contactor rated at up to 63A,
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

The TOMZN TOB9Z-VAP contactor does not support temperature sensing.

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
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterator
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


class _PendingReport:
    """Waiter for an in-flight command awaiting a correlated report."""

    def __init__(self, group_id: int, wait_for_key: int | None) -> None:
        """Initialize waiter for group_id and optional wait_for_key."""
        self.group_id = group_id
        self.wait_for_key = wait_for_key
        self.event = asyncio.Event()
        self.updates: dict[int, Any] = {}

    def matches(self, group_id: int, reported_keys: set[int]) -> bool:
        """Return True if a report for group_id satisfies this waiter."""
        if self.group_id != group_id or not reported_keys:
            return False
        return self.wait_for_key is None or self.wait_for_key in reported_keys


class VerifiedCommandClusterMixin(CustomCluster):
    """Reusable mixin for clusters with command-backed virtual attributes.

    Some Zigbee devices expose settings through manufacturer-specific commands
    and reports rather than standard ZCL attributes, often packing multiple
    related fields into a single command group. This mixin bridges those
    command-backed ("virtual") attributes onto a cluster while delegating all
    other ("real") ZCL attributes transparently to ``super()``.

    Concepts:
    - **Groups and keys:** Each virtual attribute belongs to a command group
      (``group_id``) and identifies a specific setting within that group
      (``key``) so responses can be correlated with pending requests. For
      example, a single command ``0xE7`` (``group_id``) may carry records for
      over-current (``key=1``) and over-voltage (``key=3``), each exposing an
      enabled switch and a threshold number.
    - **Caching and freshness:** Decoded reports populate zigpy's attribute
      cache. Each group stays fresh for ``REFRESH_COOLDOWN`` seconds; reads
      serve cached values when allowed and only query stale groups from the
      device.
    - **Verified writes:** Writes are never applied optimistically. Before
      writing, incoming values are validated and the live group is refreshed
      from the device; if any cached companion attribute in the same record
      disagrees with the device, the write is refused (after updating the cache
      to the live hardware state). After writing, the change succeeds only when
      confirmed by a matching report from the device (with a fallback read-back
      on timeout, or an unconditional read-back when ``VERIFY_WITH_READBACK``
      is ``True``).

    Subclass contract:
    - Implement ``_virtual_group_for()``, ``_send_query()``,
      ``_send_write()``, and ``_encode_write()``.
    - Call ``_record_group_report()`` whenever a device report is decoded (from
      ``handle_cluster_request()`` or a synchronous command reply).
    - Optionally override ``_required_attr_ids()``, ``_bounds_for()``, or
      ``_validate_value()``.
    - Optionally tune ``REFRESH_COOLDOWN``, ``REPORT_TIMEOUT``, and
      ``VERIFY_WITH_READBACK``.
    """

    REFRESH_COOLDOWN: float = 30.0  # seconds a successful refresh stays fresh
    REPORT_TIMEOUT: float = 5.0  # seconds to wait for a correlated report
    VERIFY_WITH_READBACK: bool = False  # if True, always read back after write

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize lock, refresh timestamps, and pending exchange state."""
        super().__init__(*args, **kwargs)
        self._lock = asyncio.Lock()
        self._last_refresh: dict[int, float] = {}
        self._pending_report: _PendingReport | None = None
        self._write_seq: dict[int, int] = {}
        self._suppress_update_for: int | None = None

    def _virtual_group_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Map a virtual attribute to its ``(group_id, key)`` pair.

        Return ``None`` for standard ZCL attributes that should be delegated to
        ``super()``. ``group_id`` identifies the command/report group, and
        ``key`` identifies the specific setting record within that group for
        request/report correlation.
        """
        raise NotImplementedError  # pragma: no cover

    async def _send_query(self, group_id: int) -> None:
        """Transmit a query command for ``group_id``.

        If the device returns a report synchronously as the command reply, pass
        it to ``_record_group_report()`` before returning; otherwise
        ``_await_report()`` waits for an asynchronous report up to
        ``REPORT_TIMEOUT``.
        """
        raise NotImplementedError  # pragma: no cover

    async def _send_write(self, group_id: int, payload: bytes) -> None:
        """Transmit a write command for ``group_id`` with ``payload``.

        If the device returns a report synchronously as the command reply, pass
        it to ``_record_group_report()`` before returning; otherwise
        ``_await_report()`` waits for an asynchronous report up to
        ``REPORT_TIMEOUT``.
        """
        raise NotImplementedError  # pragma: no cover

    def _bounds_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Return optional ``(min_value, max_value)`` inclusive bounds for ``attr_def``.

        Used by the default ``_validate_value()`` for integer attributes.
        Return ``None`` to skip range checking.
        """
        return None  # pragma: no cover

    def _validate_value(self, attr_def: ZCLAttributeDef, value: Any) -> Any:
        """Validate and normalize ``value`` for ``attr_def``.

        Accepts appropriate types for ``t.Bool`` and integer attributes, and
        enforces inclusive bounds if provided by ``_bounds_for()``.
        Raises ``ValueError`` on invalid types or out-of-range values.
        """
        if attr_def.type is t.Bool:
            if isinstance(value, int) and value in (0, 1):
                return bool(value)
            raise ValueError(f"{value!r} is not a valid boolean for {attr_def.name}")

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not float(value).is_integer()
        ):
            raise ValueError(f"{value!r} is not an integer for {attr_def.name}")
        int_value = int(value)
        bounds = self._bounds_for(attr_def)
        if bounds is not None and not bounds[0] <= int_value <= bounds[1]:
            raise ValueError(f"{int_value} is outside {bounds[0]}..{bounds[1]}")
        return int_value

    def _required_attr_ids(self, attr_def: ZCLAttributeDef) -> tuple[int, ...]:
        """Return all attribute IDs that travel together with ``attr_def``.

        Override when multiple attributes share a single wire record (e.g. an
        enabled flag and threshold) so pre-write and post-write checks cover
        the entire setting. Defaults to ``(attr_def.id,)``.
        """
        return (attr_def.id,)  # pragma: no cover

    def _encode_write(self, attr_def: ZCLAttributeDef, values: dict[int, Any]) -> bytes:
        """Encode ``values`` (all ``_required_attr_ids``) into a wire payload."""
        raise NotImplementedError  # pragma: no cover

    def _publish_if_changed(self, attr_id: int, value: Any) -> None:
        """Update attribute cache and notify listeners only when value changed."""
        if self.get(attr_id) != value:
            self._update_attribute(attr_id, value)

    def _record_group_report(
        self,
        group_id: int,
        updates: dict[int, Any],
        reported_keys: set[int],
    ) -> None:
        """Apply changed decoded attribute updates and wake any matching waiter.

        Updates the ZCL attribute cache (emitting attribute events) only for
        entries whose value changed, and signals ``self._pending_report`` if
        ``group_id`` matches and ``wait_for_key`` (if set) is present in
        ``reported_keys``.
        """
        for attr_id, value in updates.items():
            if attr_id == self._suppress_update_for:
                continue
            self._publish_if_changed(attr_id, value)
        pending = self._pending_report
        if pending is not None and pending.matches(group_id, reported_keys):
            pending.updates = updates
            pending.event.set()

    async def _await_report(
        self,
        group_id: int,
        send_coro: Awaitable[None],
        *,
        wait_for_key: int | None = None,
    ) -> dict[int, Any]:
        """Run ``send_coro`` and return the matching report's ``{attr_id: value}`` updates.

        Waits for a report on ``group_id`` containing ``wait_for_key`` (or any
        valid key when ``None``). Raises ``TimeoutError`` after
        ``self.REPORT_TIMEOUT``. Caller must hold ``self._lock``.
        """
        pending = _PendingReport(group_id, wait_for_key)
        self._pending_report = pending
        try:
            await send_coro
            try:
                await asyncio.wait_for(pending.event.wait(), self.REPORT_TIMEOUT)
            except TimeoutError:
                raise TimeoutError(
                    f"no correlated report for group 0x{group_id:02X}"
                ) from None
            return pending.updates
        finally:
            self._pending_report = None

    def _is_group_stale(self, group_id: int) -> bool:
        """Return True if group_id has not been refreshed within REFRESH_COOLDOWN."""
        last_refresh = self._last_refresh.get(group_id, float("-inf"))
        return time.monotonic() - last_refresh >= self.REFRESH_COOLDOWN

    async def _refresh_groups(self, group_ids: list[int]) -> None:
        """Query each stale group under ``self._lock``, logging failures.

        Re-checks ``REFRESH_COOLDOWN`` after acquiring the lock so concurrent
        callers share a single over-the-air query per group.
        """
        async with self._lock:
            for group_id in group_ids:
                if not self._is_group_stale(group_id):
                    continue
                try:
                    await self._await_report(group_id, self._send_query(group_id))
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.warning(
                        "%s: reading group 0x%02X failed: %r",
                        type(self).__name__,
                        group_id,
                        exc,
                    )
                else:
                    self._last_refresh[group_id] = time.monotonic()

    async def _read_virtual(
        self,
        virtual_attrs: list[tuple[int | str | ZCLAttributeDef, ZCLAttributeDef, int]],
        *,
        allow_cache: bool,
        only_cache: bool,
    ) -> dict[Any, Any]:
        """Refresh stale groups as needed and return cached virtual attribute values."""
        if not only_cache:
            stale_groups = list(
                dict.fromkeys(
                    group_id
                    for _, _, group_id in virtual_attrs
                    if self._is_group_stale(group_id)
                )
            )
            if stale_groups and (
                not allow_cache
                or any(
                    self.get(attr_def.id) is None for _, attr_def, _ in virtual_attrs
                )
            ):
                await self._refresh_groups(stale_groups)

        return {
            attribute: value
            for attribute, attr_def, _ in virtual_attrs
            if (value := self.get(attr_def.id)) is not None
        }

    async def read_attributes(
        self,
        attributes: list[int | str | foundation.ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> Any:
        """Read attributes, querying stale virtual groups and delegating others.

        Virtual attributes are answered from cache after refreshing any needed
        stale groups (unless ``only_cache=True``, or ``allow_cache=True`` when
        all requested virtual attributes are already cached). Unreported virtual
        attributes are omitted from ``failure`` so ZHA does not mark them
        unsupported. Standard ZCL attributes are forwarded to ``super()``.
        """
        virtual_attrs: list[
            tuple[int | str | ZCLAttributeDef, ZCLAttributeDef, int]
        ] = []
        remote_attrs: list[int | str | ZCLAttributeDef] = []

        for attribute in attributes:
            try:
                attr_def = self.find_attribute(
                    attribute, manufacturer_code=manufacturer
                )
            except KeyError:
                remote_attrs.append(attribute)
                continue
            group = self._virtual_group_for(attr_def)
            if group is not None:
                group_id, _ = group
                virtual_attrs.append((attribute, attr_def, group_id))
            else:
                remote_attrs.append(attribute)

        success = (
            await self._read_virtual(
                virtual_attrs, allow_cache=allow_cache, only_cache=only_cache
            )
            if virtual_attrs
            else {}
        )

        failure: dict[Any, Any] = {}
        if remote_attrs:
            remote_success, failure = await super().read_attributes(
                remote_attrs,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
            success.update(remote_success)

        return success, failure

    async def _write_virtual_verified(
        self,
        attr_def: ZCLAttributeDef,
        group_id: int,
        key: int,
        raw_value: Any,
    ) -> None:
        """Validate, verify live device state, write ``attr_def``, and confirm the result.

        If a newer valid write for ``attr_def`` arrives while this call is waiting
        on ``self._lock``, this call is coalesced and returns without writing.

        Raises ``ValueError`` on invalid input, incomplete pre-write report,
        companion attribute mismatch (device's state with respect to any attribute
        in this command group does not reflect what is in cache and intended), or
        unconfirmed post-write state.
        Raises ``TimeoutError`` if the device does not respond.
        """
        value = self._validate_value(attr_def, raw_value)
        seq = self._write_seq.get(attr_def.id, 0) + 1
        self._write_seq[attr_def.id] = seq

        async with self._lock:
            if self._write_seq.get(attr_def.id) != seq:
                return

            # Suppress emitting attr_def.id during the pre-write query so an
            # in-flight UI edit isn't snapped back to the previous value.
            self._suppress_update_for = attr_def.id
            try:
                required_ids = self._required_attr_ids(attr_def)
                cached_companions = {
                    attr_id: self.get(attr_id)
                    for attr_id in required_ids
                    if attr_id != attr_def.id
                }

                # 1. Query the group; abort if any attribute of this setting is missing.
                before = await self._await_report(
                    group_id, self._send_query(group_id), wait_for_key=key
                )
                if any(attr_id not in before for attr_id in required_ids):
                    raise ValueError(f"pre-write report incomplete for {attr_def.name}")

                # 2. Refuse the write if any cached companion attribute drifted from hardware.
                #    The cache is already updated to the live device values above.
                for companion_id, cached_val in cached_companions.items():
                    if cached_val is not None and before[companion_id] != cached_val:
                        if self._write_seq.get(attr_def.id) == seq:
                            self._publish_if_changed(attr_def.id, before[attr_def.id])
                        raise ValueError(
                            f"companion attr 0x{companion_id:04X} out of sync: "
                            f"cached={cached_val!r}, device={before[companion_id]!r}"
                        )

                # 3. Skip the write if the device already holds the requested value.
                if before[attr_def.id] == value:
                    if self._write_seq.get(attr_def.id) == seq:
                        self._publish_if_changed(attr_def.id, value)
                    return

                # 4. Merge new value with confirmed companion fields, encode, and write.
                expected_values = {attr_id: before[attr_id] for attr_id in required_ids}
                expected_values[attr_def.id] = value
                payload = self._encode_write(attr_def, expected_values)
                try:
                    after = await self._await_report(
                        group_id,
                        self._send_write(group_id, payload),
                        wait_for_key=key,
                    )
                except TimeoutError:
                    after = await self._await_report(
                        group_id, self._send_query(group_id), wait_for_key=key
                    )
                else:
                    if self.VERIFY_WITH_READBACK:
                        after = await self._await_report(
                            group_id, self._send_query(group_id), wait_for_key=key
                        )

                # 5. Publish attr_def's live value once (unless a newer write is queued)
                #    and confirm every field written in the record matches hardware.
                if self._write_seq.get(attr_def.id) == seq and attr_def.id in after:
                    self._publish_if_changed(attr_def.id, after[attr_def.id])
                for expected_id, expected_val in expected_values.items():
                    reported = after.get(expected_id)
                    if reported != expected_val:
                        raise ValueError(
                            f"device reports attr 0x{expected_id:04X}={reported!r}, "
                            f"not {expected_val!r}"
                        )
            finally:
                self._suppress_update_for = None

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Write attributes, handling command-backed ones transparently.

        Command-backed attributes are validated, refreshed, written, and
        verified independently (reporting failures as ``Status.FAILURE``);
        standard ZCL attributes are forwarded to ``super()``.
        """
        records: list[foundation.WriteAttributesStatusRecord] = []
        remote_attrs: dict[str | int | foundation.ZCLAttributeDef, Any] = {}

        for attribute, value in attributes.items():
            try:
                attr_def = self.find_attribute(
                    attribute, manufacturer_code=manufacturer
                )
            except KeyError:
                remote_attrs[attribute] = value
                continue

            group = self._virtual_group_for(attr_def)
            if group is None:
                remote_attrs[attribute] = value
                continue

            group_id, key = group
            status = foundation.Status.SUCCESS
            try:
                await self._write_virtual_verified(attr_def, group_id, key, value)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning(
                    "%s: writing %s=%r failed: %r",
                    type(self).__name__,
                    attr_def.name,
                    value,
                    exc,
                )
                status = foundation.Status.FAILURE
            records.append(foundation.WriteAttributesStatusRecord(status, attr_def.id))

        if remote_attrs:
            remote_res = await super().write_attributes(
                remote_attrs, manufacturer=manufacturer, **kwargs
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

    VERIFY_WITH_READBACK: bool = True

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

    def _virtual_group_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Return (command_id, setting_id) for protection attributes, else None."""
        setting = self._BY_ATTR_ID.get(attr_def.id)
        if setting is None:
            return None
        return setting.command_id, setting.setting_id

    def _bounds_for(self, attr_def: ZCLAttributeDef) -> tuple[int, int] | None:
        """Return (min_value, max_value) for threshold attributes."""
        setting = self._BY_ATTR_ID[attr_def.id]
        return (setting.min_value, setting.max_value)

    async def _send_group_command(self, command_id: int, payload: bytes) -> None:
        """Send a settings command (``temp_power_settings`` or ``current_voltage_settings``).

        Processes any synchronous settings report returned as the command reply.
        """
        reply = await self.command(command_id, payload)
        expected_schema = (
            self.ClientCommandDefs.temp_power_settings_report.schema
            if command_id == self.ServerCommandDefs.temp_power_settings.id
            else self.ClientCommandDefs.current_voltage_settings_report.schema
        )
        if isinstance(reply, expected_schema):
            self.report_received(command_id, bytes(reply.data))

    async def _send_query(self, group_id: int) -> None:
        """Query all settings in ``group_id`` by sending an empty payload."""
        await self._send_group_command(group_id, b"")

    async def _send_write(self, group_id: int, payload: bytes) -> None:
        """Write a packed setting record to ``group_id``."""
        await self._send_group_command(group_id, payload)

    def _required_attr_ids(self, attr_def: ZCLAttributeDef) -> tuple[int, ...]:
        """Return both the enabled and threshold attribute IDs for this setting."""
        setting = self._BY_ATTR_ID[attr_def.id]
        return (setting.enabled_attr.id, setting.threshold_attr.id)

    def _encode_write(self, attr_def: ZCLAttributeDef, values: dict[int, Any]) -> bytes:
        """Encode the setting's enabled flag and threshold into a 4-byte record."""
        setting = self._BY_ATTR_ID[attr_def.id]
        return encode_record(
            setting.setting_id,
            bool(values[setting.enabled_attr.id]),
            int(values[setting.threshold_attr.id]),
        )

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: Any,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Store settings decoded from incoming settings reports."""
        if hdr.command_id in (
            self.ClientCommandDefs.temp_power_settings_report.id,
            self.ClientCommandDefs.current_voltage_settings_report.id,
        ):
            self.report_received(hdr.command_id, bytes(args.data))
        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)

    def report_received(self, command_id: int, data: bytes) -> None:
        """Decode a settings report, ignoring records from other command groups."""
        updates: dict[int, Any] = {}
        reported_keys: set[int] = set()
        for setting_id, enabled, threshold in decode_records(data):
            setting = self._BY_SETTING_ID.get(setting_id)
            _LOGGER.debug(
                "Tongou breaker report: cmd=0x%02X setting_id=%s (%s) "
                "enabled=%s threshold=%s",
                command_id,
                setting_id,
                setting.enabled_attr.name if setting else "unknown",
                enabled,
                threshold,
            )
            if setting is None or setting.command_id != command_id:
                continue
            updates[setting.enabled_attr.id] = enabled
            updates[setting.threshold_attr.id] = threshold
            reported_keys.add(setting_id)
        self._record_group_report(command_id, updates, reported_keys)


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
        mode="box",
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
        mode="box",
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
        mode="box",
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
        mode="box",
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
        mode="box",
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
