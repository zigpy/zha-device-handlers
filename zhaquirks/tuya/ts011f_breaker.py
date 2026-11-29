"""TS011F smart circuit breaker for ZHA.

This DIN-rail format contactor/switch is sold as a white-label product under various
brand names (Tongou, EARU, TOMZN, UNSH, Chayo). It is a contactor rated at up to 63A,
and while it offers software protection settings, suitable for secondary protection.

Matches the following DIN rail smart circuit breakers:
- _TZ3000_cayepv1a TS011F (Tongou TO-Q-SY2-163JZT)
- _TZ3000_lepzuhto TS011F (EARU EAKCB-T-M-Z 1P 63A)
- _TZ3000_zrm3oxsh TS011F (EARU EAYCBM 2P)
- _TZ3000_303avxxt TS011F (TOMZN TOB9Z-VAP)
- _TZ3000_ibefeicf TS011F (TOMZN TOB9Z-VAP)
- _TZ3000_qystbcjg TS011F (UNSH SMKG-1KNL-EU-Z)
- _TZ3000_zjchz7pd TS011F (Immax NEO 07573L)
- _TZ3000_zv6x8bt2 TS011F (Tuya DIN rail smart circuit breaker)

See also: https://github.com/Koenkk/zigbee-herdsman-converters/issues/10204


This ZHA quirk exposes the breaker's protection settings:
a threshold and an on/off "breaker" flag each for over-current, over-voltage,
under-voltage, temperature, and power.
The TOMZN TOB9Z-VAP breaker does not support temperature sensing.

Protocol details:
The protocol runs on cluster 0xE001 of endpoint 1 (verified on hardware):
- Settings are grouped under two command IDs:
  0xE7 = over-current, over-voltage, under-voltage
  0xE6 = temperature, power
- Each setting is a 4-byte record:
  [setting id, enabled, threshold high byte, threshold low byte]
- Writing a setting sends its group's command ID with a 4-byte record. The enabled
  flag and threshold always travel together.
- Querying a group sends its command ID with an empty payload.
- In both cases, the breaker responds with a report using the same command ID
  carrying all records in that group. Settings are not exposed as standard ZCL
  attributes, so these reports are the only source of truth.
- Entities are backed by a local cluster (0xFC70) holding the last reported state.
"""

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
import logging
import time
from typing import Any, Final

from zha.quirks import TUYA_PLUG_ONOFF
import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import foundation
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks import LocalDataCluster
from zhaquirks.builder import (
    NumberDeviceClass,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfPower,
    UnitOfTemperature,
)
from zhaquirks.tuya import (
    TuyaZBE000Cluster,
    TuyaZBElectricalMeasurement,
    TuyaZBExternalSwitchTypeCluster,
    TuyaZBMeteringCluster,
    TuyaZBOnOffAttributeCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder

_LOGGER = logging.getLogger(__name__)

PROTECTION_CLUSTER_ID: Final = 0xFC70  # local cluster, never sent on the wire
REFRESH_COOLDOWN: Final = 30.0  # seconds a successful refresh stays fresh
REPORT_TIMEOUT: Final = 5.0  # seconds to wait for the breaker's report
RAW_PAYLOAD: Final = {"data": t.Bytes}


class TongouThresholdCluster(TuyaZBExternalSwitchTypeCluster):
    """Cluster 0xE001: stock external switch type attribute plus protection commands."""

    class ServerCommandDefs(BaseCommandDefs):
        """Commands to the breaker: one record to write, empty payload to query."""

        set_options_2: Final = ZCLCommandDef(id=0xE6, schema=RAW_PAYLOAD)
        set_options_3: Final = ZCLCommandDef(id=0xE7, schema=RAW_PAYLOAD)

    class ClientCommandDefs(BaseCommandDefs):
        """Reports from the breaker: every record of the group."""

        options_2_report: Final = ZCLCommandDef(id=0xE6, schema=RAW_PAYLOAD)
        options_3_report: Final = ZCLCommandDef(id=0xE7, schema=RAW_PAYLOAD)

    async def send_options(self, command_id: int, payload: bytes = b"") -> None:
        """Send a write (one record) or a query (no payload) to the breaker."""
        reply = await self.command(command_id, payload)
        client_cmds = TongouThresholdCluster.ClientCommandDefs
        expected_schema = (
            client_cmds.options_2_report.schema
            if command_id == self.ServerCommandDefs.set_options_2.id
            else client_cmds.options_3_report.schema
        )
        if isinstance(reply, expected_schema):
            self._deliver_report(command_id, reply.data)

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: Any,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Forward settings reports to the protection cluster."""
        if hdr.command_id in (
            self.ClientCommandDefs.options_2_report.id,
            self.ClientCommandDefs.options_3_report.id,
        ):
            self._deliver_report(hdr.command_id, args.data)
        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)

    def _deliver_report(self, command_id: int, data: bytes) -> None:
        """Hand a report's payload to the protection cluster."""
        self.endpoint.tongou_protection.report_received(command_id, bytes(data))


@dataclass(frozen=True)
class Setting:
    """One protection setting: a threshold and the flag that arms it."""

    sid: int
    command_id: int
    name: str
    min_value: int
    max_value: int
    unit: str
    device_class: NumberDeviceClass

    @property
    def label(self) -> str:
        """Return the sentence-case name for entity labels."""
        return self.name.replace("_", "-").capitalize()


# Ranges match Zigbee2MQTT's TS011F_with_threshold converter, except the
# under-voltage maximum: the firmware rejects thresholds above 220 V.
SETTINGS: Final = (
    Setting(
        1,
        TongouThresholdCluster.ServerCommandDefs.set_options_3.id,
        "over_current",
        1,
        65,
        UnitOfElectricCurrent.AMPERE,
        NumberDeviceClass.CURRENT,
    ),
    Setting(
        3,
        TongouThresholdCluster.ServerCommandDefs.set_options_3.id,
        "over_voltage",
        90,
        265,
        UnitOfElectricPotential.VOLT,
        NumberDeviceClass.VOLTAGE,
    ),
    Setting(
        4,
        TongouThresholdCluster.ServerCommandDefs.set_options_3.id,
        "under_voltage",
        75,
        220,
        UnitOfElectricPotential.VOLT,
        NumberDeviceClass.VOLTAGE,
    ),
    Setting(
        5,
        TongouThresholdCluster.ServerCommandDefs.set_options_2.id,
        "temperature",
        40,
        100,
        UnitOfTemperature.CELSIUS,
        NumberDeviceClass.TEMPERATURE,
    ),
    Setting(
        7,
        TongouThresholdCluster.ServerCommandDefs.set_options_2.id,
        "power",
        1,
        26,
        UnitOfPower.KILO_WATT,
        NumberDeviceClass.POWER,
    ),
)
SETTINGS_BY_ID: Final = {setting.sid: setting for setting in SETTINGS}
SETTINGS_BY_NAME: Final = {setting.name: setting for setting in SETTINGS}


def encode_record(setting: Setting, enabled: bool, threshold: int) -> bytes:
    """Build the 4-byte record that writes one setting."""
    return bytes([setting.sid, enabled]) + threshold.to_bytes(2, "big")


def decode_records(data: bytes) -> Iterator[tuple[int, bool, int]]:
    """Yield (setting id, enabled, threshold) for each 4-byte record in a report."""
    for offset in range(0, len(data) - 3, 4):
        sid, enabled = data[offset], data[offset + 1]
        yield sid, bool(enabled), int.from_bytes(data[offset + 2 : offset + 4], "big")


class TongouProtectionCluster(LocalDataCluster):
    """Local cluster 0xFC70: protection settings exposed as standard ZCL attributes.

    Attribute values are populated strictly from the breaker's own reports, never
    optimistically from writes, so entities reflect confirmed hardware state.
    """

    cluster_id = PROTECTION_CLUSTER_ID
    name = "TongouProtection"
    ep_attribute = "tongou_protection"

    class AttributeDefs(BaseAttributeDefs):
        """One threshold and one enabled flag per setting."""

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

    # Unreported attributes are unknown (None), not unsupported.
    _VALID_ATTRIBUTES = {attribute.id for attribute in AttributeDefs}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize synchronization primitives for serializing breaker access."""
        super().__init__(*args, **kwargs)
        self._lock = asyncio.Lock()
        self._report_arrived: dict[int, asyncio.Event] = {
            TongouThresholdCluster.ClientCommandDefs.options_2_report.id: asyncio.Event(),
            TongouThresholdCluster.ClientCommandDefs.options_3_report.id: asyncio.Event(),
        }
        self._last_refresh: dict[int, float] = dict.fromkeys(
            self._report_arrived, float("-inf")
        )

    def report_received(self, command_id: int, data: bytes) -> None:
        """Store every setting decoded from a breaker report."""
        for sid, enabled, threshold in decode_records(data):
            setting = SETTINGS_BY_ID.get(sid)
            _LOGGER.debug(
                "Tongou breaker report: setting=%s (%s) enabled=%s threshold=%s",
                sid,
                setting.name if setting else "unknown",
                enabled,
                threshold,
            )
            if setting is None:
                continue
            self._update_attribute(
                self.find_attribute(f"{setting.name}_enabled").id, enabled
            )
            self._update_attribute(
                self.find_attribute(f"{setting.name}_threshold").id, threshold
            )
        if command_id in self._report_arrived:
            self._report_arrived[command_id].set()

    def _last_reported(self, setting: Setting) -> tuple[bool, int] | None:
        """Return (enabled, threshold) as last reported, or None if unknown."""
        enabled = self.get(f"{setting.name}_enabled")
        threshold = self.get(f"{setting.name}_threshold")
        if enabled is None or threshold is None:
            return None
        return bool(enabled), int(threshold)

    async def _exchange(self, command_id: int, payload: bytes = b"") -> None:
        """Send a write or query and wait for the corresponding report.

        The caller must hold self._lock.
        """
        arrived = self._report_arrived[command_id]
        arrived.clear()
        await self.endpoint.tuya_external_switch_type.send_options(command_id, payload)
        try:
            await asyncio.wait_for(arrived.wait(), REPORT_TIMEOUT)
        except TimeoutError:
            raise TimeoutError(
                f"no report from the breaker after command 0x{command_id:02X}"
            ) from None

    def _resolve_attributes(
        self, attributes: list[int | str | foundation.ZCLAttributeDef]
    ) -> list[ZCLAttributeDef]:
        """Resolve requested attribute identifiers to known attribute definitions."""
        resolved: list[ZCLAttributeDef] = []
        for attribute in attributes:
            try:
                resolved.append(self.find_attribute(attribute))
            except KeyError:
                continue
        return resolved

    def _command_ids_for(self, attr_defs: list[ZCLAttributeDef]) -> list[int]:
        """Return the unique option group command IDs needed for the given attributes."""
        command_ids: list[int] = []
        for attr_def in attr_defs:
            name, _, _ = attr_def.name.rpartition("_")
            setting = SETTINGS_BY_NAME.get(name)
            if setting is not None and setting.command_id not in command_ids:
                command_ids.append(setting.command_id)
        return command_ids

    async def _refresh_groups(self, command_ids: list[int]) -> None:
        """Query stale option groups so cached attributes match the breaker."""
        async with self._lock:
            now = time.monotonic()
            for command_id in command_ids:
                if now - self._last_refresh[command_id] < REFRESH_COOLDOWN:
                    continue
                try:
                    await self._exchange(command_id)
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.warning(
                        "Tongou breaker: reading settings (0x%02X) failed: %r",
                        command_id,
                        exc,
                    )
                else:
                    self._last_refresh[command_id] = time.monotonic()

    async def read_attributes(
        self,
        attributes: list[int | str | foundation.ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> Any:
        """Return attributes, querying stale option groups from the breaker."""
        if not only_cache:
            attr_defs = self._resolve_attributes(attributes)
            needed = [
                command_id
                for command_id in self._command_ids_for(attr_defs)
                if time.monotonic() - self._last_refresh[command_id] >= REFRESH_COOLDOWN
            ]
            if needed and (
                not allow_cache
                or any(self.get(attr_def.id) is None for attr_def in attr_defs)
            ):
                await self._refresh_groups(needed)
        return await super().read_attributes(
            attributes,
            allow_cache=allow_cache,
            only_cache=only_cache,
            manufacturer=manufacturer,
            **kwargs,
        )

    async def _write(self, attribute_name: str, new_value: Any) -> None:
        """Modify one component of a setting and wait for hardware confirmation."""
        name, _, field = attribute_name.rpartition("_")
        setting = SETTINGS_BY_NAME[name]
        if field == "threshold":
            new_value = int(new_value)
            if not setting.min_value <= new_value <= setting.max_value:
                raise ValueError(
                    f"{new_value} is outside {setting.min_value} to "
                    f"{setting.max_value} {setting.unit}"
                )

        async with self._lock:
            if self._last_reported(setting) is None:
                await self._exchange(setting.command_id)
            current = self._last_reported(setting)
            if current is None:
                raise ValueError("the breaker does not report this setting")

            enabled, threshold = current
            if field == "threshold":
                threshold = new_value
            else:
                enabled = bool(new_value)
            wanted = (enabled, threshold)

            await self._exchange(setting.command_id, encode_record(setting, *wanted))
            current = self._last_reported(setting)
            if current != wanted:
                raise ValueError(
                    f"the breaker reports (enabled, threshold) = {current}, "
                    f"not {wanted}"
                )

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Write attributes to the breaker as 0xE6/0xE7 commands."""
        records = []
        for attribute, value in attributes.items():
            attr_def = self.find_attribute(attribute)
            status = foundation.Status.SUCCESS
            try:
                await self._write(attr_def.name, value)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning(
                    "Tongou breaker: writing %s=%r failed: %r",
                    attr_def.name,
                    value,
                    exc,
                )
                status = foundation.Status.FAILURE
            records.append(foundation.WriteAttributesStatusRecord(status, attr_def.id))
        return [records]


def _add_setting_entities(
    quirk_builder: TuyaQuirkBuilder, setting: Setting
) -> TuyaQuirkBuilder:
    """Attach threshold number and breaker switch entities for one setting."""
    return quirk_builder.number(
        attribute_name=f"{setting.name}_threshold",
        cluster_id=TongouProtectionCluster.cluster_id,
        min_value=setting.min_value,
        max_value=setting.max_value,
        step=1,
        unit=setting.unit,
        device_class=setting.device_class,
        translation_key=f"{setting.name}_threshold",
        fallback_name=f"{setting.label} threshold",
    ).switch(
        attribute_name=f"{setting.name}_enabled",
        cluster_id=TongouProtectionCluster.cluster_id,
        translation_key=f"{setting.name}_breaker",
        fallback_name=f"{setting.label} breaker",
    )


base_breaker = (
    TuyaQuirkBuilder()
    .tuya_enchantment()
    .replaces(TuyaZBOnOffAttributeCluster)
    .replaces(TuyaZBMeteringCluster)
    .replaces(TuyaZBElectricalMeasurement)
    .replaces(TuyaZBE000Cluster)
    .replaces(TongouThresholdCluster)
    .adds(TongouProtectionCluster)
    .exposes_feature(TUYA_PLUG_ONOFF)
)

for _setting in SETTINGS:
    if _setting.name != "temperature":
        base_breaker = _add_setting_entities(base_breaker, _setting)

# TOMZN TOB9Z-VAP variants without temperature sensing
(
    base_breaker.clone()
    .applies_to("_TZ3000_303avxxt", "TS011F")
    .applies_to("_TZ3000_ibefeicf", "TS011F")
    .add_to_registry()
)

# Breakers with full protection settings including temperature
(
    _add_setting_entities(base_breaker.clone(), SETTINGS_BY_NAME["temperature"])
    .applies_to("_TZ3000_cayepv1a", "TS011F")
    .applies_to("_TZ3000_lepzuhto", "TS011F")
    .applies_to("_TZ3000_zrm3oxsh", "TS011F")
    .applies_to("_TZ3000_qystbcjg", "TS011F")
    .applies_to("_TZ3000_zjchz7pd", "TS011F")
    .applies_to("_TZ3000_zv6x8bt2", "TS011F")
    .add_to_registry()
)
