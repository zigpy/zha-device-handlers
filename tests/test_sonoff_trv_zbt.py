"""Tests for the Sonoff TRV-ZBT quirk."""

from unittest import mock

import pytest
from zha.application import EntityPlatform, EntityType
import zigpy.application
from zigpy.exceptions import DeliveryError
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic
from zigpy.zcl.clusters.hvac import Thermostat

import zhaquirks
from zhaquirks.builder.metadata import ZCLSensorMetadata
from zhaquirks.sonoff import trv_zbt
from zhaquirks.sonoff.trv_zbt import (
    CustomSonoffCluster,
    SonoffScheduleGroupCommand,
    SonoffThermostat,
    convert_sonoff_trvzbt_fault_code,
    convert_sonoff_trvzbt_open_window_detected,
    convert_sonoff_trvzbt_valve_opening_ratio,
    parse_sonoff_trvzbt_schedule_group,
)

zhaquirks.setup()


async def test_trv_zbt_matches_exact_model(zigpy_device_from_v2_quirk):
    """The FC11 and thermostat clusters are replaced for TRV-ZBT only."""

    device = zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="TRV-ZBT",
        cluster_ids={
            1: {
                Basic.cluster_id: ClusterType.Server,
                Thermostat.cluster_id: ClusterType.Server,
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    assert isinstance(
        device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id],
        CustomSonoffCluster,
    )
    assert isinstance(
        device.endpoints[1].in_clusters[Thermostat.cluster_id],
        SonoffThermostat,
    )
    assert (
        trv_zbt.SONOFF_TRVZBT_QUIRK_BUILDER.custom_device_class
        is trv_zbt.SonoffTRVZBTDevice
    )


def test_trv_zbt_keeps_standard_climate_system_mode_type():
    """Climate consumes the standard Thermostat system-mode enum."""

    assert SonoffThermostat.AttributeDefs.system_mode.type is Thermostat.SystemMode
    assert (
        trv_zbt.SonoffSystemMode(Thermostat.SystemMode.Auto)
        is trv_zbt.SonoffSystemMode.Auto
    )
    assert (
        trv_zbt.SonoffSystemMode(Thermostat.SystemMode.Heat)
        is trv_zbt.SonoffSystemMode.Manual
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, "Normal"),
        (0x0A020005, "Temperature sensor issue, Low battery"),
        (0x0A020040, "Unknown"),
    ],
)
def test_trv_zbt_fault_code_decoding(value, expected):
    """Packed fault bitmaps are converted into useful diagnostic text."""

    assert convert_sonoff_trvzbt_fault_code(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0), (42, 42), (100, 100), (0xFF, None), (-1, None), (101, None)],
)
def test_trv_zbt_valve_opening_ratio_decoding(value, expected):
    """Valve opening reports valid percentages and hides invalid positions."""

    assert convert_sonoff_trvzbt_valve_opening_ratio(value) == expected


def test_trv_zbt_valve_opening_ratio_contract():
    """The private valve-opening attribute preserves its documented contract."""

    valve_opening = CustomSonoffCluster.AttributeDefs.valve_opening_ratio

    assert valve_opening.id == 0x6040
    assert valve_opening.type is t.uint8_t
    assert valve_opening.access == (
        foundation.ZCLAttributeAccess.Read | foundation.ZCLAttributeAccess.Report
    )


def test_trv_zbt_valve_opening_ratio_entity():
    """Valve opening is a standard percentage sensor."""

    metadata = trv_zbt.SONOFF_TRVZBT_QUIRK_BUILDER.entity_metadata
    valve_sensor = next(
        item
        for item in metadata
        if getattr(item, "attribute_name", None) == "valve_opening_ratio"
    )
    assert isinstance(valve_sensor, ZCLSensorMetadata)
    assert valve_sensor.entity_platform is EntityPlatform.SENSOR
    assert valve_sensor.entity_type is EntityType.STANDARD
    assert valve_sensor.unit == "%"
    assert valve_sensor.attribute_converter is convert_sonoff_trvzbt_valve_opening_ratio


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (b"\x20\x03\x00\x00\x01\x01", "Detected"),
        (b"\x20\x03\x00\x00\x01\x00", "Not detected"),
        (b"", "Not detected"),
        (b"\x01\x02", None),
    ],
)
def test_trv_zbt_open_window_notification_decoding(value, expected):
    """FC11 HVAC notifications distinguish open-window states."""

    assert convert_sonoff_trvzbt_open_window_detected(value) == expected


def test_trv_zbt_schedule_group_decoding():
    """A variable-length schedule response decodes its transitions correctly."""

    schedule = parse_sonoff_trvzbt_schedule_group(
        b"\x01\x00\x00\x02\x02\x01\x00\x00\x40\x06\x90\x01\x08\x07"
    )

    assert schedule is not None
    assert schedule["day_name"] == "Monday"
    assert schedule["schedule"] == "00:00/16 06:40/18"


def test_trv_zbt_schedule_group_rejects_truncated_transitions():
    """A schedule response must contain every transition it declares."""

    assert (
        parse_sonoff_trvzbt_schedule_group(b"\x01\x00\x00\x02\x02\x01\x00\x00\x40\x06")
        is None
    )


def test_trv_zbt_schedule_group_command_serialization():
    """Schedule reads and writes use the device's variable-length payload."""

    read_command = SonoffScheduleGroupCommand(1, 0, 2)
    write_command = SonoffScheduleGroupCommand(
        1,
        1,
        2,
        transition_count=2,
        day_of_week=0x02,
        mode=1,
        transition_1_time=0,
        transition_1_heat_setpoint=1600,
        transition_2_time=400,
        transition_2_heat_setpoint=1800,
    )

    assert read_command.serialize() == b"\x01\x00\x02"
    assert write_command.serialize() == (
        b"\x01\x01\x02\x02\x02\x01\x00\x00\x40\x06\x90\x01\x08\x07"
    )


async def test_trv_zbt_schedule_and_bluetooth_responses_update_virtual_state(
    zigpy_device_from_v2_quirk,
):
    """Private device responses update their corresponding HA-facing state."""

    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBT",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    header = foundation.ZCLHeader()

    with (
        mock.patch.object(cluster, "_sonoff_trvzbt_schedule_temporary_mode_read"),
        mock.patch.object(cluster, "_sonoff_trvzbt_schedule_device_work_mode_read"),
    ):
        header.command_id = 0x13
        cluster.handle_cluster_request(
            header,
            [b"\x01\x00\x00\x01\x02\x01\x00\x00\x40\x06"],
        )
        header.command_id = 0x10
        cluster.handle_cluster_request(header, [b"\x01\x00"])

    assert (
        cluster._attr_cache[cluster.AttributeDefs.weekly_schedule_monday.id]
        == "00:00/16"
    )
    assert (
        cluster._attr_cache[cluster.AttributeDefs.bluetooth_pairing_status.id]
        == "success"
    )


def test_trv_zbt_protocol_helper_edge_cases():
    """Protocol helpers validate malformed values and preserve raw payloads."""

    command = SonoffScheduleGroupCommand(
        1,
        1,
        2,
        transition_count=1,
        day_of_week=2,
        mode=1,
        transition_1_time=0,
        transition_1_heat_setpoint=1600,
    )
    assert "transition_1_time=0" in repr(command)

    with pytest.raises(ValueError, match="Unsupported"):
        SonoffScheduleGroupCommand(1, 2, 0).serialize()
    with pytest.raises(ValueError, match="transition_count"):
        SonoffScheduleGroupCommand(1, 1, 0).serialize()
    with pytest.raises(ValueError, match="uint8"):
        SonoffScheduleGroupCommand(256, 0, 0).serialize()
    with pytest.raises(ValueError, match="uint16"):
        SonoffScheduleGroupCommand._uint16_le(65536, "time")
    with pytest.raises(ValueError, match="int16"):
        SonoffScheduleGroupCommand._int16_le(32768, "temperature")

    assert trv_zbt.SonoffRawBytes(b"\x01\x02").serialize() == b"\x01\x02"
    assert trv_zbt.SonoffRawBytes.deserialize(b"\x01")[1] == b""

    class ValueContainer:
        value = (1, 2, 3)

    class ValuesContainer:
        values = (4, 5, 6)

    assert trv_zbt.SonoffHvacMessageNotification(None) == b""
    assert trv_zbt.SonoffHvacMessageNotification(bytearray(b"\x01")) == b"\x01"
    assert trv_zbt.SonoffHvacMessageNotification(ValueContainer()) == b"\x01\x02\x03"
    assert trv_zbt.SonoffHvacMessageNotification(ValuesContainer()) == b"\x04\x05\x06"
    assert trv_zbt.SonoffHvacMessageNotification(1) == b""
    assert trv_zbt.SonoffHvacMessageNotification.deserialize(b"\x07")[0] == b"\x07"

    assert trv_zbt.convert_sonoff_trvzbt_fault_code(None) == "Unknown"
    assert trv_zbt.convert_sonoff_trvzbt_fault_code(-1) == "Unknown"
    assert trv_zbt.convert_sonoff_trvzbt_fault_code(0x100000000) == "Unknown"
    assert trv_zbt.convert_sonoff_trvzbt_fault_code(0x80) == "Unknown"
    assert (
        trv_zbt.convert_sonoff_trvzbt_motor_travel_calibration_status(None) == "Unknown"
    )
    assert trv_zbt.convert_sonoff_trvzbt_motor_travel_calibration_status(0) == "Normal"
    assert (
        trv_zbt.convert_sonoff_trvzbt_motor_travel_calibration_status(2)
        == "Unknown 0x02"
    )
    assert trv_zbt.convert_sonoff_trvzbt_device_work_mode(None) == "Unknown"
    assert trv_zbt.convert_sonoff_trvzbt_device_work_mode(3) == "Manual"
    assert trv_zbt.convert_sonoff_trvzbt_device_work_mode(8) == "Unknown 0x08"
    assert trv_zbt.convert_sonoff_trvzbt_open_window_detected(None) is None
    assert trv_zbt.convert_sonoff_trvzbt_open_window_detected(1) is None
    assert trv_zbt.convert_sonoff_trvzbt_weekly_program_state(None) == "unknown"
    assert trv_zbt.convert_sonoff_trvzbt_weekly_program_state(0) == "none"
    assert trv_zbt.convert_sonoff_trvzbt_weekly_program_state(0x81) == "Monday, unknown"
    assert trv_zbt._sonoff_trvzbt_bytes([b"\x01"]) == b"\x01"
    assert trv_zbt._sonoff_trvzbt_bytes(None) == b""

    write_response = trv_zbt.parse_sonoff_trvzbt_schedule_group(b"\x01\x01\x02\x00")
    assert write_response["response_type"] == "write"
    assert write_response["status_name"] == "success"
    assert trv_zbt.parse_sonoff_trvzbt_schedule_group(b"\x01") is None
    assert (
        trv_zbt.parse_sonoff_trvzbt_schedule_group(b"\x01\x00\x00\x01\x02\x01") is None
    )


async def test_trv_zbt_schedule_editor_helpers(zigpy_device_from_v2_quirk):
    """The editor cache produces protocol payloads and restores read schedules."""

    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBT",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    payload, group, day, transitions = trv_zbt._sonoff_trvzbt_build_editor_payload(
        cluster
    )

    assert payload[:3] == b"\x01\x01\x00"
    assert group == 0
    assert day in trv_zbt.SONOFF_TRVZBT_SCHEDULE_DAY_BITS
    assert transitions[0] == (0, 1600)
    assert trv_zbt._sonoff_trvzbt_format_minutes(90) == "01:30"
    assert trv_zbt._sonoff_trvzbt_uint8(255, "value") == 255
    with pytest.raises(ValueError, match="uint8"):
        trv_zbt._sonoff_trvzbt_uint8(-1, "value")

    schedule = trv_zbt._sonoff_trvzbt_default_schedule(0, day)
    trv_zbt._sonoff_trvzbt_cache_schedule(cluster, schedule)
    trv_zbt._sonoff_trvzbt_update_editor_from_schedule(cluster, schedule)
    trv_zbt._sonoff_trvzbt_load_cached_schedule(cluster)
    assert (
        trv_zbt._sonoff_trvzbt_get_attr(
            cluster, trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_GROUP_ATTR
        )
        == 0
    )
    assert trv_zbt._sonoff_trvzbt_schedule_cache(cluster)[(0, day)]["schedule"]

    first_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[1]
    cluster._update_attribute(first_time, 30)
    with pytest.raises(ValueError, match="00:00"):
        trv_zbt._sonoff_trvzbt_validate_schedule_times(cluster)

    entity = type(
        "Entity",
        (),
        {"unique_id_suffix": "local_temperature_calibration", "cluster_id": 0},
    )()
    assert trv_zbt._sonoff_trvzbt_is_replaced_default_entity(entity)


def _trv_zbt_device(zigpy_device_from_v2_quirk):
    """Create a quirked device without starting delayed background reads."""

    completed_task = mock.Mock()
    completed_task.done.return_value = True

    def close_task(coroutine):
        coroutine.close()
        return completed_task

    with (
        mock.patch.object(
            zigpy.application.ControllerApplication,
            "create_task",
            side_effect=close_task,
        ),
        mock.patch.object(
            trv_zbt.asyncio,
            "create_task",
            side_effect=close_task,
        ),
    ):
        device = zigpy_device_from_v2_quirk(
            "SONOFF",
            "TRV-ZBT",
            cluster_ids={
                1: {
                    Thermostat.cluster_id: ClusterType.Server,
                    CustomSonoffCluster.cluster_id: ClusterType.Server,
                }
            },
        )
    return (
        device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id],
        device.endpoints[1].in_clusters[Thermostat.cluster_id],
    )


def test_trv_zbt_construction_does_not_schedule_startup_reads(
    zigpy_device_from_v2_quirk,
):
    """State refresh starts from ZHA initialization, not cluster construction."""

    with mock.patch.object(
        zigpy.application.ControllerApplication, "create_task"
    ) as application_create_task:
        zigpy_device_from_v2_quirk(
            "SONOFF",
            "TRV-ZBT",
            cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
        )

    application_create_task.assert_not_called()


async def test_trv_zbt_refreshes_state_after_zha_initialization(
    zigpy_device_from_v2_quirk,
):
    """All state reads run once only after ZHA initialization succeeds."""

    cluster, _ = _trv_zbt_device(zigpy_device_from_v2_quirk)
    device = object.__new__(trv_zbt.SonoffTRVZBTDevice)
    device._zigpy_device = cluster.endpoint.device
    call_order = []

    async def initialize(_self, from_cache):
        call_order.append(("initialize", from_cache))

    async def refresh():
        assert call_order == [("initialize", True)]
        call_order.append(("refresh", None))

    with (
        mock.patch.object(trv_zbt.QuirkV2Device, "async_initialize", initialize),
        mock.patch.object(
            cluster, "sonoff_trvzbt_refresh_after_initialization", refresh
        ),
    ):
        await device.async_initialize(from_cache=True)

    assert call_order == [("initialize", True), ("refresh", None)]


async def test_trv_zbt_initialization_refresh_is_ordered_and_isolates_failures(
    zigpy_device_from_v2_quirk,
):
    """A failed optional read does not prevent the other state refreshes."""

    cluster, _ = _trv_zbt_device(zigpy_device_from_v2_quirk)
    work_mode_name = cluster.AttributeDefs.device_work_mode.name
    schedule_fetch = mock.AsyncMock()
    cluster.read_attributes = mock.AsyncMock(
        side_effect=[DeliveryError("offline"), ({work_mode_name: 3}, {})]
    )

    with mock.patch.object(cluster, "schedule_fetch", schedule_fetch):
        await cluster.sonoff_trvzbt_refresh_after_initialization()

    assert cluster.read_attributes.await_args_list == [
        mock.call([cluster.AttributeDefs.temporary_mode.name], allow_cache=False),
        mock.call([work_mode_name], allow_cache=False),
    ]
    schedule_fetch.assert_awaited_once_with()


async def test_trv_zbt_command_paths_update_device_state(zigpy_device_from_v2_quirk):
    """Editor commands serialize expected payloads and update virtual state."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    thermostat._update_attribute(
        thermostat.AttributeDefs.occupied_heating_setpoint.id, 1900
    )
    thermostat._update_attribute(thermostat.AttributeDefs.system_mode.id, 1)

    schedule_group_raw = mock.AsyncMock()
    bluetooth_pairing = mock.AsyncMock()
    parent_write = mock.AsyncMock(return_value=({}, {}))
    sleep = mock.AsyncMock()
    with (
        mock.patch.object(cluster, "schedule_group_raw", schedule_group_raw),
        mock.patch.object(cluster, "bluetooth_pairing", bluetooth_pairing),
        mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write),
        mock.patch.object(trv_zbt.asyncio, "sleep", sleep),
    ):
        await cluster.schedule_apply()
        await cluster.schedule_fetch()
        assert schedule_group_raw.await_count == 2
        assert schedule_group_raw.await_args_list[1].kwargs["data"] == b"\x01\x00\x00"

        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            trv_zbt.SonoffTemporaryModeEditor.Boost,
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 60
        )
        await cluster.temporary_mode_apply()
        assert cluster._attr_cache[cluster.AttributeDefs.temporary_mode.id] == 0
        assert parent_write.await_count == 2

        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            trv_zbt.SonoffTemporaryModeEditor.Timer,
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 120
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR,
            2000,
        )
        await cluster.temporary_mode_apply()
        assert (
            cluster._attr_cache[cluster.AttributeDefs.timer_mode_target_temperature.id]
            == 2000
        )

        await cluster.bluetooth_pairing_press()
        bluetooth_pairing.assert_awaited_once()


async def test_trv_zbt_local_reads_writes_and_private_responses(
    zigpy_device_from_v2_quirk,
):
    """Virtual attributes remain local and private responses update their cache."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    calibration_name = thermostat.AttributeDefs.local_temperature_calibration.name
    thermostat.read_attributes = mock.AsyncMock(
        return_value=({calibration_name: 4}, {})
    )
    thermostat.write_attributes = mock.AsyncMock(return_value=({}, {}))

    success, failure = await cluster.read_attributes(
        [
            cluster.AttributeDefs.schedule_editor_group.name,
            cluster.AttributeDefs.schedule_editor_day.name,
            cluster.AttributeDefs.local_temperature_offset.name,
        ]
    )
    assert not failure
    assert success[cluster.AttributeDefs.local_temperature_offset.name] == 4

    await cluster.write_attributes(
        {
            cluster.AttributeDefs.local_temperature_offset.name: 2,
            cluster.AttributeDefs.schedule_editor_group.name: 1,
            cluster.AttributeDefs.schedule_editor_day.name: 2,
        }
    )
    thermostat.write_attributes.assert_awaited_once()
    assert cluster._attr_cache[trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_GROUP_ATTR] == 1

    await cluster.write_attributes(
        {cluster.AttributeDefs.temporary_mode.name: trv_zbt.SonoffTemporaryMode.None_}
    )
    assert cluster._attr_cache[cluster.AttributeDefs.temporary_mode.id] == 255

    header = foundation.ZCLHeader()
    with (
        mock.patch.object(cluster, "_sonoff_trvzbt_schedule_temporary_mode_read"),
        mock.patch.object(cluster, "_sonoff_trvzbt_schedule_device_work_mode_read"),
    ):
        header.command_id = 0x13
        cluster.handle_cluster_request(header, [b"\x01\x01\x00\x01"])
        assert cluster._attr_cache[trv_zbt.SONOFF_TRVZBT_SCHEDULE_STATUS_ATTR] == "fail"
        header.command_id = 0x10
        cluster.handle_cluster_request(header, [b"\x02\x01"])
        assert (
            cluster._attr_cache[trv_zbt.SONOFF_TRVZBT_BLUETOOTH_PAIRING_STATUS_ATTR]
            == "fail"
        )


async def test_trv_zbt_delayed_reads_and_temporary_exit(zigpy_device_from_v2_quirk):
    """Delayed reads retry failures and exiting temporary mode restores thermostat state."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    sleep = mock.AsyncMock()
    temporary_name = cluster.AttributeDefs.temporary_mode.name
    work_mode_name = cluster.AttributeDefs.device_work_mode.name
    with mock.patch.object(trv_zbt.asyncio, "sleep", sleep):
        cluster.read_attributes = mock.AsyncMock(
            side_effect=[DeliveryError("offline"), ({temporary_name: 1}, {})]
        )
        await cluster._sonoff_trvzbt_read_temporary_mode_later(delay=0)
        cluster.read_attributes = mock.AsyncMock(
            side_effect=[DeliveryError("offline"), ({work_mode_name: 3}, {})]
        )
        await cluster._sonoff_trvzbt_read_device_work_mode_later(delay=0)

        cluster._update_attribute(
            cluster.AttributeDefs.temporary_mode.id,
            trv_zbt.SonoffTemporaryMode.Boost,
        )
        pending_task = mock.Mock()
        pending_task.done.return_value = False
        cluster._sonoff_trvzbt_temporary_mode_read_task = pending_task
        cluster._sonoff_trvzbt_schedule_temporary_mode_read(delay=5)
        assert (
            cluster._attr_cache[cluster.AttributeDefs.temporary_mode.id]
            == trv_zbt.SonoffTemporaryMode.Boost
        )

        thermostat.sonoff_trvzbt_send_setpoint_signal = mock.AsyncMock(
            return_value=1950
        )
        thermostat.write_attributes = mock.AsyncMock(return_value=({}, {}))
        cluster._sonoff_trvzbt_pre_temporary_state = {
            "occupied_heating_setpoint": 1950,
            "system_mode": 1,
        }
        cluster._update_attribute(cluster.AttributeDefs.temporary_mode_duration.id, 300)
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 300
        )
        with (
            mock.patch.object(
                cluster,
                "_sonoff_trvzbt_schedule_temporary_mode_read",
            ) as temporary_scheduler,
            mock.patch.object(
                cluster,
                "_sonoff_trvzbt_schedule_device_work_mode_read",
            ) as work_mode_scheduler,
        ):
            await cluster.temporary_mode_exit()

    thermostat.sonoff_trvzbt_send_setpoint_signal.assert_awaited_once_with(
        setpoint=1950
    )
    assert cluster._attr_cache[cluster.AttributeDefs.temporary_mode.id] == (
        trv_zbt.SonoffTemporaryMode.Boost
    )
    assert cluster._attr_cache[cluster.AttributeDefs.temporary_mode_duration.id] == 300
    assert (
        cluster._attr_cache[trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR]
        == 300
    )
    temporary_scheduler.assert_called_once_with(delay=5)
    work_mode_scheduler.assert_called_once_with(delay=5)
    assert cluster._sonoff_trvzbt_pre_temporary_state is None


async def test_trv_zbt_mixed_virtual_and_real_attribute_io(
    zigpy_device_from_v2_quirk,
):
    """ID-based editor writes stay local while normal attributes are forwarded."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    parent_read = mock.AsyncMock(return_value=({"open_window": 1}, {}))
    parent_write = mock.AsyncMock(return_value=({"open_window": 1}, {}))
    with (
        mock.patch.object(trv_zbt.CustomCluster, "read_attributes", parent_read),
        mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write),
    ):
        success, failure = await cluster.read_attributes(
            [cluster.AttributeDefs.open_window.name]
        )
        assert success == {"open_window": 1}
        assert not failure

        period_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[2]
        period_temperature = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[2]
        await cluster.write_attributes(
            {
                period_time: 180,
                period_temperature: 1900,
                trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR: 180,
                cluster.AttributeDefs.open_window.name: 1,
            }
        )
        assert cluster._attr_cache[period_time] == 180
        assert cluster._attr_cache[period_temperature] == 1900
        assert (
            cluster._attr_cache[
                trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR
            ]
            == 180
        )
        parent_write.assert_awaited_once()

        with pytest.raises(ValueError, match="at least"):
            await cluster.write_attributes({period_time: 0})
        assert cluster._attr_cache[period_time] == 180


async def test_trv_zbt_temporary_mode_validation_and_capture(
    zigpy_device_from_v2_quirk,
):
    """Temporary mode validates limits and captures missing thermostat state."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    setpoint_name = thermostat.AttributeDefs.occupied_heating_setpoint.name
    system_mode_name = thermostat.AttributeDefs.system_mode.name
    thermostat.read_attributes = mock.AsyncMock(
        return_value=({setpoint_name: 2100, system_mode_name: 4}, {})
    )
    with mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()):
        await cluster._sonoff_trvzbt_capture_pre_temporary_state()
        assert cluster._sonoff_trvzbt_pre_temporary_state == {
            "occupied_heating_setpoint": 2100,
            "system_mode": 4,
        }

        cluster._sonoff_trvzbt_pre_temporary_state = None
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            trv_zbt.SonoffTemporaryModeEditor.Timer,
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 61
        )
        with pytest.raises(ValueError, match="whole number"):
            await cluster.temporary_mode_apply()

        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 60
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_TARGET_TEMPERATURE_ATTR,
            400,
        )
        with pytest.raises(ValueError, match="5-30"):
            await cluster.temporary_mode_apply()


async def test_trv_zbt_does_not_cache_incomplete_pre_temporary_state(
    zigpy_device_from_v2_quirk,
):
    """A missing restore value leaves pre-temporary state eligible for retry."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    setpoint_attr = thermostat.AttributeDefs.occupied_heating_setpoint
    system_mode_attr = thermostat.AttributeDefs.system_mode
    thermostat._update_attribute(setpoint_attr.id, None)
    thermostat._update_attribute(system_mode_attr.id, None)
    thermostat.read_attributes = mock.AsyncMock(
        return_value=({setpoint_attr.name: 2100}, {system_mode_attr.name: 1})
    )

    await cluster._sonoff_trvzbt_capture_pre_temporary_state()

    assert cluster._sonoff_trvzbt_pre_temporary_state is None

    thermostat.read_attributes = mock.AsyncMock(
        return_value=(
            {setpoint_attr.name: 2100, system_mode_attr.name: 4},
            {},
        )
    )
    await cluster._sonoff_trvzbt_capture_pre_temporary_state()

    assert cluster._sonoff_trvzbt_pre_temporary_state == {
        "occupied_heating_setpoint": 2100,
        "system_mode": 4,
    }


async def test_trv_zbt_temporary_mode_requires_complete_pre_state(
    zigpy_device_from_v2_quirk,
):
    """Temporary mode must not start after three incomplete state reads."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    setpoint_attr = thermostat.AttributeDefs.occupied_heating_setpoint
    system_mode_attr = thermostat.AttributeDefs.system_mode
    thermostat._update_attribute(setpoint_attr.id, None)
    thermostat._update_attribute(system_mode_attr.id, None)
    thermostat.read_attributes = mock.AsyncMock(
        return_value=({setpoint_attr.name: 2100}, {system_mode_attr.name: 1})
    )
    cluster._update_attribute(
        trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
        trv_zbt.SonoffTemporaryModeEditor.Boost,
    )
    cluster._update_attribute(
        trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 60
    )
    parent_write = mock.AsyncMock(return_value=({}, {}))

    with (
        mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()),
        mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write),
        pytest.raises(ValueError, match="pre-temporary thermostat state"),
    ):
        await cluster.temporary_mode_apply()

    assert thermostat.read_attributes.await_count == 3
    parent_write.assert_not_awaited()


async def test_trv_zbt_temporary_mode_retries_pre_state_before_applying(
    zigpy_device_from_v2_quirk,
):
    """Temporary mode starts when the third pre-state read is complete."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    setpoint_attr = thermostat.AttributeDefs.occupied_heating_setpoint
    system_mode_attr = thermostat.AttributeDefs.system_mode
    thermostat._update_attribute(setpoint_attr.id, None)
    thermostat._update_attribute(system_mode_attr.id, None)
    thermostat.read_attributes = mock.AsyncMock(
        side_effect=[
            ({setpoint_attr.name: 2100}, {system_mode_attr.name: 1}),
            ({setpoint_attr.name: 2100}, {system_mode_attr.name: 1}),
            ({setpoint_attr.name: 2100, system_mode_attr.name: 4}, {}),
        ]
    )
    cluster._update_attribute(
        trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
        trv_zbt.SonoffTemporaryModeEditor.Boost,
    )
    cluster._update_attribute(
        trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 60
    )
    parent_write = mock.AsyncMock(return_value=({}, {}))

    with (
        mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()),
        mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write),
    ):
        await cluster.temporary_mode_apply()

    assert thermostat.read_attributes.await_count == 3
    assert cluster._sonoff_trvzbt_pre_temporary_state == {
        "occupied_heating_setpoint": 2100,
        "system_mode": 4,
    }
    assert parent_write.await_count == 2


async def test_trv_zbt_editor_mode_waits_for_device_confirmation(
    zigpy_device_from_v2_quirk,
):
    """A stale device state does not overwrite the pending editor selection."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    editor_mode = cluster.AttributeDefs.temporary_mode_editor_mode
    await cluster.write_attributes(
        {editor_mode.name: trv_zbt.SonoffTemporaryModeEditor.Boost}
    )
    cluster._sonoff_trvzbt_pre_temporary_state = {
        "occupied_heating_setpoint": 2100,
        "system_mode": 4,
    }

    with (
        mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()),
        mock.patch.object(
            trv_zbt.CustomCluster,
            "write_attributes",
            mock.AsyncMock(return_value=({}, {})),
        ),
    ):
        await cluster.temporary_mode_apply()

    assert cluster._sonoff_trvzbt_pending_editor_mode == (
        trv_zbt.SonoffTemporaryModeEditor.Boost
    )

    cluster._update_attribute(
        cluster.AttributeDefs.temporary_mode.id, trv_zbt.SonoffTemporaryMode.None_
    )

    assert (
        cluster._attr_cache[editor_mode.id] == trv_zbt.SonoffTemporaryModeEditor.Boost
    )

    cluster._update_attribute(
        cluster.AttributeDefs.temporary_mode.id, trv_zbt.SonoffTemporaryMode.Boost
    )

    assert cluster._sonoff_trvzbt_pending_editor_mode is None


async def test_trv_zbt_thermostat_setpoint_and_boost_protection(
    zigpy_device_from_v2_quirk,
):
    """Thermostat writes are blocked during Boost and restore a cached setpoint."""

    private_cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    setpoint_attr = thermostat.AttributeDefs.occupied_heating_setpoint
    parent_write = mock.AsyncMock(return_value=({}, {}))
    with mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write):
        assert not thermostat._is_boost_mode_active()
        private_cluster._update_attribute(
            private_cluster.AttributeDefs.temporary_mode.id,
            trv_zbt.SonoffTemporaryMode.Boost,
        )
        assert thermostat._is_boost_mode_active()
        with pytest.raises(ValueError, match="Boost"):
            await thermostat.write_attributes({setpoint_attr.name: 2000})

        private_cluster._update_attribute(
            private_cluster.AttributeDefs.temporary_mode.id,
            trv_zbt.SonoffTemporaryMode.Timer,
        )
        thermostat.read_attributes = mock.AsyncMock(
            return_value=({setpoint_attr.id: 2050}, {})
        )
        thermostat._attr_cache[setpoint_attr.id] = None
        assert await thermostat.sonoff_trvzbt_send_setpoint_signal() == 2050
        assert thermostat._attr_cache[setpoint_attr.id] == 2050
        await thermostat.write_attributes({setpoint_attr.name: 2100})


async def test_trv_zbt_temporary_mode_and_attribute_error_paths(
    zigpy_device_from_v2_quirk,
):
    """Invalid editor values reject unsafe writes without forwarding malformed data."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    with mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()):
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR, 99
        )
        with pytest.raises(ValueError, match="None, Boost or Timer"):
            await cluster.temporary_mode_apply()

        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            trv_zbt.SonoffTemporaryModeEditor.Boost,
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, -60
        )
        with pytest.raises(ValueError, match="must not be negative"):
            await cluster.temporary_mode_apply()

        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 181 * 60
        )
        cluster._sonoff_trvzbt_pre_temporary_state = {
            "occupied_heating_setpoint": 2000,
            "system_mode": 4,
        }
        parent_write = mock.AsyncMock(return_value=({}, {}))
        with mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write):
            await cluster.temporary_mode_apply()
        assert (
            cluster._attr_cache[
                trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR
            ]
            == 180 * 60
        )

    parent_read = mock.AsyncMock(return_value=({}, {"unknown": 1}))
    with mock.patch.object(trv_zbt.CustomCluster, "read_attributes", parent_read):
        _success, failure = await cluster.read_attributes(["unknown"])
    assert failure == {"unknown": 1}


async def test_trv_zbt_write_duration_limits(zigpy_device_from_v2_quirk):
    """Direct temporary-mode writes enforce the limits reported by the device."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    with pytest.raises(ValueError, match="0-180"):
        await cluster.write_attributes(
            {
                cluster.AttributeDefs.temporary_mode.name: trv_zbt.SonoffTemporaryMode.Boost,
                cluster.AttributeDefs.temporary_mode_duration.name: 181 * 60,
            }
        )

    with pytest.raises(ValueError, match="0-1440"):
        await cluster.write_attributes(
            {
                cluster.AttributeDefs.temporary_mode.name: trv_zbt.SonoffTemporaryMode.Timer,
                cluster.AttributeDefs.temporary_mode_duration.name: 1441 * 60,
            }
        )


def test_trv_zbt_protocol_error_guards():
    """Malformed protocol values are ignored or rejected predictably."""

    assert trv_zbt.SonoffHvacMessageNotification(b"\x01").serialize() == b"\x01"
    assert trv_zbt.convert_sonoff_trvzbt_fault_code(0x0A020081) == (
        "Temperature sensor issue, Unknown"
    )
    assert trv_zbt.convert_sonoff_trvzbt_open_window_detected(object()) is None
    assert (
        trv_zbt.parse_sonoff_trvzbt_schedule_group(
            b"\x01\x00\x00\x02\x02\x01\xa1\x05\x40\x06\x00\x00\x40\x06"
        )["schedule"]
        == "00:00/16"
    )
    with pytest.raises(ValueError, match="uint16"):
        trv_zbt._sonoff_trvzbt_uint16(-1, "value")
    with pytest.raises(ValueError, match="int16"):
        trv_zbt._sonoff_trvzbt_int16(32768, "value")


async def test_trv_zbt_schedule_editor_edge_cases(zigpy_device_from_v2_quirk):
    """Schedule editor normalizes invalid local values and rejects bad payloads."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    day_attr = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_DAY_ATTR
    first_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[1]
    second_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[2]
    first_temperature = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[1]

    cluster._update_attribute(day_attr, "invalid")
    assert (
        trv_zbt._sonoff_trvzbt_get_attr(cluster, day_attr)
        in trv_zbt.SONOFF_TRVZBT_SCHEDULE_DAY_LOOKUP
    )

    cluster._update_attribute(
        first_time, trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_NULL_TIME
    )
    with pytest.raises(ValueError, match="slot 1"):
        trv_zbt._sonoff_trvzbt_validate_schedule_times(cluster)
    with pytest.raises(ValueError, match="slot 1"):
        trv_zbt._sonoff_trvzbt_build_editor_payload(cluster)

    cluster._update_attribute(first_time, 0)
    cluster._update_attribute(
        second_time, trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_NULL_TIME
    )
    trv_zbt._sonoff_trvzbt_validate_schedule_times(cluster)
    cluster._update_attribute(second_time, 1440)
    with pytest.raises(ValueError, match="below"):
        trv_zbt._sonoff_trvzbt_build_editor_payload(cluster)

    cluster._update_attribute(second_time, 120)
    cluster._update_attribute(first_temperature, 400)
    with pytest.raises(ValueError, match="5.0-30.0"):
        trv_zbt._sonoff_trvzbt_build_editor_payload(cluster)


async def test_trv_zbt_schedule_editor_ignores_unselected_or_empty_data(
    zigpy_device_from_v2_quirk,
):
    """Schedule responses only populate the selected editor group and day."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    day = trv_zbt._sonoff_trvzbt_get_attr(
        cluster, trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_DAY_ATTR
    )
    empty = {"editor_transitions": []}
    trv_zbt._sonoff_trvzbt_update_editor_from_schedule(cluster, empty)

    ignored = {
        "editor_transitions": [(0, 1600)],
        "active_num": 1,
        "day_of_week": day,
    }
    trv_zbt._sonoff_trvzbt_update_editor_from_schedule(cluster, ignored)

    selected = {
        "editor_transitions": [(0, 1600), (0, 1700)],
        "active_num": 0,
        "day_of_week": day,
    }
    trv_zbt._sonoff_trvzbt_update_editor_from_schedule(cluster, selected)
    assert (
        cluster._attr_cache[trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR]
        == 2
    )
    assert trv_zbt._sonoff_trvzbt_load_cached_schedule(cluster) is None


async def test_trv_zbt_temporary_mode_zero_duration_and_local_failures(
    zigpy_device_from_v2_quirk,
):
    """Zero-duration Boost and unavailable thermostat paths stay deterministic."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    parent_write = mock.AsyncMock(return_value=({}, {}))
    with (
        mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()),
        mock.patch.object(trv_zbt.CustomCluster, "write_attributes", parent_write),
    ):
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            trv_zbt.SonoffTemporaryModeEditor.Boost,
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 0
        )
        cluster._sonoff_trvzbt_pre_temporary_state = {
            "occupied_heating_setpoint": 2000,
            "system_mode": 4,
        }
        await cluster.temporary_mode_apply()

        exit_mode = mock.AsyncMock()
        with mock.patch.object(cluster, "temporary_mode_exit", exit_mode):
            cluster._update_attribute(
                trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
                trv_zbt.SonoffTemporaryModeEditor.None_,
            )
            await cluster.temporary_mode_apply()
        exit_mode.assert_awaited_once()

    cluster.endpoint.in_clusters.pop(thermostat.cluster_id)
    with pytest.raises(ValueError, match="thermostat cluster"):
        await cluster.temporary_mode_exit()
    with pytest.raises(ValueError, match="thermostat cluster"):
        await cluster.write_attributes(
            {cluster.AttributeDefs.local_temperature_offset.name: 1}
        )


async def test_trv_zbt_invalid_direct_writes_and_private_fallbacks(
    zigpy_device_from_v2_quirk,
):
    """Direct writes validate duration values and unknown private data is ignored."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    mode = cluster.AttributeDefs.temporary_mode.name
    duration = cluster.AttributeDefs.temporary_mode_duration.name
    with pytest.raises(ValueError, match="must not be negative"):
        await cluster.write_attributes(
            {mode: trv_zbt.SonoffTemporaryMode.Boost, duration: -1}
        )
    with pytest.raises(ValueError, match="whole number"):
        await cluster.write_attributes(
            {mode: trv_zbt.SonoffTemporaryMode.Timer, duration: 1}
        )

    header = foundation.ZCLHeader()
    with (
        mock.patch.object(cluster, "_sonoff_trvzbt_schedule_temporary_mode_read"),
        mock.patch.object(cluster, "_sonoff_trvzbt_schedule_device_work_mode_read"),
    ):
        header.command_id = 0x13
        assert cluster.handle_cluster_request(header, [b"\x01"]) is None


async def test_trv_zbt_editor_and_read_guard_paths(zigpy_device_from_v2_quirk):
    """Invalid editor inputs are normalized and missing clusters do not crash reads."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    day_name = cluster.AttributeDefs.schedule_editor_day.name
    day_attr = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_DAY_ATTR
    first_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[1]
    second_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[2]

    cluster._update_attribute(day_attr, 99)
    assert (
        trv_zbt._sonoff_trvzbt_get_attr(cluster, day_attr)
        in trv_zbt.SONOFF_TRVZBT_SCHEDULE_DAY_LOOKUP
    )
    cluster._update_attribute(first_time, 0)
    cluster._update_attribute(second_time, 1440)
    with pytest.raises(ValueError, match="below 24:00"):
        trv_zbt._sonoff_trvzbt_validate_schedule_times(cluster)

    cluster._sonoff_trvzbt_schedule_cache = {}
    assert trv_zbt._sonoff_trvzbt_load_cached_schedule(cluster) is None
    replaced = type(
        "Entity",
        (),
        {"unique_id_suffix": "local_temperature_calibration", "cluster_id": None},
    )()
    assert trv_zbt._sonoff_trvzbt_is_replaced_default_entity(replaced)
    assert not trv_zbt._sonoff_trvzbt_is_replaced_default_entity(object())

    await cluster.write_attributes({day_name: "invalid"})
    await cluster.write_attributes({day_attr: "invalid"})
    await cluster.write_attributes(
        {cluster.AttributeDefs.temporary_mode_editor_duration.name: 120}
    )

    cluster.endpoint.in_clusters.pop(thermostat.cluster_id)
    success, failure = await cluster.read_attributes(
        [cluster.AttributeDefs.local_temperature_offset.name]
    )
    assert not failure
    assert cluster.AttributeDefs.local_temperature_offset.name in success


async def test_trv_zbt_delayed_reads_and_temporary_state_guards(
    zigpy_device_from_v2_quirk,
):
    """Retry readers and temporary-state helpers handle unavailable data safely."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    completed_task = mock.Mock()
    completed_task.done.return_value = False
    cluster._sonoff_trvzbt_temporary_mode_read_task = completed_task
    cluster._sonoff_trvzbt_device_work_mode_read_task = completed_task
    cluster._sonoff_trvzbt_schedule_temporary_mode_read()
    cluster._sonoff_trvzbt_schedule_device_work_mode_read()

    with mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()):
        cluster.read_attributes = mock.AsyncMock(return_value=({}, {}))
        await cluster._sonoff_trvzbt_read_temporary_mode_later(delay=0)
        await cluster._sonoff_trvzbt_read_device_work_mode_later(delay=0)

        cluster._update_attribute(
            cluster.AttributeDefs.temporary_mode.id,
            trv_zbt.SonoffTemporaryMode.Boost,
        )
        await cluster._sonoff_trvzbt_capture_pre_temporary_state()
        cluster._update_attribute(cluster.AttributeDefs.temporary_mode.id, "invalid")

        cluster.endpoint.in_clusters.pop(thermostat.cluster_id)
        await cluster._sonoff_trvzbt_capture_pre_temporary_state()


async def test_trv_zbt_temporary_timer_and_exit_failure_paths(
    zigpy_device_from_v2_quirk,
):
    """Temporary mode preserves state when the optional thermostat restore fails."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    with mock.patch.object(trv_zbt.asyncio, "sleep", mock.AsyncMock()):
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_MODE_ATTR,
            trv_zbt.SonoffTemporaryModeEditor.Timer,
        )
        cluster._update_attribute(
            trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_EDITOR_DURATION_ATTR, 1441 * 60
        )
        with pytest.raises(ValueError, match="0-1440"):
            await cluster.temporary_mode_apply()

        cluster._sonoff_trvzbt_pre_temporary_state = {
            "occupied_heating_setpoint": 2000,
            "system_mode": 4,
        }
        thermostat.sonoff_trvzbt_send_setpoint_signal = mock.AsyncMock(
            return_value=2000
        )
        thermostat.write_attributes = mock.AsyncMock(
            side_effect=RuntimeError("offline")
        )
        with (
            mock.patch.object(cluster, "_sonoff_trvzbt_schedule_temporary_mode_read"),
            mock.patch.object(cluster, "_sonoff_trvzbt_schedule_device_work_mode_read"),
        ):
            await cluster.temporary_mode_exit()
    assert cluster._sonoff_trvzbt_pre_temporary_state is not None


async def test_trv_zbt_private_command_falls_back_for_unknown_commands(
    zigpy_device_from_v2_quirk,
):
    """Unknown private commands retain the parent cluster behavior."""

    cluster, _thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    header = foundation.ZCLHeader()
    header.command_id = 0x7F
    with mock.patch.object(
        trv_zbt.CustomCluster, "handle_cluster_request", return_value="parent"
    ):
        assert cluster.handle_cluster_request(header, []) == "parent"


async def test_trv_zbt_remaining_schedule_and_attribute_guards(
    zigpy_device_from_v2_quirk,
):
    """Remaining schedule and local-attribute guards preserve valid editor data."""

    cluster, thermostat = _trv_zbt_device(zigpy_device_from_v2_quirk)
    first_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[1]
    second_time = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[2]
    day_attr = trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_DAY_ATTR

    cluster._update_attribute(first_time, 0)
    cluster._update_attribute(
        second_time, trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_NULL_TIME
    )
    trv_zbt._sonoff_trvzbt_build_editor_payload(cluster)
    cluster._update_attribute(second_time, 0)
    with pytest.raises(ValueError, match="strictly increasing"):
        trv_zbt._sonoff_trvzbt_build_editor_payload(cluster)

    cluster._update_attribute(
        second_time, trv_zbt.SONOFF_TRVZBT_SCHEDULE_EDITOR_NULL_TIME
    )
    cluster._update_attribute(first_time, 30)
    with pytest.raises(ValueError, match="first schedule period"):
        trv_zbt._sonoff_trvzbt_build_editor_payload(cluster)

    cluster.endpoint.in_clusters.pop(trv_zbt.SONOFF_TRVZBT_PRIVATE_CLUSTER_ID)
    assert not thermostat._is_boost_mode_active()
    private_cluster = mock.Mock()
    private_cluster._attr_cache = {
        trv_zbt.SONOFF_TRVZBT_TEMPORARY_MODE_ATTR: "not-a-mode"
    }
    cluster.endpoint.in_clusters[trv_zbt.SONOFF_TRVZBT_PRIVATE_CLUSTER_ID] = (
        private_cluster
    )
    assert not thermostat._is_boost_mode_active()

    cluster._attr_cache[day_attr] = "invalid"
    success, failure = await cluster.read_attributes(
        [cluster.AttributeDefs.schedule_editor_day.name]
    )
    assert not failure
    assert success[cluster.AttributeDefs.schedule_editor_day.name] in (
        trv_zbt.SONOFF_TRVZBT_SCHEDULE_DAY_LOOKUP
    )

    cluster._attr_cache[day_attr] = 99
    success, failure = await cluster.read_attributes(
        [cluster.AttributeDefs.schedule_editor_day.name]
    )
    assert not failure
    assert success[cluster.AttributeDefs.schedule_editor_day.name] in (
        trv_zbt.SONOFF_TRVZBT_SCHEDULE_DAY_LOOKUP
    )

    await cluster.write_attributes({cluster.AttributeDefs.schedule_editor_day.name: 99})
    await cluster.write_attributes({day_attr: 99})
    original_second_time = cluster._attr_cache[second_time]
    with pytest.raises(ValueError, match="at least"):
        await cluster.write_attributes(
            {cluster.AttributeDefs.schedule_period_2_time.name: 0}
        )
    assert cluster._attr_cache[second_time] == original_second_time
