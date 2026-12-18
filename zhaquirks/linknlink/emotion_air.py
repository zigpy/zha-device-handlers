"""LinknLink eMotion Air multi-sensor / smart button quirk."""

from __future__ import annotations

import asyncio
import logging
import struct
from typing import Any

from zigpy.exceptions import DeliveryError
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks.builder import (
    LIGHT_LUX,
    EntityPlatform,
    EntityType,
    QuirkBuilder,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import (
    BUTTON,
    COMMAND,
    DOUBLE_PRESS,
    ENDPOINT_ID,
    LONG_PRESS,
    SHORT_PRESS,
    TRIPLE_PRESS,
    ZHA_SEND_EVENT,
)
from zhaquirks.linknlink import LINKNLINK

_LOGGER = logging.getLogger(__name__)

LINKNLINK_MANUFACTURER_CODE = 0x4231
BUTTON_ACTION_CLUSTER_ID = 0xFC01
AIR_CONFIG_CLUSTER_ID = 0xFC00
FW_VERSION_AIR_CONFIG_MIN = 0x10240000
FW_VERSION_BUTTON_ACTION_MIN = 0x10270000

ACTION_SINGLE = "single"
ACTION_DOUBLE = "double"
ACTION_TRIPLE = "triple"
ACTION_HOLD = "hold"

ACTION_BY_ID = {
    1: ACTION_SINGLE,
    2: ACTION_DOUBLE,
    3: ACTION_TRIPLE,
    4: ACTION_HOLD,
}


class ButtonAction(t.enum8):
    """Button action values exposed by the last_action sensor entity."""

    single = 1
    double = 2
    triple = 3
    hold = 4


ACTION_ENUM_BY_ID = {
    1: ButtonAction.single,
    2: ButtonAction.double,
    3: ButtonAction.triple,
    4: ButtonAction.hold,
}


class ButtonActionCluster(CustomCluster):
    """Proprietary LinknLink button action cluster (0xFC01)."""

    cluster_id = BUTTON_ACTION_CLUSTER_ID
    name = "LinknLink Button Action"
    ep_attribute = "linknlink_button_action"

    ATTR_LAST_ACTION = 0x0000

    class AttributeDefs(BaseAttributeDefs):
        """Quirk-local attribute used to expose a readable HA sensor entity."""

        last_action = ZCLAttributeDef(
            id=0x0000,
            type=ButtonAction,
            access="rp",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        cluster_revision = foundation.ZCL_CLUSTER_REVISION_ATTR

    # The device sends this as a server -> client cluster command, so on the
    # server cluster representation it belongs in ClientCommandDefs.
    class ClientCommandDefs(BaseCommandDefs):
        """Cluster commands sent by the device."""

        button_action = ZCLCommandDef(
            id=0x00,
            schema={"action_id": t.uint8_t, "action_str": t.CharacterString},
            is_manufacturer_specific=True,
        )

    def _emit(self, action: str, action_id: int) -> None:
        """Update cached action attribute and emit ZHA event."""
        _LOGGER.debug("eMotion Air button action: %s (id=%s)", action, action_id)
        enum_value = ACTION_ENUM_BY_ID.get(action_id)
        if enum_value is not None:
            self._update_attribute(self.ATTR_LAST_ACTION, enum_value)
        self.listener_event(
            ZHA_SEND_EVENT,
            action,
            {"action_id": action_id, "action": action},
        )

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list[Any],
        *,
        dst_addressing: Any = None,
    ) -> None:
        """Handle the decoded BUTTON_ACTION command."""
        if hdr.command_id != 0x00:
            return

        action_id = 0
        action_str = None
        try:
            action_id = int(args[0])
            if len(args) > 1:
                action_str = args[1]
        except (IndexError, TypeError, ValueError):
            action_id = int(getattr(args, "action_id", 0) or 0)
            action_str = getattr(args, "action_str", None)

        if isinstance(action_str, bytes | bytearray):
            action_str = bytes(action_str).decode("utf-8", errors="ignore")

        action = ACTION_BY_ID.get(action_id) or (
            str(action_str) if action_str else None
        )
        if not action:
            return

        self._emit(action, action_id)

    def handle_message(
        self,
        hdr: foundation.ZCLHeader,
        args: list[Any],
        *,
        dst_addressing: Any = None,
    ) -> None:
        """Handle incoming frame, tolerating legacy callers without dst_addressing."""
        try:
            super().handle_message(hdr, args, dst_addressing=dst_addressing)
        except TypeError:
            super().handle_message(hdr, args)


AIR_CONFIG_PROTOCOL_VERSION = 0x01
AIR_CONFIG_CMD_SET = 0x01
AIR_CONFIG_CMD_GET = 0x02
AIR_CONFIG_CMD_STATUS = 0x81
AIR_CONFIG_CMD_GET_RSP = 0x82
AIR_CONFIG_PAYLOAD_FMT = "<BHBBHBHHHH"
# The device is a sleepy end device polling every ~7s, so a write can wait up
# to one poll period before it is picked up. Retry across two full periods.
SET_CONFIG_RETRIES = 3
SET_CONFIG_RETRY_DELAY = 8.0


class AirConfigParams(t.Struct):
    """Fixed 16-byte SET_CONFIG / GET_CONFIG_RSP body used by firmware."""

    format_version: t.uint8_t
    mask: t.uint16_t
    freq: t.uint8_t
    trith: t.uint8_t
    absence_timeout: t.uint16_t
    radar_enable: t.uint8_t
    lx_interval: t.uint16_t
    sht_interval: t.uint16_t
    lx_thread1: t.uint16_t
    lx_thread2: t.uint16_t


class AirConfigStatusPayload(t.Struct):
    """CONFIG_STATUS / GET_CONFIG_RSP payload: status + 16-byte params."""

    status: t.uint8_t
    format_version: t.uint8_t
    mask: t.uint16_t
    freq: t.uint8_t
    trith: t.uint8_t
    absence_timeout: t.uint16_t
    radar_enable: t.uint8_t
    lx_interval: t.uint16_t
    sht_interval: t.uint16_t
    lx_thread1: t.uint16_t
    lx_thread2: t.uint16_t


class RadarFrequency(t.enum8):
    """Radar sample rate."""

    Freq_0_5Hz = 0
    Freq_1Hz = 1
    Freq_2Hz = 2
    Freq_4Hz = 3
    Freq_8Hz = 4


class AirConfigCluster(CustomCluster):
    """Proprietary LinknLink air/radar configuration cluster (0xFC00)."""

    cluster_id = AIR_CONFIG_CLUSTER_ID
    name = "LinknLink Air Config"
    ep_attribute = "linknlink_air_config"

    MASK_BY_ATTR_ID = {
        0x0001: 1 << 0,
        0x0002: 1 << 1,
        0x0003: 1 << 2,
        0x0004: 1 << 3,
        0x0005: 1 << 4,
        0x0006: 1 << 5,
        0x0007: 1 << 6,
        0x0008: 1 << 7,
    }
    _FIELD_ORDER = (0x0001, 0x0002, 0x0003, 0x0004, 0x0005, 0x0006, 0x0007, 0x0008)

    class AttributeDefs(BaseAttributeDefs):
        """Attributes mirroring the 0xFC00 parameter block."""

        protocol_version = ZCLAttributeDef(
            id=0x0000,
            type=t.uint8_t,
            access="r",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        freq = ZCLAttributeDef(
            id=0x0001,
            type=RadarFrequency,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        trith = ZCLAttributeDef(
            id=0x0002,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        absence_timeout = ZCLAttributeDef(
            id=0x0003,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        radar_enable = ZCLAttributeDef(
            id=0x0004,
            type=t.Bool,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        lx_interval = ZCLAttributeDef(
            id=0x0005,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        sht_interval = ZCLAttributeDef(
            id=0x0006,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        lx_thread1 = ZCLAttributeDef(
            id=0x0007,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        lx_thread2 = ZCLAttributeDef(
            id=0x0008,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=True,
            manufacturer_code=LINKNLINK_MANUFACTURER_CODE,
        )
        cluster_revision = foundation.ZCL_CLUSTER_REVISION_ATTR

    class ServerCommandDefs(BaseCommandDefs):
        """Commands accepted by the device."""

        set_config = ZCLCommandDef(
            id=AIR_CONFIG_CMD_SET,
            schema={"payload": AirConfigParams},
            is_manufacturer_specific=True,
        )
        get_config = ZCLCommandDef(
            id=AIR_CONFIG_CMD_GET,
            schema={},
            is_manufacturer_specific=True,
        )

    class ClientCommandDefs(BaseCommandDefs):
        """Responses emitted by the device."""

        config_status = ZCLCommandDef(
            id=AIR_CONFIG_CMD_STATUS,
            schema={"payload": AirConfigStatusPayload},
            is_manufacturer_specific=True,
        )
        get_config_rsp = ZCLCommandDef(
            id=AIR_CONFIG_CMD_GET_RSP,
            schema={"payload": AirConfigStatusPayload},
            is_manufacturer_specific=True,
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the air config cluster."""
        super().__init__(*args, **kwargs)
        self._rsp_event = asyncio.Event()
        self._refresh_task: asyncio.Task[None] | None = None

    def _current(self, attr_id: int, default: int = 0) -> int:
        """Return the cached integer value for an attribute or a default."""
        value = self._attr_cache.get(attr_id)
        return default if value is None else int(value)

    def _apply_params(self, format_version: int, values: tuple[int, ...]) -> None:
        """Update cached cluster attributes from unpacked parameter values."""
        if format_version != AIR_CONFIG_PROTOCOL_VERSION:
            _LOGGER.warning("Unexpected air config version %s", format_version)
        self._update_attribute(0x0000, format_version)
        for attr_id, value in zip(self._FIELD_ORDER, values, strict=True):
            self._update_attribute(attr_id, value)

    def _decode(self, data: bytes) -> None:
        """Accept either raw 16-byte params or status+params (17 bytes)."""
        if len(data) == struct.calcsize(AIR_CONFIG_PAYLOAD_FMT) + 1:
            status, data = data[0], data[1:]
            if status != foundation.Status.SUCCESS:
                _LOGGER.warning("eMotion Air config rejected: %s", status)
        if len(data) != struct.calcsize(AIR_CONFIG_PAYLOAD_FMT):
            _LOGGER.debug("Ignoring unexpected air config payload len=%s", len(data))
            return
        version, _mask, *values = struct.unpack(AIR_CONFIG_PAYLOAD_FMT, data)
        self._apply_params(version, tuple(values))

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list[Any],
        *,
        dst_addressing: Any = None,
    ) -> None:
        """Decode CONFIG_STATUS / GET_CONFIG_RSP from the device."""
        if hdr.command_id not in (AIR_CONFIG_CMD_STATUS, AIR_CONFIG_CMD_GET_RSP):
            return
        payload = None
        if args is not None:
            try:
                payload = args[0]
            except (IndexError, TypeError, KeyError):
                payload = getattr(args, "payload", None)
        if payload is None:
            return
        try:
            if (
                isinstance(payload, AirConfigStatusPayload)
                and payload.status != foundation.Status.SUCCESS
            ):
                _LOGGER.warning("eMotion Air config rejected: %s", payload.status)
            if isinstance(payload, AirConfigStatusPayload | AirConfigParams):
                self._apply_params(
                    int(payload.format_version),
                    (
                        int(payload.freq),
                        int(payload.trith),
                        int(payload.absence_timeout),
                        int(payload.radar_enable),
                        int(payload.lx_interval),
                        int(payload.sht_interval),
                        int(payload.lx_thread1),
                        int(payload.lx_thread2),
                    ),
                )
                return
            self._decode(bytes(payload))
        finally:
            self._rsp_event.set()

    async def _refresh_config(self, manufacturer: int | None = None) -> None:
        """Send GET_CONFIG and wait for the sleepy device's response."""
        self._rsp_event.clear()
        try:
            await super().command(
                AIR_CONFIG_CMD_GET,
                manufacturer=(
                    manufacturer
                    if manufacturer is not None
                    else self.endpoint.manufacturer_id
                ),
                expect_reply=False,
            )
            async with asyncio.timeout(35.0):
                await self._rsp_event.wait()
        except TimeoutError:
            _LOGGER.debug("eMotion Air GET_CONFIG response not received in time")
        except Exception:  # noqa: BLE001
            _LOGGER.debug("eMotion Air GET_CONFIG failed", exc_info=True)

    async def read_attributes(
        self,
        attributes: list[int | str],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | None = None,
        **kwargs: Any,
    ) -> Any:
        """Refresh the whole parameter block, then serve from cache."""
        if not only_cache:
            if self._refresh_task is None or self._refresh_task.done():
                self._refresh_task = asyncio.create_task(
                    self._refresh_config(manufacturer=manufacturer)
                )
            try:
                await asyncio.shield(self._refresh_task)
            finally:
                if self._refresh_task is not None and self._refresh_task.done():
                    self._refresh_task = None
        return await super().read_attributes(
            attributes,
            allow_cache=True,
            only_cache=True,
            manufacturer=manufacturer,
            **kwargs,
        )

    async def write_attributes(
        self,
        attributes: dict[int | str, Any],
        manufacturer: int | None = None,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Translate attribute writes into a SET_CONFIG command."""
        mask = 0
        values: dict[int, int] = {}
        for name_or_id, value in attributes.items():
            attr = self.find_attribute(name_or_id)
            bit = self.MASK_BY_ATTR_ID.get(attr.id)
            if bit is None:
                raise ValueError(f"{attr.name} is not writable on this cluster")
            mask |= bit
            values[attr.id] = int(value)
        if not mask:
            return [[]]

        payload = AirConfigParams(
            format_version=AIR_CONFIG_PROTOCOL_VERSION,
            mask=mask,
            freq=values.get(0x0001, self._current(0x0001)),
            trith=values.get(0x0002, self._current(0x0002)),
            absence_timeout=values.get(0x0003, self._current(0x0003)),
            radar_enable=values.get(0x0004, self._current(0x0004)),
            lx_interval=values.get(0x0005, self._current(0x0005)),
            sht_interval=values.get(0x0006, self._current(0x0006)),
            lx_thread1=values.get(0x0007, self._current(0x0007)),
            lx_thread2=values.get(0x0008, self._current(0x0008)),
        )
        _LOGGER.debug("SET_CONFIG mask=0x%04x payload=%s", mask, payload)

        # The device is a sleepy end device: the coordinator buffers the frame
        # until the next poll. Retry so a write that arrives just as the
        # buffered transaction expires still gets through.
        manuf = (
            manufacturer if manufacturer is not None else self.endpoint.manufacturer_id
        )
        last_exc: Exception | None = None
        status = foundation.Status.FAILURE
        for attempt in range(SET_CONFIG_RETRIES):
            try:
                await super().command(
                    AIR_CONFIG_CMD_SET,
                    payload,
                    manufacturer=manuf,
                    expect_reply=False,
                )
                status = foundation.Status.SUCCESS
                break
            except DeliveryError as exc:
                last_exc = exc
                _LOGGER.debug(
                    "SET_CONFIG not delivered (attempt %s/%s): %s",
                    attempt + 1,
                    SET_CONFIG_RETRIES,
                    exc,
                )
                if attempt + 1 < SET_CONFIG_RETRIES:
                    await asyncio.sleep(SET_CONFIG_RETRY_DELAY)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                _LOGGER.exception("eMotion Air SET_CONFIG failed")
                break

        if status != foundation.Status.SUCCESS:
            raise DeliveryError(
                "eMotion Air did not receive the configuration. The device may be "
                "out of range or asleep; pressing its button wakes it up "
                f"(last error: {last_exc})"
            )

        records = []
        for attr_id, value in values.items():
            self._update_attribute(attr_id, value)
            records.append(foundation.WriteAttributesStatusRecord(status, attr_id))
        return [records]


def _ep1_in_clusters(device: Any) -> set[int]:
    """Return cluster IDs present on endpoint 1's server cluster map."""
    endpoints = getattr(device, "endpoints", None) or {}
    ep = endpoints.get(1)
    if ep is None:
        return set()
    return set(getattr(ep, "in_clusters", ()) or ())


def _has_air_config_only(device: Any) -> bool:
    """Firmware V1.2.4-V1.2.6: exposes 0xFC00 without 0xFC01."""
    clusters = _ep1_in_clusters(device)
    return (
        AIR_CONFIG_CLUSTER_ID in clusters and BUTTON_ACTION_CLUSTER_ID not in clusters
    )


def _has_air_config_and_button(device: Any) -> bool:
    """Firmware >= V1.2.7: exposes both 0xFC00 and 0xFC01."""
    clusters = _ep1_in_clusters(device)
    return AIR_CONFIG_CLUSTER_ID in clusters and BUTTON_ACTION_CLUSTER_ID in clusters


def _with_air_config(builder: QuirkBuilder) -> QuirkBuilder:
    """Attach the 0xFC00 cluster replacement and its 8 config entities."""
    return (
        builder.replaces(AirConfigCluster, endpoint_id=1)
        .enum(
            AirConfigCluster.AttributeDefs.freq.name,
            RadarFrequency,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.CONFIG,
            translation_key="radar_frequency",
            fallback_name="Radar frequency",
        )
        .number(
            AirConfigCluster.AttributeDefs.trith.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            min_value=1,
            max_value=10,
            step=1,
            entity_type=EntityType.CONFIG,
            translation_key="radar_sensitivity",
            fallback_name="Radar sensitivity",
        )
        .number(
            AirConfigCluster.AttributeDefs.absence_timeout.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            min_value=0,
            max_value=510,
            step=2,
            unit=UnitOfTime.SECONDS,
            entity_type=EntityType.CONFIG,
            translation_key="radar_absence_timeout",
            fallback_name="Radar absence timeout",
        )
        .switch(
            AirConfigCluster.AttributeDefs.radar_enable.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.CONFIG,
            translation_key="radar_enable",
            fallback_name="Radar enabled",
        )
        .number(
            AirConfigCluster.AttributeDefs.lx_interval.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            min_value=2,
            max_value=60000,
            step=1,
            unit=UnitOfTime.SECONDS,
            entity_type=EntityType.CONFIG,
            translation_key="illuminance_interval",
            fallback_name="Illuminance interval",
        )
        .number(
            AirConfigCluster.AttributeDefs.sht_interval.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            min_value=10,
            max_value=60000,
            step=1,
            unit=UnitOfTime.SECONDS,
            entity_type=EntityType.CONFIG,
            translation_key="temp_humidity_interval",
            fallback_name="Temperature/humidity interval",
        )
        .number(
            AirConfigCluster.AttributeDefs.lx_thread1.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            min_value=0,
            max_value=60000,
            step=1,
            unit=LIGHT_LUX,
            entity_type=EntityType.CONFIG,
            translation_key="illuminance_threshold_low",
            fallback_name="Illuminance threshold low",
        )
        .number(
            AirConfigCluster.AttributeDefs.lx_thread2.name,
            AirConfigCluster.cluster_id,
            endpoint_id=1,
            min_value=0,
            max_value=60000,
            step=1,
            unit=LIGHT_LUX,
            entity_type=EntityType.CONFIG,
            translation_key="illuminance_threshold_high",
            fallback_name="Illuminance threshold high",
        )
    )


def _with_button_action(builder: QuirkBuilder) -> QuirkBuilder:
    """Attach the 0xFC01 button action cluster, sensor, and device triggers."""
    return (
        builder.replaces(ButtonActionCluster, endpoint_id=1)
        .enum(
            ButtonActionCluster.AttributeDefs.last_action.name,
            ButtonAction,
            ButtonActionCluster.cluster_id,
            endpoint_id=1,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.STANDARD,
            translation_key="last_action",
            fallback_name="Last action",
        )
        .device_automation_triggers(
            {
                (SHORT_PRESS, BUTTON): {COMMAND: ACTION_SINGLE, ENDPOINT_ID: 1},
                (DOUBLE_PRESS, BUTTON): {COMMAND: ACTION_DOUBLE, ENDPOINT_ID: 1},
                (TRIPLE_PRESS, BUTTON): {COMMAND: ACTION_TRIPLE, ENDPOINT_ID: 1},
                (LONG_PRESS, BUTTON): {COMMAND: ACTION_HOLD, ENDPOINT_ID: 1},
            }
        )
    )


# Match on both OTA firmware version ranges and endpoint 1's reported server
# clusters so older firmwares never receive non-existent clusters or broken
# entities (while `allow_missing=True` still allows cluster-based matching before
# `current_file_version` is read):
#   - < V1.2.4       : neither 0xFC00 nor 0xFC01 -> standard ZHA handling
#   - V1.2.4..V1.2.6 : 0xFC00 only               -> air config entities only
#   - >= V1.2.7      : 0xFC00 + 0xFC01           -> air config + button action
_with_button_action(
    _with_air_config(
        QuirkBuilder(LINKNLINK, "eMotion Air")
        .firmware_version_filter(
            min_version=FW_VERSION_BUTTON_ACTION_MIN, allow_missing=True
        )
        .filter(_has_air_config_and_button)
    )
).add_to_registry()
_with_air_config(
    QuirkBuilder(LINKNLINK, "eMotion Air")
    .firmware_version_filter(
        min_version=FW_VERSION_AIR_CONFIG_MIN,
        max_version=FW_VERSION_BUTTON_ACTION_MIN,
        allow_missing=True,
    )
    .filter(_has_air_config_only)
).add_to_registry()
