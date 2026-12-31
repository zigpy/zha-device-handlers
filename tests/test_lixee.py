"""Tests for LiXee quirks."""

from unittest import mock

import pytest
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.smartenergy import Metering

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.lixee.zlinky import (
    MAX_CONSECUTIVE_SUMMATION_DROPS,
    ZLinkyTICFWV15,
    ZLinkyTICMetering,
)

zhaquirks.setup()

CURRENT_SUMM = Metering.AttributeDefs.current_summ_delivered.id
TIER1_SUMM = Metering.AttributeDefs.current_tier1_summ_delivered.id
TIER2_SUMM = Metering.AttributeDefs.current_tier2_summ_delivered.id
INSTANTANEOUS_DEMAND = Metering.AttributeDefs.instantaneous_demand.id


def _report(device, attr_id: int, value: int, tsn: int = 1) -> None:
    """Receive a uint48 attribute report on the Metering cluster, as sent on air."""
    # Frame control 0x18: server to client, disable default response
    data = (
        bytes([0x18, tsn, foundation.GeneralCommand.Report_Attributes])
        + attr_id.to_bytes(2, "little")
        + bytes([foundation.DataTypeId.uint48])
        + value.to_bytes(6, "little")
    )
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=Metering.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(data),
        )
    )


@pytest.fixture
def zlinky(zigpy_device_from_quirk):
    """ZLinky_TIC device and its Metering cluster listener."""
    device = zigpy_device_from_quirk(ZLinkyTICFWV15)
    metering = device.endpoints[1].smartenergy_metering
    assert isinstance(metering, ZLinkyTICMetering)
    return device, metering, ClusterListener(metering)


async def test_index_dropping_to_zero_is_ignored(zlinky):
    """Test a transient 0 between two valid indexes never reaches the cache."""
    device, metering, listener = zlinky

    _report(device, CURRENT_SUMM, 87_121_664, tsn=1)
    _report(device, CURRENT_SUMM, 0, tsn=2)
    assert metering.get(CURRENT_SUMM) == 87_121_664

    _report(device, CURRENT_SUMM, 87_121_704, tsn=3)
    assert metering.get(CURRENT_SUMM) == 87_121_704

    values = [value for attr_id, value in listener.attribute_updates]
    assert 0 not in values
    assert values[-1] == 87_121_704


async def test_truncated_index_is_ignored(zlinky):
    """Test a truncated index (garbled TIC frame) is ignored."""
    device, metering, _ = zlinky

    _report(device, TIER1_SUMM, 59_467_985, tsn=1)
    _report(device, TIER1_SUMM, 145_853, tsn=2)
    assert metering.get(TIER1_SUMM) == 59_467_985


async def test_tiers_are_guarded_independently(zlinky):
    """Test a drop on one tier does not block the others."""
    device, metering, _ = zlinky

    _report(device, TIER1_SUMM, 59_467_985, tsn=1)
    _report(device, TIER2_SUMM, 27_653_671, tsn=2)
    _report(device, TIER2_SUMM, 0, tsn=3)
    _report(device, TIER1_SUMM, 59_468_000, tsn=4)

    assert metering.get(TIER1_SUMM) == 59_468_000
    assert metering.get(TIER2_SUMM) == 27_653_671


async def test_first_value_and_small_dips_are_accepted(zlinky):
    """Test an empty cache accepts anything, and a dip above 90 % is kept."""
    device, metering, _ = zlinky

    _report(device, CURRENT_SUMM, 0, tsn=1)
    assert metering.get(CURRENT_SUMM) == 0

    _report(device, CURRENT_SUMM, 1_000, tsn=2)
    _report(device, CURRENT_SUMM, 950, tsn=3)
    assert metering.get(CURRENT_SUMM) == 950


async def test_other_attributes_are_not_filtered(zlinky):
    """Test non-summation attributes can still go down to 0."""
    device, metering, _ = zlinky

    metering.update_attribute(INSTANTANEOUS_DEMAND, 4_000)
    metering.update_attribute(INSTANTANEOUS_DEMAND, 0)
    assert metering.get(INSTANTANEOUS_DEMAND) == 0


async def test_lower_index_accepted_after_consecutive_drops(zlinky):
    """Test a new meter (index restarting low) is accepted after repeated drops."""
    device, metering, _ = zlinky

    _report(device, CURRENT_SUMM, 87_121_664, tsn=0)

    for tsn in range(1, MAX_CONSECUTIVE_SUMMATION_DROPS):
        _report(device, CURRENT_SUMM, tsn, tsn=tsn)
        assert metering.get(CURRENT_SUMM) == 87_121_664

    _report(device, CURRENT_SUMM, 42, tsn=MAX_CONSECUTIVE_SUMMATION_DROPS)
    assert metering.get(CURRENT_SUMM) == 42


async def test_repeated_zeros_are_never_accepted(zlinky):
    """Test a device restarted without TIC input can send 0 for as long as it wants."""
    device, metering, listener = zlinky

    _report(device, CURRENT_SUMM, 87_121_664, tsn=0)

    for tsn in range(1, 3 * MAX_CONSECUTIVE_SUMMATION_DROPS):
        _report(device, CURRENT_SUMM, 0, tsn=tsn)
        assert metering.get(CURRENT_SUMM) == 87_121_664

    _report(device, CURRENT_SUMM, 87_121_704, tsn=100)
    assert metering.get(CURRENT_SUMM) == 87_121_704
    assert 0 not in [value for _, value in listener.attribute_updates]


async def test_zeros_do_not_affect_the_drop_counter(zlinky):
    """Test a new meter is accepted after 10 non-zero drops, even with 0 in between."""
    device, metering, _ = zlinky

    _report(device, CURRENT_SUMM, 87_121_664, tsn=0)

    for index in range(1, MAX_CONSECUTIVE_SUMMATION_DROPS):
        _report(device, CURRENT_SUMM, index, tsn=2 * index)
        _report(device, CURRENT_SUMM, 0, tsn=2 * index + 1)
        assert metering.get(CURRENT_SUMM) == 87_121_664

    _report(device, CURRENT_SUMM, 42, tsn=100)
    assert metering.get(CURRENT_SUMM) == 42


async def test_drop_counter_resets_on_valid_value(zlinky):
    """Test sporadic drops never add up to an accepted reset."""
    device, metering, _ = zlinky

    _report(device, CURRENT_SUMM, 1_000_000, tsn=0)

    for tsn in range(1, 3 * MAX_CONSECUTIVE_SUMMATION_DROPS, 2):
        _report(device, CURRENT_SUMM, 23, tsn=tsn)
        assert metering.get(CURRENT_SUMM) >= 1_000_000

        _report(device, CURRENT_SUMM, 1_000_000 + tsn, tsn=tsn + 1)

        assert metering.get(CURRENT_SUMM) == 1_000_000 + tsn


async def test_read_zero_index_is_ignored(zlinky):
    """Test a 0 read back after a rejoin or reboot does not reach the cache."""
    device, metering, _ = zlinky
    _report(device, CURRENT_SUMM, 87_121_664)

    record = foundation.ReadAttributeRecord(
        attrid=CURRENT_SUMM,
        status=foundation.Status.SUCCESS,
        value=foundation.TypeValue(type=foundation.DataTypeId.uint48, value=0),
    )
    with mock.patch.object(
        metering, "read_attributes_raw", mock.AsyncMock(return_value=[[record]])
    ):
        await metering.read_attributes([CURRENT_SUMM])

    assert metering.get(CURRENT_SUMM) == 87_121_664
