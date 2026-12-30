"""Tests for the Sonoff TRVZB time."""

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
from zhaquirks.sonoff.trvzb import CustomSonoffCluster

zhaquirks.setup()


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
