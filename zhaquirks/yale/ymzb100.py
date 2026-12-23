"""Yale Doorman V2N lock module (ASSA ABLOY YMZB-100).

The module transmits on `0xEACC`, a cluster its simple descriptor never declares, so the quirk adds
it. `0xEACC` has no attribute table: every attribute of `Ymzb100EaccCluster` is a local shadow,
filled by the module's reports or by the quirk itself.

Until its 16-byte `0xFE` challenge is answered the module ignores all traffic, so the quirk answers
every challenge with `SHA256(challenge || BE16(nwk) || enable key)` for each known key, and binding
and configuration are skipped: until the gate is open, nothing answers a read.

The one thing the module needs from the user is the door code, sent as `0x25` (`slot, 0x00, code,
0xff x12`) through `zha.issue_zigbee_cluster_command`. The quirk records that request and re-sends
it on every `0x3B`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import time
from typing import Any, Final, NamedTuple

import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import DoorLock
from zigpy.zcl.clusters.general import Basic, PowerConfiguration
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    Status,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks import LocalDataCluster
from zhaquirks.builder import EntityType, QuirkBuilder, SensorDeviceClass
from zhaquirks.clusters import CustomCluster

MANUFACTURER_NAME = "ASSA ABLOY"
MODEL_NAME = "Yale YMZB-100"
MANUFACTURER_CODE = 0x101D
ENDPOINT_ID = 1

DOORMAN_CLUSTER_ID = 0xEACC
DOORMAN_EP_ATTRIBUTE = "doorman_eacc"

CHALLENGE_LENGTH = 16
AUTH_RESPONSE_LENGTH = 32
# One key per build: the same 32 bytes on every unit of that build, not per installation and not
# per network. The key a unit was provisioned with cannot be read over the air, so every key is
# sent.
EVA_ENABLE_KEY: Final[bytes] = bytes.fromhex(
    "D7A532FA1DA83B937B9FDD1C899EA763DE2407704DE9DD447024FA9EA73FE484"
)
FUTUREHOME_ENABLE_KEY: Final[bytes] = bytes.fromhex(
    "101112131404050607081a1b1c1d15161718191e1f00010203090a0b0c0d0e0f"
)
ENABLE_KEYS: Final[tuple[bytes, ...]] = (EVA_ENABLE_KEY, FUTUREHOME_ENABLE_KEY)

INTEGRATION_PAYLOAD_LENGTH = 17
INTEGRATION_CODE_BYTES = 3
INTEGRATION_CODE_DIGITS = (5, 6)
INTEGRATION_PAD_BYTE = 0xFF
INTEGRATION_RESEND_SECONDS = 5.0

# One user record's code field: a length-prefixed field of up to 32 bytes, the lock's own limit.
SLOT_CODE_MAX_BYTES = 32

# Read once per session, right after the module proves it is awake. Keyed by `ep_attribute`; a
# cluster the device lacks is skipped.
WAKE_READS = (
    (
        "basic",
        (
            Basic.AttributeDefs.app_version.id,
            Basic.AttributeDefs.hw_version.id,
            Basic.AttributeDefs.sw_build_id.id,
        ),
    ),
    # 0x0020 is `battery_voltage`, in units of 100 mV. The percentage is 0x0021, which this module
    # never answers.
    ("power", (PowerConfiguration.AttributeDefs.battery_voltage.id,)),
    (
        "door_lock",
        (
            DoorLock.AttributeDefs.lock_state.id,
            DoorLock.AttributeDefs.door_state.id,
        ),
    ),
)


class SilentMode(t.enum8):
    """Parameter 0x01: how loud the lock's own feedback is."""

    quiet = 0x01
    low = 0x02
    high = 0x03


class Language(t.enum8):
    """Parameter 0x05: the lock's spoken and prompted language."""

    en = 0x01
    da = 0x04
    no = 0x05
    sv = 0x06


class AlarmMode(t.enum8):
    """Parameter 0x11: alarm mode."""

    off = 0x00
    home = 0x01
    away = 0x02


@dataclass(frozen=True)
class ConfigParam:
    """One of the six parameters the module answers with `0x19`."""

    id: int
    name: str
    minimum: int
    maximum: int
    values: tuple[int, ...] | None = None


PARAMETERS = (
    ConfigParam(0x01, "silent_mode", 1, 3, (1, 2, 3)),
    ConfigParam(0x02, "auto_relock", 0x00, 0xFF, (0x00, 0xFF)),
    ConfigParam(0x05, "language", 1, 6, (1, 4, 5, 6)),
    # 100 ms units: 10..200 is 1.0..20.0 s.
    ConfigParam(0x10, "arm_hold_time", 10, 200),
    ConfigParam(0x11, "alarm_mode", 0, 2, (0, 1, 2)),
    # The one parameter that changes how the lock behaves on every unlocking entry: at 1 it runs its
    # own part-alarm exchange before it opens, at 0 it unlocks immediately.
    ConfigParam(0x12, "part_alarm_enabled", 0, 1, (0, 1)),
)
PARAMETERS_BY_ID = {param.id: param for param in PARAMETERS}
PARAMETERS_BY_NAME = {param.name: param for param in PARAMETERS}


class StatusBits(t.bitmap8):
    """A report's status byte.

    It is that frame's snapshot, not the live lock state: `0x30` frames carry `0x00` while DoorLock
    attributes 0/3 read locked and closed. Only the battery bit has an entity.
    """

    battery_low = 0x80


LOCK_ALARMS = frozenset({0x12, 0x15, 0x18, 0x20, 0x1B})
UNLOCK_ALARMS = frozenset({0x13, 0x16, 0x19, 0x21})
# The module↔lock heartbeat arrives every ~66 s with the same status and error bytes. Link status,
# not lock activity: it must not drive `action`, which would otherwise flip once a minute.
LINK_STATUS_ALARMS = frozenset({0xB1, 0xB3, 0xB4})

# The lock never reports DoorLock attributes 0/3, it only answers reads, so the alarm handler
# writes them from the alarm and re-reads them afterwards. These are the alarms that imply either.
DOOR_STATE_ALARM_TYPES = frozenset(LOCK_ALARMS | UNLOCK_ALARMS | {0x23, 0xA1, 0x09})
DOOR_STATE_SLOW_REFRESH = 60.0
DOOR_STATE_READ_DELAY = 0.6
DOOR_STATE_READ_RETRY_DELAY = 1.5
DOOR_STATE_READ_DEBOUNCE = 3.0

ACTION_UNKNOWN = "unknown"

ALARM_EVENTS = {
    0x09: "jammed",
    0x12: "keypad_lock",
    0x13: "keypad_unlock",
    0x15: "manual_lock",
    0x16: "manual_unlock",
    0x18: "rf_lock",
    0x19: "rf_unlock",
    0x1B: "auto_relock_complete",
    0x20: "tag_lock",
    0x21: "tag_unlock",
    0x24: "long_pressed",
    0x25: "user_blocked",
    0x26: "user_enabled",
    0x27: "bad_float_id",
    0x28: "failed_to_lock",
    0x29: "lever_pressed",
    0x2A: "hook_bolt_change",
    0xA7: "replace_now",
    0xB1: "door_comm_error",
}

# Alarm types whose label is selected by `alarm_level`.
ALARM_LEVEL_EVENTS = {
    0x23: {0: "door_opened", 1: "door_closed"},
    0x2B: {1: "alarm_mode_home", 2: "alarm_mode_away"},
    0xA1: {
        1: "tamper_invalid_code",
        2: "tamper_cover_removed",
        3: "tamper_force_open",
        4: "3min_lock_cleared",
        5: "alert_cleared",
        6: "alert_home",
        7: "alert_away",
    },
}

ALARM_LEVEL_FALLBACK = {
    0x23: "door_invalid",
    0x2B: "alarm_mode_invalid",
    0xA1: "tamper_unknown",
}

PRODUCT_CODES = {2: "V2x", 3: "V2xFinland", 0x58: "L3"}


class IntegrationRequest(NamedTuple):
    """The `0x25` payload as the pair to re-send: the integration slot and the door code."""

    slot: int
    code: str


def compute_auth_digest(challenge: bytes, nwk: int, key: bytes) -> bytes:
    """`SHA256(challenge[16] || BE16(module nwk) || key[32])`.

    `nwk` is the module's short address, the one the challenge came from, and goes in big-endian.
    """
    if len(challenge) != CHALLENGE_LENGTH:
        raise ValueError(
            f"challenge must be {CHALLENGE_LENGTH} bytes, got {len(challenge)}"
        )
    if len(key) != AUTH_RESPONSE_LENGTH:
        raise ValueError(f"key must be {AUTH_RESPONSE_LENGTH} bytes, got {len(key)}")
    if not 0 <= nwk <= 0xFFFF:
        raise ValueError(f"network address must be 0..65535, got {nwk}")
    return hashlib.sha256(challenge + nwk.to_bytes(2, "big") + key).digest()


def build_cluster_command_frame(
    tsn: int,
    command_id: int,
    payload: bytes,
    *,
    direction: foundation.Direction = foundation.Direction.Client_to_Server,
) -> bytes:
    """Return the wire bytes of one `0xEACC` command: header plus payload, no length prefixes.

    `FrameControl.cluster()` derives the disable-default-response bit from the direction, which
    gives the wrong byte for the `0xFE` ack, so the frame control is built explicitly. An ordinary
    command goes out as `0x11` (cluster-specific, client→server, no default response); the ack is
    the one `0x19` frame (cluster-specific, server→client, no default response).
    """
    header = foundation.ZCLHeader(
        frame_control=foundation.FrameControl(
            frame_type=foundation.FrameType.CLUSTER_COMMAND,
            is_manufacturer_specific=False,
            direction=direction,
            disable_default_response=True,
            reserved=0b000,
        ),
        manufacturer=None,
        tsn=tsn,
        command_id=command_id,
    )
    return header.serialize() + payload


def build_auth_response_frame(
    tsn: int, challenge: bytes, nwk: int, key: bytes
) -> bytes:
    """Return the complete `0xFE` auth response frame: `19 <tsn> fe <32-byte digest>`."""
    return build_cluster_command_frame(
        tsn,
        Ymzb100EaccCluster.ServerCommandDefs.auth_response.id,
        compute_auth_digest(challenge, nwk, key),
        direction=foundation.Direction.Server_to_Client,
    )


def lock_state_from_alarm(alarm_type: int) -> int | None:
    """Return the DoorLock attribute 0 value an alarm implies, or `None` when it implies none."""
    if alarm_type in LOCK_ALARMS:
        return int(DoorLock.LockState.Locked)
    if alarm_type in UNLOCK_ALARMS:
        return int(DoorLock.LockState.Unlocked)
    return None


DOOR_STATES_BY_ALARM = {
    (0x23, 0): DoorLock.DoorState.Open,
    (0x23, 1): DoorLock.DoorState.Closed,
    (0x09, 0): DoorLock.DoorState.Error_jammed,
    (0xA1, 3): DoorLock.DoorState.Error_forced_open,
}


def door_state_from_alarm(alarm_type: int, alarm_level: int) -> int | None:
    """Return the DoorLock attribute 3 value an alarm pair implies, or `None`.

    The module writes 2 for both error pairs, so the alarm pair is the only place the jammed and
    force-open distinction exists.
    """
    state = DOOR_STATES_BY_ALARM.get((alarm_type, alarm_level))
    return None if state is None else int(state)


DOOR_STATE_LABELS = {
    DoorLock.DoorState.Open: "open",
    DoorLock.DoorState.Closed: "closed",
    # The module writes 2 both for a jammed bolt and for the force-open pair: one value, one label.
    DoorLock.DoorState.Error_jammed: "error_jammed",
}


def door_state_converter(value: int) -> str:
    """Label DoorLock attribute 3, the only door state the lock reports."""
    state = DoorLock.DoorState(int(value))
    return DOOR_STATE_LABELS.get(state, state.name.lower())


def alarm_action(alarm_type: int, alarm_level: int) -> str | None:
    """`None` for "no event", the alarm label for a table hit, `unknown` otherwise."""
    if alarm_type == 0:
        return None
    level_table = ALARM_LEVEL_EVENTS.get(alarm_type)
    if level_table is not None:
        return level_table.get(alarm_level, ALARM_LEVEL_FALLBACK.get(alarm_type))
    return ALARM_EVENTS.get(alarm_type, ACTION_UNKNOWN)


def decode_packed_bcd(value: int) -> str | None:
    """Packed BCD major.minor as printed (`0x21` → `"2.1"`); `None` when it is not BCD."""
    major = (value >> 4) & 0x0F
    minor = value & 0x0F
    if value > 0xFF or major > 9 or minor > 9:
        return None
    return f"{major}.{minor}"


def decode_product_code(product_code: int) -> str:
    """Return the model name a product code maps to, with an `Unknown(0xNN)` fallback."""
    return PRODUCT_CODES.get(product_code, f"Unknown(0x{product_code:02x})")


def pack_digits(code: str, what: str = "code") -> bytes:
    """Pack decimal digits two per byte, first digit in the high nibble (`"1234"` → `12 34`)."""
    if len(code) % 2 != 0:
        raise ValueError(f"{what} must have an even number of digits, got {len(code)}")
    packed = bytearray()
    for index in range(0, len(code), 2):
        high, low = code[index], code[index + 1]
        if not high.isdigit() or not low.isdigit():
            raise ValueError(f"{what} must contain digits only, got {code!r}")
        packed.append((int(high) << 4) | int(low))
    return bytes(packed)


def pack_integration_code(code: str) -> bytes:
    """Return the three code bytes of the `0x25` payload; a 5-digit code ends in a `0xF` nibble."""
    if not INTEGRATION_CODE_DIGITS[0] <= len(code) <= INTEGRATION_CODE_DIGITS[1]:
        raise ValueError(
            f"integration code must be {INTEGRATION_CODE_DIGITS[0]} or "
            f"{INTEGRATION_CODE_DIGITS[1]} digits, got {len(code)}"
        )
    if len(code) == 5:
        packed = bytearray(pack_digits(code + "0", "integration code"))
        packed[-1] |= 0x0F
        return bytes(packed)
    return pack_digits(code, "integration code")


def unpack_integration_code(code_bytes: bytes) -> str | None:
    """Return the digits of a packed integration code, or `None` when the bytes are not one."""
    nibbles = [nibble for byte in code_bytes for nibble in (byte >> 4, byte & 0x0F)]
    if nibbles and nibbles[-1] == 0x0F:
        nibbles.pop()
    if len(nibbles) not in INTEGRATION_CODE_DIGITS or any(n > 9 for n in nibbles):
        return None
    return "".join(str(nibble) for nibble in nibbles)


def encode_integration_mode_activation(slot: int, code: str) -> bytes:
    """`0x25`: `slot, 0x00, code[3], 0xff x12` = exactly 17 bytes.

    The 12 filler bytes are positional: the module re-maps the payload into its own frame and
    depends on where each byte sits.
    """
    if not 0 <= slot <= 0xFF:
        raise ValueError(f"slot must be 0..255, got {slot}")
    payload = bytes([slot, 0x00]) + pack_integration_code(code)
    return payload + bytes([INTEGRATION_PAD_BYTE]) * (
        INTEGRATION_PAYLOAD_LENGTH - len(payload)
    )


def decode_integration_request(payload: Any) -> IntegrationRequest | None:
    """Return the recorded pair of a `0x25` payload, or `None` when it is not one."""
    try:
        raw = bytes(payload)
    except (TypeError, ValueError):
        return None
    if len(raw) != INTEGRATION_PAYLOAD_LENGTH:
        return None
    code = unpack_integration_code(raw[2 : 2 + INTEGRATION_CODE_BYTES])
    return None if code is None else IntegrationRequest(raw[0], code)


def encode_get_configuration_parameter(parameter_id: int) -> bytes:
    """`0xFC`: one parameter id byte."""
    spec = PARAMETERS_BY_ID.get(parameter_id)
    if spec is None:
        raise ValueError(f"unknown parameter id 0x{parameter_id:02x}")
    return bytes([spec.id])


def encode_set_configuration_parameter(parameter_id: int, value: int) -> bytes:
    """`0xFD`: `parameterId, value`, validated against the parameter's domain."""
    spec = PARAMETERS_BY_ID.get(parameter_id)
    if spec is None:
        raise ValueError(f"unknown parameter id 0x{parameter_id:02x}")
    return bytes([spec.id, validate_parameter(spec, value)])


def validate_parameter(spec: ConfigParam, value: Any) -> int:
    """Coerce and validate a parameter value before it is sent as `0xFD`.

    A Python boolean maps onto the parameter's two-value domain, which is what the switch entities
    mean by "on" (`auto_relock` on is `0xff` on the wire).
    """
    if isinstance(value, bool):
        if spec.values is None or len(spec.values) != 2:
            raise ValueError(f"{spec.name} is not a boolean parameter")
        numeric = spec.values[-1] if value else spec.values[0]
    elif isinstance(value, int):
        numeric = value
    else:
        try:
            numeric = int(str(value), 0)
        except (TypeError, ValueError) as err:
            raise ValueError(f"{spec.name} must be an integer, got {value!r}") from err
    if spec.values is not None and numeric not in spec.values:
        raise ValueError(f"{spec.name} accepts {list(spec.values)}, got {numeric}")
    if not spec.minimum <= numeric <= spec.maximum:
        raise ValueError(
            f"{spec.name} must be {spec.minimum}..{spec.maximum}, got {numeric}"
        )
    return numeric


class ChallengePayload(t.FixedList, item_type=t.uint8_t, length=CHALLENGE_LENGTH):
    """The module's 16 raw challenge bytes; no length prefix on the wire."""


class AuthResponsePayload(
    t.FixedList, item_type=t.uint8_t, length=AUTH_RESPONSE_LENGTH
):
    """The 32 raw digest bytes; no length prefix on the wire."""


class IntegrationPayload(
    t.FixedList, item_type=t.uint8_t, length=INTEGRATION_PAYLOAD_LENGTH
):
    """`slot, 0x00, code[3], 0xff x12`."""


class UnknownTagBody(t.List, item_type=t.uint8_t):
    """`0x38` after the report prefix: `0xff, tag id, 0xff…`, width following the tag's id."""


class ArmDisarmDetail(t.FixedList, item_type=t.uint8_t, length=2):
    """The two `0x4E` bytes after the credential slot."""


class ArmDisarmPayload(t.FixedList, item_type=t.uint8_t, length=5):
    """The five bytes `0x4E` carries in both directions; the module requires `len == 5`."""


class Ymzb100EaccCluster(LocalDataCluster):
    """`0xEACC`: the module's commands, keyed `doorman_eacc` on the endpoint."""

    cluster_id = DOORMAN_CLUSTER_ID
    ep_attribute = DOORMAN_EP_ATTRIBUTE

    class AttributeDefs(BaseAttributeDefs):
        """Local shadows, never read from the wire. The IDs are arbitrary but stable."""

        action: Final = ZCLAttributeDef(id=0x0005, type=t.CharacterString, access="r")
        lock_model: Final = ZCLAttributeDef(
            id=0x0008, type=t.CharacterString, access="r"
        )
        lock_firmware_version: Final = ZCLAttributeDef(
            id=0x0009, type=t.CharacterString, access="r"
        )
        lock_hardware_version: Final = ZCLAttributeDef(
            id=0x000A, type=t.CharacterString, access="r"
        )
        lock_api_version: Final = ZCLAttributeDef(
            id=0x000B, type=t.CharacterString, access="r"
        )
        battery_low: Final = ZCLAttributeDef(id=0x0015, type=t.Bool, access="r")
        # The last tag the lock read, in hex: the only way a tag UID can be learned from the device.
        unknown_tag: Final = ZCLAttributeDef(
            id=0x0016, type=t.CharacterString, access="r"
        )
        silent_mode: Final = ZCLAttributeDef(id=0x0030, type=SilentMode, access="rw")
        auto_relock: Final = ZCLAttributeDef(id=0x0031, type=t.uint8_t, access="rw")
        language: Final = ZCLAttributeDef(id=0x0032, type=Language, access="rw")
        arm_hold_time: Final = ZCLAttributeDef(id=0x0033, type=t.uint8_t, access="rw")
        alarm_mode: Final = ZCLAttributeDef(id=0x0034, type=AlarmMode, access="rw")
        part_alarm_enabled: Final = ZCLAttributeDef(
            id=0x0035, type=t.uint8_t, access="rw"
        )

    _VALID_ATTRIBUTES = {attribute.id for attribute in AttributeDefs}

    class ClientCommandDefs(BaseCommandDefs):
        """The commands the module sends; zigpy decodes server→client frames against this map."""

        param_rsp = ZCLCommandDef(
            id=0x0019,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "parameter_id": t.uint8_t,
                "value": t.uint8_t,
            },
        )
        product_data = ZCLCommandDef(
            id=0x001B,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "lock_firmware_version": t.uint8_t,
                "product_code": t.uint8_t,
                "hardware_version": t.uint8_t,
                "api_version": t.uint8_t,
            },
        )
        integration_mode_act = ZCLCommandDef(
            id=0x0025,
            schema={"ignored": t.uint8_t, "integration_state": t.uint8_t},
        )
        alarm_report = ZCLCommandDef(
            id=0x0030,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "alarm_type": t.uint8_t,
                "alarm_level": t.uint8_t,
            },
        )
        user_added = ZCLCommandDef(
            id=0x0031,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "slot": t.uint8_t,
            },
        )
        user_removed = ZCLCommandDef(
            id=0x0032,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "slot": t.uint8_t,
            },
        )
        session_established = ZCLCommandDef(id=0x003B, schema={})
        arm_disarm = ZCLCommandDef(
            id=0x004E,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "credential_slot": t.uint8_t,
                "detail": ArmDisarmDetail,
            },
        )
        unknown_tag = ZCLCommandDef(
            id=0x0038,
            schema={
                "status_bits": t.uint8_t,
                "error_code": t.uint8_t,
                "body": UnknownTagBody,
            },
        )
        challenge = ZCLCommandDef(id=0x00FE, schema={"payload": ChallengePayload})

    class ServerCommandDefs(BaseCommandDefs):
        """The commands a hub sends.

        `0x25` and `0xFE` exist in both directions with different payloads, which is why the ids
        appear in both maps. Only `0xFC`, `0xFD` and the `0xFE` ack are sent by the quirk itself.
        """

        datek_delete_user = ZCLCommandDef(id=0x0001, schema={"user_id": t.uint8_t})
        integration_mode_activation = ZCLCommandDef(
            id=0x0025, schema={"payload": IntegrationPayload}
        )
        get_configuration_parameter = ZCLCommandDef(
            id=0x00FC, schema={"parameter_id": t.uint8_t}
        )
        set_configuration_parameter = ZCLCommandDef(
            id=0x00FD, schema={"parameter_id": t.uint8_t, "value": t.uint8_t}
        )
        auth_response = ZCLCommandDef(
            id=0x00FE, schema={"payload": AuthResponsePayload}
        )
        arm_disarm = ZCLCommandDef(id=0x004E, schema={"payload": ArmDisarmPayload})

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Seed the session and door-state bookkeeping."""
        super().__init__(*args, **kwargs)
        self._initial_state_requested = False
        self._integration_request: IntegrationRequest | None = None
        self._integration_sent_at = 0.0
        self._door_state_read_at = 0.0
        self._door_state_read_deadline = 0.0
        self._door_state_expected: int | None = None
        self._door_state_read_pending = False
        # Not zero: the wake pass reads the door state anyway, so the slow refresh starts a minute in.
        self._door_state_slow_at = time.monotonic()

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: Any,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Dispatch the module's commands.

        `super()` is deliberately not called: zigpy answers an unrecognised cluster command with a
        default response, and a reply to a gated module is pure noise.
        """
        command_id = hdr.command_id
        if command_id == self.ClientCommandDefs.challenge.id:
            self._handle_challenge(args)
        elif command_id == self.ClientCommandDefs.alarm_report.id:
            self._handle_alarm_report(args)
        elif command_id == self.ClientCommandDefs.param_rsp.id:
            self._handle_parameter_response(args)
        elif command_id == self.ClientCommandDefs.product_data.id:
            self._handle_product_data(args)
        elif command_id in (
            self.ClientCommandDefs.user_added.id,
            self.ClientCommandDefs.user_removed.id,
        ):
            self._handle_user_slot(args)
        elif command_id == self.ClientCommandDefs.unknown_tag.id:
            self._handle_unknown_tag(args)
        elif command_id == self.ClientCommandDefs.session_established.id:
            self._handle_session_established()
        elif command_id == self.ClientCommandDefs.integration_mode_act.id:
            # The two bytes of a `0x25` report carry no decoded meaning; the id is declared so it is
            # known, and nothing is read from them.
            self._request_initial_state_once()
            return
        else:
            self.debug("Unhandled 0xEACC command 0x%02X", command_id)

        self._maybe_refresh_door_state()
        self._request_initial_state_once()

    def _handle_challenge(self, args: Any) -> None:
        """`0xFE`: answer the challenge with each known key's digest."""
        try:
            challenge = bytes(args.payload)
        except AttributeError:
            self.warning("0xFE challenge without a payload; ignored")
            return
        if len(challenge) != CHALLENGE_LENGTH:
            self.warning("0xFE challenge was %d bytes, not 16; ignored", len(challenge))
            return

        self.create_catching_task(self._send_auth_response(challenge))

    async def _send_auth_response(self, challenge: bytes) -> None:
        """Send one `0x19` frame per known enable key, each holding that key's digest."""
        # A wrong digest is consumed with no side effect and the challenge kept, so the matching key lands.
        for key in ENABLE_KEYS:
            tsn = self.endpoint.device.get_sequence()
            frame = build_auth_response_frame(
                tsn, challenge, self.endpoint.device.nwk, key
            )
            try:
                await self._send_frame(
                    frame, self.ServerCommandDefs.auth_response.id, tsn
                )
            except Exception as err:  # noqa: BLE001 - a sleepy end device may not be reachable
                # The exception never carries the frame, and so never the key.
                self.debug("0xFE auth response not sent: %s", type(err).__name__)

    def _apply_report_status(self, args: Any) -> None:
        """Publish the status prefix every report carries: only its battery bit has an entity."""
        status_bits = int(args.status_bits)
        self._update_attribute(
            _ATTR.battery_low.name, bool(status_bits & StatusBits.battery_low)
        )

    def _handle_alarm_report(self, args: Any) -> None:
        """`0x30`: `status_bits, error_code, alarm_type, alarm_level`."""
        self._apply_report_status(args)
        alarm_type = int(args.alarm_type)
        alarm_level = int(args.alarm_level)

        if alarm_type not in LINK_STATUS_ALARMS:
            action = alarm_action(alarm_type, alarm_level)
            if action is not None:
                self._update_attribute(_ATTR.action.name, action)
            if action == "replace_now":
                self._update_attribute(_ATTR.battery_low.name, True)

        if alarm_type in DOOR_STATE_ALARM_TYPES:
            self._update_door_lock_state(alarm_type, alarm_level)
            self._schedule_door_state_read(expected=lock_state_from_alarm(alarm_type))

    def _update_door_lock_state(self, alarm_type: int, alarm_level: int) -> None:
        """Put the alarm's state into the DoorLock cache, so the entities follow the alarm."""
        cluster = getattr(self.endpoint, "door_lock", None)
        if cluster is None:
            return
        lock_state = lock_state_from_alarm(alarm_type)
        if lock_state is not None:
            cluster.update_attribute(DoorLock.AttributeDefs.lock_state.id, lock_state)
        door_state = door_state_from_alarm(alarm_type, alarm_level)
        if door_state is not None:
            cluster.update_attribute(DoorLock.AttributeDefs.door_state.id, door_state)

    def _handle_parameter_response(self, args: Any) -> None:
        """`0x19`: the answer to a `0xFC` read."""
        self._apply_report_status(args)
        parameter_id = int(args.parameter_id)
        spec = PARAMETERS_BY_ID.get(parameter_id)
        if spec is None:
            # Unknown ids are only logged: there is no attribute to put them in.
            self.debug(
                "0x19 for unknown parameter 0x%02X, value 0x%02X",
                parameter_id,
                int(args.value),
            )
        else:
            # `auto_relock` keeps its raw 0x00/0xff domain, which is the switch entity's domain too.
            self._update_attribute(spec.name, int(args.value))

    def _handle_product_data(self, args: Any) -> None:
        """`0x1B`: the lock's own versions, as packed BCD."""
        self._apply_report_status(args)
        self._update_attribute(
            _ATTR.lock_model.name, decode_product_code(int(args.product_code))
        )
        for field, attribute_name in (
            ("lock_firmware_version", _ATTR.lock_firmware_version.name),
            ("hardware_version", _ATTR.lock_hardware_version.name),
            ("api_version", _ATTR.lock_api_version.name),
        ):
            version = decode_packed_bcd(int(getattr(args, field)))
            if version is not None:
                self._update_attribute(attribute_name, version)

    def _handle_user_slot(self, args: Any) -> None:
        """`0x31`/`0x32`: `status_bits, error_code, slot`; the slot itself has no entity."""
        self._apply_report_status(args)

    def _handle_unknown_tag(self, args: Any) -> None:
        """`0x38`: `status_bits, error_code, body`; `body` is `0xff`, the four UID bytes, `0xff`x3."""
        self._apply_report_status(args)
        body = bytes(args.body)
        if len(body) < 5:
            self.debug(
                "0x38 body of %d bytes is too short for a tag id; ignored", len(body)
            )
            return
        self._update_attribute(_ATTR.unknown_tag.name, body[1:5].hex())

    def _maybe_refresh_door_state(self) -> None:
        """Refresh attributes 0/3 on any module activity, at most once a minute.

        The module accepts a reporting configuration and then never reports, so a frame that maps to
        no state change would leave HA's lock entity stale until the next lock event.
        """
        now = time.monotonic()
        if now - self._door_state_slow_at < DOOR_STATE_SLOW_REFRESH:
            return
        self._door_state_slow_at = now
        self._schedule_door_state_read()

    def _schedule_door_state_read(self, expected: int | None = None) -> None:
        """Schedule a door-state read, at the debounce window's end when one is open."""
        now = time.monotonic()
        if now - self._door_state_read_at < DOOR_STATE_READ_DEBOUNCE:
            # Inside the window: move the read to the window's end instead of dropping it.
            self._door_state_read_deadline = (
                self._door_state_read_at + DOOR_STATE_READ_DEBOUNCE
            )
        else:
            self._door_state_read_at = now
            self._door_state_read_deadline = now + DOOR_STATE_READ_DELAY
        if expected is not None:
            self._door_state_expected = expected
        if self._door_state_read_pending:
            return
        self._door_state_read_pending = True
        self.create_catching_task(self._read_door_state())

    async def _read_door_state(self) -> None:
        """Read DoorLock attributes 0/3 once the debounce window has closed.

        An event that lands while the read or its retry is in flight moves the deadline out, so the
        loop reads again rather than returning with that event unreconciled.
        """
        try:
            while True:
                while (delay := self._door_state_read_deadline - time.monotonic()) > 0:
                    await asyncio.sleep(delay)
                started = time.monotonic()
                await self._reconcile_door_state()
                if self._door_state_read_deadline <= started:
                    return
        finally:
            self._door_state_read_pending = False

    async def _reconcile_door_state(self) -> None:
        """Read attributes 0/3, reading once more if the read failed or contradicts the alarm.

        The read can race the lock, whose serial status reaches the module after the alarm, so a
        value that contradicts the alarm that triggered it is read once more before giving up.
        """
        cluster = getattr(self.endpoint, "door_lock", None)
        if cluster is None:
            return
        expected = self._door_state_expected
        self._door_state_expected = None
        attributes = [
            DoorLock.AttributeDefs.lock_state.id,
            DoorLock.AttributeDefs.door_state.id,
        ]
        success = await self._read_door_state_attributes(cluster, attributes)
        value = (
            None
            if success is None
            else success.get(DoorLock.AttributeDefs.lock_state.id)
        )
        if success is not None and (
            expected is None or value is None or int(value) == expected
        ):
            return
        if success is None:
            self.debug("DoorLock state read failed; reading once more")
        else:
            self.debug(
                "DoorLock state read %s contradicts the expected %s; reading once more",
                int(value),
                expected,
            )
        await asyncio.sleep(DOOR_STATE_READ_RETRY_DELAY)
        await self._read_door_state_attributes(cluster, attributes)

    async def _read_door_state_attributes(
        self, cluster: Any, attributes: list[int]
    ) -> dict[int, Any] | None:
        """Read the attributes into their cache; `None` when the read raised."""
        try:
            success, failure = await cluster.read_attributes(
                attributes, allow_cache=False
            )
        except Exception as err:  # noqa: BLE001 - a sleeping module answers nothing
            self.debug("DoorLock state read failed: %s", type(err).__name__)
            return None
        self.debug("DoorLock state read: %s (failed: %s)", success, failure)
        return success

    def _request_initial_state_once(self) -> None:
        """Read what the module answers, once per session, after its first frame.

        The trigger is an inbound `0xEACC` frame: the module has just transmitted, so it is awake.
        It never polls a sleepy end device, and it runs once per cluster instance, not per frame.
        """
        if self._initial_state_requested:
            return
        self._initial_state_requested = True
        # The entity is restored from the recorder after a restart with whatever the heartbeat last
        # wrote there, and the heartbeat does not set `action`, so that value would stay stale.
        self._update_attribute(_ATTR.action.name, ACTION_UNKNOWN)
        self.create_catching_task(self._request_initial_state())

    async def _request_initial_state(self) -> None:
        """Run the one read pass: the standard clusters, the parameters, the lock's reporting."""
        await self._read_standard_clusters()
        await self._request_all_parameters()
        await self._configure_lock_reporting()

    async def _read_standard_clusters(self) -> None:
        """Read the standard clusters into their own caches."""
        for ep_attribute, attribute_ids in WAKE_READS:
            cluster = getattr(self.endpoint, ep_attribute, None)
            if cluster is None:
                self.debug(
                    "No %s cluster on endpoint 1; its wake read is skipped",
                    ep_attribute,
                )
                continue
            try:
                success, failure = await cluster.read_attributes(
                    list(attribute_ids), allow_cache=False
                )
            except Exception as err:  # noqa: BLE001 - a sleeping device answers nothing
                self.debug(
                    "Wake read of %s failed: %s", ep_attribute, type(err).__name__
                )
                continue
            self.debug(
                "Wake read of %s: %s (failed: %s)", ep_attribute, success, failure
            )

    async def _request_all_parameters(self) -> None:
        """Ask for the six parameters (`0xFC`); they answer only through `0x19`.

        Until the lock activates the module's serial link, it drops all of them, which is why the
        config entities stay `unknown`.
        """
        for spec in PARAMETERS:
            try:
                await self._send_command(
                    self.ServerCommandDefs.get_configuration_parameter.id,
                    encode_get_configuration_parameter(spec.id),
                )
            except Exception as err:  # noqa: BLE001 - the module is asleep; nothing else to do
                self.debug(
                    "0xFC read of %s not sent: %s", spec.name, type(err).__name__
                )
                return

    async def _configure_lock_reporting(self) -> None:
        """Ask the module to report attributes 0/3 on change.

        If it refuses, the reads after each alarm are the whole mechanism.
        """
        cluster = getattr(self.endpoint, "door_lock", None)
        if cluster is None:
            return
        for attribute_id in (
            DoorLock.AttributeDefs.lock_state.id,
            DoorLock.AttributeDefs.door_state.id,
        ):
            try:
                response = await cluster.configure_reporting(attribute_id, 0, 900, 1)
            except Exception as err:  # noqa: BLE001 - the module answers nothing here
                self.debug(
                    "Configure reporting 0x%02X failed: %s",
                    attribute_id,
                    type(err).__name__,
                )
                continue
            self.debug("Configure reporting 0x%02X: %s", attribute_id, response)

    def _handle_session_established(self) -> None:
        """`0x3B`: the lock opened a serial session — the one moment a `0x25` is answered.

        The recorded request is re-sent here. A duplicate `0x3B` within a few seconds is ignored so
        a burst of session reports cannot spam the link.
        """
        request = self._integration_request
        if request is None:
            return
        now = time.monotonic()
        if now - self._integration_sent_at < INTEGRATION_RESEND_SECONDS:
            return
        self._integration_sent_at = now
        self.create_catching_task(self._send_integration(request))

    async def _send_integration(self, request: IntegrationRequest) -> None:
        """Send the recorded `0x25` request."""
        await self._send_command(
            self.ServerCommandDefs.integration_mode_activation.id,
            encode_integration_mode_activation(request.slot, request.code),
        )

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,
        *,
        update_cache: bool = True,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Turn writes of the configuration parameters into `0xFD` commands.

        A successful write is always put into the shadow, whatever `update_cache` says: the module
        accepts no value it refuses and reports no refusal, so the shadow is the only feedback there
        is. What it does report on the next `0x19` read-back wins.
        """
        results: list[foundation.WriteAttributesStatusRecord] = []
        for key, value in attributes.items():
            try:
                name = self.find_attribute(key).name
            except KeyError:
                results.append(
                    foundation.WriteAttributesStatusRecord(Status.UNSUPPORTED_ATTRIBUTE)
                )
                continue
            spec = PARAMETERS_BY_NAME.get(name)
            if spec is None:
                self.debug("%r is not a configuration parameter", key)
                results.append(foundation.WriteAttributesStatusRecord(Status.READ_ONLY))
                continue
            try:
                payload = encode_set_configuration_parameter(spec.id, value)
                await self._send_command(
                    self.ServerCommandDefs.set_configuration_parameter.id, payload
                )
            except Exception as err:  # noqa: BLE001 - report it to ZHA instead of raising
                self.debug("0xFD write of %s failed: %s", spec.name, type(err).__name__)
                results.append(foundation.WriteAttributesStatusRecord(Status.FAILURE))
            else:
                self._update_attribute(spec.name, value)
                results.append(foundation.WriteAttributesStatusRecord(Status.SUCCESS))
        return [results]

    def command(
        self,
        command_id: int,
        *args: Any,
        manufacturer: int | None = None,
        **kwargs: Any,
    ) -> Any:
        """Record the `0x25` request and send every command without waiting for a reply.

        The module answers no default responses, and nothing at all while gated, so a caller waiting
        for one would only stall for the reply timeout. zigpy still builds these frames with
        `disable_default_response=False` (`0x01`) for a server cluster, while the quirk's own frames
        set the bit (`0x11`); the module answers neither.
        """
        if command_id == self.ServerCommandDefs.integration_mode_activation.id:
            self._record_integration_request(args, kwargs)
        return super().command(
            command_id,
            *args,
            manufacturer=manufacturer,
            expect_reply=False,
            **kwargs,
        )

    def _record_integration_request(
        self, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> None:
        """Keep the `0x25` payload for the `0x3B` re-send."""
        payload = kwargs.get("payload", args[0] if args else None)
        request = decode_integration_request(payload)
        if request is None:
            # Never the payload itself: it carries the door code. Its length and slot are not secret.
            try:
                raw = bytes(payload)
            except (TypeError, ValueError):
                self.debug("0x25 payload is not bytes; not recorded")
                return
            self.debug(
                "0x25 payload of %d bytes, slot %s, is not a slot with a 5 or 6 digit code",
                len(raw),
                raw[:1].hex() or "-",
            )
            return
        self._integration_request = request

    async def _send_command(self, command_id: int, payload: bytes) -> None:
        """Send one `0xEACC` command as an ordinary hub frame."""
        tsn = self.endpoint.device.get_sequence()
        await self._send_frame(
            build_cluster_command_frame(tsn, command_id, payload), command_id, tsn
        )

    async def _send_frame(self, frame: bytes, command_id: int, tsn: int) -> None:
        """Hand the finished frame to zigpy, fire-and-forget."""
        await self.endpoint.request(
            cluster=self.cluster_id,
            sequence=tsn,
            data=frame,
            command_id=command_id,
            expect_reply=False,
        )


# The shadow attributes are named once, from their definitions, so a rename fails loudly.
_ATTR = Ymzb100EaccCluster.AttributeDefs

if not {spec.name for spec in PARAMETERS}.issubset(
    {attribute.name for attribute in _ATTR}
):
    raise ValueError("every PARAMETERS name must be an attribute of Ymzb100EaccCluster")


class SlotCode(t.LVBytes):
    """A user record's code field: length-prefixed packed bytes.

    `"987654"` is the record `98 76 54` — two decimal digits per byte, the lock's own layout. An
    RFID tag is not a PIN, so it passes its bytes as hex.
    """

    def __new__(cls, value: Any) -> SlotCode:
        """Accept the packed bytes as hex or as a byte list."""
        if isinstance(value, str):
            value = bytes.fromhex(value)
        elif isinstance(value, (list, tuple)):
            value = bytes(value)
        if not isinstance(value, (bytes, bytearray)):
            raise ValueError(  # noqa: TRY004 - a bad service-call argument is a ValueError
                f"slot code must be hex or a byte list, got {value!r}"
            )
        if not 1 <= len(value) <= SLOT_CODE_MAX_BYTES:
            raise ValueError(
                f"slot code must be 1..{SLOT_CODE_MAX_BYTES} bytes, got {len(value)}"
            )
        return super().__new__(cls, bytes(value))


def _raw_code_field(command: ZCLCommandDef, field_name: str) -> ZCLCommandDef:
    """Copy a stock command definition, carrying one code field as raw bytes.

    A JSON byte list in a `CharacterString` reaches the wire as the text of that list, and a byte
    above 0x7f becomes two UTF-8 octets.
    """
    schema = {}
    for field in command.schema.fields:
        name = f"{field.name}?" if field.optional else field.name
        schema[name] = SlotCode if field.name == field_name else field.type
    return ZCLCommandDef(id=command.id, schema=schema)


class Ymzb100DoorLock(CustomCluster, DoorLock):
    """`0x0101` with both slot-record code fields retyped; every other definition is zigpy's."""

    class ServerCommandDefs(DoorLock.ServerCommandDefs):
        """Server commands, with the two slot records carried as raw bytes."""

        set_pin_code = _raw_code_field(
            DoorLock.ServerCommandDefs.set_pin_code, "pin_code"
        )
        set_rfid_code = _raw_code_field(
            DoorLock.ServerCommandDefs.set_rfid_code, "rfid_code"
        )


# The lock's own identity, from its `0x1B` product data.
SENSOR_DIAGNOSTICS = (
    (_ATTR.lock_model.name, "Lock model"),
    (_ATTR.lock_firmware_version.name, "Lock firmware version"),
    (_ATTR.lock_hardware_version.name, "Lock hardware version"),
    (_ATTR.lock_api_version.name, "Lock API version"),
)


def _add_diagnostics(builder: QuirkBuilder) -> QuirkBuilder:
    """Add the read-only surface: the last event, identity and tag, state and battery."""
    builder = builder.sensor(
        attribute_name=_ATTR.action.name,
        cluster_id=DOORMAN_CLUSTER_ID,
        entity_type=EntityType.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENUM,
        translation_key="action",
        fallback_name="Action",
    )
    for attribute_name, fallback_name in SENSOR_DIAGNOSTICS:
        builder = builder.sensor(
            attribute_name=attribute_name,
            cluster_id=DOORMAN_CLUSTER_ID,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key=attribute_name,
            fallback_name=fallback_name,
        )
    builder = builder.sensor(
        # The UID of the last tag the lock rejected, to copy into a `set_rfid_code` call.
        attribute_name=_ATTR.unknown_tag.name,
        cluster_id=DOORMAN_CLUSTER_ID,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        translation_key="unknown_tag",
        fallback_name="Unknown tag id",
    )
    return builder.sensor(
        # Not a shadow: the alarm handler re-reads DoorLock attribute 3 and this follows it.
        attribute_name=DoorLock.AttributeDefs.door_state.name,
        cluster_id=DoorLock.cluster_id,
        attribute_converter=door_state_converter,
        device_class=SensorDeviceClass.ENUM,
        translation_key="door_state",
        fallback_name="Door state",
    ).binary_sensor(
        attribute_name=_ATTR.battery_low.name,
        cluster_id=DOORMAN_CLUSTER_ID,
        translation_key="battery_low",
        fallback_name="Low battery",
    )


def _add_controls(builder: QuirkBuilder) -> QuirkBuilder:
    """Add the configuration parameters as entities."""
    return (
        builder.enum(
            attribute_name=_ATTR.silent_mode.name,
            enum_class=SilentMode,
            cluster_id=DOORMAN_CLUSTER_ID,
            entity_type=EntityType.CONFIG,
            translation_key="silent_mode",
            fallback_name="Silent mode",
        )
        .enum(
            attribute_name=_ATTR.language.name,
            enum_class=Language,
            cluster_id=DOORMAN_CLUSTER_ID,
            entity_type=EntityType.CONFIG,
            translation_key="language",
            fallback_name="Language",
        )
        .enum(
            attribute_name=_ATTR.alarm_mode.name,
            enum_class=AlarmMode,
            cluster_id=DOORMAN_CLUSTER_ID,
            entity_type=EntityType.CONFIG,
            translation_key="alarm_mode",
            fallback_name="Alarm mode",
        )
        .number(
            attribute_name=_ATTR.arm_hold_time.name,
            cluster_id=DOORMAN_CLUSTER_ID,
            min_value=10,
            max_value=200,
            step=1,
            entity_type=EntityType.CONFIG,
            translation_key="arm_hold_time",
            fallback_name="Arm hold time",
        )
        .switch(
            attribute_name=_ATTR.part_alarm_enabled.name,
            cluster_id=DOORMAN_CLUSTER_ID,
            off_value=0x00,
            on_value=0x01,
            entity_type=EntityType.CONFIG,
            translation_key="part_alarm_enabled",
            fallback_name="Part alarm enabled",
        )
        .switch(
            attribute_name=_ATTR.auto_relock.name,
            cluster_id=DOORMAN_CLUSTER_ID,
            off_value=0x00,
            on_value=0xFF,
            entity_type=EntityType.CONFIG,
            translation_key="auto_relock",
            fallback_name="Autorelock",
        )
    )


def matches_signature(device: Any) -> bool:
    """Require the node descriptor's manufacturer code.

    The `(manufacturer, model)` pair is matched by the registry; this filter pins the manufacturer
    code so a different Yale module cannot inherit the quirk. The cluster lists are not checked:
    `0xEACC` is never declared, and a firmware variant may add clusters.
    """
    node_descriptor = getattr(device, "node_desc", None)
    if node_descriptor is None:
        return True
    return getattr(node_descriptor, "manufacturer_code", None) in (
        None,
        MANUFACTURER_CODE,
    )


_add_controls(
    _add_diagnostics(
        QuirkBuilder(MANUFACTURER_NAME, MODEL_NAME)
        .filter(matches_signature)
        .adds(Ymzb100EaccCluster)
        .replaces(Ymzb100DoorLock)
        .skip_configuration()
    )
).add_to_registry()
