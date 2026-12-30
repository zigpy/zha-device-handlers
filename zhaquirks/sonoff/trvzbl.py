"""Sonoff TRVZBL - Zigbee Thermostatic Radiator Valve."""

import asyncio
from datetime import datetime
import logging
import time
from typing import Any
import weakref

from zha.application.helpers import write_attributes_safe
from zha.application.platforms.climate import (
    HVACMode,
    Thermostat as ZHAClimateThermostat,
)
from zha.application.platforms.number import ThermostatLocalTempCalibration
from zha.application.platforms.number.device_class import NumberMode
from zha.exceptions import ZHAException
from zigpy.exceptions import ControllerException
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    DataTypeId,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks.builder import (
    PERCENTAGE,
    EntityFilter,
    EntityType,
    NumberDeviceClass,
    QuirkBuilder,
    ReportingConfig,
    UnitOfTemperature,
    UnitOfTime,
)
from zhaquirks.builder.device import QuirkV2Device
from zhaquirks.clusters import CustomCluster

LOGGER = logging.getLogger(__name__)


SONOFF_TRVZBL_PRIVATE_CLUSTER_ID = 0xFC11
SONOFF_TRVZBL_TEMPORARY_MODE_ATTR = 0x6014
SONOFF_TRVZBL_REMOTE_LINKAGE_ATTR = 0x601E
SONOFF_TRVZBL_PANEL_LINKAGE_ENABLED_ATTR = 0xFF00
SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR = 0xFF01
SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR = 0xFF02
SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR = 0xFF03
SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_MIN_X100 = 500
SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_MAX_X100 = 3000
SONOFF_TRVZBL_REMOTE_TEMPERATURE_MIN_X100 = -3000
SONOFF_TRVZBL_REMOTE_TEMPERATURE_MAX_X100 = 10000


SONOFF_TRVZBL_REMOTE_SAMPLE_MAX_AGE_SECONDS = 120
SONOFF_TRVZBL_FETCH_WINDOW_SECONDS = 15
SONOFF_TRVZBL_REFRESH_MIN_INTERVAL_SECONDS = 30
SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS = 5
SONOFF_TRVZBL_ACTIVE_GROUP_REFRESH_SECONDS = 5
SONOFF_TRVZBL_ACTIVE_GROUP_READ_TIMEOUT_SECONDS = 30
SONOFF_TRVZBL_MODE_VERIFY_TTL_SECONDS = 30
SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS = 10
SONOFF_TRVZBL_APPLY_TRANSPORT_TIMEOUT_SECONDS = 10
_SONOFF_TRVZBL_CONTROLLER_UNAVAILABLE = object()
_SONOFF_TRVZBL_READ_STATE_ATTRS = {
    "device work mode": "_sonoff_trvzbl_device_work_mode_read_state",
    "temporary mode": "_sonoff_trvzbl_temporary_mode_read_state",
    "active schedule group": "_sonoff_trvzbl_active_schedule_group_read_state",
}


def _sonoff_trvzbl_write_succeeded(
    result: list[list[foundation.WriteAttributesStatusRecord]],
) -> bool:
    """Return whether every status in a ZCL write response is successful."""

    return bool(result) and all(
        record.status == foundation.Status.SUCCESS
        for records in result
        for record in records
    )


def _sonoff_trvzbl_success_result() -> list[
    list[foundation.WriteAttributesStatusRecord]
]:
    """Return a write-style result for operations that only touched local state."""

    return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]


def _sonoff_trvzbl_merge_write_results(*result_groups):
    """Merge write results into one status list, with failures first."""

    combined_results = [
        record
        for result_group in result_groups
        for status_group in result_group
        for record in status_group
    ]
    if not combined_results:
        return _sonoff_trvzbl_success_result()

    return [
        sorted(
            combined_results,
            key=lambda record: record.status == foundation.Status.SUCCESS,
        )
    ]


def _sonoff_trvzbl_normalize_write_attributes(cluster, attributes, manufacturer):
    """Resolve keys for local handling while retaining the original write keys."""

    normalized = {}
    original_keys = {}
    manufacturer_mismatches = {}
    for key, value in attributes.items():
        try:
            attr_def = cluster.find_attribute(key, manufacturer_code=manufacturer)
        except KeyError as exc:
            # Local attributes are also handled when a numeric ID does not match
            # the supplied manufacturer; physical keys are still forwarded unchanged.
            attr_def = cluster.find_attribute(key)
            manufacturer_mismatches[attr_def] = exc
        if attr_def in normalized:
            raise ValueError(f"Cannot write the same attribute twice: {attr_def}")
        normalized[attr_def] = value
        original_keys[attr_def] = key
    return normalized, original_keys, manufacturer_mismatches


def _sonoff_trvzbl_pop(attributes, attr_def):
    """Pop a normalized attribute given by name, id or definition."""

    found, value = _sonoff_trvzbl_peek(attributes, attr_def)
    if not found:
        return False, None
    for key in (attr_def.name, attr_def.id, attr_def):
        if key in attributes:
            attributes.pop(key)
            break
    return True, value


def _sonoff_trvzbl_peek(attributes, attr_def):
    """Look up a normalized attribute given by name, id or definition."""

    keys = [key for key in (attr_def.name, attr_def.id, attr_def) if key in attributes]
    if len(keys) > 1:
        raise ValueError(f"Cannot write the same attribute twice: {attr_def}")
    return (True, attributes[keys[0]]) if keys else (False, None)


def _sonoff_trvzbl_mode_in(value, modes) -> bool:
    """Return whether a cached/read mode value equals one of the given modes."""

    try:
        return int(value) in {int(mode) for mode in modes}
    except (TypeError, ValueError):
        return False


class Uint8ArrayPayload(bytes):
    """ZCL array payload backed by uint8 elements."""

    def __new__(cls, value: Any = b"") -> "Uint8ArrayPayload":
        """Create the payload from bytes-like values or a decoded ZCL array."""

        if value is None:
            raw_value = b""
        elif isinstance(value, cls):
            raw_value = bytes(value)
        elif isinstance(value, foundation.Array):
            if int(value.type) != int(DataTypeId.uint8):
                raise ValueError(
                    f"Expected uint8 array, got element type {value.type!r}"
                )
            raw_value = bytes(int(item) for item in value.value)
        elif isinstance(value, (bytes, bytearray, memoryview)):
            raw_value = bytes(value)
        elif isinstance(value, (list, tuple)):
            raw_value = bytes(int(item) for item in value)
        else:
            raw_value = bytes(value)

        return super().__new__(cls, raw_value)

    @classmethod
    def deserialize(cls, data: bytes) -> tuple["Uint8ArrayPayload", bytes]:
        """Deserialize an element-type/count-prefixed uint8 ZCL array."""

        if len(data) < 3:
            raise ValueError("Data is too short to contain a uint8 array payload")
        if data[0] != int(DataTypeId.uint8):
            raise ValueError(f"Expected uint8 array element type, got 0x{data[0]:02X}")

        payload_len = int.from_bytes(data[1:3], "little")
        end = 3 + payload_len
        if len(data) < end:
            raise ValueError("Data is too short for declared uint8 array payload")
        return cls(data[3:end]), data[end:]

    def serialize(self) -> bytes:
        """Serialize element bytes with the ZCL uint8 array header."""

        # Firmware expects the outer array header as part of the raw attribute value.
        payload = bytes(self)
        return (
            bytes((int(DataTypeId.uint8),))
            + len(payload).to_bytes(2, "little")
            + payload
        )


def _sonoff_trvzbl_decode_linkage(
    value: Any, item_type: int
) -> tuple[bool | None, int | None]:
    """Decode a temperature linkage item from a `0x601E` TLV."""

    raw = bytes(Uint8ArrayPayload(value))
    if len(raw) < 3 or raw[0] == 0 or raw[1] == 0 or raw[2] >= raw[1]:
        return None, None

    offset = 3
    for _ in range(raw[0]):
        # Every linkage item is encoded as a type byte, length byte, then value bytes.
        if len(raw) - offset < 2:
            return None, None
        linkage_type = raw[offset]
        value_len = raw[offset + 1]
        offset += 2
        if len(raw) - offset < value_len:
            return None, None

        if linkage_type == item_type and value_len == 3:
            bind_state = raw[offset]
            if bind_state > 0x03:
                return None, None
            temperature_x100 = int.from_bytes(
                raw[offset + 1 : offset + 3], "little", signed=True
            )
            return bind_state != 0x00, (
                temperature_x100 if bind_state in (0x01, 0x03) else None
            )

        offset += value_len

    return None, None


def _sonoff_trvzbl_decode_panel_linkage(
    value: Any,
) -> tuple[bool | None, int | None]:
    """Decode the optional `0x601E:T=0x02` target-temperature linkage TLV."""

    return _sonoff_trvzbl_decode_linkage(value, 0x02)


def _sonoff_trvzbl_encode_panel_linkage(
    bind_state: int, target_x100: int = 0
) -> Uint8ArrayPayload:
    """Encode one `0x601E:T=0x02` panel-linkage state frame."""

    if bind_state not in (0x00, 0x01, 0x02, 0x03):
        raise ValueError("panel linkage bind state must be 0-3")
    if bind_state in (0x01, 0x03) and not (
        SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_MIN_X100
        <= target_x100
        <= SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_MAX_X100
    ):
        raise ValueError("linked target temperature must be 5-30 C")

    # Unbound/offline frames must not carry a stale target temperature value.
    encoded_target_x100 = target_x100 if bind_state in (0x01, 0x03) else 0
    return Uint8ArrayPayload(
        bytes((0x01, 0x01, 0x00, 0x02, 0x03, bind_state))
        + int(encoded_target_x100).to_bytes(2, "little", signed=True)
    )


def _sonoff_trvzbl_encode_remote_temperature(
    bind_state: int, temperature_x100: int = 0
) -> Uint8ArrayPayload:
    """Encode one `0x601E:T=0x01` remote-temperature state frame."""

    if bind_state not in (0x00, 0x01, 0x02, 0x03):
        raise ValueError("remote temperature bind state must be 0-3")
    if bind_state in (0x01, 0x03) and not (
        SONOFF_TRVZBL_REMOTE_TEMPERATURE_MIN_X100
        <= temperature_x100
        <= SONOFF_TRVZBL_REMOTE_TEMPERATURE_MAX_X100
    ):
        raise ValueError("remote temperature must be between -30 and 100 C")

    # Unbound/offline frames must not carry a stale temperature value.
    encoded_temperature_x100 = temperature_x100 if bind_state in (0x01, 0x03) else 0
    return Uint8ArrayPayload(
        bytes((0x01, 0x01, 0x00, 0x01, 0x03, bind_state))
        + int(encoded_temperature_x100).to_bytes(2, "little", signed=True)
    )


def _sonoff_trvzbl_decode_remote_temperature(
    value: Any,
) -> tuple[bool | None, int | None]:
    """Decode the optional `0x601E:T=0x01` remote-temperature TLV."""

    return _sonoff_trvzbl_decode_linkage(value, 0x01)


class SonoffScreenDirection(t.enum8):
    """TRV-ZBL screen direction: 0 deg = 0x00, 180 deg = 0x02."""

    Degree_0 = 0x00
    Degree_180 = 0x02


class SonoffLowBatteryValveState(t.enum8):
    """Valve state used when the battery is too low."""

    Close = 0x00
    Open_30 = 0x1E


class SonoffTemporaryMode(t.enum8):
    """Temporary mode."""

    Boost = 0x00
    Timer = 0x01
    None_ = 0xFF


class SonoffTemporaryModeEditor(t.enum8):
    """Local editor values for temporary mode; avoids 0 as a selectable value."""

    None_ = 0x03
    Boost = 0x01
    Timer = 0x02


class SonoffSystemMode(t.enum8):
    """Thermostat system modes exposed by Zigbee2MQTT for TRV-ZBL."""

    Off = 0x00
    Auto = 0x01
    Manual = 0x04


class SonoffTRVZBLClimate(ZHAClimateThermostat):
    """Climate entity with the TRV-ZBL's heating-only system modes."""

    _SYSTEM_MODE_TO_HVAC_MODE = {
        int(SonoffSystemMode.Off): HVACMode.OFF,
        int(SonoffSystemMode.Auto): HVACMode.AUTO,
        int(SonoffSystemMode.Manual): HVACMode.HEAT,
    }
    _HVAC_MODE_TO_SYSTEM_MODE = {
        HVACMode.OFF: SonoffSystemMode.Off,
        HVACMode.AUTO: SonoffSystemMode.Auto,
        HVACMode.HEAT: SonoffSystemMode.Manual,
    }

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return the TRV-ZBL system mode as a Home Assistant mode."""
        try:
            system_mode = int(self._system_mode)
        except (TypeError, ValueError):
            return None

        return self._SYSTEM_MODE_TO_HVAC_MODE.get(system_mode)

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Return the heating-only modes supported by the TRV-ZBL."""
        return [HVACMode.OFF, HVACMode.AUTO, HVACMode.HEAT]

    @property
    def system_mode_string(self) -> str | None:
        """Return the device mode and its matching Home Assistant mode."""
        mode = self.hvac_mode
        if mode is None:
            return None
        return f"[{self._system_mode}]/{mode.value}"

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Write the matching standard ZCL system mode."""
        if hvac_mode not in self.hvac_modes:
            self.warning(
                "can't set '%s' mode. Supported modes are: %s",
                hvac_mode,
                self.hvac_modes,
            )
            return

        await write_attributes_safe(
            self._cluster,
            {
                Thermostat.AttributeDefs.system_mode.name: (
                    self._HVAC_MODE_TO_SYSTEM_MODE[hvac_mode]
                )
            },
        )
        self.maybe_emit_state_changed_event()


class SonoffDeviceWorkMode(t.enum8):
    """Device work mode reported by the private cluster."""

    Single_Fire = 0x00
    Zero_Fire = 0x01
    Frost_Protection = 0x02
    Manual = 0x03
    Schedule = 0x04
    Temporary_Manual = 0x05


SONOFF_TRVZBL_DEVICE_WORK_MODE_LOOKUP = {
    0x00: "Single Fire",
    0x01: "Zero Fire",
    0x02: "Frost Protection",
    0x03: "Manual",
    0x04: "Schedule",
    0x05: "Temporary Manual",
}


class SonoffMotorTravelCalibrationStatus(t.enum8):
    """Motor travel calibration result."""

    Failed = 0x01


class SonoffScheduleGroup(t.enum8):
    """Editable weekly schedule group."""

    Schedule_1 = 0x00
    Schedule_2 = 0x01
    Schedule_3 = 0x02


class SonoffScheduleDay(t.enum8):
    """Editable weekly schedule operating day bitmask."""

    Sunday = 0x01
    Monday = 0x02
    Tuesday = 0x04
    Wednesday = 0x08
    Thursday = 0x10
    Friday = 0x20
    Saturday = 0x40


class SonoffScheduleTime(t.enum16):
    """Editable schedule transition time in minutes after midnight."""

    # HA enum/select uses member names as option text. Keep the old 30-minute UI.
    NULL = 0xFFFF
    locals()["00:00"] = 0
    locals()["00:30"] = 30
    locals()["01:00"] = 60
    locals()["01:30"] = 90
    locals()["02:00"] = 120
    locals()["02:30"] = 150
    locals()["03:00"] = 180
    locals()["03:30"] = 210
    locals()["04:00"] = 240
    locals()["04:30"] = 270
    locals()["05:00"] = 300
    locals()["05:30"] = 330
    locals()["06:00"] = 360
    locals()["06:30"] = 390
    locals()["07:00"] = 420
    locals()["07:30"] = 450
    locals()["08:00"] = 480
    locals()["08:30"] = 510
    locals()["09:00"] = 540
    locals()["09:30"] = 570
    locals()["10:00"] = 600
    locals()["10:30"] = 630
    locals()["11:00"] = 660
    locals()["11:30"] = 690
    locals()["12:00"] = 720
    locals()["12:30"] = 750
    locals()["13:00"] = 780
    locals()["13:30"] = 810
    locals()["14:00"] = 840
    locals()["14:30"] = 870
    locals()["15:00"] = 900
    locals()["15:30"] = 930
    locals()["16:00"] = 960
    locals()["16:30"] = 990
    locals()["17:00"] = 1020
    locals()["17:30"] = 1050
    locals()["18:00"] = 1080
    locals()["18:30"] = 1110
    locals()["19:00"] = 1140
    locals()["19:30"] = 1170
    locals()["20:00"] = 1200
    locals()["20:30"] = 1230
    locals()["21:00"] = 1260
    locals()["21:30"] = 1290
    locals()["22:00"] = 1320
    locals()["22:30"] = 1350
    locals()["23:00"] = 1380
    locals()["23:30"] = 1410


# 0x0010 fault_code is uint32, but the protocol actually packs it as:
#   0x0A LL VV VV
# 0x0A is the fault marker, LL is the length, and VVVV is the fault bitmask.
SONOFF_TRVZBL_FAULT_CODE_LOOKUP = {
    0: "Temperature sensor issue",
    1: "Valve adjustment issue",
    2: "Low battery",
    3: "Low battery for firmware upgrade",
    4: "Battery status abnormal",
    5: "External temperature sensor issue",
}
SONOFF_TRVZBL_KNOWN_FAULT_CODE_MASK = sum(
    1 << bit for bit in SONOFF_TRVZBL_FAULT_CODE_LOOKUP
)
SONOFF_TRVZBL_MOTOR_TRAVEL_CALIBRATION_STATUS_LOOKUP = {
    0x00: "Normal",
    0x01: "Failed",
}


# Weekly programming uses private command 0x13 on cluster 0xFC11;
# day_of_week is a weekday bitmask rather than a numeric value from 1 to 7.
SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP = {
    0x01: "Sunday",
    0x02: "Monday",
    0x04: "Tuesday",
    0x08: "Wednesday",
    0x10: "Thursday",
    0x20: "Friday",
    0x40: "Saturday",
}
SONOFF_TRVZBL_SCHEDULE_DAY_BITS = tuple(SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP)
SONOFF_TRVZBL_SCHEDULE_GROUP_VALUES = tuple(
    int(group)
    for group in (
        SonoffScheduleGroup.Schedule_1,
        SonoffScheduleGroup.Schedule_2,
        SonoffScheduleGroup.Schedule_3,
    )
)


# The weekday bit order of 0x6008 weekly_program_state differs from scheduleGroup day_of_week
# so a separate lookup is maintained to avoid displaying enabled days incorrectly.
SONOFF_TRVZBL_WEEKLY_PROGRAM_STATE_DAY_LOOKUP = {
    0x01: "Monday",
    0x02: "Tuesday",
    0x04: "Wednesday",
    0x08: "Thursday",
    0x10: "Friday",
    0x20: "Saturday",
    0x40: "Sunday",
}
SONOFF_TRVZBL_ISO_WEEKDAY_TO_SCHEDULE_DAY = {
    1: int(SonoffScheduleDay.Monday),
    2: int(SonoffScheduleDay.Tuesday),
    3: int(SonoffScheduleDay.Wednesday),
    4: int(SonoffScheduleDay.Thursday),
    5: int(SonoffScheduleDay.Friday),
    6: int(SonoffScheduleDay.Saturday),
    7: int(SonoffScheduleDay.Sunday),
}


def _sonoff_trvzbl_today_schedule_day():
    """Return today's schedule day bit using the HA host local date."""

    return SONOFF_TRVZBL_ISO_WEEKDAY_TO_SCHEDULE_DAY.get(
        datetime.now().isoweekday(), int(SonoffScheduleDay.Sunday)
    )


# 0xF001-0xF037 are virtual attributes used internally by the quirk; they do not exist in the device protocol.
SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY = {
    0x01: 0xF001,
    0x02: 0xF002,
    0x04: 0xF003,
    0x08: 0xF004,
    0x10: 0xF005,
    0x20: 0xF006,
    0x40: 0xF007,
}
SONOFF_TRVZBL_SCHEDULE_STATUS_ATTR = 0xF008
SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR = 0xF010
SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR = 0xF011
SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR = 0xF012
SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR = 0xF013
SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR = 0xF014
SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR = 0xF015
SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR = 0xF016
SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR = 0xF017
SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS = 12
SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME = int(SonoffScheduleTime.NULL)
SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS = {
    index: 0xF020 + index - 1
    for index in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1)
}
SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS = {
    index: 0xF030 + index - 1
    for index in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1)
}
_SONOFF_TRVZBL_LOCAL_ATTRIBUTE_IDS = frozenset(
    {
        SONOFF_TRVZBL_PANEL_LINKAGE_ENABLED_ATTR,
        SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR,
        SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR,
        SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR,
        SONOFF_TRVZBL_SCHEDULE_STATUS_ATTR,
        SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR,
        SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR,
        SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR,
        SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
        SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR,
        SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR,
        SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR,
        SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR,
        *SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY.values(),
        *SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS.values(),
        *SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS.values(),
    }
)


SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS = {
    SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR: 0,
    SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR: 1,
    SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR: "not fetched",
    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR: int(SonoffTemporaryModeEditor.Timer),
    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR: 60 * 60,
    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR: 2100,
    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR: "not applied",
}
for _period in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1):
    SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS[
        SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[_period]
    ] = 0 if _period == 1 else SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS[
        SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[_period]
    ] = 500
SONOFF_TRVZBL_SCHEDULE_EDITOR_SLOT_ATTRS = (
    SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR,
    *SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS.values(),
    *SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS.values(),
)


class SonoffRawBytes(bytes):
    """Raw command payload without a length prefix."""

    def serialize(self):
        """Serialize bytes as-is."""

        return bytes(self)

    @classmethod
    def deserialize(cls, data):
        """Consume the remaining bytes as one field."""

        return cls(data), b""


class SonoffHvacMessageNotification(bytes):
    """Normalize the 0x6030 ZCL array report into bytes."""

    def __new__(cls, value=b""):
        """Accept zigpy Array objects, lists, tuples, and raw bytes."""

        if value is None:
            data = b""
        elif isinstance(value, (bytes, bytearray)):
            data = bytes(value)
        else:
            array_value = getattr(value, "value", None)
            if array_value is None:
                array_value = getattr(value, "values", None)

            if array_value is not None:
                data = bytes(int(item) for item in array_value)
            else:
                try:
                    data = bytes(int(item) for item in value)
                except TypeError:
                    data = b""

        return super().__new__(cls, data)

    def serialize(self):
        """Serialize bytes as-is."""

        return bytes(self)

    @classmethod
    def deserialize(cls, data):
        """Consume the remaining bytes as one field."""

        return cls(data), b""


def convert_sonoff_trvzbl_fault_code(value):
    """Decode the TRV-ZBL packed fault code."""

    try:
        raw_value = int(value)
    except (TypeError, ValueError):
        return "Unknown"

    if raw_value < 0 or raw_value > 0xFFFFFFFF:
        return "Unknown"

    if raw_value == 0:
        return "Normal"

    feature = (raw_value >> 24) & 0xFF
    length = (raw_value >> 16) & 0xFF
    fault_bits = raw_value & 0xFFFF
    if feature == 0x0A and length in (1, 2):
        raw_value = fault_bits

    descriptions = [
        description
        for bit, description in SONOFF_TRVZBL_FAULT_CODE_LOOKUP.items()
        if raw_value & (1 << bit)
    ]

    if not descriptions:
        return "Normal" if raw_value == 0 else "Unknown"

    if raw_value & ~SONOFF_TRVZBL_KNOWN_FAULT_CODE_MASK:
        descriptions.append("Unknown")

    return ", ".join(descriptions)


def convert_sonoff_trvzbl_motor_travel_calibration_status(value):
    """Decode the TRV-ZBL motor travel calibration status."""

    try:
        raw_value = int(value)
    except (TypeError, ValueError):
        return "Unknown"

    return SONOFF_TRVZBL_MOTOR_TRAVEL_CALIBRATION_STATUS_LOOKUP.get(
        raw_value, f"Unknown 0x{raw_value:02X}"
    )


def convert_sonoff_trvzbl_device_work_mode(value):
    """Decode the TRV-ZBL device work mode."""

    try:
        raw_value = int(getattr(value, "value", value))
    except (TypeError, ValueError):
        return "Unknown"

    return SONOFF_TRVZBL_DEVICE_WORK_MODE_LOOKUP.get(
        raw_value, f"Unknown 0x{raw_value:02X}"
    )


def convert_sonoff_trvzbl_open_window_detected(value):
    """Decode the TRV-ZBL HVAC notification payload."""

    if value is None:
        return None

    try:
        data = bytes(value)
    except TypeError:
        try:
            data = bytes(int(item) for item in value)
        except (TypeError, ValueError):
            return None

    # A manual read of 0x6030 may return an empty array b"", meaning there is currently no
    # HVAC notification to read. Treating it as Not detected is a UI compatibility choice;
    # refresh_state already avoids polling 0x6030 so valid reported state is not overwritten.
    if not data:
        return "Not detected"

    # The device reports 0x6030 as a ZCL array(0x48). The HVAC message body is:
    #   T=0x00 window-open detection notification, L=0x01, V=0x00/0x01
    # The complete array encoding seen in captures is typically: 20 03 00 00 01 00
    if len(data) >= 6 and data[0] == 0x20:
        element_count = int.from_bytes(data[1:3], "little")
        if element_count <= len(data) - 3:
            data = data[3 : 3 + element_count]

    if len(data) < 3 or data[0] != 0x00 or data[1] < 1:
        # Currently only T=0 window-open detection notifications are implemented.
        return None

    return "Detected" if data[2] == 0x01 else "Not detected"


def convert_sonoff_trvzbl_weekly_program_state(value):
    """Decode the weekly program enabled-day bitmap."""

    try:
        raw_value = int(value)
    except (TypeError, ValueError):
        return "unknown"

    days = [
        day_name
        for day_bit, day_name in SONOFF_TRVZBL_WEEKLY_PROGRAM_STATE_DAY_LOOKUP.items()
        if raw_value & day_bit
    ]
    if not days:
        return "none"

    if raw_value & ~0x7F:
        days.append("unknown")

    return ", ".join(days)


def _sonoff_trvzbl_bytes(value):
    """Return command payload bytes from zigpy decoded arguments."""

    if isinstance(value, (bytes, bytearray)):
        return bytes(value)

    if isinstance(value, (list, tuple)) and len(value) == 1:
        return _sonoff_trvzbl_bytes(value[0])

    try:
        return bytes(value)
    except TypeError:
        return b""


def _sonoff_trvzbl_format_schedule(transitions):
    """Return the compact schedule text shown in HA."""

    return " ".join(
        f"{minutes // 60:02d}:{minutes % 60:02d}/{heat_setpoint / 100:g}"
        for minutes, heat_setpoint in transitions
    )


def parse_sonoff_trvzbl_schedule_group(value):
    """Decode a TRV-ZBL private schedule group response."""

    data = _sonoff_trvzbl_bytes(value)
    if len(data) == 4 and data[1] == 0x01:
        # Write response: 01 01 active_num status; status=0x00 means the device acknowledged successfully.
        return {
            "response_type": "write",
            "schedule_type": data[0],
            "read_or_write": data[1],
            "active_num": data[2],
            "status": data[3],
            "status_name": "success" if data[3] == 0x00 else "fail",
            "raw": data.hex(" "),
        }

    if len(data) < 6:
        return None

    # Read response header:
    #   0: schedule_type, 1: read_or_write, 2: active_num,
    #   3: transition_count, 4: day_of_week bitmap, 5: mode
    schedule_type = data[0]
    read_or_write = data[1]
    active_num = data[2]
    transition_count = data[3]
    day_of_week = data[4]
    mode = data[5]

    if transition_count == 0:
        return None

    transitions = []  # (minutes, heat_setpoint_x100)
    offset = 6
    padding_seen = False
    for _ in range(transition_count):
        if offset + 4 > len(data):
            LOGGER.debug(
                "TRV-ZBL schedule response truncated: declared=%s parsed=%s raw=%s",
                transition_count,
                len(transitions),
                data.hex(" "),
            )
            return None

        minutes = int.from_bytes(data[offset : offset + 2], "little")
        heat_setpoint = int.from_bytes(
            data[offset + 2 : offset + 4], "little", signed=True
        )
        offset += 4

        if minutes >= 24 * 60:
            padding_seen = True
            continue

        if padding_seen:
            LOGGER.debug("TRV-ZBL schedule response: valid entry after padding")
            return None

        transitions.append((minutes, heat_setpoint))

    if not transitions:
        return None

    deduped_transitions = []
    for transition in transitions:
        if transition not in deduped_transitions:
            # The device has a fixed 12-slot layout and may repeat the last transition to fill remaining slots.
            deduped_transitions.append(transition)

    day_names = [
        SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP[day_bit]
        for day_bit in SONOFF_TRVZBL_SCHEDULE_DAY_BITS
        if day_of_week & day_bit
    ]

    return {
        "response_type": "read",
        "schedule_type": schedule_type,
        "read_or_write": read_or_write,
        "active_num": active_num,
        "transition_count": transition_count,
        "day_of_week": day_of_week,
        "day_name": ", ".join(day_names)
        if day_names
        else f"unknown_0x{day_of_week:02x}",
        "mode": mode,
        "schedule": _sonoff_trvzbl_format_schedule(deduped_transitions),
        "editor_transitions": transitions[:SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS],
        "raw": data.hex(" "),
    }


def _sonoff_trvzbl_uint8(value, name):
    value = int(value)
    if value < 0 or value > 0xFF:
        raise ValueError(f"{name} must be uint8")
    return value


def _sonoff_trvzbl_uint16(value, name):
    value = int(value)
    if value < 0 or value > 0xFFFF:
        raise ValueError(f"{name} must be uint16")
    return value


def _sonoff_trvzbl_int16(value, name):
    value = int(value)
    if value < -0x8000 or value > 0x7FFF:
        raise ValueError(f"{name} must be int16")
    return value


def _sonoff_trvzbl_get_attr(cluster, attrid):
    value = cluster._attr_cache.get(
        attrid, SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS.get(attrid)
    )
    if attrid == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR:
        default_day = _sonoff_trvzbl_today_schedule_day()
        if value is None:
            value = default_day
        try:
            day = int(value)
        except (TypeError, ValueError):
            day = default_day
        if day not in SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP:
            day = default_day
        if value != day:
            cluster._update_attribute(attrid, day)
        return day
    return value


def _sonoff_trvzbl_format_minutes(minutes):
    """Format schedule minutes as HH:MM."""

    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _sonoff_trvzbl_validate_schedule_times(cluster):
    """Validate local schedule editor transition order."""

    previous_time = None
    for index in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1):
        attrid = SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[index]
        transition_time = _sonoff_trvzbl_uint16(
            _sonoff_trvzbl_get_attr(cluster, attrid),
            f"schedule_period_{index}_time",
        )

        if index == 1 and transition_time == SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME:
            raise ValueError("weekly schedule time slot 1 must be 00:00")

        if transition_time == SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME:
            continue

        if transition_time >= 24 * 60:
            raise ValueError(
                f"weekly schedule time slot {index} must be below 24:00 or NULL"
            )

        if index == 1:
            if transition_time != 0:
                raise ValueError("weekly schedule time slot 1 must be 00:00")
        elif previous_time is not None and transition_time <= previous_time:
            minimum_time = previous_time + 30
            raise ValueError(
                f"weekly schedule time slot {index} must be at least "
                f"{_sonoff_trvzbl_format_minutes(minimum_time)} or NULL"
            )

        previous_time = transition_time


def _sonoff_trvzbl_make_schedule(active_num, day_bit, transitions, response_type):
    """Build a schedule dict (same shape as the parser output) for one group/day."""

    transitions = [(int(minutes), int(heat)) for minutes, heat in transitions]
    return {
        "response_type": response_type,
        "schedule_type": 0x01,
        "read_or_write": 0x01,
        "active_num": active_num,
        "transition_count": len(transitions),
        "day_of_week": day_bit,
        "day_name": SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP.get(
            day_bit, f"unknown_0x{day_bit:02x}"
        ),
        "mode": 0x01,
        "schedule": _sonoff_trvzbl_format_schedule(transitions),
        "editor_transitions": transitions,
        "raw": "",
    }


def _sonoff_trvzbl_build_editor_payload(cluster):
    """Build a schedule write payload from the local HA editor entities."""

    active_num = _sonoff_trvzbl_uint8(
        _sonoff_trvzbl_get_attr(cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR),
        "schedule_group",
    )
    day_of_week = _sonoff_trvzbl_uint8(
        _sonoff_trvzbl_get_attr(cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR),
        "schedule_operating_day",
    )
    transitions = []
    previous_time = -1
    for index in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1):
        transition_time = _sonoff_trvzbl_uint16(
            _sonoff_trvzbl_get_attr(
                cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[index]
            ),
            f"schedule_period_{index}_time",
        )
        if index == 1 and transition_time == SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME:
            raise ValueError("weekly schedule time slot 1 must be 00:00")

        if transition_time == SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME:
            continue
        if transition_time >= 24 * 60:
            raise ValueError(f"schedule_period_{index}_time must be below 1440")
        if transition_time <= previous_time:
            raise ValueError("schedule period times must be strictly increasing")

        heat_setpoint = _sonoff_trvzbl_int16(
            _sonoff_trvzbl_get_attr(
                cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[index]
            ),
            f"schedule_period_{index}_temperature",
        )
        if heat_setpoint < 500 or heat_setpoint > 3000:
            raise ValueError(f"schedule_period_{index}_temperature must be 5.0-30.0 C")

        transitions.append((transition_time, heat_setpoint))
        previous_time = transition_time

    if not transitions:
        raise ValueError("weekly schedule time slot 1 must be 00:00")

    if transitions[0][0] != 0:
        raise ValueError("the first schedule period must start at 00:00")

    payload = bytes((0x01, 0x01, active_num, len(transitions), day_of_week, 0x01))
    for transition_time, heat_setpoint in transitions:
        payload += transition_time.to_bytes(2, "little")
        payload += heat_setpoint.to_bytes(2, "little", signed=True)

    return payload, active_num, day_of_week, transitions


def _sonoff_trvzbl_update_editor_from_schedule(
    cluster, schedule, force=False, *, publish_success_status=True
):
    """Populate the local schedule editor from a decoded schedule."""

    transitions = schedule.get("editor_transitions") or []
    if not transitions:
        return False

    selected_day = _sonoff_trvzbl_uint8(
        _sonoff_trvzbl_get_attr(cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR),
        "schedule_editor_day",
    )
    selected_group = _sonoff_trvzbl_uint8(
        _sonoff_trvzbl_get_attr(cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR),
        "schedule_editor_group",
    )
    if (
        schedule["active_num"] != selected_group
        or not schedule["day_of_week"] & selected_day
    ):
        LOGGER.debug(
            "TRV-ZBL schedule editor ignored group=%s day=0x%02x "
            "selected_group=%s selected_day=0x%02x",
            schedule["active_num"],
            schedule["day_of_week"],
            selected_group,
            selected_day,
        )
        return False

    in_fetch_window = time.monotonic() <= cluster._sonoff_trvzbl_fetch_deadline
    if (
        not force
        and in_fetch_window
        and cluster._sonoff_trvzbl_fetch_editor_revision is not None
        and cluster._sonoff_trvzbl_editor_revision
        != cluster._sonoff_trvzbl_fetch_editor_revision
    ):
        LOGGER.debug(
            "TRV-ZBL schedule editor changed after fetch; response not applied"
        )
        return False

    if not force and cluster._sonoff_trvzbl_editor_dirty and not in_fetch_window:
        LOGGER.debug("TRV-ZBL schedule editor has unsaved edits; response not applied")
        return False

    editor_transitions = []
    previous_minutes = None
    for minutes, heat_setpoint in transitions[
        :SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS
    ]:
        if minutes == previous_minutes:
            break
        editor_transitions.append((minutes, heat_setpoint))
        previous_minutes = minutes

    if any(minutes % 30 for minutes, _ in editor_transitions):
        cluster._sonoff_trvzbl_editor_loaded_key = None
        _sonoff_trvzbl_reset_editor_slots(cluster)
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
            "unsupported times (not 30 min steps)",
        )
        LOGGER.warning(
            "TRV-ZBL schedule contains times outside the 30-minute editor grid: %s",
            schedule.get("schedule"),
        )
        return False

    cluster._update_attribute(
        SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR,
        min(len(editor_transitions), SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS),
    )

    for index, (minutes, heat_setpoint) in enumerate(editor_transitions, start=1):
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[index],
            _sonoff_trvzbl_uint16(minutes, f"schedule_period_{index}_time"),
        )
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[index],
            _sonoff_trvzbl_int16(heat_setpoint, f"schedule_period_{index}_temperature"),
        )

    for index in range(
        len(editor_transitions) + 1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1
    ):
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[index],
            SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME,
        )
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[index],
            _sonoff_trvzbl_int16(500, f"schedule_period_{index}_temperature"),
        )

    cluster._sonoff_trvzbl_editor_loaded_key = (selected_group, selected_day)
    cluster._sonoff_trvzbl_editor_dirty = False
    if publish_success_status:
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
            "loaded from cache" if force else "fetch loaded",
        )
    return True


def _sonoff_trvzbl_schedule_cache(cluster):
    """Return the per-group/day cache of received schedule snapshots."""

    cache = getattr(cluster, "_sonoff_trvzbl_schedule_cache", None)
    if cache is None:
        cache = {}
        setattr(cluster, "_sonoff_trvzbl_schedule_cache", cache)
    return cache


def _sonoff_trvzbl_cache_schedule(cluster, schedule):
    """Store decoded schedule data for every day included in the response."""

    cache = _sonoff_trvzbl_schedule_cache(cluster)
    for day_bit in SONOFF_TRVZBL_SCHEDULE_DAY_BITS:
        if not schedule["day_of_week"] & day_bit:
            continue
        key = (schedule["active_num"], day_bit)
        cached_schedule = dict(schedule)
        cached_schedule["day_of_week"] = day_bit
        cached_schedule["day_name"] = SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP[day_bit]
        cache[key] = cached_schedule


def _sonoff_trvzbl_publish_schedule(cluster, schedule):
    """Publish schedule data for every day included in a response."""

    for day_bit, attrid in SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY.items():
        if schedule["day_of_week"] & day_bit:
            cluster._update_attribute(attrid, schedule["schedule"])


def _sonoff_trvzbl_reset_editor_slots(cluster):
    """Blank the editor slots so stale values of another day are never shown."""

    for attrid in SONOFF_TRVZBL_SCHEDULE_EDITOR_SLOT_ATTRS:
        cluster._update_attribute(
            attrid, SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS[attrid]
        )


def _sonoff_trvzbl_invalidate_group(cluster, group):
    """Forget cached schedules of a group whose device state is no longer known."""

    cache = _sonoff_trvzbl_schedule_cache(cluster)
    for key in [key for key in cache if key[0] == group]:
        del cache[key]
    cluster._sonoff_trvzbl_editor_loaded_key = None
    cluster._sonoff_trvzbl_confirmed_fetch_key = None


def _sonoff_trvzbl_load_cached_schedule(cluster):
    """Reload editor fields from the selected group/day cache, if there is one."""

    group = _sonoff_trvzbl_uint8(
        _sonoff_trvzbl_get_attr(cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR),
        "schedule_editor_group",
    )
    day = _sonoff_trvzbl_uint8(
        _sonoff_trvzbl_get_attr(cluster, SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR),
        "schedule_editor_day",
    )
    if getattr(cluster, "_sonoff_trvzbl_confirmed_fetch_key", None) == (
        group,
        day,
    ) and cluster._sonoff_trvzbl_editor_loaded_key == (group, day):
        return
    cluster._sonoff_trvzbl_editor_loaded_key = None
    cluster._sonoff_trvzbl_editor_dirty = False

    schedule = _sonoff_trvzbl_schedule_cache(cluster).get((group, day))
    if schedule is None:
        _sonoff_trvzbl_reset_editor_slots(cluster)
        cluster._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, "not fetched"
        )
        return

    if _sonoff_trvzbl_update_editor_from_schedule(cluster, schedule, force=True):
        LOGGER.debug(
            "TRV-ZBL schedule editor loaded cached group=%s day=0x%02x",
            group,
            day,
        )


class _SonoffScheduleEditorPreview:
    """Stage schedule editor updates without emitting attribute events."""

    def __init__(self, cluster):
        self._attr_cache = {
            attrid: cluster._attr_cache.get(attrid, default)
            for attrid, default in SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS.items()
        }
        self._attr_cache[SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR] = (
            cluster._attr_cache.get(SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR)
        )
        self._sonoff_trvzbl_schedule_cache = cluster._sonoff_trvzbl_schedule_cache
        self._sonoff_trvzbl_editor_loaded_key = cluster._sonoff_trvzbl_editor_loaded_key
        self._sonoff_trvzbl_confirmed_fetch_key = (
            cluster._sonoff_trvzbl_confirmed_fetch_key
        )
        self._sonoff_trvzbl_editor_dirty = cluster._sonoff_trvzbl_editor_dirty
        self._sonoff_trvzbl_editor_revision = cluster._sonoff_trvzbl_editor_revision
        self._sonoff_trvzbl_fetch_deadline = cluster._sonoff_trvzbl_fetch_deadline
        self._sonoff_trvzbl_fetch_editor_revision = (
            cluster._sonoff_trvzbl_fetch_editor_revision
        )

    def _update_attribute(self, attrid, value):
        self._attr_cache[attrid] = value


def _sonoff_trvzbl_editor_day(value):
    """Normalize an editor day in the same way as an ordinary editor write."""
    default_day = _sonoff_trvzbl_today_schedule_day()
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default_day
    return value if value in SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP else default_day


def _sonoff_trvzbl_validate_editor_write(cluster, attributes, editor_defs):
    """Validate the final editor state before publishing any part of a write."""
    defs = cluster.AttributeDefs
    found_group, group = _sonoff_trvzbl_peek(attributes, defs.schedule_editor_group)
    changes = [
        (attr_def, value)
        for attr_def in editor_defs
        for found, value in [_sonoff_trvzbl_peek(attributes, attr_def)]
        if found
    ]
    if not any(
        attr_def.id != SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR for attr_def, _ in changes
    ):
        return

    preview = _SonoffScheduleEditorPreview(cluster)
    if found_group:
        group = _sonoff_trvzbl_uint8(group, "schedule_group")
        if group not in SONOFF_TRVZBL_SCHEDULE_GROUP_VALUES:
            raise ValueError("schedule_group must be 0, 1 or 2")
        old_group = _sonoff_trvzbl_get_attr(
            preview, SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR
        )
        preview._update_attribute(SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR, group)
        if old_group != group:
            _sonoff_trvzbl_load_cached_schedule(preview)

    for attr_def, value in changes:
        if attr_def.id == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR:
            value = _sonoff_trvzbl_editor_day(value)
            old_day = _sonoff_trvzbl_get_attr(preview, attr_def.id)
            preview._update_attribute(attr_def.id, value)
            if old_day != value:
                _sonoff_trvzbl_load_cached_schedule(preview)
        else:
            preview._update_attribute(attr_def.id, value)

    _sonoff_trvzbl_validate_schedule_times(preview)


async def _sonoff_trvzbl_read_attribute_once(cluster_ref, attr_name, label, attempt):
    """Read one uncached attribute, returning None when the read should stop."""

    cluster = cluster_ref()
    if cluster is None or not cluster._sonoff_trvzbl_is_alive():
        LOGGER.debug("TRV-ZBL %s read skipped: device is gone", label)
        return None

    try:
        if label == "active schedule group":
            deadline = (
                time.monotonic() + SONOFF_TRVZBL_ACTIVE_GROUP_READ_TIMEOUT_SECONDS
            )
            read_timeout = asyncio.timeout(max(0, deadline - time.monotonic()))
            try:
                async with read_timeout:
                    success, failure = await cluster.read_attributes(
                        [attr_name], allow_cache=False
                    )
            except TimeoutError as exc:
                if read_timeout.expired():
                    raise TimeoutError("active schedule group read timed out") from exc
                raise
            if read_timeout.expired() or time.monotonic() >= deadline:
                raise TimeoutError("active schedule group read timed out")
        else:
            success, failure = await cluster.read_attributes(
                [attr_name], allow_cache=False
            )
    except ControllerException:
        LOGGER.debug(
            "TRV-ZBL %s read skipped: ApplicationController is not running", label
        )
        return _SONOFF_TRVZBL_CONTROLLER_UNAVAILABLE
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("TRV-ZBL %s read attempt %s failed: %s", label, attempt, exc)
        return False

    if attr_name in success:
        if attr_name == cluster.AttributeDefs.temporary_mode.name:
            cluster._sonoff_trvzbl_mode_verified_at = time.monotonic()
        LOGGER.info(
            "TRV-ZBL %s read success on attempt %s: %s",
            label,
            attempt,
            success[attr_name],
        )
        return True

    LOGGER.info(
        "TRV-ZBL %s read attempt %s no value: success=%s failure=%s",
        label,
        attempt,
        success,
        failure,
    )
    return False


async def _sonoff_trvzbl_read_coordinator(cluster_ref, state):
    """Coordinate delayed and priority reads without overlap."""

    attempts = 0
    attempts_write_generation = state["priority_write_generation"]
    label = state["label"]
    attr_name = state["attr_name"]

    try:
        while True:
            if (
                state["priority"]
                and state["priority_write_generation"] != attempts_write_generation
            ):
                attempts = 0
                attempts_write_generation = state["priority_write_generation"]

            state["wake_event"].clear()
            delay = state["due_at"] - time.monotonic()
            if delay > 0:
                try:
                    await asyncio.wait_for(state["wake_event"].wait(), timeout=delay)
                    continue
                except TimeoutError:
                    pass

            if state["due_at"] > time.monotonic():
                continue

            read_started_at = time.monotonic()
            write_generation_at_read_start = state["priority_write_generation"]
            state["read_in_progress"] = True
            try:
                if label == "active schedule group":
                    active_cluster = cluster_ref()
                    if active_cluster is None:
                        return
                    async with active_cluster._sonoff_trvzbl_op_lock:
                        result = await _sonoff_trvzbl_read_attribute_once(
                            cluster_ref, attr_name, label, attempts + 1
                        )
                    del active_cluster
                else:
                    result = await _sonoff_trvzbl_read_attribute_once(
                        cluster_ref, attr_name, label, attempts + 1
                    )
            finally:
                state["read_in_progress"] = False
            if result is None:
                return

            if (
                state["priority"]
                and state["priority_write_generation"] != write_generation_at_read_start
            ):
                attempts = 0
                attempts_write_generation = state["priority_write_generation"]

            if result is _SONOFF_TRVZBL_CONTROLLER_UNAVAILABLE:
                if not state["priority"]:
                    return

                attempts += 1
                if attempts >= 3:
                    LOGGER.warning(
                        "TRV-ZBL %s read stopped after %s attempts while "
                        "ApplicationController was unavailable",
                        label,
                        attempts,
                    )
                    return

                now = time.monotonic()
                retry_deadline = max(
                    now + state["retry_delay"],
                    state["last_priority_write_at"]
                    + SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS,
                )
                state["due_at"] = retry_deadline
                state["next_bounded_read_at"] = max(
                    state["next_bounded_read_at"], retry_deadline
                )
                continue

            now = time.monotonic()
            attempts += 1
            if result:
                attempts = 0

            if state["priority"]:
                latest_write = state["last_priority_write_at"]
                final_read = (
                    latest_write is not None
                    and read_started_at
                    >= latest_write + SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS
                    and state["priority_write_generation"]
                    == write_generation_at_read_start
                )
                if final_read and result:
                    return

                if not result and attempts >= 3:
                    LOGGER.warning(
                        "TRV-ZBL %s read failed after %s attempts; keeping current value",
                        label,
                        attempts,
                    )
                    if final_read:
                        return
                    attempts = 0

                if final_read:
                    state["due_at"] = now + state["retry_delay"]
                    state["next_bounded_read_at"] = state["due_at"]
                    continue

                state["next_bounded_read_at"] = (
                    now + SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS
                )

                trailing_deadline = (
                    state["last_priority_write_at"]
                    + SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS
                )
                state["due_at"] = min(trailing_deadline, state["next_bounded_read_at"])
                if attempts:
                    state["due_at"] = min(
                        state["due_at"],
                        now + state["retry_delay"],
                    )
                continue

            if result:
                return
            if attempts >= 3:
                LOGGER.warning(
                    "TRV-ZBL %s read failed after %s attempts; keeping current value",
                    label,
                    attempts,
                )
                return

            state["due_at"] = now + state["retry_delay"]
    finally:
        cluster = cluster_ref()
        if cluster is not None:
            state_attr = _SONOFF_TRVZBL_READ_STATE_ATTRS[label]
            if getattr(cluster, state_attr) is state:
                setattr(cluster, state_attr, None)
            task = asyncio.current_task()
            if cluster._sonoff_trvzbl_read_tasks.get(label) is task:
                cluster._sonoff_trvzbl_read_tasks.pop(label, None)


class SonoffThermostat(CustomCluster, Thermostat):
    """Thermostat cluster with TRV-ZBL system modes."""

    class AttributeDefs(Thermostat.AttributeDefs):
        """Define TRV-ZBL-specific thermostat attribute types."""

        # The standard Thermostat.system_mode attribute ID is unchanged; only its enum type is replaced.
        system_mode = ZCLAttributeDef(
            id=Thermostat.AttributeDefs.system_mode.id,
            type=SonoffSystemMode,
            zcl_type=DataTypeId.enum8,
            access=Thermostat.AttributeDefs.system_mode.access,
            mandatory=Thermostat.AttributeDefs.system_mode.mandatory,
            manufacturer_code=Thermostat.AttributeDefs.system_mode.manufacturer_code,
        )
        min_heat_setpoint_limit = ZCLAttributeDef(
            id=Thermostat.AttributeDefs.min_heat_setpoint_limit.id,
            type=t.int16s,
            mandatory=Thermostat.AttributeDefs.min_heat_setpoint_limit.mandatory,
            manufacturer_code=Thermostat.AttributeDefs.min_heat_setpoint_limit.manufacturer_code,
        )
        max_heat_setpoint_limit = ZCLAttributeDef(
            id=Thermostat.AttributeDefs.max_heat_setpoint_limit.id,
            type=t.int16s,
            mandatory=Thermostat.AttributeDefs.max_heat_setpoint_limit.mandatory,
            manufacturer_code=Thermostat.AttributeDefs.max_heat_setpoint_limit.manufacturer_code,
        )

    def _sonoff_trvzbl_private_cluster(self):
        """Return the paired private cluster, if present."""

        return getattr(self.endpoint, "in_clusters", {}).get(
            SONOFF_TRVZBL_PRIVATE_CLUSTER_ID
        )

    async def _is_boost_mode_active(self) -> bool | None:
        """Return Boost state, or None when the private cluster is unavailable."""

        private_cluster = self._sonoff_trvzbl_private_cluster()
        if private_cluster is None:
            LOGGER.warning(
                "TRV-ZBL could not verify temporary mode before setpoint write: "
                "private cluster 0xFC11 is not available"
            )
            return None

        return await private_cluster.sonoff_trvzbl_is_boost_active()

    async def sonoff_trvzbl_send_setpoint_signal(
        self, setpoint=None, manufacturer=None, **kwargs
    ):
        """Send a setpoint write signal so the device exits temporary mode."""

        setpoint_attr = self.AttributeDefs.occupied_heating_setpoint
        if setpoint is None:
            setpoint = self._attr_cache.get(setpoint_attr.id)
        if setpoint is None:
            success, _ = await self.read_attributes(
                [setpoint_attr.name], allow_cache=False, manufacturer=manufacturer
            )
            setpoint = success.get(setpoint_attr.name)
            if setpoint is None:
                setpoint = success.get(setpoint_attr.id)

        if setpoint is None:
            raise ValueError("cannot determine the current occupied_heating_setpoint")

        setpoint = _sonoff_trvzbl_int16(setpoint, "occupied_heating_setpoint")
        result = await super().write_attributes(
            {setpoint_attr.name: setpoint}, manufacturer=manufacturer, **kwargs
        )
        if not _sonoff_trvzbl_write_succeeded(result):
            raise ValueError(
                f"device rejected occupied_heating_setpoint write: {result}"
            )
        self._update_attribute(setpoint_attr.id, setpoint)
        return setpoint

    async def write_attributes(self, attributes, manufacturer=None, **kwargs):
        """Block HA target-temperature writes while device is in Boost mode."""

        normalized, _, manufacturer_mismatches = (
            _sonoff_trvzbl_normalize_write_attributes(self, attributes, manufacturer)
        )
        if manufacturer_mismatches:
            raise next(iter(manufacturer_mismatches.values()))
        setpoint_attr = self.AttributeDefs.occupied_heating_setpoint
        system_mode_attr = self.AttributeDefs.system_mode
        touches_setpoint, _ = _sonoff_trvzbl_peek(normalized, setpoint_attr)
        touches_system_mode, _ = _sonoff_trvzbl_peek(normalized, system_mode_attr)
        if touches_setpoint:
            boost_active = await self._is_boost_mode_active()
            if boost_active is True:
                raise ValueError(
                    "occupied_heating_setpoint cannot be changed while Boost mode is active"
                )

        result = await super().write_attributes(
            attributes, manufacturer=manufacturer, **kwargs
        )

        if touches_setpoint and _sonoff_trvzbl_write_succeeded(result):
            private_cluster = self._sonoff_trvzbl_private_cluster()
            if private_cluster is not None:
                private_cluster.sonoff_trvzbl_on_setpoint_written()
        if touches_system_mode and _sonoff_trvzbl_write_succeeded(result):
            private_cluster = self._sonoff_trvzbl_private_cluster()
            if private_cluster is not None:
                private_cluster._sonoff_trvzbl_schedule_device_work_mode_read(
                    delay=SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS,
                    priority=True,
                )
        return result


class CustomSonoffCluster(CustomCluster):
    """Custom Sonoff cluster."""

    # SONOFF TRV-ZBL advanced features are exposed through vendor-specific cluster 0xFC11.
    cluster_id = SONOFF_TRVZBL_PRIVATE_CLUSTER_ID

    def __init__(self, *args, **kwargs):
        """Initialize the private cluster and its local editor state."""
        super().__init__(*args, **kwargs)

        self._sonoff_trvzbl_tasks = set()
        self._sonoff_trvzbl_read_tasks = {}
        self._sonoff_trvzbl_last_read_scheduled = {}
        self._sonoff_trvzbl_device_work_mode_read_state = None
        self._sonoff_trvzbl_temporary_mode_read_state = None
        self._sonoff_trvzbl_active_schedule_group_read_state = None

        self._sonoff_trvzbl_op_lock = asyncio.Lock()

        self._sonoff_trvzbl_pre_temporary_state = None
        self._sonoff_trvzbl_remote_sample_time = None
        self._sonoff_trvzbl_mode_verified_at = None
        self._sonoff_trvzbl_temporary_mode_editor_dirty = False

        self._sonoff_trvzbl_schedule_cache = {}
        self._sonoff_trvzbl_uncertain_schedule_groups = set()
        self._sonoff_trvzbl_editor_loaded_key = None
        self._sonoff_trvzbl_confirmed_fetch_key = None
        self._sonoff_trvzbl_editor_dirty = False
        self._sonoff_trvzbl_editor_revision = 0
        self._sonoff_trvzbl_fetch_editor_revision = None
        self._sonoff_trvzbl_fetch_deadline = 0.0
        self._sonoff_trvzbl_fetch_request_key = None
        self._sonoff_trvzbl_fetch_state = None
        self._sonoff_trvzbl_pending_apply = None

        for attrid, value in SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS.items():
            self._update_attribute(attrid, value)
        self._update_attribute(
            SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR,
            _sonoff_trvzbl_today_schedule_day(),
        )
        self._update_attribute(
            self.AttributeDefs.temporary_mode.id, SonoffTemporaryMode.None_
        )
        self._sonoff_trvzbl_schedule_temporary_mode_read(delay=60)
        self._sonoff_trvzbl_schedule_device_work_mode_read(delay=60)

    def get(self, key, default=None):
        """Return cached attributes, falling back to local editor defaults."""
        try:
            attr_def = self.find_attribute(key)
        except KeyError:
            return default

        value = super().get(key)
        if value is not None:
            return value

        if attr_def.id == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR:
            return _sonoff_trvzbl_today_schedule_day()

        return SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS.get(attr_def.id, default)

    def _update_attribute(self, attrid, value):
        """Keep local editor and linkage mirrors in sync with device state."""

        super()._update_attribute(attrid, value)
        if attrid == self.AttributeDefs.temporary_mode.id:
            self._sonoff_trvzbl_mode_verified_at = None
            try:
                mode = int(value)
            except (TypeError, ValueError):
                return

            editor_mode = None
            if mode == int(SonoffTemporaryMode.Boost):
                editor_mode = SonoffTemporaryModeEditor.Boost
            elif mode == int(SonoffTemporaryMode.Timer):
                editor_mode = SonoffTemporaryModeEditor.Timer
            elif mode == int(SonoffTemporaryMode.None_):
                editor_mode = SonoffTemporaryModeEditor.None_

            if (
                editor_mode is not None
                and self._attr_cache.get(SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR)
                == editor_mode
            ):
                self._sonoff_trvzbl_temporary_mode_editor_dirty = False
            if (
                editor_mode is not None
                and not self._sonoff_trvzbl_temporary_mode_editor_dirty
            ):
                super()._update_attribute(
                    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR, editor_mode
                )
        elif attrid == self.AttributeDefs.remote_attribute_linkage.id:
            enabled, target_x100 = _sonoff_trvzbl_decode_panel_linkage(value)
            if enabled is not None:
                super()._update_attribute(
                    SONOFF_TRVZBL_PANEL_LINKAGE_ENABLED_ATTR, enabled
                )
                if enabled and target_x100 is not None:
                    super()._update_attribute(
                        SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR,
                        target_x100,
                    )

            remote_enabled, remote_temperature_x100 = (
                _sonoff_trvzbl_decode_remote_temperature(value)
            )
            if remote_enabled is not None:
                # T=0x01 state 0x02 remains selected but is currently offline.
                super()._update_attribute(
                    SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR, remote_enabled
                )
                if remote_temperature_x100 is not None:
                    super()._update_attribute(
                        SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR,
                        remote_temperature_x100,
                    )

    def _sonoff_trvzbl_is_alive(self):
        """Return False once the owning device was removed from the controller."""

        device = getattr(getattr(self, "endpoint", None), "device", None)
        if device is None:
            return False
        application = getattr(device, "application", None)
        if application is None:
            return False
        try:
            return device.ieee in application.devices
        except Exception:  # noqa: BLE001 - never let a liveness probe raise
            return True

    def _sonoff_trvzbl_start_task(self, coro):
        """Create a tracked task, or return None when no loop is running."""

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            LOGGER.debug("TRV-ZBL background read not scheduled: no running loop")
            return None

        task = self.endpoint.device.create_task(coro)
        self._sonoff_trvzbl_tasks.add(task)
        task.add_done_callback(self._sonoff_trvzbl_tasks.discard)
        return task

    def sonoff_trvzbl_cancel_tasks(self):
        """Cancel every pending background read of this cluster."""

        self._sonoff_trvzbl_finish_fetch(
            self._sonoff_trvzbl_fetch_state, "fetch unconfirmed"
        )
        for task in list(self._sonoff_trvzbl_tasks):
            task.cancel()
        self._sonoff_trvzbl_tasks.clear()
        self._sonoff_trvzbl_read_tasks.clear()
        self._sonoff_trvzbl_device_work_mode_read_state = None
        self._sonoff_trvzbl_temporary_mode_read_state = None
        self._sonoff_trvzbl_active_schedule_group_read_state = None

    def _sonoff_trvzbl_finish_fetch(self, state, status=None):
        """Retire a fetch only if it is still the active generation."""

        if state is None or self._sonoff_trvzbl_fetch_state is not state:
            return
        self._sonoff_trvzbl_fetch_state = None
        self._sonoff_trvzbl_fetch_request_key = None
        self._sonoff_trvzbl_fetch_deadline = 0.0
        self._sonoff_trvzbl_fetch_editor_revision = None
        task = state.get("task")
        if (
            task is not None
            and task is not asyncio.current_task(loop=task.get_loop())
            and not task.done()
        ):
            task.cancel()
        if (
            status is not None
            and self.get(SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
            == "fetch sent"
        ):
            self._update_attribute(
                SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, status
            )

    async def _sonoff_trvzbl_expire_fetch(self, state):
        """Expire an unanswered fetch without disturbing a newer operation."""

        try:
            await asyncio.sleep(max(0, state["deadline"] - time.monotonic()))
        finally:
            self._sonoff_trvzbl_finish_fetch(state, "fetch unconfirmed")

    def _sonoff_trvzbl_schedule_read(
        self, kind, attr_def, delay, min_interval=0.0, priority=False
    ):
        """Schedule a delayed read of one attribute, at most one per kind."""

        task = self._sonoff_trvzbl_read_tasks.get(kind)
        if task is not None and not task.done():
            state = getattr(self, _SONOFF_TRVZBL_READ_STATE_ATTRS[kind])
            if priority and state is not None:
                now = time.monotonic()
                if not state["priority"]:
                    state["priority"] = True
                    state["next_bounded_read_at"] = (
                        now + SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS
                    )
                    state["retry_delay"] = (
                        SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS
                    )
                state["last_priority_write_at"] = now
                state["priority_write_generation"] += 1
                if not state["read_in_progress"]:
                    if state["next_bounded_read_at"] < now and state["due_at"] > now:
                        state["next_bounded_read_at"] = state["due_at"]
                    state["due_at"] = min(
                        state["due_at"],
                        state["next_bounded_read_at"],
                        now + SONOFF_TRVZBL_DEVICE_WORK_MODE_REFRESH_SECONDS,
                    )
                state["wake_event"].set()
                self._sonoff_trvzbl_last_read_scheduled[kind] = now
            return

        now = time.monotonic()
        last = self._sonoff_trvzbl_last_read_scheduled.get(kind)
        if not priority and last is not None and now - last < min_interval:
            return

        state = {
            "label": kind,
            "attr_name": attr_def.name,
            "wake_event": asyncio.Event(),
            "due_at": now + delay,
            "retry_delay": delay,
            "priority": priority,
            "last_priority_write_at": now if priority else None,
            "priority_write_generation": 1 if priority else 0,
            "next_bounded_read_at": now + delay if priority else None,
            "read_in_progress": False,
        }
        coroutine = _sonoff_trvzbl_read_coordinator(weakref.ref(self), state)

        task = self._sonoff_trvzbl_start_task(coroutine)
        if task is not None:
            self._sonoff_trvzbl_read_tasks[kind] = task
            self._sonoff_trvzbl_last_read_scheduled[kind] = now
            setattr(self, _SONOFF_TRVZBL_READ_STATE_ATTRS[kind], state)

    def _sonoff_trvzbl_schedule_temporary_mode_read(
        self, delay=60, min_interval=0.0, priority=False
    ):
        """Schedule a delayed read of the current temporary mode."""

        self._sonoff_trvzbl_schedule_read(
            "temporary mode",
            self.AttributeDefs.temporary_mode,
            delay,
            min_interval,
            priority,
        )

    def _sonoff_trvzbl_schedule_device_work_mode_read(
        self, delay=60, min_interval=0.0, priority=False
    ):
        """Schedule a delayed read of the current device work mode."""

        self._sonoff_trvzbl_schedule_read(
            "device work mode",
            self.AttributeDefs.device_work_mode,
            delay,
            min_interval,
            priority,
        )

    async def sonoff_trvzbl_is_boost_active(self) -> bool | None:
        """Return the Boost state, or None when it cannot be verified."""

        attr = self.AttributeDefs.temporary_mode
        verified_at = self._sonoff_trvzbl_mode_verified_at
        if (
            verified_at is not None
            and time.monotonic() - verified_at <= SONOFF_TRVZBL_MODE_VERIFY_TTL_SECONDS
        ):
            value = self._attr_cache.get(attr.id)
            if value is None:
                LOGGER.warning(
                    "TRV-ZBL could not verify temporary mode before setpoint write: "
                    "cached value is missing"
                )
                return None
            return _sonoff_trvzbl_mode_in(value, (SonoffTemporaryMode.Boost,))

        try:
            success, _ = await self.read_attributes([attr.name], allow_cache=False)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "TRV-ZBL could not verify temporary mode before setpoint write: %s",
                exc,
            )
            return None

        value = success.get(attr.name, success.get(attr.id))
        if value is None:
            LOGGER.warning(
                "TRV-ZBL could not verify temporary mode before setpoint write: "
                "read returned no value"
            )
            return None

        self._update_attribute(attr.id, value)
        self._sonoff_trvzbl_mode_verified_at = time.monotonic()
        return _sonoff_trvzbl_mode_in(value, (SonoffTemporaryMode.Boost,))

    def sonoff_trvzbl_on_setpoint_written(self):
        """End temporary mode after a standard setpoint write outside Boost."""

        self._sonoff_trvzbl_pre_temporary_state = None
        self._sonoff_trvzbl_schedule_temporary_mode_read(delay=5, priority=True)
        self._sonoff_trvzbl_schedule_device_work_mode_read(delay=5, priority=True)

    async def _sonoff_trvzbl_raw_write(
        self, attributes, what, manufacturer=None, **kwargs
    ):
        """Write real attributes and raise when the device rejects any of them."""

        result = await super().write_attributes(
            attributes, manufacturer=manufacturer, **kwargs
        )
        if not _sonoff_trvzbl_write_succeeded(result):
            raise ValueError(
                f"TRV-ZBL {what} write was rejected by the device: {result}"
            )
        return result

    async def _sonoff_trvzbl_capture_pre_temporary_state(self, manufacturer=None):
        """Cache the state that should be restored when temporary mode exits."""

        mode_attr = self.AttributeDefs.temporary_mode
        mode = self._attr_cache.get(mode_attr.id)
        try:
            success, _ = await self.read_attributes(
                [mode_attr.name], allow_cache=False, manufacturer=manufacturer
            )
            fresh = success.get(mode_attr.name, success.get(mode_attr.id))
            if fresh is not None:
                mode = fresh
                self._update_attribute(mode_attr.id, fresh)
                self._sonoff_trvzbl_mode_verified_at = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            LOGGER.debug("TRV-ZBL temporary mode verification read failed: %s", exc)

        if _sonoff_trvzbl_mode_in(
            mode, (SonoffTemporaryMode.Boost, SonoffTemporaryMode.Timer)
        ):
            return

        thermostat_cluster = getattr(self.endpoint, "in_clusters", {}).get(
            SonoffThermostat.cluster_id
        )
        if thermostat_cluster is None:
            return

        setpoint_attr = SonoffThermostat.AttributeDefs.occupied_heating_setpoint
        system_mode_attr = SonoffThermostat.AttributeDefs.system_mode
        setpoint = thermostat_cluster._attr_cache.get(setpoint_attr.id)
        system_mode = thermostat_cluster._attr_cache.get(system_mode_attr.id)

        missing = []
        if setpoint is None:
            missing.append(setpoint_attr.name)
        if system_mode is None:
            missing.append(system_mode_attr.name)
        if missing:
            try:
                success, _ = await thermostat_cluster.read_attributes(
                    missing, allow_cache=False, manufacturer=manufacturer
                )
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("TRV-ZBL pre-temporary state read failed: %s", exc)
                success = {}
            if setpoint is None:
                setpoint = success.get(
                    setpoint_attr.name, success.get(setpoint_attr.id)
                )
            if system_mode is None:
                system_mode = success.get(
                    system_mode_attr.name, success.get(system_mode_attr.id)
                )

        self._sonoff_trvzbl_pre_temporary_state = {
            "occupied_heating_setpoint": setpoint,
            "system_mode": system_mode,
        }
        LOGGER.info(
            "TRV-ZBL captured pre-temporary state: occupied_heating_setpoint=%s "
            "system_mode=%s",
            setpoint,
            system_mode,
        )

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        # 0xFC11 is the SONOFF TRV-ZBL private cluster. The attributes below are based on the protocol documentation
        # and cover child lock, window detection, valve parameters, temporary mode, weekly programming, and more.
        child_lock = ZCLAttributeDef(
            id=0x0000,
            type=t.Bool,
            manufacturer_code=None,
        )
        # fault_code is a read-only diagnostic bitmask. The converter maps its bits to text.
        fault_code = ZCLAttributeDef(
            id=0x0010,
            type=t.uint32_t,
            access="r",
            manufacturer_code=None,
        )
        device_work_mode = ZCLAttributeDef(
            id=0x0018,
            type=SonoffDeviceWorkMode,
            zcl_type=DataTypeId.uint8,
            access="r",
            manufacturer_code=None,
        )
        screen_direction = ZCLAttributeDef(
            id=0x0021,
            type=SonoffScreenDirection,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        open_window = ZCLAttributeDef(
            id=0x6000,
            type=t.Bool,
            manufacturer_code=None,
        )
        # Temperature attributes are stored in 0.01 deg C units; QuirkBuilder exposes them with multiplier=0.01.
        frost_protection_temperature = ZCLAttributeDef(
            id=0x6002,
            type=t.int16s,
            manufacturer_code=None,
        )

        # Valve mechanical/voltage diagnostic attributes are reported by the device and are usually read-only.
        idle_steps = ZCLAttributeDef(
            id=0x6003,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        closing_steps = ZCLAttributeDef(
            id=0x6004,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_opening_limit_voltage = ZCLAttributeDef(
            id=0x6005,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_closing_limit_voltage = ZCLAttributeDef(
            id=0x6006,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )
        valve_motor_running_voltage = ZCLAttributeDef(
            id=0x6007,
            type=t.uint16_t,
            access="r",
            manufacturer_code=None,
        )

        # Weekly programming and mode-related attributes. 0x6008 is the enabled-day bitmap;
        # 0x601D is the current active schedule group; the actual schedule data uses command 0x13.
        weekly_program_state = ZCLAttributeDef(
            id=0x6008,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        manual_mode_temperature = ZCLAttributeDef(
            id=0x6009,
            type=t.int16s,
            manufacturer_code=None,
        )
        auto_mode_temperature = ZCLAttributeDef(
            id=0x600A,
            type=t.int16s,
            manufacturer_code=None,
        )
        valve_opening_degree = ZCLAttributeDef(
            id=0x600B,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        valve_closing_degree = ZCLAttributeDef(
            id=0x600C,
            type=t.uint8_t,
            manufacturer_code=None,
        )

        temperature_control_accuracy = ZCLAttributeDef(
            id=0x6011,
            type=t.int16s,
            manufacturer_code=None,
        )
        temperature_trigger_of_valve_closing = ZCLAttributeDef(
            id=0x6012,
            type=t.int16s,
            manufacturer_code=None,
        )
        temperature_control_mode = ZCLAttributeDef(
            id=0x6013,
            type=t.enum8,
            manufacturer_code=None,
        )

        # Temporary mode is represented by three attributes:
        # 0x6014 is the mode, 0x6015 is the duration in seconds, and 0x6016 is the timer-mode target temperature.
        temporary_mode = ZCLAttributeDef(
            id=SONOFF_TRVZBL_TEMPORARY_MODE_ATTR,
            type=SonoffTemporaryMode,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        temporary_mode_duration = ZCLAttributeDef(
            id=0x6015,
            type=t.uint32_t,
            manufacturer_code=None,
        )
        timer_mode_target_temperature = ZCLAttributeDef(
            id=0x6016,
            type=t.int16s,
            manufacturer_code=None,
        )
        low_battery_valve_state = ZCLAttributeDef(
            id=0x601C,
            type=SonoffLowBatteryValveState,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        weekly_schedule_active_num = ZCLAttributeDef(
            id=0x601D,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        # 0x601E is the device's actual remote-linkage array.
        remote_attribute_linkage = ZCLAttributeDef(
            id=SONOFF_TRVZBL_REMOTE_LINKAGE_ATTR,
            type=Uint8ArrayPayload,
            zcl_type=DataTypeId.array,
            access="rw",
            manufacturer_code=None,
        )

        # 0x6030 is a notification array and should not be polled as frequently as stable state attributes.
        hvac_message_notification = ZCLAttributeDef(
            id=0x6030,
            type=SonoffHvacMessageNotification,
            zcl_type=DataTypeId.array,
            access="r",
            manufacturer_code=None,
        )
        heat_percentage_hour = ZCLAttributeDef(
            id=0x6033,
            type=t.uint8_t,
            access="r",
            manufacturer_code=None,
        )
        motor_travel_calibration = ZCLAttributeDef(
            id=0x6036,
            type=t.Bool,
            access="w",
            manufacturer_code=None,
        )
        motor_travel_calibration_status = ZCLAttributeDef(
            id=0x6037,
            type=SonoffMotorTravelCalibrationStatus,
            zcl_type=DataTypeId.uint8,
            access="rp",
            manufacturer_code=None,
        )

        # 0xFF00 onward are ZHA-local virtual attributes and do not consume any device private-protocol attributes.
        panel_linkage_enabled = ZCLAttributeDef(
            id=SONOFF_TRVZBL_PANEL_LINKAGE_ENABLED_ATTR,
            type=t.Bool,
            manufacturer_code=None,
        )
        panel_linkage_target_temperature = ZCLAttributeDef(
            id=SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR,
            type=t.int16s,
            manufacturer_code=None,
        )
        external_temperature_input = ZCLAttributeDef(
            id=SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR,
            type=t.int16s,
            manufacturer_code=None,
        )
        external_temperature_sensor = ZCLAttributeDef(
            id=SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR,
            type=t.Bool,
            manufacturer_code=None,
        )

        # The 0xF00x attributes below are local virtual attributes that hold scheduleGroup read-back data.
        # They are not real device attributes, so they are read-only and updated only by _update_attribute().
        weekly_schedule_sunday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x01],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_monday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x02],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_tuesday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x04],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_wednesday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x08],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_thursday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x10],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_friday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x20],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_saturday = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_ATTR_BY_DAY[0x40],
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        weekly_schedule_status = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_STATUS_ATTR,
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        temporary_mode_editor_mode = ZCLAttributeDef(
            id=SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            type=SonoffTemporaryModeEditor,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        temporary_mode_editor_duration = ZCLAttributeDef(
            id=SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR,
            type=t.uint32_t,
            manufacturer_code=None,
        )
        temporary_mode_editor_target_temperature = ZCLAttributeDef(
            id=SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR,
            type=t.int16s,
            manufacturer_code=None,
        )
        temporary_mode_editor_apply_status = ZCLAttributeDef(
            id=SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR,
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )
        schedule_editor_group = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR,
            type=SonoffScheduleGroup,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        schedule_editor_day = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR,
            type=SonoffScheduleDay,
            zcl_type=DataTypeId.uint8,
            manufacturer_code=None,
        )
        schedule_editor_period_count = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        schedule_editor_apply_status = ZCLAttributeDef(
            id=SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
            type=t.CharacterString,
            access="r",
            manufacturer_code=None,
        )

        for _period in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1):
            locals()[f"schedule_period_{_period}_time"] = ZCLAttributeDef(
                id=SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[_period],
                type=SonoffScheduleTime,
                zcl_type=DataTypeId.enum16,
                manufacturer_code=None,
            )
            locals()[f"schedule_period_{_period}_temperature"] = ZCLAttributeDef(
                id=SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[_period],
                type=t.int16s,
                manufacturer_code=None,
            )
        del _period

    class ServerCommandDefs(BaseCommandDefs):
        """Commands sent from HA to the device."""

        # Raw entry point for weekly schedule command 0x13.
        schedule_group_raw = ZCLCommandDef(
            id=0x13,
            schema={"data": SonoffRawBytes},
            manufacturer_code=None,
        )

    class ClientCommandDefs(BaseCommandDefs):
        """Commands sent from the device to HA."""

        schedule_group_response = ZCLCommandDef(
            id=0x13,
            schema={"data": SonoffRawBytes},
            manufacturer_code=None,
        )

    async def schedule_apply(self, expect_reply=False):
        """Write the schedule currently configured in the local editor."""

        async with self._sonoff_trvzbl_op_lock:
            group = _sonoff_trvzbl_uint8(
                _sonoff_trvzbl_get_attr(self, SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR),
                "schedule_group",
            )
            day = _sonoff_trvzbl_uint8(
                _sonoff_trvzbl_get_attr(self, SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR),
                "schedule_operating_day",
            )
            selected_key = (group, day)
            if (
                self._sonoff_trvzbl_editor_loaded_key != selected_key
                or self._sonoff_trvzbl_confirmed_fetch_key != selected_key
            ):
                self._update_attribute(
                    SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, "not fetched"
                )
                raise ZHAException(
                    "Schedule fetch cannot be confirmed; Schedule apply is unavailable."
                )

            payload, active_num, day_of_week, transitions = (
                _sonoff_trvzbl_build_editor_payload(self)
            )
            ack = asyncio.get_running_loop().create_future()
            pending = {
                "active_num": active_num,
                "day_of_week": day_of_week,
                "transitions": transitions,
                "future": ack,
                "verify": active_num in self._sonoff_trvzbl_uncertain_schedule_groups,
                "readback_requested": False,
            }
            self._sonoff_trvzbl_pending_apply = pending
            self._update_attribute(
                SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, "apply sent"
            )
            deadline = time.monotonic() + SONOFF_TRVZBL_APPLY_TRANSPORT_TIMEOUT_SECONDS
            transport_timeout = asyncio.timeout(max(0, deadline - time.monotonic()))
            try:
                async with transport_timeout:
                    await self.schedule_group_raw(
                        data=payload, expect_reply=expect_reply
                    )
                    if transport_timeout.expired() or time.monotonic() >= deadline:
                        raise TimeoutError("schedule apply transport timed out")
                    if pending["verify"]:
                        pending["readback_requested"] = True
                        await self.schedule_group_raw(
                            data=bytes((0x01, 0x00, active_num)), expect_reply=False
                        )
                if transport_timeout.expired() or time.monotonic() >= deadline:
                    raise TimeoutError("schedule apply transport timed out")
            except asyncio.CancelledError:
                if not ack.done():
                    self._sonoff_trvzbl_pending_apply = None
                    self._sonoff_trvzbl_uncertain_schedule_groups.add(active_num)
                    _sonoff_trvzbl_invalidate_group(self, active_num)
                    self._update_attribute(
                        SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
                        "apply unconfirmed",
                    )
                raise
            except Exception:
                if not ack.done():
                    self._sonoff_trvzbl_pending_apply = None
                    self._sonoff_trvzbl_uncertain_schedule_groups.add(active_num)
                    _sonoff_trvzbl_invalidate_group(self, active_num)
                    self._update_attribute(
                        SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
                        "apply unconfirmed"
                        if (
                            pending["verify"]
                            or transport_timeout.expired()
                            or time.monotonic() >= deadline
                        )
                        else "apply failed",
                    )
                raise
            LOGGER.info(
                "TRV-ZBL schedule editor apply: active=%s day=0x%02x "
                "transitions=%s payload=%s",
                active_num,
                day_of_week,
                transitions,
                payload.hex(" "),
            )
            try:
                status = await asyncio.wait_for(
                    ack, SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS
                )
            except (TimeoutError, asyncio.CancelledError):
                if not ack.done() or ack.cancelled():
                    self._sonoff_trvzbl_pending_apply = None
                    self._sonoff_trvzbl_uncertain_schedule_groups.add(active_num)
                    _sonoff_trvzbl_invalidate_group(self, active_num)
                    self._update_attribute(
                        SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
                        "apply unconfirmed",
                    )
                raise
            if status is None:
                raise ValueError("schedule readback cannot be confirmed")
            if status != 0x00:
                raise ValueError("the device rejected the weekly schedule write")

    async def schedule_fetch(self, expect_reply=False):
        """Read the schedule group selected in the local editor."""

        async with self._sonoff_trvzbl_op_lock:
            active_num = _sonoff_trvzbl_uint8(
                _sonoff_trvzbl_get_attr(self, SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR),
                "schedule_group",
            )
            selected_day = _sonoff_trvzbl_uint8(
                _sonoff_trvzbl_get_attr(self, SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR),
                "schedule_operating_day",
            )
            payload = bytes((0x01, 0x00, active_num))
            self._sonoff_trvzbl_finish_fetch(self._sonoff_trvzbl_fetch_state)
            self._sonoff_trvzbl_editor_loaded_key = None
            self._sonoff_trvzbl_confirmed_fetch_key = None
            self._sonoff_trvzbl_fetch_request_key = (active_num, selected_day)
            self._sonoff_trvzbl_fetch_editor_revision = (
                self._sonoff_trvzbl_editor_revision
            )
            deadline = time.monotonic() + SONOFF_TRVZBL_FETCH_WINDOW_SECONDS
            self._sonoff_trvzbl_fetch_deadline = deadline
            state = {"deadline": deadline, "response_received": False}
            self._sonoff_trvzbl_fetch_state = state
            task = self._sonoff_trvzbl_start_task(
                self._sonoff_trvzbl_expire_fetch(state)
            )
            state["task"] = task
            if task is not None:
                task.add_done_callback(
                    lambda _: self._sonoff_trvzbl_finish_fetch(
                        state, "fetch unconfirmed"
                    )
                )
            self._update_attribute(
                SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, "fetch sent"
            )
            transport_timeout = asyncio.timeout(max(0, deadline - time.monotonic()))
            try:
                async with transport_timeout:
                    await self.schedule_group_raw(
                        data=payload, expect_reply=expect_reply
                    )
                if transport_timeout.expired() or time.monotonic() >= deadline:
                    raise TimeoutError("schedule fetch transport timed out")
            except asyncio.CancelledError:
                if not state["response_received"]:
                    self._sonoff_trvzbl_finish_fetch(state, "fetch unconfirmed")
                raise
            except TimeoutError:
                if not state["response_received"]:
                    self._sonoff_trvzbl_finish_fetch(
                        state,
                        "fetch unconfirmed"
                        if transport_timeout.expired() or time.monotonic() >= deadline
                        else "fetch failed",
                    )
                raise
            except Exception:
                if not state["response_received"]:
                    self._sonoff_trvzbl_finish_fetch(
                        state,
                        "fetch unconfirmed"
                        if transport_timeout.expired() or time.monotonic() >= deadline
                        else "fetch failed",
                    )
                raise
            LOGGER.info(
                "TRV-ZBL schedule editor fetch: active=%s selected_day=0x%02x payload=%s",
                active_num,
                selected_day,
                payload.hex(" "),
            )

    async def temporary_mode_apply(self, expect_reply=False):
        """Apply the locally edited temporary mode settings to the device."""

        await asyncio.sleep(0.2)

        async with self._sonoff_trvzbl_op_lock:
            exit_requested = (
                self.get(SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR)
                == SonoffTemporaryModeEditor.None_
            )
            try:
                await self._sonoff_trvzbl_temporary_mode_apply_locked(expect_reply)
            except Exception:
                self._update_attribute(
                    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR,
                    "exit failed" if exit_requested else "apply failed",
                )
                raise
            else:
                self._sonoff_trvzbl_temporary_mode_editor_dirty = False

    async def _sonoff_trvzbl_temporary_mode_apply_locked(self, expect_reply):
        editor_mode = _sonoff_trvzbl_uint8(
            _sonoff_trvzbl_get_attr(
                self, SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_MODE_ATTR
            ),
            "temporary_mode",
        )
        if editor_mode == int(SonoffTemporaryModeEditor.Boost):
            mode = int(SonoffTemporaryMode.Boost)
        elif editor_mode == int(SonoffTemporaryModeEditor.Timer):
            mode = int(SonoffTemporaryMode.Timer)
        elif editor_mode == int(SonoffTemporaryModeEditor.None_):
            await self._sonoff_trvzbl_temporary_mode_exit_locked(
                expect_reply=expect_reply
            )
            return
        else:
            raise ValueError("temporary_mode must be None, Boost or Timer")
        duration_seconds = int(
            _sonoff_trvzbl_get_attr(
                self, SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR
            )
        )
        target_temperature = _sonoff_trvzbl_int16(
            _sonoff_trvzbl_get_attr(
                self,
                SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR,
            ),
            "timer_mode_target_temperature",
        )

        if duration_seconds < 0:
            raise ValueError("temporary_mode_duration must not be negative")
        if duration_seconds % 60 != 0:
            raise ValueError(
                "temporary_mode_duration must be a whole number of minutes"
            )

        await self._sonoff_trvzbl_capture_pre_temporary_state()

        duration_attr = self.AttributeDefs.temporary_mode_duration
        mode_attr = self.AttributeDefs.temporary_mode
        if mode == int(SonoffTemporaryMode.Boost):
            max_seconds = 180 * 60
            if duration_seconds > max_seconds:
                duration_seconds = max_seconds
                self._update_attribute(
                    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR,
                    duration_seconds,
                )
            if duration_seconds == 0:
                await self._sonoff_trvzbl_raw_write(
                    {
                        duration_attr.name: duration_seconds,
                        mode_attr.name: mode,
                    },
                    "Boost",
                )
                self._update_attribute(duration_attr.id, duration_seconds)
                self._update_attribute(mode_attr.id, mode)
                LOGGER.info("TRV-ZBL Boost apply sent zero duration")
            else:
                # Firmware workaround: force a duration refresh by
                # writing a different duration together with the mode first.
                alternate_duration = (
                    duration_seconds + 60
                    if duration_seconds < max_seconds
                    else duration_seconds - 60
                )
                await self._sonoff_trvzbl_raw_write(
                    {
                        duration_attr.name: alternate_duration,
                        mode_attr.name: mode,
                    },
                    "Boost",
                )
                self._update_attribute(duration_attr.id, alternate_duration)
                self._update_attribute(mode_attr.id, mode)
                await self._sonoff_trvzbl_raw_write(
                    {duration_attr.name: duration_seconds}, "Boost duration"
                )
                self._update_attribute(duration_attr.id, duration_seconds)
                LOGGER.info(
                    "TRV-ZBL Boost apply forced duration refresh: alternate=%s target=%s",
                    alternate_duration,
                    duration_seconds,
                )
        else:
            max_seconds = 1440 * 60
            if duration_seconds > max_seconds:
                raise ValueError(
                    "temporary_mode_duration must be 0-1440 minutes while Timer mode is active"
                )
            if target_temperature < 500 or target_temperature > 3000:
                raise ValueError("timer_mode_target_temperature must be 5-30 C")
            await self._sonoff_trvzbl_raw_write(
                {
                    self.AttributeDefs.timer_mode_target_temperature.name: target_temperature,
                },
                "Timer target temperature",
            )
            self._update_attribute(
                self.AttributeDefs.timer_mode_target_temperature.id, target_temperature
            )
            await self._sonoff_trvzbl_raw_write(
                {duration_attr.name: duration_seconds}, "Timer duration"
            )
            self._update_attribute(duration_attr.id, duration_seconds)
            await self._sonoff_trvzbl_raw_write({mode_attr.name: mode}, "Timer mode")
            self._update_attribute(mode_attr.id, mode)
        self._update_attribute(
            SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR, "apply sent"
        )
        LOGGER.info(
            "TRV-ZBL temporary mode apply: mode=%s duration_seconds=%s target_temperature=%s",
            mode,
            duration_seconds,
            target_temperature,
        )

    async def temporary_mode_exit(self, expect_reply=False):
        """Exit temporary mode by sending the current thermostat setpoint."""

        async with self._sonoff_trvzbl_op_lock:
            try:
                await self._sonoff_trvzbl_temporary_mode_exit_locked(
                    expect_reply=expect_reply
                )
            except Exception:
                self._update_attribute(
                    SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR,
                    "exit failed",
                )
                raise

    async def _sonoff_trvzbl_temporary_mode_exit_locked(self, expect_reply=False):
        thermostat_cluster = getattr(self.endpoint, "in_clusters", {}).get(
            SonoffThermostat.cluster_id
        )
        if thermostat_cluster is None:
            raise ValueError("thermostat cluster is not available")

        pre_state = self._sonoff_trvzbl_pre_temporary_state or {}
        restore_setpoint = pre_state.get("occupied_heating_setpoint")
        restore_system_mode = pre_state.get("system_mode")

        setpoint = await thermostat_cluster.sonoff_trvzbl_send_setpoint_signal(
            setpoint=restore_setpoint
        )
        restored_system_mode = False
        if restore_system_mode is not None:
            system_mode_attr = SonoffThermostat.AttributeDefs.system_mode
            try:
                await asyncio.sleep(0.2)
                result = await thermostat_cluster.write_attributes(
                    {system_mode_attr.name: restore_system_mode}
                )
                if not _sonoff_trvzbl_write_succeeded(result):
                    raise ValueError(f"device rejected system_mode write: {result}")
                thermostat_cluster._update_attribute(
                    system_mode_attr.id, restore_system_mode
                )
                restored_system_mode = True
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning(
                    "TRV-ZBL temporary mode exit: failed to restore system_mode=%s: %s",
                    restore_system_mode,
                    exc,
                )
                self._sonoff_trvzbl_schedule_temporary_mode_read(delay=5, priority=True)
                self._sonoff_trvzbl_schedule_device_work_mode_read(
                    delay=5, priority=True
                )
                raise
        self._sonoff_trvzbl_temporary_mode_editor_dirty = False
        self._update_attribute(
            self.AttributeDefs.temporary_mode.id, SonoffTemporaryMode.None_
        )
        self._update_attribute(self.AttributeDefs.temporary_mode_duration.id, 0)
        self._update_attribute(SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 0)
        self._update_attribute(
            SONOFF_TRVZBL_TEMPORARY_MODE_EDITOR_APPLY_STATUS_ATTR, "exit sent"
        )
        self._sonoff_trvzbl_schedule_temporary_mode_read(delay=5)
        self._sonoff_trvzbl_schedule_device_work_mode_read(delay=5)
        if restore_system_mode is None or restored_system_mode:
            self._sonoff_trvzbl_pre_temporary_state = None
        LOGGER.info(
            "TRV-ZBL temporary mode exit: sent occupied_heating_setpoint=%s "
            "restore_system_mode=%s",
            setpoint,
            restore_system_mode,
        )

    async def _sonoff_trvzbl_write_panel_linkage(
        self, bind_state, target_x100=0, manufacturer=None, **kwargs
    ):
        """Write and mirror one acknowledged 0x601E panel linkage state."""

        payload = _sonoff_trvzbl_encode_panel_linkage(int(bind_state), int(target_x100))
        result = await super().write_attributes(
            {self.AttributeDefs.remote_attribute_linkage.name: payload},
            manufacturer=manufacturer,
            **kwargs,
        )
        if not _sonoff_trvzbl_write_succeeded(result):
            LOGGER.warning(
                "TRV-ZBL panel linkage write was not acknowledged: state=%s target=%s",
                bind_state,
                target_x100,
            )
            return result

        self._update_attribute(self.AttributeDefs.remote_attribute_linkage.id, payload)
        LOGGER.info(
            "TRV-ZBL panel linkage write: state=%s target_temperature=%s",
            bind_state,
            int(target_x100) if bind_state in (0x01, 0x03) else None,
        )
        return result

    async def _sonoff_trvzbl_write_remote_temperature(
        self, bind_state, temperature_x100=0, manufacturer=None, **kwargs
    ):
        """Write one remote-temperature state through `0x601E:T=0x01`."""

        payload = _sonoff_trvzbl_encode_remote_temperature(
            int(bind_state), int(temperature_x100)
        )
        result = await super().write_attributes(
            {self.AttributeDefs.remote_attribute_linkage.name: payload},
            manufacturer=manufacturer,
            **kwargs,
        )
        if not _sonoff_trvzbl_write_succeeded(result):
            LOGGER.warning(
                "TRV-ZBL remote temperature write was not acknowledged: state=%s temperature=%s",
                bind_state,
                temperature_x100,
            )
            return result

        if bind_state in (0x01, 0x03):
            self._sonoff_trvzbl_remote_sample_time = time.monotonic()
        self._update_attribute(self.AttributeDefs.remote_attribute_linkage.id, payload)
        LOGGER.info(
            "TRV-ZBL remote temperature write: state=%s temperature=%s",
            bind_state,
            temperature_x100 if bind_state in (0x01, 0x03) else None,
        )
        return result

    def _sonoff_trvzbl_fresh_remote_sample(self):
        """Return the cached remote sample only if it is recent enough, else None."""

        sample = self._attr_cache.get(SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR)
        sample_time = self._sonoff_trvzbl_remote_sample_time
        if sample is None or sample_time is None:
            return None
        if time.monotonic() - sample_time > SONOFF_TRVZBL_REMOTE_SAMPLE_MAX_AGE_SECONDS:
            return None
        return int(sample)

    async def read_attributes(
        self,
        attributes,
        allow_cache=False,
        only_cache=False,
        manufacturer=None,
        **kwargs,
    ):
        """Return local virtual attributes from cache instead of reading the device."""

        success = {}
        failure = {}
        remaining = []
        seen = set()
        for attr in attributes:
            try:
                attr_def = self.find_attribute(attr, manufacturer_code=manufacturer)
            except KeyError:
                remaining.append(attr)
                continue
            if attr_def in seen:
                raise ValueError(
                    f"Cannot read the same attribute twice in the same call: {attr_def}"
                )
            seen.add(attr_def)
            attrid = attr_def.id
            if attrid in _SONOFF_TRVZBL_LOCAL_ATTRIBUTE_IDS:
                default = (
                    False
                    if attrid
                    in (
                        SONOFF_TRVZBL_PANEL_LINKAGE_ENABLED_ATTR,
                        SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR,
                    )
                    else (
                        _sonoff_trvzbl_today_schedule_day()
                        if attrid == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR
                        else SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS.get(attrid)
                    )
                )
                value = self._attr_cache.get(attrid, default)
                if attrid == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR:
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        value = default
                    if value not in SONOFF_TRVZBL_SCHEDULE_DAY_LOOKUP:
                        value = default
                    self._update_attribute(attrid, value)
                success[attr] = value
            else:
                remaining.append(attr)

        if remaining:
            real_success, real_failure = await super().read_attributes(
                remaining,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
            success.update(real_success)
            failure.update(real_failure)

        return success, failure

    async def write_attributes(self, attributes, manufacturer=None, **kwargs):
        """Handle local virtual attributes before forwarding real writes."""

        async with self._sonoff_trvzbl_op_lock:
            return await self._sonoff_trvzbl_write_attributes_locked(
                attributes, manufacturer, **kwargs
            )

    async def _sonoff_trvzbl_write_attributes_locked(  # noqa: C901
        self, attributes, manufacturer=None, **kwargs
    ):
        """Apply virtual editor writes and forward device-backed attributes."""
        defs = self.AttributeDefs
        (
            remaining_attributes,
            original_keys,
            manufacturer_mismatches,
        ) = _sonoff_trvzbl_normalize_write_attributes(self, attributes, manufacturer)
        for attr_def, error in manufacturer_mismatches.items():
            if attr_def.id in _SONOFF_TRVZBL_LOCAL_ATTRIBUTE_IDS:
                continue
            if attr_def == defs.temporary_mode and int(
                remaining_attributes[attr_def]
            ) == int(SonoffTemporaryMode.None_):
                continue
            raise error
        for attr_def in remaining_attributes:
            if (
                attr_def.id in _SONOFF_TRVZBL_LOCAL_ATTRIBUTE_IDS
                and not attr_def.access & foundation.ZCLAttributeAccess.Write
            ):
                raise ValueError(f"{attr_def.name} is a read-only local attribute")
        results = []

        found_mode, written_temporary_mode = _sonoff_trvzbl_peek(
            remaining_attributes, defs.temporary_mode
        )
        found_duration, written_duration = _sonoff_trvzbl_peek(
            remaining_attributes, defs.temporary_mode_duration
        )

        target_temporary_mode = (
            written_temporary_mode
            if found_mode
            else self._attr_cache.get(defs.temporary_mode.id)
        )
        target_duration = (
            written_duration
            if found_duration
            else self._attr_cache.get(defs.temporary_mode_duration.id)
        )

        if (
            (found_mode or found_duration)
            and target_temporary_mode is not None
            and target_duration is not None
        ):
            duration_seconds = int(target_duration)
            if duration_seconds < 0:
                raise ValueError("temporary_mode_duration must not be negative")
            if duration_seconds % 60 != 0:
                raise ValueError(
                    "temporary_mode_duration must be a whole number of minutes"
                )

            mode_value = int(target_temporary_mode)
            if mode_value == int(SonoffTemporaryMode.Boost):
                if duration_seconds > 180 * 60:
                    raise ValueError(
                        "temporary_mode_duration must be 0-180 minutes "
                        "while Boost mode is active"
                    )
            elif mode_value == int(SonoffTemporaryMode.Timer):
                if duration_seconds > 1440 * 60:
                    raise ValueError(
                        "temporary_mode_duration must be 0-1440 minutes "
                        "while Timer mode is active"
                    )

        editor_defs = [defs.schedule_editor_day, defs.schedule_editor_period_count]
        for period in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1):
            editor_defs.append(getattr(defs, f"schedule_period_{period}_time"))
            editor_defs.append(getattr(defs, f"schedule_period_{period}_temperature"))
        _sonoff_trvzbl_validate_editor_write(self, remaining_attributes, editor_defs)

        # Validate every linkage value before the first device-backed write.
        # In particular, schedule-group activation below must not succeed if
        # a later panel/remote-temperature write would fail during encoding.
        found_panel_target, panel_target = _sonoff_trvzbl_peek(
            remaining_attributes, defs.panel_linkage_target_temperature
        )
        found_panel_enabled, panel_enabled = _sonoff_trvzbl_peek(
            remaining_attributes, defs.panel_linkage_enabled
        )
        if found_panel_enabled and not bool(panel_enabled):
            _sonoff_trvzbl_encode_panel_linkage(0x00)
        elif found_panel_target:
            _sonoff_trvzbl_encode_panel_linkage(0x01, int(panel_target))
        elif found_panel_enabled:
            cached_panel_target = self._attr_cache.get(
                SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR
            )
            _sonoff_trvzbl_encode_panel_linkage(
                0x01 if cached_panel_target is not None else 0x02,
                int(cached_panel_target or 0),
            )

        found_remote_temp, remote_temp = _sonoff_trvzbl_peek(
            remaining_attributes, defs.external_temperature_input
        )
        found_remote_enabled, remote_enabled = _sonoff_trvzbl_peek(
            remaining_attributes, defs.external_temperature_sensor
        )
        if found_remote_enabled:
            if bool(remote_enabled):
                remote_sample = (
                    int(remote_temp)
                    if found_remote_temp
                    else self._sonoff_trvzbl_fresh_remote_sample()
                )
                _sonoff_trvzbl_encode_remote_temperature(
                    0x01 if remote_sample is not None else 0x02,
                    int(remote_sample or 0),
                )
            else:
                _sonoff_trvzbl_encode_remote_temperature(0x00)
        elif found_remote_temp and self._attr_cache.get(
            SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR, False
        ):
            _sonoff_trvzbl_encode_remote_temperature(0x01, int(remote_temp))

        found, value = _sonoff_trvzbl_pop(
            remaining_attributes, defs.schedule_editor_group
        )
        if found:
            active_num = _sonoff_trvzbl_uint8(value, "schedule_group")
            if active_num not in SONOFF_TRVZBL_SCHEDULE_GROUP_VALUES:
                raise ValueError("schedule_group must be 0, 1 or 2")
            active_attr = defs.weekly_schedule_active_num
            old_group = self._attr_cache.get(SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR)
            old_selected_group = self.get(SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR)
            result = await super().write_attributes(
                {active_attr.name: active_num},
                manufacturer=manufacturer,
                **kwargs,
            )
            if not _sonoff_trvzbl_write_succeeded(result):
                LOGGER.warning(
                    "TRV-ZBL schedule group activation failed: active=%s", active_num
                )
                return result
            results.extend(result)
            self._update_attribute(active_attr.id, active_num)
            self._update_attribute(SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR, active_num)
            if old_group != active_num:
                self._sonoff_trvzbl_editor_revision += 1
            if old_selected_group != active_num:
                self._sonoff_trvzbl_confirmed_fetch_key = None
                self._sonoff_trvzbl_finish_fetch(self._sonoff_trvzbl_fetch_state)
                _sonoff_trvzbl_load_cached_schedule(self)

        found_panel_target, written_panel_target = _sonoff_trvzbl_pop(
            remaining_attributes, defs.panel_linkage_target_temperature
        )
        found_panel_enabled, written_panel_enabled = _sonoff_trvzbl_pop(
            remaining_attributes, defs.panel_linkage_enabled
        )
        found_remote_temp, written_remote_temp = _sonoff_trvzbl_pop(
            remaining_attributes, defs.external_temperature_input
        )
        found_remote_enabled, written_remote_enabled = _sonoff_trvzbl_pop(
            remaining_attributes, defs.external_temperature_sensor
        )

        if found_panel_enabled and not bool(written_panel_enabled):
            results.extend(
                await self._sonoff_trvzbl_write_panel_linkage(
                    0x00, manufacturer=manufacturer, **kwargs
                )
            )
        elif found_panel_target:
            results.extend(
                await self._sonoff_trvzbl_write_panel_linkage(
                    0x01,
                    int(written_panel_target),
                    manufacturer=manufacturer,
                    **kwargs,
                )
            )
        elif found_panel_enabled:
            if bool(written_panel_enabled):
                target_x100 = self._attr_cache.get(
                    SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR
                )
                results.extend(
                    await self._sonoff_trvzbl_write_panel_linkage(
                        0x01 if target_x100 is not None else 0x02,
                        int(target_x100 or 0),
                        manufacturer=manufacturer,
                        **kwargs,
                    )
                )

        if found_remote_enabled:
            if bool(written_remote_enabled):
                if found_remote_temp:
                    sample_x100 = int(written_remote_temp)
                else:
                    sample_x100 = self._sonoff_trvzbl_fresh_remote_sample()
                results.extend(
                    await self._sonoff_trvzbl_write_remote_temperature(
                        0x01 if sample_x100 is not None else 0x02,
                        int(sample_x100 or 0),
                        manufacturer=manufacturer,
                        **kwargs,
                    )
                )
            else:
                results.extend(
                    await self._sonoff_trvzbl_write_remote_temperature(
                        0x00, manufacturer=manufacturer, **kwargs
                    )
                )
        elif found_remote_temp:
            if self._attr_cache.get(
                SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_SENSOR_ATTR, False
            ):
                results.extend(
                    await self._sonoff_trvzbl_write_remote_temperature(
                        0x01,
                        int(written_remote_temp),
                        manufacturer=manufacturer,
                        **kwargs,
                    )
                )
            else:
                self._update_attribute(
                    SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR,
                    int(written_remote_temp),
                )
                self._sonoff_trvzbl_remote_sample_time = time.monotonic()

        for attr_def in editor_defs:
            found, value = _sonoff_trvzbl_pop(remaining_attributes, attr_def)
            if not found:
                continue

            if attr_def.id == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR:
                value = _sonoff_trvzbl_editor_day(value)

            old_value = self._attr_cache.get(attr_def.id)
            old_editor_value = self.get(attr_def.id)
            self._update_attribute(attr_def.id, value)

            if old_value != value:
                self._sonoff_trvzbl_editor_revision += 1

            if attr_def.id == SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR:
                if old_editor_value != value:
                    self._sonoff_trvzbl_confirmed_fetch_key = None
                    self._sonoff_trvzbl_finish_fetch(self._sonoff_trvzbl_fetch_state)
                    _sonoff_trvzbl_load_cached_schedule(self)
            else:
                self._sonoff_trvzbl_editor_dirty = True
                if (
                    old_editor_value != value
                    and self.get(SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
                    == "fetch sent"
                ):
                    self._update_attribute(
                        SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
                        "fetch superseded",
                    )

        for attr_def in (
            defs.temporary_mode_editor_mode,
            defs.temporary_mode_editor_duration,
            defs.temporary_mode_editor_target_temperature,
        ):
            found, value = _sonoff_trvzbl_pop(remaining_attributes, attr_def)
            if found:
                if attr_def == defs.temporary_mode_editor_mode:
                    device_mode = self._attr_cache.get(defs.temporary_mode.id)
                    editor_mode = {
                        SonoffTemporaryMode.Boost: SonoffTemporaryModeEditor.Boost,
                        SonoffTemporaryMode.Timer: SonoffTemporaryModeEditor.Timer,
                        SonoffTemporaryMode.None_: SonoffTemporaryModeEditor.None_,
                    }.get(device_mode)
                    self._sonoff_trvzbl_temporary_mode_editor_dirty = (
                        editor_mode is None or value != editor_mode
                    )
                self._update_attribute(attr_def.id, value)

        found, value = _sonoff_trvzbl_peek(remaining_attributes, defs.temporary_mode)
        if found and int(value) == int(SonoffTemporaryMode.None_):
            # 0xFF is the display state for no temporary mode; device testing shows that it rejects writes of this value.
            # When the UI selects None, update only the local state to avoid ZCL INVALID_VALUE.
            _sonoff_trvzbl_pop(remaining_attributes, defs.temporary_mode)
            self._update_attribute(defs.temporary_mode.id, SonoffTemporaryMode.None_)

        if remaining_attributes:
            for attr_def in remaining_attributes:
                if attr_def.id in _SONOFF_TRVZBL_LOCAL_ATTRIBUTE_IDS:
                    raise ValueError(f"Unhandled local attribute: {attr_def.name}")
            found_raw, raw_linkage_value = _sonoff_trvzbl_peek(
                remaining_attributes, defs.remote_attribute_linkage
            )

            write_result = await super().write_attributes(
                {
                    original_keys[attr_def]: value
                    for attr_def, value in remaining_attributes.items()
                },
                manufacturer=manufacturer,
                **kwargs,
            )
            if found_raw and _sonoff_trvzbl_write_succeeded(write_result):
                self._update_attribute(
                    defs.remote_attribute_linkage.id, raw_linkage_value
                )
            return _sonoff_trvzbl_merge_write_results(results, write_result)

        return _sonoff_trvzbl_merge_write_results(results)

    def handle_cluster_request(self, hdr, args, *super_args, **kwargs):
        """Log decoded private schedule responses."""

        if hdr.command_id == self.ClientCommandDefs.schedule_group_response.id:
            # scheduleGroup is an unsolicited device response. When zigpy does not know its schema, it still
            # reaches this handler, so parse it manually in the quirk and update the local virtual attributes.
            # Decoded CommandSchema payloads expose the actual bytes as args.data.
            # Keep the fallback for callers that provide raw bytes directly.
            schedule = parse_sonoff_trvzbl_schedule_group(getattr(args, "data", args))
            if schedule is None:
                LOGGER.debug(
                    "TRV-ZBL schedule group response: unable to decode %r", args
                )
            elif schedule["response_type"] == "write":
                self._update_attribute(
                    SONOFF_TRVZBL_SCHEDULE_STATUS_ATTR, schedule["status_name"]
                )
                pending = self._sonoff_trvzbl_pending_apply
                if pending is None or pending["active_num"] != schedule["active_num"]:
                    LOGGER.debug("TRV-ZBL unmatched schedule write response ignored")
                elif pending["verify"]:
                    LOGGER.debug("TRV-ZBL ambiguous schedule write response ignored")
                else:
                    self._sonoff_trvzbl_pending_apply = None
                    if schedule["status"] == 0x00:
                        applied = _sonoff_trvzbl_make_schedule(
                            pending["active_num"],
                            pending["day_of_week"],
                            pending["transitions"],
                            "applied",
                        )
                        _sonoff_trvzbl_cache_schedule(self, applied)
                        _sonoff_trvzbl_publish_schedule(self, applied)
                        self._sonoff_trvzbl_editor_dirty = False
                        self._update_attribute(
                            SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, "applied"
                        )
                    else:
                        self._update_attribute(
                            SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
                            "apply failed",
                        )
                    future = pending.get("future")
                    if future is not None and not future.done():
                        future.set_result(schedule["status"])
                LOGGER.info(
                    "TRV-ZBL schedule group write response: active=%s status=%s raw=%s",
                    schedule["active_num"],
                    schedule["status_name"],
                    schedule["raw"],
                )
            else:
                apply = self._sonoff_trvzbl_pending_apply
                if (
                    apply is not None
                    and apply["verify"]
                    and schedule["active_num"] == apply["active_num"]
                    and schedule["day_of_week"] & apply["day_of_week"]
                ):
                    if not apply["readback_requested"]:
                        return None
                    transitions = list(schedule["editor_transitions"])
                    while (
                        len(transitions) > len(apply["transitions"])
                        and len(transitions) > 1
                        and transitions[-1] == transitions[-2]
                    ):
                        transitions.pop()
                    matched = transitions == apply["transitions"]
                    self._sonoff_trvzbl_pending_apply = None
                    if matched:
                        _sonoff_trvzbl_cache_schedule(self, schedule)
                        _sonoff_trvzbl_publish_schedule(self, schedule)
                        self._sonoff_trvzbl_editor_dirty = False
                        self._sonoff_trvzbl_uncertain_schedule_groups.discard(
                            apply["active_num"]
                        )
                    else:
                        _sonoff_trvzbl_invalidate_group(self, apply["active_num"])
                    self._update_attribute(
                        SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR,
                        "applied" if matched else "apply unconfirmed",
                    )
                    future = apply["future"]
                    if not future.done():
                        future.set_result(0 if matched else None)
                    return None
                state = self._sonoff_trvzbl_fetch_state
                request_key = self._sonoff_trvzbl_fetch_request_key
                matches_fetch = (
                    request_key is not None
                    and schedule["active_num"] == request_key[0]
                    and schedule["day_of_week"] & request_key[1]
                )
                if matches_fetch and state is not None:
                    state["response_received"] = True
                _sonoff_trvzbl_publish_schedule(self, schedule)
                _sonoff_trvzbl_cache_schedule(self, schedule)
                loaded = _sonoff_trvzbl_update_editor_from_schedule(
                    self, schedule, publish_success_status=False
                )
                if matches_fetch:
                    in_fetch_window = (
                        time.monotonic() <= self._sonoff_trvzbl_fetch_deadline
                    )
                    if (
                        in_fetch_window
                        and loaded
                        and self._sonoff_trvzbl_editor_loaded_key == request_key
                    ):
                        self._sonoff_trvzbl_confirmed_fetch_key = request_key
                        self._sonoff_trvzbl_finish_fetch(state, "fetch loaded")
                    else:
                        self._sonoff_trvzbl_finish_fetch(state, "fetch unconfirmed")
                LOGGER.info(
                    "TRV-ZBL schedule group %s %s: active=%s transitions=%s "
                    "mode=0x%02x schedule=%s raw=%s",
                    schedule["day_name"],
                    f"0x{schedule['day_of_week']:02x}",
                    schedule["active_num"],
                    schedule["transition_count"],
                    schedule["mode"],
                    schedule["schedule"],
                    schedule["raw"],
                )

            return None

        self._sonoff_trvzbl_schedule_temporary_mode_read(
            delay=5, min_interval=SONOFF_TRVZBL_REFRESH_MIN_INTERVAL_SECONDS
        )
        self._sonoff_trvzbl_schedule_device_work_mode_read(
            delay=5, min_interval=SONOFF_TRVZBL_REFRESH_MIN_INTERVAL_SECONDS
        )
        return super().handle_cluster_request(hdr, args, *super_args, **kwargs)


class SonoffTRVZBLDevice(QuirkV2Device):
    """Reconcile local schedule state and refresh the active group."""

    async def async_initialize(self, from_cache: bool = False) -> None:
        """Restore terminal statuses before initializing entities."""
        endpoint = self.device.endpoints.get(1)
        cluster = (
            endpoint.in_clusters.get(CustomSonoffCluster.cluster_id)
            if endpoint is not None
            else None
        )
        if isinstance(cluster, CustomSonoffCluster):
            status_attr = SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR
            status = cluster.get(status_attr)
            if status == "fetch sent" and cluster._sonoff_trvzbl_fetch_state is None:
                cluster._update_attribute(status_attr, "fetch unconfirmed")
            elif (
                status == "apply sent" and cluster._sonoff_trvzbl_pending_apply is None
            ):
                cluster._update_attribute(status_attr, "apply unconfirmed")

        await super().async_initialize(from_cache)

        if isinstance(cluster, CustomSonoffCluster):
            cluster._sonoff_trvzbl_schedule_read(
                "active schedule group",
                cluster.AttributeDefs.weekly_schedule_active_num,
                delay=SONOFF_TRVZBL_ACTIVE_GROUP_REFRESH_SECONDS,
            )


SONOFF_TRVZBL_QUIRK_BUILDER = (
    QuirkBuilder("SONOFF", "TRV-ZBL")
    .zha_device_class(SonoffTRVZBLDevice)
    .replaces(SonoffThermostat)
    .replaces(CustomSonoffCluster)
    .replaces_entity(
        ZHAClimateThermostat,
        SonoffTRVZBLClimate,
        endpoint_id=1,
        cluster_id=SonoffThermostat.cluster_id,
    )
    .enum(
        SonoffThermostat.AttributeDefs.system_mode.name,
        SonoffSystemMode,
        SonoffThermostat.cluster_id,
        unique_id_suffix="system_mode",
        translation_key="system_mode",
        fallback_name="System mode",
    )
    .removes_entity(EntityFilter(entity_cls=ThermostatLocalTempCalibration))
    # The custom Climate entity maps the Thermostat system_mode values
    # to the TRV-ZBL's Off, Auto, and Manual operating modes.
    .number(
        SonoffThermostat.AttributeDefs.local_temperature_calibration.name,
        SonoffThermostat.cluster_id,
        min_value=-10.0,
        max_value=10.0,
        step=0.2,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        mode=NumberMode.BOX,
        multiplier=0.1,
        unique_id_suffix="513-local_temperature_calibration",
        translation_key="local_temperature_offset",
        fallback_name="Local temperature offset",
    )
    .number(
        SonoffThermostat.AttributeDefs.occupied_heating_setpoint.name,
        SonoffThermostat.cluster_id,
        min_value=5.0,
        max_value=30.0,
        step=0.5,
        multiplier=0.01,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        mode=NumberMode.BOX,
        entity_type=EntityType.STANDARD,
        translation_key="heating_target_temperature",
        fallback_name="Heating target temperature",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.temperature_control_mode.name,
        CustomSonoffCluster.cluster_id,
        on_value=2,
        off_value=1,
        translation_key="adaptive_mode",
        fallback_name="Adaptive mode",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.child_lock.name,
        CustomSonoffCluster.cluster_id,
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.panel_linkage_enabled.name,
        CustomSonoffCluster.cluster_id,
        translation_key="panel_target_temperature_linkage",
        fallback_name="Panel target temperature linkage",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.panel_linkage_target_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=5.0,
        max_value=30.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        mode=NumberMode.BOX,
        # The 0x601E target temperature is transmitted as degrees Celsius * 100.
        multiplier=0.01,
        translation_key="panel_linked_target_temperature",
        fallback_name="Panel linked target temperature",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.external_temperature_input.name,
        CustomSonoffCluster.cluster_id,
        min_value=-30.0,
        max_value=100.0,
        step=0.01,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        mode=NumberMode.BOX,
        # Firmware carries remote-temperature samples in 0.01 C units.
        multiplier=0.01,
        translation_key="external_temperature_input",
        fallback_name="External temperature input",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.external_temperature_sensor.name,
        CustomSonoffCluster.cluster_id,
        translation_key="external_temperature_sensor",
        fallback_name="External temperature sensor",
    )
    .switch(
        CustomSonoffCluster.AttributeDefs.open_window.name,
        CustomSonoffCluster.cluster_id,
        translation_key="open_window",
        fallback_name="Open window",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.temporary_mode_editor_duration.name,
        CustomSonoffCluster.cluster_id,
        min_value=0,
        max_value=1440,
        step=1,
        device_class=NumberDeviceClass.DURATION,
        unit=UnitOfTime.MINUTES,
        # Device attribute 0x6015 uses seconds; the HA number entity displays minutes.
        multiplier=1 / 60,
        translation_key="temporary_mode_duration",
        fallback_name="Temporary mode duration",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.temporary_mode_editor_target_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=5.0,
        max_value=30.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        # The device stores the value as degrees Celsius * 100; HA displays degrees Celsius.
        multiplier=0.01,
        translation_key="timer_mode_target_temperature",
        fallback_name="Timer mode target temperature",
    )
    .enum(
        CustomSonoffCluster.AttributeDefs.temporary_mode_editor_mode.name,
        SonoffTemporaryModeEditor,
        CustomSonoffCluster.cluster_id,
        translation_key="temporary_mode",
        fallback_name="Temporary mode",
    )
    .command_button(
        "temporary_mode_apply",
        CustomSonoffCluster.cluster_id,
        unique_id_suffix="temporary_mode_apply",
        translation_key="temporary_mode_apply",
        fallback_name="Temporary mode apply",
    )
    .enum(
        CustomSonoffCluster.AttributeDefs.screen_direction.name,
        SonoffScreenDirection,
        CustomSonoffCluster.cluster_id,
        translation_key="screen_direction",
        fallback_name="Screen direction",
    )
    .enum(
        CustomSonoffCluster.AttributeDefs.low_battery_valve_state.name,
        SonoffLowBatteryValveState,
        CustomSonoffCluster.cluster_id,
        translation_key="low_battery_valve_state",
        fallback_name="Low battery valve state",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.frost_protection_temperature.name,
        CustomSonoffCluster.cluster_id,
        min_value=5.0,
        max_value=15.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        # Private temperature attributes are stored uniformly in 0.01 deg C units.
        multiplier=0.01,
        translation_key="frost_protection_temperature",
        fallback_name="Frost protection temperature",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.valve_opening_degree.name,
        CustomSonoffCluster.cluster_id,
        min_value=0,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        entity_type=EntityType.CONFIG,
        translation_key="heating_valve_opening",
        fallback_name="Heating valve opening",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.valve_closing_degree.name,
        CustomSonoffCluster.cluster_id,
        min_value=0,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        entity_type=EntityType.CONFIG,
        translation_key="idle_valve_opening",
        fallback_name="Idle valve opening",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.temperature_control_accuracy.name,
        CustomSonoffCluster.cluster_id,
        min_value=-1.0,
        max_value=-0.2,
        step=0.2,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        unit=UnitOfTemperature.CELSIUS,
        # The differential is also stored in 0.01 C units, but the UI step is 0.1 C.
        multiplier=0.01,
        translation_key="heating_on_offset",
        fallback_name="Heating on offset",
    )
    .sensor(
        CustomSonoffCluster.AttributeDefs.fault_code.name,
        CustomSonoffCluster.cluster_id,
        attribute_converter=convert_sonoff_trvzbl_fault_code,
        translation_key="fault_status",
        fallback_name="Fault status",
    )
    .sensor(
        CustomSonoffCluster.AttributeDefs.device_work_mode.name,
        CustomSonoffCluster.cluster_id,
        attribute_converter=convert_sonoff_trvzbl_device_work_mode,
        translation_key="device_work_mode",
        fallback_name="Device work mode",
    )
    .sensor(
        CustomSonoffCluster.AttributeDefs.motor_travel_calibration_status.name,
        CustomSonoffCluster.cluster_id,
        attribute_converter=convert_sonoff_trvzbl_motor_travel_calibration_status,
        translation_key="motor_travel_calibration_status",
        fallback_name="Calibration status",
        entity_type=EntityType.DIAGNOSTIC,
    )
    .sensor(
        CustomSonoffCluster.AttributeDefs.hvac_message_notification.name,
        CustomSonoffCluster.cluster_id,
        attribute_converter=convert_sonoff_trvzbl_open_window_detected,
        translation_key="open_window_detected",
        fallback_name="Open window detected",
    )
    # Native ZHA Battery and Identify entities are not created here and will continue to be displayed.
    # The weekly schedule editor uses quirk-local virtual attributes rather than writing device attributes directly.
    .command_button(
        "schedule_apply",
        CustomSonoffCluster.cluster_id,
        unique_id_suffix="schedule_apply",
        translation_key="schedule_apply",
        fallback_name="Schedule apply",
    )
    .command_button(
        "schedule_fetch",
        CustomSonoffCluster.cluster_id,
        unique_id_suffix="schedule_fetch",
        translation_key="schedule_fetch",
        fallback_name="Schedule fetch",
    )
    .enum(
        CustomSonoffCluster.AttributeDefs.weekly_schedule_active_num.name,
        SonoffScheduleGroup,
        CustomSonoffCluster.cluster_id,
        reporting_config=ReportingConfig(
            min_interval=1, max_interval=3600, reportable_change=1
        ),
        translation_key="active_schedule_group",
        fallback_name="Active schedule group",
    )
    .enum(
        CustomSonoffCluster.AttributeDefs.schedule_editor_group.name,
        SonoffScheduleGroup,
        CustomSonoffCluster.cluster_id,
        translation_key="schedule_group",
        fallback_name="Schedule group",
    )
    .enum(
        CustomSonoffCluster.AttributeDefs.schedule_editor_day.name,
        SonoffScheduleDay,
        CustomSonoffCluster.cluster_id,
        translation_key="schedule_operating_day",
        fallback_name="Schedule operating day",
    )
)


for _index in range(1, SONOFF_TRVZBL_SCHEDULE_EDITOR_MAX_PERIODS + 1):
    SONOFF_TRVZBL_QUIRK_BUILDER = SONOFF_TRVZBL_QUIRK_BUILDER.enum(
        getattr(
            CustomSonoffCluster.AttributeDefs,
            f"schedule_period_{_index}_time",
        ).name,
        SonoffScheduleTime,
        CustomSonoffCluster.cluster_id,
        translation_key=f"schedule_period_{_index}_time",
        fallback_name=f"Schedule period {_index} start time",
    ).number(
        getattr(
            CustomSonoffCluster.AttributeDefs,
            f"schedule_period_{_index}_temperature",
        ).name,
        CustomSonoffCluster.cluster_id,
        min_value=5.0,
        max_value=30.0,
        step=0.5,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key=f"schedule_period_{_index}_temperature",
        fallback_name=f"Schedule period {_index} temperature",
    )


(
    SONOFF_TRVZBL_QUIRK_BUILDER.write_attr_button(
        attribute_name=CustomSonoffCluster.AttributeDefs.motor_travel_calibration.name,
        cluster_id=CustomSonoffCluster.cluster_id,
        attribute_value=0x01,
        unique_id_suffix="start_motor_travel_calibration",
        translation_key="calibrate_valve",
        fallback_name="Calibrate valve",
    ).add_to_registry()
)
