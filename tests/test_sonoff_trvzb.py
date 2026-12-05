"""Tests for the Sonoff TRVZB weekly schedule."""

import asyncio
from datetime import UTC, datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from zigpy.time import TimeSnapshot
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Time
from zigpy.zcl.clusters.hvac import Thermostat

import zhaquirks
from zhaquirks.sonoff.trvzb import (
    TRVZB_QUIRK,
    CustomSonoffCluster,
    SonoffWeeklyScheduleCluster,
    format_weekly_schedule,
    parse_weekly_schedule,
)

zhaquirks.setup()

SCHEDULE_ATTRS = SonoffWeeklyScheduleCluster.AttributeDefs


def _default_response(status: foundation.Status) -> foundation.CommandSchema:
    """Build the Default Response the valve sends to SetWeeklySchedule."""
    return foundation.GENERAL_COMMANDS[
        foundation.GeneralCommand.Default_Response
    ].schema(
        command_id=Thermostat.ServerCommandDefs.set_weekly_schedule.id,
        status=status,
    )


@pytest.fixture
def trvzb(zigpy_device_from_v2_quirk):
    """Return a TRVZB with the quirk applied."""
    return zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="TRVZB",
        cluster_ids={
            1: {
                Thermostat.cluster_id: ClusterType.Server,
                CustomSonoffCluster.cluster_id: ClusterType.Server,
                Time.cluster_id: ClusterType.Client,
            }
        },
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("00:00/19", [(0, 1900)]),
        (
            "00:00/19 06:30/21.5 22:00/19",
            [(0, 1900), (390, 2150), (1320, 1900)],
        ),
        # Transitions can be given in any order, and spaces don't matter
        ("  22:00/18   00:00/4.0 07:15/35 ", [(0, 400), (435, 3500), (1320, 1800)]),
        # The valve pads a day to 6 transitions, as Zigbee2MQTT shows them
        (
            "00:00/16 07:00/19 10:00/16 10:00/16 17:00/19 23:00/16",
            [(0, 1600), (420, 1900), (600, 1600), (1020, 1900), (1380, 1600)],
        ),
    ],
)
def test_parse_weekly_schedule(value, expected):
    """Test that a day schedule is parsed into sorted transitions."""
    assert parse_weekly_schedule(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "at least one transition"),
        ("06:00/20", "must start at 00:00"),
        (
            "00:00/20 01:00/20 02:00/20 03:00/20 04:00/20 05:00/20 06:00/20",
            "at most 6 transitions",
        ),
        ("00:00/20 06:00/20 06:00/21", "Two temperatures start at 06:00"),
        ("00:00-20", "use HH:MM/temperature"),
        ("0:00/20", "use HH:MM/temperature"),
        ("00:00/warm", "Invalid temperature"),
        ("00:00/20 24:00/20", "Invalid time"),
        ("00:00/20 12:60/20", "Invalid time"),
        ("00:00/3.5", "between 4 and 35"),
        ("00:00/35.5", "between 4 and 35"),
        ("00:00/20.2", "steps of 0.5"),
    ],
)
def test_parse_weekly_schedule_invalid(value, message):
    """Test that an invalid day schedule is rejected with a clear message."""
    with pytest.raises(ValueError, match=message):
        parse_weekly_schedule(value)


def test_format_weekly_schedule():
    """Test that transitions are formatted back in the input format."""
    assert (
        format_weekly_schedule([(0, 1900), (390, 2150), (1320, 2000)])
        == "00:00/19 06:30/21.5 22:00/20"
    )


def test_sensor_names_in_day_order():
    """The sensor names sort from Monday to Sunday."""
    names = [
        entity.fallback_name
        for entity in TRVZB_QUIRK.entity_metadata
        if entity.cluster_id == SonoffWeeklyScheduleCluster.cluster_id
    ]

    assert names == [
        "Weekly schedule 1 Monday",
        "Weekly schedule 2 Tuesday",
        "Weekly schedule 3 Wednesday",
        "Weekly schedule 4 Thursday",
        "Weekly schedule 5 Friday",
        "Weekly schedule 6 Saturday",
        "Weekly schedule 7 Sunday",
    ]
    assert sorted(names) == names


async def test_write_weekly_schedule(trvzb):
    """Test that writing a day sends SetWeeklySchedule and keeps the schedule."""
    endpoint = trvzb.endpoints[1]
    schedule_cluster = endpoint.sonoff_weekly_schedule

    with mock.patch.object(
        endpoint,
        "request",
        mock.AsyncMock(return_value=_default_response(foundation.Status.SUCCESS)),
    ) as request:
        result = await schedule_cluster.write_attributes(
            {SCHEDULE_ATTRS.weekly_schedule_monday.name: "22:00/19 00:00/19 06:30/21.5"}
        )

    assert result == [
        [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
    ]

    # One command, to the Thermostat cluster, with the frame Zigbee2MQTT sends
    assert request.call_count == 1
    assert request.call_args.kwargs["cluster"] == Thermostat.cluster_id
    data = request.call_args.kwargs["data"]
    assert data[0] == 0x01  # cluster-specific, client to server
    assert data[2] == Thermostat.ServerCommandDefs.set_weekly_schedule.id
    assert data[3:] == bytes.fromhex(
        "03"  # 3 transitions
        "02"  # Monday
        "01"  # heat
        "0000"
        "6c07"  # 00:00, 19 °C
        "8601"
        "6608"  # 06:30, 21.5 °C
        "2805"
        "6c07"  # 22:00, 19 °C
    )

    assert (
        schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_monday.name)
        == "00:00/19 06:30/21.5 22:00/19"
    )
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_tuesday.name) is None


async def test_write_weekly_schedule_several_days(trvzb):
    """Test that each day written is sent as its own command."""
    endpoint = trvzb.endpoints[1]
    schedule_cluster = endpoint.sonoff_weekly_schedule

    with mock.patch.object(
        endpoint,
        "request",
        mock.AsyncMock(return_value=_default_response(foundation.Status.SUCCESS)),
    ) as request:
        await schedule_cluster.write_attributes(
            {
                SCHEDULE_ATTRS.weekly_schedule_sunday.name: "00:00/18",
                SCHEDULE_ATTRS.weekly_schedule_saturday.name: "00:00/20",
            }
        )

    days = [call.kwargs["data"][4] for call in request.call_args_list]
    assert days == [0x01, 0x40]  # Sunday, then Saturday
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_sunday.name) == (
        "00:00/18"
    )
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_saturday.name) == (
        "00:00/20"
    )


async def test_write_weekly_schedule_invalid_sends_nothing(trvzb):
    """Test that one invalid day stops the whole write before anything is sent."""
    endpoint = trvzb.endpoints[1]
    schedule_cluster = endpoint.sonoff_weekly_schedule

    with (
        mock.patch.object(endpoint, "request", mock.AsyncMock()) as request,
        pytest.raises(ValueError, match="must start at 00:00"),
    ):
        await schedule_cluster.write_attributes(
            {
                SCHEDULE_ATTRS.weekly_schedule_monday.name: "00:00/19",
                SCHEDULE_ATTRS.weekly_schedule_friday.name: "06:00/21",
            }
        )

    assert request.call_count == 0
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_monday.name) is None


async def test_write_weekly_schedule_rejected(trvzb):
    """Test that a schedule the valve rejects is reported and not kept."""
    endpoint = trvzb.endpoints[1]
    schedule_cluster = endpoint.sonoff_weekly_schedule
    schedule_cluster.update_attribute(
        SCHEDULE_ATTRS.weekly_schedule_monday.id, "00:00/19"
    )

    with mock.patch.object(
        endpoint,
        "request",
        mock.AsyncMock(return_value=_default_response(foundation.Status.FAILURE)),
    ):
        result = await schedule_cluster.write_attributes(
            {SCHEDULE_ATTRS.weekly_schedule_monday.name: "00:00/21"}
        )

    assert result == [
        [
            foundation.WriteAttributesStatusRecord(
                status=foundation.Status.FAILURE,
                attrid=SCHEDULE_ATTRS.weekly_schedule_monday.id,
            )
        ]
    ]
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_monday.name) == (
        "00:00/19"
    )


def _receive(trvzb, frame: str) -> None:
    """Pass a ZCL frame from the valve to its Thermostat cluster."""
    thermostat = trvzb.endpoints[1].thermostat
    hdr, args = thermostat.deserialize(bytes.fromhex(frame))
    thermostat.handle_message(hdr, args)


async def test_schedule_pushed_by_valve(trvzb):
    """Test that a schedule the valve sends on its own is kept, padding removed."""
    schedule_cluster = trvzb.endpoints[1].sonoff_weekly_schedule

    # A TRVZB (firmware 0x00001404) sent one GetWeeklyScheduleResponse per day,
    # 38 s after it rejoined. It pads each day to 6 transitions.
    _receive(
        trvzb,
        "19 1f 00"  # cluster-specific, server to client, TSN, response
        "06"  # 6 transitions
        "02"  # Monday
        "01"  # heat
        "0000 4006"  # 00:00, 16 °C
        "a401 6c07"  # 07:00, 19 °C
        "5802 4006"  # 10:00, 16 °C
        "5802 4006"  # 10:00, 16 °C (padding)
        "fc03 6c07"  # 17:00, 19 °C
        "6405 4006",  # 23:00, 16 °C
    )
    _receive(
        trvzb,
        "19 24 00 06"
        "40"  # Saturday
        "01 0000 4006 a401 6c07 5802 6c07 5802 6c07 5802 6c07 6405 4006",
    )

    assert (
        schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_monday.name)
        == "00:00/16 07:00/19 10:00/16 17:00/19 23:00/16"
    )
    assert (
        schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_saturday.name)
        == "00:00/16 07:00/19 10:00/19 23:00/16"
    )
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_tuesday.name) is None


async def test_schedule_pushed_for_several_days(trvzb):
    """Test that a response for several days updates each of them."""
    schedule_cluster = trvzb.endpoints[1].sonoff_weekly_schedule

    _receive(trvzb, "09 11 00 01 41 01 0000 d007")  # Sunday and Saturday, 20 °C

    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_sunday.name) == (
        "00:00/20"
    )
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_saturday.name) == (
        "00:00/20"
    )
    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_monday.name) is None


async def test_schedule_pushed_for_cooling_ignored(trvzb):
    """Test that a schedule without the heat mode alone is ignored."""
    schedule_cluster = trvzb.endpoints[1].sonoff_weekly_schedule

    _receive(trvzb, "09 12 00 01 02 02 0000 d007")  # Monday, cool

    assert schedule_cluster.get(SCHEDULE_ATTRS.weekly_schedule_monday.name) is None


@time_machine.travel(datetime(2026, 12, 5, 8, 33, 50, tzinfo=UTC), tick=False)
async def test_time_since_1970(trvzb):
    """Test that the valve gets the time in seconds since 1970, as it expects."""
    trvzb.application.local_timezone = ZoneInfo("Europe/Paris")
    endpoint = trvzb.endpoints[1]
    time_cluster = endpoint.out_clusters[Time.cluster_id]

    with mock.patch.object(endpoint, "reply", mock.AsyncMock()) as reply:
        # The Read Attributes request a TRVZB sent 23 s after it rejoined
        hdr, args = time_cluster.deserialize(bytes.fromhex("10 07 00 00 00 07 00"))
        time_cluster.handle_message(hdr, args)
        await asyncio.sleep(0)

    assert reply.call_count == 1
    hdr, data = foundation.ZCLHeader.deserialize(reply.call_args.kwargs["data"])
    assert hdr.command_id == foundation.GeneralCommand.Read_Attributes_rsp
    response, _ = foundation.GENERAL_COMMANDS[
        foundation.GeneralCommand.Read_Attributes_rsp
    ].schema.deserialize(data)

    values = {record.attrid: record.value.value for record in response.status_records}
    assert values == {
        Time.AttributeDefs.time.id: 1796459630,  # 2026-12-05 08:33:50 UTC
        Time.AttributeDefs.local_time.id: 1796463230,  # 09:33:50 in Paris
    }
    # zigpy alone would send the seconds since 2000: 849774830 and 849778430


def test_time_invalid_kept(trvzb):
    """Test that an unknown time stays unknown instead of being shifted."""
    time_cluster = trvzb.endpoints[1].out_clusters[Time.cluster_id]
    invalid = t.UTCTime(t.UTCTime.INVALID)
    snapshot = TimeSnapshot(
        time=invalid,
        time_zone=t.int32s(0),
        standard_time=t.StandardTime(invalid),
        local_time=t.LocalTime(invalid),
    )

    assert time_cluster.handle_read_attribute_time(snapshot) == invalid
    assert time_cluster.handle_read_attribute_local_time(snapshot) == invalid
