"""Tests for the BSEED E-Series gas boiler thermostat quirk."""

import asyncio
from unittest import mock

import pytest
import zigpy.zcl
from zigpy.zcl import ClusterType, foundation

from tests.common import wait_for_zigpy_tasks
import zhaquirks.tuya.ts0601_bseed_boiler as bseed

ZCL_SET_DATA = 0x00
ZCL_QUERY_DATA = 0x03


@pytest.fixture
def device(zigpy_device_from_v2_quirk):
    """Return a device the quirk applies to."""
    return zigpy_device_from_v2_quirk(
        "_TZE204_5toc8efa",
        "TS0601",
        cluster_ids={1: {0xEF00: ClusterType.Server}},
    )


async def _written_datapoints(cluster, **attributes):
    """Write attributes and return the (dp, dp_type, payload) sent, plus all commands."""
    with mock.patch.object(
        zigpy.zcl.Cluster, "request", return_value=[0x00, 0]
    ) as request:
        await cluster.write_attributes(attributes)
        await wait_for_zigpy_tasks()
        await asyncio.sleep(0.05)  # let a delayed refresh run
    commands = [call.args[1] for call in request.call_args_list]
    datapoints = [
        (dp.dp, int(dp.data.dp_type), dp.data.payload)
        for call in request.call_args_list
        if call.args[1] == ZCL_SET_DATA
        for dp in call.args[3].datapoints
    ]
    return datapoints, commands


def test_format_schedule():
    """A day's raw payload is shown as text; an unknown layout is shown as hex."""
    day = bytes.fromhex("07060000c80b2300dc0d1e00c8111e00c8")
    assert (
        bseed.format_schedule(day)
        == "06:00 20.0 | 11:35 22.0 | 13:30 20.0 | 17:30 20.0"
    )
    assert bseed.format_schedule(b"\x01\x02") == "01 02"


def test_schedule_bytes():
    """The raw type accepts bytes, ints or hex text and serializes without a prefix."""
    expected = bytes.fromhex("01060000c8")
    assert bytes(bseed.ScheduleBytes("01 06 00 00 c8")) == expected
    assert bytes(bseed.ScheduleBytes([1, 6, 0, 0, 200])) == expected
    assert bseed.ScheduleBytes(expected).serialize() == expected


async def test_schedule_write_is_sent_as_raw_datapoint(device):
    """Writing a day's schedule sends one raw datapoint and caches the value."""
    cluster = device.endpoints[1].tuya_manufacturer
    payload = "01 06 00 00 c8 0b 1e 00 c8 0d 1e 00 c8 11 1e 00 c8"

    datapoints, _ = await _written_datapoints(cluster, schedule_day_1=payload)

    assert datapoints == [(110, 0, bytes.fromhex(payload))]
    assert bytes(cluster.get("schedule_day_1")) == bytes.fromhex(payload)


async def test_mode_write_requests_datapoints(device):
    """After a mode write the unit is asked to report; other writes do not."""
    cluster = device.endpoints[1].tuya_manufacturer
    cluster.REFRESH_DELAY = 0

    _, commands = await _written_datapoints(cluster, operating_mode=1)
    assert commands == [ZCL_SET_DATA, ZCL_QUERY_DATA]

    _, commands = await _written_datapoints(cluster, child_lock=1)
    assert commands == [ZCL_SET_DATA]


async def test_time_request_is_answered(device):
    """The unit's time request is answered with a plain (not manufacturer) command."""
    cluster = device.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        zigpy.zcl.Cluster, "request", return_value=[0x24, 0]
    ) as request:
        header, args = cluster.deserialize(b"\x09\x12\x24\x0d\x00")
        cluster.handle_message(header, args)
        await wait_for_zigpy_tasks()

    assert request.called
    assert request.call_args.args[1] == 0x24
    assert request.call_args.args[0] is False  # not manufacturer specific


async def test_mcu_version_response_is_ignored(device):
    """The unit's MCU version reply is accepted without any handling."""
    cluster = device.endpoints[1].tuya_manufacturer
    assert (
        cluster.handle_mcu_version_response(mock.sentinel.payload)
        == foundation.Status.SUCCESS
    )
