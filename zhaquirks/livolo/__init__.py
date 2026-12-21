"""Shared constants and raw frame handling for Livolo devices.

Livolo devices do not speak standard ZCL on cluster 0x0001.  They send raw
frames with a proprietary header (``7a d1 ...`` / ``7c d2 15 d8 ...``) and
accept "write attributes" frames whose data type byte actually selects the
gang or command on the device.

The parsing and framing below are a direct port of Zigbee2MQTT's ``livolo.ts``
converter and of the reverse-engineered Livolo gateway captures documented in
https://github.com/Koenkk/zigbee2mqtt/issues/33433.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import enum
from typing import Any

LIVOLO_MANUFACTURER_CODE = 0x1AD2

#: Livolo devices are controlled on endpoint 6, even when they only expose
#: Basic there.  Zigbee2MQTT always targets endpoint 6 as well.
LIVOLO_ENDPOINT_ID = 6

#: Zigbee2MQTT sends every command/write/read-response from the coordinator
#: endpoint 1 (the adapter default when ``srcEndpoint`` is not given).
LIVOLO_CONTROL_SOURCE_ENDPOINT = 1

#: Zigbee2MQTT explicitly sends its poll from endpoint 8.
LIVOLO_POLL_SOURCE_ENDPOINT = 8

#: How often the device is asked for its state, in seconds.
#:
#: These devices do not report every physical button press on their own, so
#: Zigbee2MQTT polls them every five minutes.  We poll a bit more often so the
#: entities in Home Assistant stay reasonably fresh; the frame is tiny and the
#: devices are mains powered.
LIVOLO_POLL_INTERVAL = 60.0

#: How long a standard ZCL request (attribute read, bind, reporting) may take
#: before it is considered unanswered.
LIVOLO_REQUEST_TIMEOUT = 5.0

#: Timeout for the state read, in seconds.
#:
#: The switches join as sleepy end devices: the coordinator keeps the reply
#: until the device polls its parent, which can take several seconds.  The
#: standard 5 s request timeout is too short for that, so the poll uses a
#: longer one (the reply is still applied if it arrives later).
LIVOLO_STATE_TIMEOUT = 15.0

#: Reporting intervals requested for the standard OnOff attribute.  The device
#: is mains powered, so a 15 minute maximum keeps the traffic low.
LIVOLO_REPORT_MIN_INTERVAL = 0
LIVOLO_REPORT_MAX_INTERVAL = 900

#: How long after a gang command the replies to older reads are ignored.
#:
#: The read and the command travel in parallel: a read that was already in
#: flight when the command was sent describes the previous state, and applying
#: it would visibly undo the command in Home Assistant.
LIVOLO_WRITE_SETTLE = 5.0

#: How long to wait for the proprietary state frame after the poll toggle.
#:
#: The tested firmwares answer in 15-70 ms, but the reply is a separate frame:
#: without this grace the fallback OnOff read would be sent before the state
#: frame arrives, defeating the purpose of the poll.
LIVOLO_REPLY_GRACE = 0.5

#: Standard ZCL OnOff attribute (the gang bitfield on some firmwares).
ONOFF_ATTRIBUTE_ID = 0x0000

#: The manufacturer frames always use this transaction sequence number.
LIVOLO_TSN = 0xE9

#: ZCL profile id, used by the raw transport and the poll endpoint.
ZCL_PROFILE_ID = 0x0104

#: Z-Stack status returned by ``AF.Register`` when the endpoint is already
#: registered (e.g. a second Livolo device registers endpoint 8 again).
ZNP_STATUS_APS_DUPLICATE_ENTRY = 0xB8

CLUSTER_POWER_CONFIGURATION = 0x0001
CLUSTER_ON_OFF = 0x0006
CLUSTER_LEVEL_CONTROL = 0x0008

# ---------------------------------------------------------------------------
# Livolo attribute IDs on cluster 0x0001
# ---------------------------------------------------------------------------

#: Switch state write (also the "poll" attribute).
ATTR_LIVOLO_SWITCH = 0x0001
#: Attribute used by the "keep me joined" handshake.
ATTR_LIVOLO_PREVENT_DISCONNECT = 0x2002

#: The byte that follows the attribute id in a Livolo vendor write is *not* a
#: ZCL data type: it selects the gang on the device.
GANG_LEFT = 0x01
GANG_RIGHT = 0x02

#: gang name -> selector byte of the vendor write.
GANG_SELECTORS = {
    "left": GANG_LEFT,
    "right": GANG_RIGHT,
}

#: gang name -> bit set in the first payload byte when the gang is on.
GANG_BITS = {
    "left": 0x01,
    "right": 0x02,
}

#: Mask of the bits that can carry a gang state.  Some firmwares answer the
#: OnOff read with extra high bits set (e.g. ``0xe0``) that do not describe a
#: gang; such a reply is not a state and must be ignored.  The tested one gang
#: unit reports ``0x07`` when it is on, so bits above the two supported gangs
#: are accepted as part of a valid bitfield.
GANG_BITS_MASK = 0x0F

# ---------------------------------------------------------------------------
# Raw frame headers
# ---------------------------------------------------------------------------

#: ``7a d1`` followed by the 8 byte IEEE address: state report.
HEADER_STATE = b"\x7a\xd1"
#: ``7c d2 15 d8 80``: device information frame.  New firmwares put the type
#: at index 14 behind a ``0x13`` marker at index 13; older ones send
#: ``0x11``/``0x12`` there and no usable type at all.
HEADER_INFO = b"\x7c\xd2\x15\xd8\x80"
#: Marker byte that introduces the device type in an information frame.
INFO_TYPE_MARKER = 0x13
#: Index of the device type byte in an information frame.
INFO_TYPE_INDEX = 14
#: ``7c d2 15 d8 00``: legacy state report (state byte at index 15).
HEADER_LEGACY_STATE = b"\x7c\xd2\x15\xd8\x00"

#: Manufacturer ZCL header: frame control 0x7c, manufacturer code 0x1ad2 (LE),
#: transaction sequence number 0xe9.
MANUFACTURER_HEADER = (
    bytes([0x7C]) + LIVOLO_MANUFACTURER_CODE.to_bytes(2, "little") + bytes([LIVOLO_TSN])
)

#: ZCL frame control used by Zigbee2MQTT for its plain cluster commands
#: (cluster-specific command, client -> server): ``01 00 02`` is a toggle.
PLAIN_FRAME_CONTROL = 0x01

# General command ids used in the vendor frames
COMMAND_READ_ATTRIBUTES_RESPONSE = 0x01
COMMAND_WRITE_ATTRIBUTES = 0x02

# Device types sent in the information frame that this quirk supports.
DEVICE_TYPE_SWITCH = 1
DEVICE_TYPE_SWITCH_2GANG = 2


class LivoloDeviceType(enum.IntEnum):
    """Device type reported by a Livolo information frame."""

    UNKNOWN = 0
    SWITCH = DEVICE_TYPE_SWITCH
    SWITCH_2GANG = DEVICE_TYPE_SWITCH_2GANG


# ---------------------------------------------------------------------------
# Virtual attributes exposed by the quirk's cluster
# ---------------------------------------------------------------------------

ATTR_LEFT = 0x1000
ATTR_RIGHT = 0x1001
ATTR_DEVICE_TYPE = 0x1010

VIRTUAL_ATTRIBUTE_IDS = frozenset(
    {
        ATTR_LEFT,
        ATTR_RIGHT,
        ATTR_DEVICE_TYPE,
    }
)

# ---------------------------------------------------------------------------
# Model identifiers
# ---------------------------------------------------------------------------

#: The model string of the tested switches.  It is padded with trailing spaces
#: (Zigbee2MQTT uses ``"TI0001          "``) and the amount of padding differs
#: between firmware revisions, so the quirk is registered with 0-32 trailing
#: spaces.
MODEL_IDS = ("TI0001",)

MAX_MODEL_PADDING = 32


class FrameKind(enum.Enum):
    """Kind of raw Livolo frame."""

    STATE = "state"
    LEGACY_STATE = "legacy_state"
    INFO = "info"


@dataclass(frozen=True)
class LivoloFrame:
    """A parsed Livolo raw frame."""

    kind: FrameKind
    attributes: dict[int, Any] = field(default_factory=dict)
    dp: int | None = None
    device_type: LivoloDeviceType | None = None
    info_type: int | None = None
    raw: bytes = b""

    @property
    def prevent_disconnect(self) -> bool:
        """Whether this frame may need a read response to keep the device joined."""
        return self.kind is FrameKind.STATE and self.dp in (1, 2)


def _switch_attributes(status: int) -> dict[int, bool]:
    """Map an OnOff bitfield to the gang attributes."""
    return {
        ATTR_LEFT: bool(status & 0x01),
        ATTR_RIGHT: bool(status & 0x02),
    }


def _parse_state_frame(data: bytes) -> LivoloFrame:
    """Parse a ``7a d1`` state frame."""
    dp = data[10]
    attributes: dict[int, Any] = {}

    # Only switches are supported: dp 7 carries the gang bitfield at index 14
    # and the rarer dp 13 at index 13.
    if dp == 7:
        attributes = _switch_attributes(data[14])
    elif dp == 13:
        attributes = _switch_attributes(data[13])

    return LivoloFrame(
        kind=FrameKind.STATE,
        attributes=attributes,
        dp=dp,
        raw=data,
    )


def parse_frame(data: bytes) -> LivoloFrame | None:
    """Parse a raw Livolo frame received on cluster 0x0001."""
    if len(data) < 16:
        return None

    if data[0:2] == HEADER_STATE:
        return _parse_state_frame(data)

    if data[0:5] == HEADER_INFO:
        # New firmwares send ``13 <type> 00`` from index 13; older ones send
        # ``11``/``12`` there and no device type at all (e.g. the 2 gang unit
        # reports ``12 00 e0``, where ``e0`` is not a gang state either).
        info_type: int | None = None
        detected: LivoloDeviceType | None = None
        if (
            len(data) > INFO_TYPE_INDEX
            and data[INFO_TYPE_INDEX - 1] == INFO_TYPE_MARKER
        ):
            info_type = data[INFO_TYPE_INDEX]
            try:
                detected = LivoloDeviceType(info_type)
            except ValueError:
                detected = None
            if detected is LivoloDeviceType.UNKNOWN:
                detected = None
        attributes: dict[int, Any] = {}
        if detected is not None:
            attributes[ATTR_DEVICE_TYPE] = int(detected)
        return LivoloFrame(
            kind=FrameKind.INFO,
            attributes=attributes,
            device_type=detected,
            info_type=info_type,
            raw=data,
        )

    if data[0:5] == HEADER_LEGACY_STATE:
        return LivoloFrame(
            kind=FrameKind.LEGACY_STATE,
            attributes=_switch_attributes(data[15]),
            raw=data,
        )

    return None


def read_response_frame() -> bytes:
    """Build the manufacturer Read Attributes Response used as keep-alive.

    The payload is exactly what Zigbee2MQTT sends for a switch: attribute
    0x2002, data type ``0x0e`` and a single zero byte.
    """
    return (
        MANUFACTURER_HEADER
        + bytes([COMMAND_READ_ATTRIBUTES_RESPONSE])
        + ATTR_LIVOLO_PREVENT_DISCONNECT.to_bytes(2, "little")
        + b"\x00"
        + bytes([0x0E])
        + b"\x00"
    )


def manufacturer_write_frame(
    command_id: int, attr_id: int, selector: int, value: bytes
) -> bytes:
    """Build a Livolo vendor write frame.

    ``selector`` is the byte that Livolo expects where a ZCL data type would
    normally be; it selects the gang.
    """
    padded = bytes(value).ljust(8, b"\x00")[:8]
    return (
        MANUFACTURER_HEADER
        + bytes([command_id])
        + int(attr_id).to_bytes(2, "little")
        + bytes([selector])
        + padded
    )


def toggle_frame(tsn: int = 0) -> bytes:
    """Build the ``genOnOff.toggle`` frame used to poll a Livolo device."""
    return bytes([PLAIN_FRAME_CONTROL, tsn & 0xFF, 0x02])


def level_move_frame(level: int, transition: int, tsn: int) -> bytes:
    """Build the ``genLevelCtrl.moveToLevelWithOnOff`` frame."""
    return bytes(
        [
            PLAIN_FRAME_CONTROL,
            tsn & 0xFF,
            0x04,
            level & 0xFF,
            transition & 0xFF,
            0x00,
            0x00,
        ]
    )


__all__ = [
    "ATTR_DEVICE_TYPE",
    "ATTR_LEFT",
    "ATTR_LIVOLO_PREVENT_DISCONNECT",
    "ATTR_LIVOLO_SWITCH",
    "ATTR_RIGHT",
    "CLUSTER_LEVEL_CONTROL",
    "CLUSTER_ON_OFF",
    "CLUSTER_POWER_CONFIGURATION",
    "COMMAND_READ_ATTRIBUTES_RESPONSE",
    "COMMAND_WRITE_ATTRIBUTES",
    "FrameKind",
    "GANG_BITS",
    "GANG_BITS_MASK",
    "GANG_SELECTORS",
    "HEADER_INFO",
    "HEADER_LEGACY_STATE",
    "HEADER_STATE",
    "INFO_TYPE_INDEX",
    "INFO_TYPE_MARKER",
    "LIVOLO_CONTROL_SOURCE_ENDPOINT",
    "LIVOLO_ENDPOINT_ID",
    "LIVOLO_MANUFACTURER_CODE",
    "LIVOLO_POLL_INTERVAL",
    "LIVOLO_POLL_SOURCE_ENDPOINT",
    "LIVOLO_REPLY_GRACE",
    "LIVOLO_REPORT_MAX_INTERVAL",
    "LIVOLO_REPORT_MIN_INTERVAL",
    "LIVOLO_REQUEST_TIMEOUT",
    "LIVOLO_STATE_TIMEOUT",
    "LIVOLO_TSN",
    "LIVOLO_WRITE_SETTLE",
    "LivoloDeviceType",
    "LivoloFrame",
    "MANUFACTURER_HEADER",
    "MAX_MODEL_PADDING",
    "MODEL_IDS",
    "ONOFF_ATTRIBUTE_ID",
    "PLAIN_FRAME_CONTROL",
    "VIRTUAL_ATTRIBUTE_IDS",
    "ZCL_PROFILE_ID",
    "ZNP_STATUS_APS_DUPLICATE_ENTRY",
    "level_move_frame",
    "manufacturer_write_frame",
    "parse_frame",
    "read_response_frame",
    "toggle_frame",
]
