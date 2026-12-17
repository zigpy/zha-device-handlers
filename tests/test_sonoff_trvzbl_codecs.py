"""Tests for the Sonoff TRV-ZBL frame codecs, converters and entity filter."""

from types import SimpleNamespace

import pytest
from zigpy.zcl import foundation

from zhaquirks.sonoff import trvzbl


@pytest.mark.parametrize(
    ("state", "temperature", "frame", "decoded"),
    [
        (0x00, 0, "01 01 00 02 03 00 00 00", (False, None)),
        (0x01, 2000, "01 01 00 02 03 01 d0 07", (True, 2000)),
        (0x02, 2000, "01 01 00 02 03 02 00 00", (True, None)),
        (0x03, 500, "01 01 00 02 03 03 f4 01", (True, 500)),
    ],
)
def test_panel_linkage_codec(state, temperature, frame, decoded):
    """Encode and decode the panel linkage frame."""
    payload = trvzbl._sonoff_trvzbl_encode_panel_linkage(state, temperature)

    assert bytes(payload) == bytes.fromhex(frame)
    assert trvzbl._sonoff_trvzbl_decode_panel_linkage(payload) == decoded


@pytest.mark.parametrize(
    ("state", "temperature", "frame", "decoded"),
    [
        (0x00, 0, "01 01 00 01 03 00 00 00", (False, None)),
        (0x01, -500, "01 01 00 01 03 01 0c fe", (True, -500)),
        (0x02, 2150, "01 01 00 01 03 02 00 00", (True, None)),
        (0x03, 10000, "01 01 00 01 03 03 10 27", (True, 10000)),
    ],
)
def test_remote_temperature_codec(state, temperature, frame, decoded):
    """Encode and decode the remote temperature frame."""
    payload = trvzbl._sonoff_trvzbl_encode_remote_temperature(state, temperature)

    assert bytes(payload) == bytes.fromhex(frame)
    assert trvzbl._sonoff_trvzbl_decode_remote_temperature(payload) == decoded


@pytest.mark.parametrize(
    ("encoder", "state", "temperature"),
    [
        (trvzbl._sonoff_trvzbl_encode_panel_linkage, 0x04, 2000),
        (trvzbl._sonoff_trvzbl_encode_panel_linkage, 0x01, 499),
        (trvzbl._sonoff_trvzbl_encode_panel_linkage, 0x01, 3001),
        (trvzbl._sonoff_trvzbl_encode_remote_temperature, 0x04, 2000),
        (trvzbl._sonoff_trvzbl_encode_remote_temperature, 0x01, -3001),
        (trvzbl._sonoff_trvzbl_encode_remote_temperature, 0x01, 10001),
    ],
)
def test_linkage_encoders_reject_invalid_input(encoder, state, temperature):
    """Reject unknown bind states and out of range temperatures."""
    with pytest.raises(ValueError):
        encoder(state, temperature)


@pytest.mark.parametrize(
    ("decoder", "item_type", "other_type"),
    [
        (trvzbl._sonoff_trvzbl_decode_panel_linkage, "02", "01"),
        (trvzbl._sonoff_trvzbl_decode_remote_temperature, "01", "02"),
    ],
)
def test_linkage_decoders(decoder, item_type, other_type):
    """Skip unrelated items and ignore malformed frames."""
    skipped = f"01 01 00 {other_type} 01 aa {item_type} 03 01 d0 07"
    assert decoder(bytes.fromhex(skipped)) == (True, 2000)

    for frame in (
        "",
        "00 01 00",
        "01 00 00",
        "01 01 01",
        "01 01 00 " + item_type,
        f"01 01 00 {item_type} 03 01",
        f"01 01 00 {item_type} 03 04 d0 07",
        f"01 01 00 {other_type} 03 01 d0 07",
    ):
        assert decoder(bytes.fromhex(frame)) == (None, None), frame


@pytest.mark.parametrize(
    "value",
    [
        b"\x00\x01\x02",
        bytearray(b"\x00\x01\x02"),
        memoryview(b"\x00\x01\x02"),
        [0, 1, 2],
        (0, 1, 2),
        range(3),
        trvzbl.Uint8ArrayPayload(b"\x00\x01\x02"),
    ],
)
def test_uint8_array_payload_inputs(value):
    """Accept the supported input types."""
    assert bytes(trvzbl.Uint8ArrayPayload(value)) == b"\x00\x01\x02"


def test_uint8_array_payload_wire_format():
    """Serialize and deserialize the element type and count header."""
    wire = bytes.fromhex("20 02 00 01 02")

    assert trvzbl.Uint8ArrayPayload(b"\x01\x02").serialize() == wire
    assert trvzbl.Uint8ArrayPayload.deserialize(wire + b"\xff") == (
        b"\x01\x02",
        b"\xff",
    )
    assert trvzbl.Uint8ArrayPayload(None) == b""


@pytest.mark.parametrize("wire", ["20 00", "21 00 00", "20 02 00 01"])
def test_uint8_array_payload_rejects_bad_data(wire):
    """Reject short data and a wrong element type."""
    with pytest.raises(ValueError):
        trvzbl.Uint8ArrayPayload.deserialize(bytes.fromhex(wire))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "Normal"),
        (0x0A020000, "Normal"),
        (0x0A020004, "Low battery"),
        (0x0A020003, "Temperature sensor issue, Valve adjustment issue"),
        (0x0A020041, "Temperature sensor issue, Unknown"),
        (0x40, "Unknown"),
        (-1, "Unknown"),
        (0x100000000, "Unknown"),
        (None, "Unknown"),
    ],
)
def test_fault_code_converter(value, expected):
    """Decode the packed fault code."""
    assert trvzbl.convert_sonoff_trvzbl_fault_code(value) == expected


@pytest.mark.parametrize(
    ("converter", "value", "expected"),
    [
        (trvzbl.convert_sonoff_trvzbl_motor_travel_calibration_status, 0, "Normal"),
        (trvzbl.convert_sonoff_trvzbl_motor_travel_calibration_status, 1, "Failed"),
        (
            trvzbl.convert_sonoff_trvzbl_motor_travel_calibration_status,
            7,
            "Unknown 0x07",
        ),
        (
            trvzbl.convert_sonoff_trvzbl_motor_travel_calibration_status,
            None,
            "Unknown",
        ),
        (trvzbl.convert_sonoff_trvzbl_device_work_mode, 4, "Schedule"),
        (
            trvzbl.convert_sonoff_trvzbl_device_work_mode,
            trvzbl.SonoffDeviceWorkMode.Manual,
            "Manual",
        ),
        (trvzbl.convert_sonoff_trvzbl_device_work_mode, 9, "Unknown 0x09"),
        (trvzbl.convert_sonoff_trvzbl_device_work_mode, None, "Unknown"),
        (trvzbl.convert_sonoff_trvzbl_weekly_program_state, 0, "none"),
        (trvzbl.convert_sonoff_trvzbl_weekly_program_state, 0x03, "Monday, Tuesday"),
        (trvzbl.convert_sonoff_trvzbl_weekly_program_state, 0x81, "Monday, unknown"),
        (trvzbl.convert_sonoff_trvzbl_weekly_program_state, None, "unknown"),
    ],
)
def test_status_converters(converter, value, expected):
    """Decode status values into display text."""
    assert converter(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (b"", "Not detected"),
        (bytes.fromhex("00 01 01"), "Detected"),
        (bytes.fromhex("00 01 00"), "Not detected"),
        (bytes.fromhex("20 03 00 00 01 01"), "Detected"),
        ([0, 1, 1], "Detected"),
        (bytes.fromhex("01 01 01"), None),
        (bytes.fromhex("00 00 00"), None),
        ("text", None),
        (object(), None),
    ],
)
def test_open_window_converter(value, expected):
    """Decode the HVAC open window notification."""
    assert trvzbl.convert_sonoff_trvzbl_open_window_detected(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, b""),
        (b"\x01", b"\x01"),
        ([1, 2], b"\x01\x02"),
        (SimpleNamespace(value=[1, 2]), b"\x01\x02"),
        (SimpleNamespace(values=[3]), b"\x03"),
        (5, b""),
    ],
)
def test_hvac_notification_payload(value, expected):
    """Normalize the notification array into bytes."""
    payload = trvzbl.SonoffHvacMessageNotification(value)

    assert payload.serialize() == expected
    assert trvzbl.SonoffHvacMessageNotification.deserialize(expected) == (expected, b"")


def test_write_result_helpers():
    """Treat empty and failed write responses as unsuccessful."""
    failure = foundation.WriteAttributesStatusRecord(foundation.Status.FAILURE, 0)

    assert trvzbl._sonoff_trvzbl_write_succeeded(trvzbl._sonoff_trvzbl_success_result())
    assert not trvzbl._sonoff_trvzbl_write_succeeded([])
    assert not trvzbl._sonoff_trvzbl_write_succeeded([[failure]])


def test_attribute_lookup_helpers():
    """Find attributes by name or ID."""
    attr = trvzbl.CustomSonoffCluster.AttributeDefs.child_lock

    for key in (attr.name, attr.id):
        attributes = {key: True}
        assert trvzbl._sonoff_trvzbl_peek(attributes, attr) == (True, True)
        assert trvzbl._sonoff_trvzbl_pop(attributes, attr) == (True, True)
        assert trvzbl._sonoff_trvzbl_pop(attributes, attr) == (False, None)
        assert trvzbl._sonoff_trvzbl_peek(attributes, attr) == (False, None)

    assert trvzbl._sonoff_trvzbl_mode_in(1, (trvzbl.SonoffTemporaryMode.Timer,))
    assert not trvzbl._sonoff_trvzbl_mode_in(None, (0,))


@pytest.mark.parametrize(
    ("entity", "replaced"),
    [
        (
            SimpleNamespace(
                unique_id_suffix="local_temperature_calibration", cluster_id=None
            ),
            True,
        ),
        (SimpleNamespace(translation_key="min_heat_setpoint_limit"), True),
        (SimpleNamespace(fallback_name="Max heat setpoint limit"), True),
        (SimpleNamespace(translation_key="local_temperature_offset"), False),
        (SimpleNamespace(), False),
        (
            SimpleNamespace(
                unique_id_suffix="local_temperature_calibration",
                cluster_id=trvzbl.SonoffThermostat.cluster_id,
            ),
            True,
        ),
        (
            SimpleNamespace(
                unique_id_suffix="local_temperature_calibration",
                cluster_id=trvzbl.CustomSonoffCluster.cluster_id,
            ),
            False,
        ),
        (
            SimpleNamespace(
                translation_key="max_heat_setpoint_limit",
                cluster=SimpleNamespace(cluster_id=trvzbl.SonoffThermostat.cluster_id),
            ),
            True,
        ),
        (
            SimpleNamespace(
                translation_key="min_heat_setpoint_limit",
                cluster=SimpleNamespace(
                    cluster_id=trvzbl.CustomSonoffCluster.cluster_id
                ),
            ),
            False,
        ),
    ],
)
def test_replaced_default_entity_filter(entity, replaced):
    """Match only the default entities the quirk replaces."""
    assert trvzbl._sonoff_trvzbl_is_replaced_default_entity(entity) is replaced
