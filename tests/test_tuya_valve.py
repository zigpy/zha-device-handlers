"""Tests for Tuya quirks."""

from datetime import datetime
from unittest import mock

import pytest
import time_machine
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import foundation

from tests.common import ClusterListener, wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.builder.metadata import EntityMetadata
import zhaquirks.tuya
from zhaquirks.tuya.mcu import TuyaMCUCluster

zhaquirks.setup()


@pytest.mark.parametrize(
    "msg,attr_name,value",
    [
        (
            b"\x09\x5d\x02\x00\x4c\x06\x02\x00\x04\x00\x00\x00\x04",  # time left 4min
            "time_left",
            4,
        ),
        (
            b"\x09\x5d\x02\x00\x4c\x06\x02\x00\x04\x00\x00\x02\x57",  # time left max 599min
            "time_left",
            599,
        ),
        (
            b"\x09\x56\x02\x00\x21\x6c\x01\x00\x01\x01",  # frost lock active
            "frost_lock",
            0x01,
        ),
        (
            b"\x09\x56\x02\x00\x21\x6c\x01\x00\x01\x00",  # frost lock inactive
            "frost_lock",
            0x00,
        ),
    ],
)
async def test_parkside_handle_get_data(
    zigpy_device_from_v2_quirk, msg, attr_name, value
):
    """Test handle_get_data for multiple attributes."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_htnnfasr", "TS0601")
    ep = quirked.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    cluster_listener = ClusterListener(ep.tuya_manufacturer)

    hdr, data = ep.tuya_manufacturer.deserialize(msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert len(cluster_listener.attribute_updates) == 1
    attr_id = ep.tuya_manufacturer.attributes_by_name.get(attr_name).id
    assert cluster_listener.attribute_updates[0][0] == attr_id
    assert cluster_listener.attribute_updates[0][1] == value

    assert ep.tuya_manufacturer.get(attr_id) == value


async def test_command_psbzs(zigpy_device_from_v2_quirk):
    """Test executing cluster commands for PARKSIDE water valve."""

    water_valve_dev = zigpy_device_from_v2_quirk("_TZE200_htnnfasr", "TS0601")
    tuya_cluster = water_valve_dev.endpoints[1].tuya_manufacturer
    switch_cluster = water_valve_dev.endpoints[1].on_off
    tuya_listener = ClusterListener(tuya_cluster)

    assert len(tuya_listener.cluster_commands) == 0
    assert len(tuya_listener.attribute_updates) == 0

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as m1:
        rsp = await switch_cluster.command(0x0001)

        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=61184,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x01\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == foundation.Status.SUCCESS


async def test_write_attr_psbzs(zigpy_device_from_v2_quirk):
    """Test write cluster attributes for PARKSIDE water valve."""

    water_valve_dev = zigpy_device_from_v2_quirk("_TZE200_htnnfasr", "TS0601")
    tuya_cluster = water_valve_dev.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as m1:
        (status,) = await tuya_cluster.write_attributes(
            {
                "timer_duration": 15,
            }
        )
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=61184,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x05\x02\x00\x04\x00\x00\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await tuya_cluster.write_attributes(
            {
                "frost_lock_reset": 0,
            }
        )
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=61184,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02m\x01\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]


@pytest.mark.parametrize(
    "model,manuf,use_minutes",
    [
        ("_TZE200_sh1btabb", "TS0601", True),
        ("_TZE200_a7sghmms", "TS0601", False),
        ("_TZE204_a7sghmms", "TS0601", False),
        ("_TZE200_7ytb3h8u", "TS0601", False),
        ("_TZE204_7ytb3h8u", "TS0601", False),
        ("_TZE284_7ytb3h8u", "TS0601", False),
    ],
)
async def test_giex_02_quirk(zigpy_device_from_v2_quirk, model, manuf, use_minutes):
    """Test Giex GX02 Valve Quirk."""

    quirked_device = zigpy_device_from_v2_quirk(model, manuf)
    metering_cluster = quirked_device.endpoints[1].smartenergy_metering
    assert metering_cluster.is_attribute_unsupported(
        metering_cluster.AttributeDefs.instantaneous_demand
    )
    entry = DEVICE_REGISTRY.match_entry(quirked_device)
    metadata_by_suffix = {
        metadata.resolved_unique_id_suffix: metadata
        for metadata in entry.zha_device_factory.quirk_definition.entity_metadata
    }

    expected_max = (
        zhaquirks.tuya.tuya_valve.GIEX_24HRS_AS_MIN
        if use_minutes
        else zhaquirks.tuya.tuya_valve.GIEX_12HRS_AS_SEC
    )
    for suffix in ("irrigation_target", "irrigation_interval"):
        number_metadata: EntityMetadata = metadata_by_suffix[suffix]
        assert number_metadata.max == expected_max


async def test_giex_functions():
    """Test various Giex Valve functions."""
    assert zhaquirks.tuya.tuya_valve.giex_string_to_td("12:01:05,3") == 43265
    assert zhaquirks.tuya.tuya_valve.giex_string_to_dt("--:--:--") is None

    with time_machine.travel("2024-10-02 12:10:23 +0100"):
        assert zhaquirks.tuya.tuya_valve.giex_string_to_dt(
            "20:12:01"
        ) == datetime.fromisoformat("2024-10-02T20:12:01+04:00")


@pytest.mark.parametrize(
    "model,manuf",
    [
        ("_TZE284_8zizsafo", "TS0601"),
    ],
)
async def test_giex_03_quirk(zigpy_device_from_v2_quirk, model, manuf):
    """Test Giex GX03 Valve Quirk."""

    quirked_device = zigpy_device_from_v2_quirk(model, manuf)
    tuya_cluster = quirked_device.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as m1:
        (status,) = await tuya_cluster.write_attributes(
            {
                "valve_duration_1": 10,
            }
        )
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=61184,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x19\x02\x00\x04\x00\x00\x00\x0a",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]


async def test_water_meter_no_valve_quirk(zigpy_device_from_v2_quirk):
    """Test the TS0601 ultrasonic water meter without a valve."""

    device = zigpy_device_from_v2_quirk("_TZE284_ajlu4cud", "TS0601")
    tuya_cluster = device.endpoints[1].tuya_manufacturer

    def datapoint(dp_id: int, dp_type: int, payload: bytes) -> bytes:
        return bytes([dp_id, dp_type]) + len(payload).to_bytes(2, "big") + payload

    def report(*datapoints: bytes) -> bytes:
        return b"\x09\x01\x02\x00" + bytes([len(datapoints)]) + b"".join(datapoints)

    hdr, data = tuya_cluster.deserialize(
        report(
            datapoint(1, 0x02, (26482).to_bytes(4, "big")),
            datapoint(5, 0x05, b"\x18\x00"),
            datapoint(16, 0x02, (25023165).to_bytes(4, "big")),
            datapoint(22, 0x02, (1810).to_bytes(4, "big")),
            datapoint(26, 0x02, (369).to_bytes(4, "big")),
        )
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    assert tuya_cluster.get("water_consumed") == 26.482
    assert tuya_cluster.get("faults") == "empty_pipe_alarm,transducer_alarm"
    assert tuya_cluster.get("meter_id") == "00000025023165"
    assert device.endpoints[1].temperature.get("measured_value") == 1810
    assert tuya_cluster.get("voltage") == 3.69


@pytest.mark.parametrize(
    "value,expected",
    [
        (0, "no_alarm"),
        (24, "empty_pipe_alarm,transducer_alarm"),  # bitmap decoded little endian
        (256, "battery_alarm"),
        (b"\x18\x00", "empty_pipe_alarm,transducer_alarm"),  # already big endian
    ],
)
def test_water_meter_faults(value, expected):
    """Test the fault bitmap decoding."""

    assert zhaquirks.tuya.tuya_valve.water_meter_faults(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (25023165, "00000025023165"),
        (b"00000025023165", "00000025023165"),
        (bytes.fromhex("00000025023165"), "00000025023165"),
    ],
)
def test_water_meter_id(value, expected):
    """Test the meter serial decoding."""

    assert zhaquirks.tuya.tuya_valve.water_meter_id(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (26482, 26.482),
        (b"\x00\x00\x67\x72", 26.482),
    ],
)
def test_water_meter_consumption(value, expected):
    """Test the total consumption decoding."""

    assert zhaquirks.tuya.tuya_valve.water_meter_consumption(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (b"\x00\x00\x00\x00\x00\x00\x15\xba", 5.562),  # bytes 4..7 of a full buffer
        (b"\x00\x00\x15\xba", 5.562),  # short payload: read it as a number
        (5562, 5.562),
    ],
)
def test_water_meter_buffer_consumption(value, expected):
    """Test the month and day counter decoding."""

    assert zhaquirks.tuya.tuya_valve.water_meter_buffer_consumption(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (b"\x00\x00\x00\x1d", 0.029),  # first 4 bytes
        (b"\x00\x00\x00\x1d\xff\xff\xff\xff", 0.029),  # trailing bytes ignored
        (29, 0.029),
    ],
)
def test_water_meter_head_consumption(value, expected):
    """Test the reverse flow and flow rate decoding."""

    assert zhaquirks.tuya.tuya_valve.water_meter_head_consumption(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (24, "empty_pipe_alarm,transducer_alarm"),
        (256, "battery_alarm"),
        (0x180000, "empty_pipe_alarm,transducer_alarm"),  # 32 bit mask, byte swapped
        (b"\x18\x00", "empty_pipe_alarm,transducer_alarm"),
    ],
)
def test_water_meter_faults_payloads(value, expected):
    """Test the fault bitmap decoding for every payload shape."""

    assert zhaquirks.tuya.tuya_valve.water_meter_faults(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (25023165, "00000025023165"),
        (b"00000025023165", "00000025023165"),
        (bytes.fromhex("00000025023165"), "00000025023165"),
        (b"\x00\x00", ""),  # padding only
    ],
)
def test_water_meter_id_payloads(value, expected):
    """Test the meter serial decoding for every payload shape."""

    assert zhaquirks.tuya.tuya_valve.water_meter_id(value) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        (369, 3.69),
        (b"\x00\x00\x01\x71", 3.69),
    ],
)
def test_water_meter_voltage(value, expected):
    """Test the supply voltage decoding."""

    assert zhaquirks.tuya.tuya_valve.water_meter_voltage(value) == expected


async def test_water_meter_valve_quirk(zigpy_device_from_v2_quirk):
    """Test the TS0601 ultrasonic water meter with a valve."""

    device = zigpy_device_from_v2_quirk("_TZE284_vuwtqx0t", "TS0601")
    tuya_cluster = device.endpoints[1].tuya_manufacturer

    def datapoint(dp_id: int, dp_type: int, payload: bytes) -> bytes:
        return bytes([dp_id, dp_type]) + len(payload).to_bytes(2, "big") + payload

    def report(*datapoints: bytes) -> bytes:
        return b"\x09\x01\x02\x00" + bytes([len(datapoints)]) + b"".join(datapoints)

    monthly = (5924).to_bytes(4, "big").rjust(8, b"\x00")
    hdr, data = tuya_cluster.deserialize(
        report(
            datapoint(1, 0x02, (57246).to_bytes(4, "big")),
            datapoint(2, 0x00, monthly),
            datapoint(5, 0x05, b"\x18\x00"),
            datapoint(13, 0x01, b"\x01"),
            datapoint(14, 0x01, b"\x00"),
            datapoint(16, 0x02, (25133816).to_bytes(4, "big")),
            datapoint(22, 0x02, (600).to_bytes(4, "big")),
            datapoint(26, 0x02, (368).to_bytes(4, "big")),
        )
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    assert tuya_cluster.get("water_consumed") == 57.246
    assert tuya_cluster.get("month_consumption") == 5.924
    assert tuya_cluster.get("faults") == "empty_pipe_alarm,transducer_alarm"
    assert device.endpoints[1].on_off.get("on_off") == 1
    assert tuya_cluster.get("auto_clean") == 0
    assert tuya_cluster.get("meter_id") == "00000025133816"
    assert device.endpoints[1].temperature.get("measured_value") == 600
    assert tuya_cluster.get("voltage") == 3.68
