"""Tests for Ikea Starkvind quirks."""

import asyncio
from contextlib import nullcontext
from unittest import mock

import pytest
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import (
    Basic,
    LevelControl,
    OnOff,
    Ota,
    PowerConfiguration,
    Scenes,
)
from zigpy.zcl.clusters.hvac import Fan
from zigpy.zcl.clusters.measurement import PM25

from tests.common import ClusterListener
import zhaquirks
from zhaquirks import LevelControlWithMoveDirection
from zhaquirks.const import (
    COMMAND,
    COMMAND_MOVE_DOWN_RELEASE,
    COMMAND_MOVE_UP_RELEASE,
    DIM_DOWN,
    DIM_UP,
    LONG_RELEASE,
)
from zhaquirks.ikea import IKEA
import zhaquirks.ikea.blinds
from zhaquirks.ikea.fivebtnremote import (
    IkeaTradfriRemote1,
    IkeaTradfriRemote2,
    IkeaTradfriRemote3,
    IkeaTradfriRemote4,
    IkeaTradfriRemote5,
)
import zhaquirks.ikea.fourbtnremote
from zhaquirks.ikea.fourbtnremote import StyrbarOnOffCluster, StyrbarScenesCluster
import zhaquirks.ikea.starkvind
from zhaquirks.ikea.starkvind import IkeaAirpurifier
from zhaquirks.ikea.twobtnremote import (
    IkeaRodretRemote2Btn,
    IkeaRodretRemote2BtnNew,
    IkeaTradfriRemote2Btn,
    IkeaTradfriRemote2BtnZLL,
)

zhaquirks.setup()


@pytest.fixture
def starkvind_device(zigpy_device_from_v2_quirk):
    """Return a quirked STARKVIND air purifier."""
    return zigpy_device_from_v2_quirk(
        IKEA,
        "STARKVIND Air purifier",
        cluster_ids={
            1: {
                Fan.cluster_id: ClusterType.Server,
                IkeaAirpurifier.cluster_id: ClusterType.Server,
                PM25.cluster_id: ClusterType.Client,
            }
        },
    )


@pytest.mark.parametrize("attribute", ["fan_speed", "fan_mode"])
@pytest.mark.parametrize(
    "value,expected",
    [
        (0, 0),  # off
        (1, 1),  # auto
        (10, 2),
        (20, 4),
        (50, 10),
    ],
)
def test_fan_speed_mode_update(starkvind_device, attribute, value, expected):
    """Test reading the fan speed and mode."""

    ikea_cluster = starkvind_device.endpoints[1].in_clusters[IkeaAirpurifier.cluster_id]
    ikea_listener = ClusterListener(ikea_cluster)

    attr_id = getattr(IkeaAirpurifier.AttributeDefs, attribute).id

    ikea_cluster.update_attribute(attr_id, value)
    assert len(ikea_listener.attribute_updates) == 1
    assert ikea_listener.attribute_updates[0] == (attr_id, expected)


@pytest.mark.parametrize(
    "value,expected",
    [
        (0, 0),  # off
        (1, 1),  # auto
        (2, 10),
        (4, 20),
        (10, 50),
        (11, 11),  # out of range, written as-is
    ],
)
async def test_fan_mode_write(starkvind_device, value, expected):
    """Test writing the fan mode scales it back up to the device's range."""

    ikea_cluster = starkvind_device.endpoints[1].in_clusters[IkeaAirpurifier.cluster_id]

    write_mock = mock.AsyncMock(
        return_value=[
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
        ]
    )
    with mock.patch.object(ikea_cluster, "_write_attributes", write_mock):
        # other attributes written in the same call are passed through untouched
        await ikea_cluster.write_attributes({"fan_mode": value, "child_lock": 1})

    written = {
        attr.attrid: attr.value.value for attr in write_mock.mock_calls[0].args[0]
    }
    assert written == {
        IkeaAirpurifier.AttributeDefs.fan_mode.id: expected,
        IkeaAirpurifier.AttributeDefs.child_lock.id: 1,
    }


@mock.patch("zigpy.zcl.Cluster.bind", mock.AsyncMock())
@pytest.mark.parametrize(
    "firmware, pct_device, pct_correct, expected_pct_updates, expect_log_warning",
    (
        ("1.0.024", 50, 100, 2, False),  # old firmware, doubling
        ("2.3.075", 50, 100, 2, False),  # old firmware, doubling
        ("2.4.5", 50, 50, 1, False),  # new firmware, no doubling
        ("3.0.0", 50, 50, 1, False),  # new firmware, no doubling
        ("24.4.5", 50, 50, 1, False),  # new firmware, no doubling
        ("invalid_fw_string_1", 50, 50, 1, False),  # treated as new, no doubling
        ("invalid.fw.string.2", 50, 50, 1, True),  # treated as new, no doubling + log
        ("", 50, 50, 1, False),  # treated as new fw, no doubling
    ),
)
async def test_double_power_config_firmware(
    caplog,
    zigpy_device_from_quirk,
    firmware,
    pct_device,
    pct_correct,
    expected_pct_updates,
    expect_log_warning,
):
    """Test battery percentage remaining is doubled for old firmware."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.fivebtnremote.IkeaTradfriRemote1)

    basic_cluster = device.endpoints[1].basic
    ClusterListener(basic_cluster)
    sw_build_id = Basic.AttributeDefs.sw_build_id.id

    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    # fake read response for attributes: return plug_read argument for all attributes
    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr, foundation.Status.SUCCESS, foundation.TypeValue(None, firmware)
            )
            for attr in attributes
        ]
        return (records,)

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    )

    with p1 as mock_task, p2 as request_mock:
        # update battery percentage with no firmware in attr cache, check pct not doubled for now
        power_cluster.update_attribute(battery_pct_id, pct_device)
        assert len(power_listener.attribute_updates) == 1
        assert power_listener.attribute_updates[0] == (battery_pct_id, pct_device)

        # but also check that sw_build_id read is requested in the background for next update
        assert mock_task.call_count == 1
        await mock_task.call_args[0][0]  # await coroutine to read attribute
        assert request_mock.call_count == 1  # verify request to read sw_build_id
        assert request_mock.mock_calls[0][1][0][0] == sw_build_id

        # battery pct is updated again when the attribute read returned old firmware, check pct doubled only once then
        # if firmware turned out to be new or still unknown, do not update battery pct again, as it's correct already
        assert len(power_listener.attribute_updates) == expected_pct_updates
        if expected_pct_updates > 1:
            assert power_listener.attribute_updates[1] == (battery_pct_id, pct_correct)

        # reset mocks for testing when sw_build_id is known next
        mock_task.reset_mock()
        request_mock.reset_mock()
        power_listener = ClusterListener(power_cluster)

        # update battery percentage with firmware in attr cache, check pct doubled if needed
        basic_cluster.update_attribute(sw_build_id, firmware)
        power_cluster.update_attribute(battery_pct_id, pct_device)
        assert len(power_listener.attribute_updates) == 1
        assert power_listener.attribute_updates[0] == (battery_pct_id, pct_correct)

        # check no attribute reads were requested when sw_build_id is known
        assert mock_task.call_count == 0
        assert request_mock.call_count == 0

        # make sure a call to bind() always reads sw_build_id (e.g. on join or to refresh when repaired/reconfigured)
        await power_cluster.bind()
        assert request_mock.call_count == 1
        assert request_mock.mock_calls[0][1][0][0] == sw_build_id

        # check log output if we expect a warning
        if expect_log_warning:
            assert f"sw_build_id is not a number: {firmware} for device" in caplog.text


def _mock_sw_build_id_read(firmware, status=foundation.Status.SUCCESS):
    """Return a fake _read_attributes that answers every read with firmware."""

    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr, status, foundation.TypeValue(None, firmware)
            )
            for attr in attributes
        ]
        return (records,)

    return mock_read


@pytest.mark.parametrize(
    "cached_fw, read_fw, pct_device, pct_before_read, pct_after_read",
    (
        ("2.3.079", "24.4.13", 180, 360, 180),  # updated over the air, no doubling
        ("2.3.079", "2.3.079", 50, 100, 100),  # still old firmware, doubling
        ("24.4.13", "24.4.13", 180, 180, 180),  # still new firmware, no doubling
        ("24.4.13", "2.3.079", 50, 50, 100),  # downgraded, doubling
    ),
)
async def test_double_power_config_outdated_firmware(
    zigpy_device_from_quirk,
    cached_fw,
    read_fw,
    pct_device,
    pct_before_read,
    pct_after_read,
):
    """Test a cached sw_build_id is read again once per run and after an OTA update."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    sw_build_id = Basic.AttributeDefs.sw_build_id.id
    ota_cluster = device.endpoints[1].out_clusters[Ota.cluster_id]
    current_file_version = Ota.AttributeDefs.current_file_version.id

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    # sw_build_id and the OTA file version are cached from before this run
    basic_cluster.update_attribute(sw_build_id, cached_fw)
    ota_cluster.update_attribute(current_file_version, 0x24040013)

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=_mock_sw_build_id_read(read_fw)),
    )

    with p1 as mock_task, p2 as request_mock:
        # first battery report of the run: doubled based on the cached firmware,
        # and sw_build_id is read again in the background
        power_listener = ClusterListener(power_cluster)
        power_cluster.update_attribute(battery_pct_id, pct_device)
        assert power_listener.attribute_updates == [(battery_pct_id, pct_before_read)]
        assert mock_task.call_count == 1

        await mock_task.call_args[0][0]
        assert request_mock.call_count == 1
        assert request_mock.mock_calls[0][1][0][0] == sw_build_id

        # the percentage is only updated again if the read firmware changed the doubling
        assert power_cluster.get(battery_pct_id) == pct_after_read
        expected_updates = [(battery_pct_id, pct_before_read)]
        if pct_after_read != pct_before_read:
            expected_updates.append((battery_pct_id, pct_after_read))
        assert power_listener.attribute_updates == expected_updates
        assert mock_task.call_count == 1  # no new read started by that update

        # no further reads while the OTA file version stays the same
        mock_task.reset_mock()
        request_mock.reset_mock()
        power_cluster.update_attribute(battery_pct_id, pct_device)
        assert power_cluster.get(battery_pct_id) == pct_after_read
        assert mock_task.call_count == 0

        # the device reports another OTA file version after an update: read again
        ota_cluster.update_attribute(current_file_version, 0x24040014)
        power_cluster.update_attribute(battery_pct_id, pct_device)
        assert mock_task.call_count == 1
        await mock_task.call_args[0][0]
        assert request_mock.call_count == 1

        # bind() reads sw_build_id and records the OTA file version as well
        mock_task.reset_mock()
        request_mock.reset_mock()
        ota_cluster.update_attribute(current_file_version, 0x24040015)
        with mock.patch("zigpy.zcl.Cluster.bind", mock.AsyncMock()):
            await power_cluster.bind()
        assert request_mock.call_count == 1
        power_cluster.update_attribute(battery_pct_id, pct_device)
        assert mock_task.call_count == 0


async def test_double_power_config_reports_during_read(zigpy_device_from_quirk):
    """Test reports arriving before the sw_build_id read returns keep the newest value."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=_mock_sw_build_id_read("24.4.13")),
    )

    with p1 as mock_task, p2:
        # two reports, each starting a read, before the first read returns
        power_cluster.update_attribute(battery_pct_id, 180)
        power_cluster.update_attribute(battery_pct_id, 178)
        assert power_cluster.get(battery_pct_id) == 356
        assert mock_task.call_count == 2

        # the first read corrects the newest cached value, not the one it started with
        await mock_task.call_args_list[0][0][0]
        assert power_cluster.get(battery_pct_id) == 178

        # a report after the read is not doubled, the second read changes nothing
        power_cluster.update_attribute(battery_pct_id, 176)
        await mock_task.call_args_list[1][0][0]
        assert power_cluster.get(battery_pct_id) == 176
        assert mock_task.call_count == 2


async def test_double_power_config_changes_in_flight(zigpy_device_from_quirk):
    """Test a report and OTA version changes while a sw_build_id read is in flight."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")
    ota_cluster = device.endpoints[1].out_clusters[Ota.cluster_id]
    current_file_version = Ota.AttributeDefs.current_file_version.id
    ota_cluster.update_attribute(current_file_version, 0x24040013)

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    def mock_read(attributes, manufacturer=None):
        # the OTA file version changes during every read, a report arrives in the first
        file_version = ota_cluster.get(current_file_version)
        ota_cluster.update_attribute(current_file_version, file_version + 1)
        if request_mock.call_count == 1:
            power_cluster.update_attribute(battery_pct_id, 178)
            assert power_cluster.get(battery_pct_id) == 356
        return _mock_sw_build_id_read("24.4.13")(attributes)

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    )

    with p1 as mock_task, p2 as request_mock:
        power_cluster.update_attribute(battery_pct_id, 180)
        assert power_cluster.get(battery_pct_id) == 360

        # the report from during the read is corrected, not replaced by the older one
        await mock_task.call_args_list[0][0][0]
        assert power_cluster.get(battery_pct_id) == 178
        assert mock_task.call_count == 2

        # the read started by that report does not halve the percentage again
        await mock_task.call_args_list[1][0][0]
        assert power_cluster.get(battery_pct_id) == 178
        assert request_mock.call_count == 2

        # the OTA file version changed during the last read, so the next report reads again
        power_cluster.update_attribute(battery_pct_id, 176)
        assert power_cluster.get(battery_pct_id) == 176
        assert mock_task.call_count == 3
        mock_task.call_args[0][0].close()


async def test_double_power_config_unknown_pct_during_read(zigpy_device_from_quirk):
    """Test an unknown percentage arriving before the read returns is not halved."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=_mock_sw_build_id_read("24.4.13")),
    )

    with p1 as mock_task, p2:
        # the first report is doubled and starts a read, then the percentage is unknown
        power_cluster.update_attribute(battery_pct_id, 180)
        power_cluster.update_attribute(battery_pct_id, 0xFF)
        assert power_cluster.get(battery_pct_id) == 0xFF
        assert mock_task.call_count == 1

        await mock_task.call_args[0][0]
        assert power_cluster.get(battery_pct_id) == 0xFF


@mock.patch("zigpy.zcl.Cluster.bind", mock.AsyncMock())
async def test_double_power_config_bind_corrects_pct(zigpy_device_from_quirk):
    """Test the sw_build_id read in bind() corrects a percentage doubled in this run."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=_mock_sw_build_id_read("24.4.13")),
    )

    with p1 as mock_task, p2:
        # restored from the database: no correction without a report in this run
        power_cluster._attr_cache.set_value(
            PowerConfiguration.AttributeDefs.battery_percentage_remaining, 200
        )
        await power_cluster.bind()
        assert power_cluster.get(battery_pct_id) == 200

        # sw_build_id changed back without a read: a report is doubled again
        # and corrected by the read in the next bind()
        basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")
        power_cluster.update_attribute(battery_pct_id, 90)
        assert power_cluster.get(battery_pct_id) == 180
        assert mock_task.call_count == 0
        await power_cluster.bind()
        assert power_cluster.get(battery_pct_id) == 90


async def test_double_power_config_unsupported_pct_during_read(zigpy_device_from_quirk):
    """Test nothing is corrected if the percentage is not cached when the read returns."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")

    power_cluster = device.endpoints[1].power
    battery_pct = PowerConfiguration.AttributeDefs.battery_percentage_remaining

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=_mock_sw_build_id_read("24.4.13")),
    )

    with p1 as mock_task, p2:
        # the first report starts a read, then the attribute is marked unsupported
        power_cluster.update_attribute(battery_pct.id, 180)
        assert power_cluster.get(battery_pct.id) == 360
        power_cluster.add_unsupported_attribute(battery_pct)
        assert power_cluster.get(battery_pct.id) is None

        power_listener = ClusterListener(power_cluster)
        await mock_task.call_args[0][0]
        assert power_cluster.get(battery_pct.id) is None
        assert power_listener.attribute_updates == []

        # the next report uses the firmware that was read
        power_cluster.update_attribute(battery_pct.id, 178)
        assert power_cluster.get(battery_pct.id) == 178
        assert mock_task.call_count == 1


async def test_double_power_config_no_ota_cluster(zigpy_device_from_v2_quirk):
    """Test sw_build_id is read once per run on a device without an OTA cluster."""

    device = zigpy_device_from_v2_quirk(IKEA, "Remote Control N2")
    assert Ota.cluster_id not in device.endpoints[1].out_clusters

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=_mock_sw_build_id_read("24.4.13")),
    )

    with p1 as mock_task, p2:
        power_cluster.update_attribute(battery_pct_id, 180)
        assert power_cluster.get(battery_pct_id) == 360
        assert mock_task.call_count == 1
        await mock_task.call_args[0][0]
        assert power_cluster.get(battery_pct_id) == 180

        # without an OTA file version to compare, there are no further reads
        power_cluster.update_attribute(battery_pct_id, 178)
        assert power_cluster.get(battery_pct_id) == 178
        assert mock_task.call_count == 1


async def test_double_power_config_other_attribute(zigpy_device_from_quirk):
    """Test other attributes are not doubled and start no sw_build_id read."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)
    device.endpoints[1].basic.update_attribute(
        Basic.AttributeDefs.sw_build_id.id, "2.3.079"
    )

    power_cluster = device.endpoints[1].power
    battery_voltage_id = PowerConfiguration.AttributeDefs.battery_voltage.id

    with mock.patch.object(power_cluster, "create_catching_task") as mock_task:
        power_cluster.update_attribute(battery_voltage_id, 74)
        assert power_cluster.get(battery_voltage_id) == 74
        assert mock_task.call_count == 0


@pytest.mark.parametrize(
    "read_side_effect, read_result",
    (
        (asyncio.TimeoutError, pytest.raises(asyncio.TimeoutError)),
        (
            _mock_sw_build_id_read(None, status=foundation.Status.FAILURE),
            nullcontext(),
        ),
    ),
    ids=("timeout", "failure_status"),
)
async def test_double_power_config_firmware_read_fails(
    zigpy_device_from_quirk, read_side_effect, read_result
):
    """Test a failed sw_build_id read is tried again on the next battery report."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.blinds.IkeaTradfriRollerBlinds)

    basic_cluster = device.endpoints[1].basic
    basic_cluster.update_attribute(Basic.AttributeDefs.sw_build_id.id, "2.3.079")

    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    p1 = mock.patch.object(power_cluster, "create_catching_task")
    p2 = mock.patch.object(
        basic_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=read_side_effect),
    )

    with p1 as mock_task, p2 as request_mock:
        power_cluster.update_attribute(battery_pct_id, 50)
        assert power_cluster.get(battery_pct_id) == 100
        assert mock_task.call_count == 1
        with read_result:
            await mock_task.call_args[0][0]
        assert request_mock.call_count == 1

        # the cached firmware is still used, and the read is tried again
        mock_task.reset_mock()
        power_cluster.update_attribute(battery_pct_id, 50)
        assert power_cluster.get(battery_pct_id) == 100
        assert mock_task.call_count == 1
        mock_task.call_args[0][0].close()


@pytest.mark.parametrize(
    "firmware, reported, cached, reads_firmware",
    (
        ("2.3.075", 0x00, 0, True),  # old firmware, empty
        ("2.3.075", 0x32, 100, True),  # old firmware, 50 % doubled
        ("2.3.075", 0xFF, 0xFF, False),  # old firmware, unknown kept as is
        ("24.4.5", 0xFF, 0xFF, False),  # new firmware, unknown kept as is
        (None, 0x32, 0x32, True),  # firmware not cached, not doubled for now
        (None, 0xFF, 0xFF, False),  # firmware not needed for an unknown percentage
    ),
)
async def test_double_power_config_unknown_pct(
    zigpy_device_from_quirk, firmware, reported, cached, reads_firmware
):
    """Test an unknown battery percentage and clearing it are never doubled."""

    device = zigpy_device_from_quirk(zhaquirks.ikea.fivebtnremote.IkeaTradfriRemote1)
    power_cluster = device.endpoints[1].power
    battery_pct_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    if firmware is not None:
        device.endpoints[1].basic.update_attribute(
            Basic.AttributeDefs.sw_build_id.id, firmware
        )

    with mock.patch.object(
        power_cluster, "create_catching_task", side_effect=lambda coro: coro.close()
    ) as mock_task:
        # Report_Attributes: battery_percentage_remaining (0x0021), uint8 (0x20)
        device.packet_received(
            t.ZigbeePacket(
                profile_id=260,
                cluster_id=PowerConfiguration.cluster_id,
                src_ep=1,
                dst_ep=1,
                data=t.SerializableBytes(
                    bytes([0x18, 0x01, 0x0A, 0x21, 0x00, 0x20, reported])
                ),
            )
        )
        assert power_cluster.get(battery_pct_id) == cached
        assert mock_task.call_count == int(reads_firmware)

        # clearing the attribute through zigpy's `None` path does not raise
        mock_task.reset_mock()
        power_cluster.update_attribute(battery_pct_id, None)
        assert power_cluster.get(battery_pct_id) is None
        assert mock_task.call_count == 0


@pytest.mark.parametrize(
    "move_cmd,move_mode,stop_cmd,expected_event",
    [
        (
            None,
            None,
            LevelControl.ServerCommandDefs.stop_with_on_off.id,
            None,
        ),  # stop_with_on_off without prior move
        (
            LevelControl.ServerCommandDefs.move_with_on_off.id,
            0,
            LevelControl.ServerCommandDefs.stop_with_on_off.id,
            COMMAND_MOVE_UP_RELEASE,
        ),  # move up + stop_with_on_off (0x07)
        (
            LevelControl.ServerCommandDefs.move_with_on_off.id,
            0,
            LevelControl.ServerCommandDefs.stop.id,
            COMMAND_MOVE_UP_RELEASE,
        ),  # move up + stop (0x03)
        (
            LevelControl.ServerCommandDefs.move.id,
            1,
            LevelControl.ServerCommandDefs.stop.id,
            COMMAND_MOVE_DOWN_RELEASE,
        ),  # move down + stop (0x03)
        (
            LevelControl.ServerCommandDefs.move.id,
            1,
            LevelControl.ServerCommandDefs.stop_with_on_off.id,
            COMMAND_MOVE_DOWN_RELEASE,
        ),  # move down + stop_with_on_off (0x07)
    ],
)
async def test_ikea_level_control_direction_tracking(
    zigpy_device_from_v2_quirk, move_cmd, move_mode, stop_cmd, expected_event
):
    """Test that a dim hold release is attributed to the button that was held."""
    device = zigpy_device_from_v2_quirk(
        IKEA,
        "09B9",
        cluster_ids={1: {LevelControl.cluster_id: ClusterType.Server}},
    )

    level_cluster = device.endpoints[1].in_clusters[LevelControl.cluster_id]
    assert isinstance(level_cluster, LevelControlWithMoveDirection)

    listener = mock.MagicMock()
    level_cluster.add_listener(listener)

    # Send move command if provided
    if move_cmd is not None:
        hdr_move = foundation.ZCLHeader.cluster(tsn=1, command_id=move_cmd)
        level_cluster.handle_cluster_request(hdr_move, [move_mode, 83])

    # Send stop command
    hdr_stop = foundation.ZCLHeader.cluster(tsn=2, command_id=stop_cmd)
    level_cluster.handle_cluster_request(hdr_stop, [])

    # Verify expected directional release event
    if expected_event is None:
        listener.zha_send_event.assert_not_called()
    else:
        # Find the directional release event among all fired events
        release_calls = [
            c
            for c in listener.zha_send_event.call_args_list
            if c == mock.call(expected_event, [])
        ]
        assert len(release_calls) == 1


@pytest.mark.parametrize(
    "quirk,v2_model",
    [
        (IkeaTradfriRemote2Btn, None),
        (IkeaTradfriRemote2BtnZLL, None),
        (IkeaRodretRemote2Btn, None),
        (IkeaRodretRemote2BtnNew, None),
        (IkeaTradfriRemote1, None),
        (IkeaTradfriRemote2, None),
        (IkeaTradfriRemote3, None),
        (IkeaTradfriRemote4, None),
        (IkeaTradfriRemote5, None),
        (None, "Remote Control N2"),  # STYRBAR
        (None, "09B9"),  # BILRESA 2 button
    ],
)
@pytest.mark.parametrize(
    "move_cmd,move_mode,expected_event",
    [
        (
            LevelControl.ServerCommandDefs.move_with_on_off.id,
            LevelControl.MoveMode.Up,
            COMMAND_MOVE_UP_RELEASE,
        ),
        (
            LevelControl.ServerCommandDefs.move.id,
            LevelControl.MoveMode.Down,
            COMMAND_MOVE_DOWN_RELEASE,
        ),
    ],
)
@pytest.mark.parametrize(
    "stop_cmd",
    [
        LevelControl.ServerCommandDefs.stop.id,
        LevelControl.ServerCommandDefs.stop_with_on_off.id,
    ],
)
async def test_ikea_dim_release_direction(
    zigpy_device_from_quirk,
    zigpy_device_from_v2_quirk,
    quirk,
    v2_model,
    move_cmd,
    move_mode,
    expected_event,
    stop_cmd,
):
    """Test that every IKEA dim remote reports which dim button ended its hold.

    The remotes send the same stop for both dim buttons on most firmware, so either
    stop has to end the hold of the button that was held.
    """
    if quirk is not None:
        device = zigpy_device_from_quirk(quirk)
        level_cluster = device.endpoints[1].out_clusters[LevelControl.cluster_id]
    else:
        device = zigpy_device_from_v2_quirk(
            IKEA,
            v2_model,
            cluster_ids={1: {LevelControl.cluster_id: ClusterType.Client}},
        )
        level_cluster = device.endpoints[1].out_clusters[LevelControl.cluster_id]

    assert isinstance(level_cluster, LevelControlWithMoveDirection)

    listener = mock.MagicMock()
    level_cluster.add_listener(listener)

    hdr_move = foundation.ZCLHeader.cluster(tsn=1, command_id=move_cmd)
    level_cluster.handle_cluster_request(hdr_move, [move_mode, 83])
    hdr_stop = foundation.ZCLHeader.cluster(tsn=2, command_id=stop_cmd)
    level_cluster.handle_cluster_request(hdr_stop, [])

    other_event = (
        COMMAND_MOVE_DOWN_RELEASE
        if expected_event == COMMAND_MOVE_UP_RELEASE
        else COMMAND_MOVE_UP_RELEASE
    )
    events = listener.zha_send_event.call_args_list
    assert events.count(mock.call(expected_event, [])) == 1
    assert mock.call(other_event, []) not in events

    # the long release triggers of the quirk fire on these events, not on the stop
    triggers = device.device_automation_triggers
    assert triggers[(LONG_RELEASE, DIM_UP)][COMMAND] == COMMAND_MOVE_UP_RELEASE
    assert triggers[(LONG_RELEASE, DIM_DOWN)][COMMAND] == COMMAND_MOVE_DOWN_RELEASE


def styrbar_device(zigpy_device_from_v2_quirk):
    """Return a STYRBAR remote with its On/Off, Level and Scenes client clusters."""
    return zigpy_device_from_v2_quirk(
        IKEA,
        "Remote Control N2",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Client,
                LevelControl.cluster_id: ClusterType.Client,
                Scenes.cluster_id: ClusterType.Client,
            }
        },
    )


def styrbar_receive(device, cluster_id: int, data: bytes) -> None:
    """Receive a ZCL frame from the remote."""
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=cluster_id,
            src_ep=1,
            dst_ep=1,
            # A manufacturer specific frame carries the manufacturer code before the TSN
            tsn=data[3] if data[0] & 0x04 else data[1],
            data=t.SerializableBytes(data),
        )
    )


def received_commands(listener: ClusterListener, command_id: int) -> list[int]:
    """Return the TSNs of the received commands with the given ID."""
    return [tsn for tsn, cmd_id, _ in listener.cluster_commands if cmd_id == command_id]


# An arrow long press: Scenes `release` 0 (manufacturer specific), the stray `on`,
# Scenes `press` (2, 0) and, once the hold is recognized, Scenes `hold` 3329 (left
# arrow)
ARROW_HOLD_START = b"\x05\x7c\x11\x01\x09\x00\x00"
STRAY_ON = b"\x01\x02\x01"
ARROW_HOLD_PRESS = b"\x05\x7c\x11\x03\x07\x02\x00\x00\x00"
ARROW_HOLD = b"\x05\x7c\x11\x04\x08\x01\x0d\x00"
# The release ending an arrow hold of 2 seconds
ARROW_HOLD_END = b"\x05\x7c\x11\x05\x09\xd0\x07"
# A short press of the left arrow
ARROW_PRESS = b"\x05\x7c\x11\x07\x07\x01\x01\x0d\x00"


@pytest.mark.parametrize(
    ("frames", "delay", "passed_on_tsns"),
    [
        # The `on` of an arrow hold is dropped
        (
            [(Scenes.cluster_id, ARROW_HOLD_START), (OnOff.cluster_id, STRAY_ON)],
            0.5,
            [],
        ),
        # An `on` after the window is a press of the on button, for instance after an
        # arrow press let go before the hold, which sends the `release` of 0 alone
        (
            [(Scenes.cluster_id, ARROW_HOLD_START), (OnOff.cluster_id, STRAY_ON)],
            0.8,
            [2],
        ),
        # An `on` without an arrow hold is a press of the on button
        ([(OnOff.cluster_id, STRAY_ON)], 0.0, [2]),
        # The release ending an arrow hold carries its duration and drops nothing
        ([(Scenes.cluster_id, ARROW_HOLD_END), (OnOff.cluster_id, STRAY_ON)], 0.2, [2]),
        # Another Scenes command after the `release` of 0 ends the window
        (
            [
                (Scenes.cluster_id, ARROW_HOLD_START),
                (Scenes.cluster_id, ARROW_PRESS),
                (OnOff.cluster_id, STRAY_ON),
            ],
            0.1,
            [2],
        ),
    ],
)
async def test_styrbar_drops_stray_on(
    zigpy_device_from_v2_quirk, monkeypatch, frames, delay, passed_on_tsns
):
    """Test that the STYRBAR drops the `on` it sends at the start of an arrow hold."""
    device = styrbar_device(zigpy_device_from_v2_quirk)
    on_off = device.endpoints[1].out_clusters[OnOff.cluster_id]
    scenes = device.endpoints[1].out_clusters[Scenes.cluster_id]
    assert isinstance(on_off, StyrbarOnOffCluster)
    assert isinstance(scenes, StyrbarScenesCluster)

    on_off_listener = ClusterListener(on_off)
    scenes_listener = ClusterListener(scenes)

    now = 1000.0
    monkeypatch.setattr(zhaquirks.ikea.fourbtnremote.time, "monotonic", lambda: now)
    for cluster_id, data in frames:
        styrbar_receive(device, cluster_id, data)
        now += delay

    assert received_commands(on_off_listener, OnOff.ServerCommandDefs.on.id) == (
        passed_on_tsns
    )
    # The Scenes frames still reach their listeners
    assert len(scenes_listener.cluster_commands) == sum(
        cluster_id == Scenes.cluster_id for cluster_id, _ in frames
    )


async def test_styrbar_arrow_hold_burst(zigpy_device_from_v2_quirk):
    """Test that an arrow long press reaches ZHA as the arrow's hold, with no `on`."""
    device = styrbar_device(zigpy_device_from_v2_quirk)
    on_off_listener = ClusterListener(
        device.endpoints[1].out_clusters[OnOff.cluster_id]
    )
    scenes_listener = ClusterListener(
        device.endpoints[1].out_clusters[Scenes.cluster_id]
    )

    for cluster_id, data in (
        (Scenes.cluster_id, ARROW_HOLD_START),
        (OnOff.cluster_id, STRAY_ON),
        (Scenes.cluster_id, ARROW_HOLD_PRESS),
        (Scenes.cluster_id, ARROW_HOLD),
        (Scenes.cluster_id, ARROW_HOLD_END),
    ):
        styrbar_receive(device, cluster_id, data)

    assert on_off_listener.cluster_commands == []
    press_id = StyrbarScenesCluster.ServerCommandDefs.press.id
    hold_id = StyrbarScenesCluster.ServerCommandDefs.hold.id
    assert received_commands(scenes_listener, press_id) == [3]
    assert received_commands(scenes_listener, hold_id) == [4]


async def test_styrbar_drops_copies_of_stray_on(zigpy_device_from_v2_quirk):
    """Test that a copy of the stray `on` from another route is dropped as well."""
    device = styrbar_device(zigpy_device_from_v2_quirk)
    on_off_listener = ClusterListener(
        device.endpoints[1].out_clusters[OnOff.cluster_id]
    )

    styrbar_receive(device, Scenes.cluster_id, ARROW_HOLD_START)
    for radius in (28, 27):
        device.packet_received(
            t.ZigbeePacket(
                profile_id=260,
                cluster_id=OnOff.cluster_id,
                src_ep=1,
                dst_ep=1,
                tsn=STRAY_ON[1],
                radius=radius,
                data=t.SerializableBytes(STRAY_ON),
            )
        )

    assert on_off_listener.cluster_commands == []


@pytest.mark.parametrize(
    ("frame", "default_rsp_sent"),
    [
        # The stray `on` asks for a default response, which the remote still gets
        (STRAY_ON, True),
        # The same `on` with its default response disabled gets none
        (b"\x11\x02\x01", False),
    ],
    ids=["requested", "disabled"],
)
async def test_styrbar_stray_on_default_response(
    zigpy_device_from_v2_quirk, frame, default_rsp_sent
):
    """Test that a dropped `on` gets a default response only when it asks for one."""
    device = styrbar_device(zigpy_device_from_v2_quirk)
    on_off = device.endpoints[1].out_clusters[OnOff.cluster_id]
    on_off_listener = ClusterListener(on_off)

    styrbar_receive(device, Scenes.cluster_id, ARROW_HOLD_START)
    with mock.patch.object(on_off, "send_default_rsp") as send_default_rsp:
        styrbar_receive(device, OnOff.cluster_id, frame)

    assert on_off_listener.cluster_commands == []
    if default_rsp_sent:
        send_default_rsp.assert_called_once()
        hdr, status = send_default_rsp.call_args.args
        assert hdr.tsn == frame[1]
        assert hdr.command_id == OnOff.ServerCommandDefs.on.id
        assert status == foundation.Status.SUCCESS
    else:
        send_default_rsp.assert_not_called()
