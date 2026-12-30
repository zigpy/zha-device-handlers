"""Tests for the Zemismart water meter reading decoder."""

import pytest
import zigpy.types as t

from zhaquirks.tuya.tuya_water_meter import _parse_unsigned


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (t.int32s_be(0), 0),
        (t.int32s_be(12345), 12345),
        (t.int32s_be(-2147483648), 2147483648),
        (t.int32s_be(-1), 4294967295),
        (b"\x00\x00\x30\x39", 12345),
        (b"\xff\xff\xff\xff", 4294967295),
        (bytearray(b"\x80\x00\x00\x00"), 2147483648),
    ],
)
def test_parse_unsigned(payload, expected):
    """Decode four-byte readings without scaling or sign extension."""
    assert _parse_unsigned(payload) == expected


@pytest.mark.parametrize("payload", [b"", b"\x00" * 3, b"\x00" * 5])
def test_parse_unsigned_invalid_raw_length(payload):
    """Reject RAW readings that are not exactly four bytes long."""
    with pytest.raises(ValueError, match="Expected a four-byte reading"):
        _parse_unsigned(payload)
