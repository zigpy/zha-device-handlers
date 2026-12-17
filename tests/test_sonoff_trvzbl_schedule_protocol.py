"""Tests for the Sonoff TRV-ZBL private schedule command and response codec."""

import pytest

from zhaquirks.sonoff import trvzbl

Command = trvzbl.SonoffScheduleGroupCommand


def test_schedule_group_read_command_serialization_and_repr():
    """Serialize the compact schedule read request."""
    command = Command(0x01, 0x00, 0x02)

    assert command.serialize() == bytes.fromhex("01 00 02")
    assert repr(command) == (
        "SonoffScheduleGroupCommand(schedule_type=1, read_or_write=0, active_num=2)"
    )


def test_schedule_group_write_command_serialization_and_repr():
    """Serialize transition times and signed temperatures in little-endian order."""
    command = Command(
        0x01,
        0x01,
        0x02,
        transition_count=2,
        day_of_week=0x03,
        mode=0x01,
        transition_1_time=0,
        transition_1_heat_setpoint=2000,
        transition_2_time=420,
        transition_2_heat_setpoint=-50,
    )

    assert command.serialize() == bytes.fromhex(
        "01 01 02 02 03 01 00 00 d0 07 a4 01 ce ff"
    )
    assert repr(command) == (
        "SonoffScheduleGroupCommand(schedule_type=1, read_or_write=1, active_num=2, "
        "transition_count=2, day_of_week=3, mode=1, transition_1_time=0, "
        "transition_1_heat_setpoint=2000, transition_2_time=420, "
        "transition_2_heat_setpoint=-50)"
    )


@pytest.mark.parametrize(
    ("schedule_type", "read_or_write", "active_num"),
    [(-1, 0, 0), (256, 0, 0), (1, -1, 0), (1, 0, 256)],
)
def test_schedule_group_command_rejects_invalid_header_bytes(
    schedule_type, read_or_write, active_num
):
    """Reject values outside the uint8 header fields."""
    with pytest.raises(ValueError, match="uint8"):
        Command(schedule_type, read_or_write, active_num).serialize()


def test_schedule_group_command_rejects_unknown_operation():
    """Only read (0) and write (1) operation values are supported."""
    with pytest.raises(ValueError, match="Unsupported schedule read_or_write"):
        Command(0x01, 0x02, 0x00).serialize()


@pytest.mark.parametrize(
    ("fields", "missing"),
    [
        ({"transition_count": None, "day_of_week": 1, "mode": 1}, "transition_count"),
        ({"transition_count": 1, "day_of_week": None, "mode": 1}, "day_of_week"),
        ({"transition_count": 1, "day_of_week": 1, "mode": None}, "mode"),
    ],
)
def test_schedule_group_write_requires_header_fields(fields, missing):
    """Reject a write request when one of its required fields is absent."""
    with pytest.raises(ValueError, match=missing):
        Command(1, 1, 0, **fields).serialize()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"transition_count": 256, "day_of_week": 1, "mode": 1}, "uint8"),
        ({"transition_count": 1, "day_of_week": -1, "mode": 1}, "uint8"),
        ({"transition_count": 1, "day_of_week": 1, "mode": 256}, "uint8"),
    ],
)
def test_schedule_group_write_rejects_invalid_control_fields(fields, message):
    """Validate the transition count, weekday bitmap and schedule mode."""
    with pytest.raises(ValueError, match=message):
        Command(1, 1, 0, **fields).serialize()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("transition_1_time", -1, "uint16"),
        ("transition_1_time", 65536, "uint16"),
        ("transition_1_heat_setpoint", -32769, "int16"),
        ("transition_1_heat_setpoint", 32768, "int16"),
    ],
)
def test_schedule_group_write_rejects_out_of_range_transition_values(
    field, value, message
):
    """Reject transition values that cannot be represented on the wire."""
    fields = {
        "transition_count": 1,
        "day_of_week": 1,
        "mode": 1,
        "transition_1_time": 0,
        "transition_1_heat_setpoint": 2000,
    }
    fields[field] = value

    with pytest.raises(ValueError, match=message):
        Command(1, 1, 0, **fields).serialize()


@pytest.mark.parametrize(
    ("fields", "missing"),
    [
        (
            {
                "transition_count": 1,
                "day_of_week": 1,
                "mode": 1,
                "transition_1_heat_setpoint": 2000,
            },
            "transition_1_time",
        ),
        (
            {
                "transition_count": 1,
                "day_of_week": 1,
                "mode": 1,
                "transition_1_time": 0,
            },
            "transition_1_heat_setpoint",
        ),
    ],
)
def test_schedule_group_write_requires_transition_fields(fields, missing):
    """Reject write payloads that omit a transition time or temperature."""
    with pytest.raises(ValueError, match=missing):
        Command(1, 1, 0, **fields).serialize()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (b"\x01\x02", b"\x01\x02"),
        (bytearray(b"\x01\x02"), b"\x01\x02"),
        ([1, 2], b"\x01\x02"),
        (([1, 2],), b"\x01\x02"),
        (memoryview(b"\x01\x02"), b"\x01\x02"),
        (object(), b""),
    ],
)
def test_schedule_response_bytes_normalization(value, expected):
    """Accept zigpy's common decoded argument shapes."""
    assert trvzbl._sonoff_trvzbl_bytes(value) == expected


@pytest.mark.parametrize(
    ("payload", "status_name"),
    [("01 01 02 00", "success"), ("01 01 02 01", "fail")],
)
def test_schedule_group_write_response(payload, status_name):
    """Decode a four-byte schedule write acknowledgement."""
    result = trvzbl.parse_sonoff_trvzbl_schedule_group(bytes.fromhex(payload))

    assert result == {
        "response_type": "write",
        "schedule_type": 1,
        "read_or_write": 1,
        "active_num": 2,
        "status": 0 if status_name == "success" else 1,
        "status_name": status_name,
        "raw": payload,
    }


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        bytes.fromhex("01 00 02 01 01"),
        bytes.fromhex("01 00 02 00 01 01"),
        bytes.fromhex("01 00 02 01 01 01"),
    ],
)
def test_schedule_group_read_response_rejects_short_or_empty_data(payload):
    """Ignore responses without a complete non-empty transition list."""
    assert trvzbl.parse_sonoff_trvzbl_schedule_group(payload) is None


def test_schedule_group_read_response_rejects_truncated_transition(caplog):
    """Reject a response whose declared transition count exceeds its payload."""
    payload = bytes.fromhex("01 00 02 01 01 01 00 00")

    assert trvzbl.parse_sonoff_trvzbl_schedule_group(payload) is None
    assert "schedule response truncated" in caplog.text


def test_schedule_group_read_response_rejects_valid_entry_after_padding(caplog):
    """Treat a valid transition after a padding slot as a malformed response."""
    payload = bytes.fromhex("01 00 02 02 01 01 ff ff 00 00 00 00 d0 07")

    assert trvzbl.parse_sonoff_trvzbl_schedule_group(payload) is None
    assert "valid entry after padding" in caplog.text


def test_schedule_group_read_response_rejects_all_padding_slots():
    """Do not accept a schedule containing no real transitions."""
    payload = bytes.fromhex("01 00 02 02 01 01 ff ff 00 00 ff ff 00 00")

    assert trvzbl.parse_sonoff_trvzbl_schedule_group(payload) is None


def test_schedule_group_read_response_deduplicates_display_and_keeps_editor_data():
    """Collapse repeated display entries while retaining the decoded editor list."""
    payload = bytes.fromhex(
        "01 00 02 04 03 01 "
        "00 00 d0 07 "
        "3c 00 66 08 "
        "3c 00 66 08 "
        "ff ff 00 00"
    )

    result = trvzbl.parse_sonoff_trvzbl_schedule_group(payload)

    assert result is not None
    assert result["response_type"] == "read"
    assert result["active_num"] == 2
    assert result["transition_count"] == 4
    assert result["day_name"] == "Sunday, Monday"
    assert result["schedule"] == "00:00/20 01:00/21.5"
    assert result["editor_transitions"] == [
        (0, 2000),
        (60, 2150),
        (60, 2150),
    ]


def test_schedule_group_read_response_formats_unknown_day_bit():
    """Preserve an unrecognized weekday bitmap in a diagnostic name."""
    payload = bytes.fromhex("01 00 00 01 80 01 58 02 d0 07")

    result = trvzbl.parse_sonoff_trvzbl_schedule_group(payload)

    assert result is not None
    assert result["day_name"] == "unknown_0x80"
    assert result["schedule"] == "10:00/20"


@pytest.mark.parametrize(
    ("converter", "valid", "invalid", "message"),
    [
        (trvzbl._sonoff_trvzbl_uint8, 255, 256, "uint8"),
        (trvzbl._sonoff_trvzbl_uint16, 65535, 65536, "uint16"),
        (trvzbl._sonoff_trvzbl_int16, -32768, 32768, "int16"),
    ],
)
def test_schedule_numeric_range_helpers(converter, valid, invalid, message):
    """Accept the numeric type boundaries and reject values beyond them."""
    assert converter(valid, "value") == valid
    with pytest.raises(ValueError, match=message):
        converter(invalid, "value")


def test_schedule_format_helpers():
    """Format minute offsets and compact transition sequences."""
    assert trvzbl._sonoff_trvzbl_format_minutes(605) == "10:05"
    assert trvzbl._sonoff_trvzbl_format_schedule([(0, 2000), (605, 2150)]) == (
        "00:00/20 10:05/21.5"
    )
