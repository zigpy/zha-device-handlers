"""Tests for Tuya Thermostat."""

from types import SimpleNamespace

import pytest
from zha.application.platforms import BaseEntity
from zigpy.zcl import Cluster, foundation
from zigpy.zcl.clusters.hvac import Thermostat

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.tuya import TUYA_MCU_COMMAND, TUYA_MCU_VERSION_RSP, TuyaDPType
from zhaquirks.tuya.mcu import TuyaAttributesCluster, TuyaMCUCluster
from zhaquirks.tuya.ts0601_zxkwaztm import (
    TuyaThermostatScheduleSensor,
    WorkingDayV03,
    _schedule_to_dp,
)

zhaquirks.setup()

ZCL_TUYA_VERSION_RSP = b"\x09\x06\x11\x01\x6d\x82"
ZCL_TUYA_SET_TIME = b"\x09\x12\x24\x0d\x00"


@pytest.mark.parametrize(
    "manuf,msg,attr,value",
    [
        (
            "_TZE204_p3lqqy2r",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE204_p3lqqy2r",
            b"\t\x16\x02\x00\t\x18\x02\x00\x04\x00\x00\x00\x18",
            Thermostat.AttributeDefs.local_temperature,
            2400,
        ),  # Current temp 24, dp 24
        (
            "_TZE204_p3lqqy2r",
            b"\t\x15\x02\x00\x08\x10\x02\x00\x04\x00\x00\x00\x19",
            Thermostat.AttributeDefs.occupied_heating_setpoint,
            2500,
        ),  # Setpoint to 25, dp 16
        (
            "_TZE204_p3lqqy2r",
            b"\t\x1c\x02\x00\x0fh\x01\x00\x01\x01",
            Thermostat.AttributeDefs.running_state,
            Thermostat.RunningState.Heat_State_On,
        ),  # Running state, dp 104
        (
            "_TZE204_p3lqqy2r",
            b"\t\x1d\x02\x00\x10k\x02\x00\x04\x00\x00\x00\x1b",
            Thermostat.AttributeDefs.max_heat_setpoint_limit,
            2700,
        ),  # Max heat set point, dp 107
        (
            "_TZE204_lzriup1j",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_aaeaifez",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_aaeaifez",
            b"\t\x15\x02\x00\x08\x02\x02\x00\x04\x00\x00\x00\xd2",
            Thermostat.AttributeDefs.occupied_heating_setpoint,
            2100,
        ),  # Setpoint to 21, dp 2
        (
            "_TZE284_aaeaifez",
            b"\t\x16\x02\x00\x09\x03\x02\x00\x04\x00\x00\x00\xf9",
            Thermostat.AttributeDefs.local_temperature,
            2490,
        ),  # Current temp 24.9, dp 3
        (
            "_TZE200_viy9ihs7",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE204_xnbkhhdr",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_xnbkhhdr",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE204_cvub6xbb",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
        (
            "_TZE284_cvub6xbb",
            b"\t\x13\x02\x00\x06\x01\x01\x00\x01\x01",
            Thermostat.AttributeDefs.system_mode,
            Thermostat.SystemMode.Heat,
        ),  # Set to heat, dp 1
    ],
)
async def test_handle_get_data(zigpy_device_from_v2_quirk, manuf, msg, attr, value):
    """Test handle_get_data for multiple attributes."""

    quirked = zigpy_device_from_v2_quirk(manuf, "TS0601")
    ep = quirked.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    assert ep.thermostat is not None
    assert isinstance(ep.thermostat, Thermostat)

    thermostat_listener = ClusterListener(ep.thermostat)

    hdr, data = ep.tuya_manufacturer.deserialize(msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert len(thermostat_listener.attribute_updates) == 1
    assert thermostat_listener.attribute_updates[0][0] == attr.id
    assert thermostat_listener.attribute_updates[0][1] == value

    assert ep.thermostat.get(attr.id) == value


async def test_tuya_no_mcu_version(zigpy_device_from_v2_quirk):
    """Test lack of TUYA_MCU_VERSION_RSP messages."""

    tuya_device = zigpy_device_from_v2_quirk("_TZE284_xnbkhhdr", "TS0601")

    tuya_cluster = tuya_device.endpoints[1].tuya_manufacturer
    cluster_listener = ClusterListener(tuya_cluster)

    assert len(cluster_listener.attribute_updates) == 0

    # simulate a TUYA_MCU_VERSION_RSP message
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VERSION_RSP)
    assert hdr.command_id == TUYA_MCU_VERSION_RSP

    tuya_cluster.handle_message(hdr, args)
    assert len(cluster_listener.attribute_updates) == 0


@pytest.mark.parametrize(
    "manuf,msg,dp_id,value",
    [
        (
            "_TZE204_p3lqqy2r",
            b"\t\x1d\x02\x00\x10\x1c\x02\x00\x04\xff\xff\xff\xf7",
            28,
            -9,
        ),  # Local temp calibration to -2, dp 28
        (
            "_TZE204_lzriup1j",
            b"\t\x1d\x02\x00\x10\x13\x02\x00\x04\xff\xff\xff\x9d",
            19,
            -99,
        ),  # Local temp calibration to -9.9, dp 19
        (
            "_TZE204_cvub6xbb",
            b"\t\x1d\x02\x00\x10\x13\x02\x00\x04\xff\xff\xff\x9d",
            19,
            -99,
        ),  # Local temp calibration to -9.9, dp 19
        (
            "_TZE284_cvub6xbb",
            b"\t\x1d\x02\x00\x10\x13\x02\x00\x04\xff\xff\xff\x9d",
            19,
            -99,
        ),  # Local temp calibration to -9.9, dp 19
    ],
)
async def test_handle_get_data_tmcu(
    zigpy_device_from_v2_quirk, manuf, msg, dp_id, value
):
    """Test handle_get_data for multiple attributes."""

    attr_id = (0xEF << 8) | dp_id

    quirked = zigpy_device_from_v2_quirk(manuf, "TS0601")
    ep = quirked.endpoints[1]

    assert ep.tuya_manufacturer is not None
    assert isinstance(ep.tuya_manufacturer, TuyaMCUCluster)

    tmcu_listener = ClusterListener(ep.tuya_manufacturer)

    hdr, data = ep.tuya_manufacturer.deserialize(msg)
    status = ep.tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert len(tmcu_listener.attribute_updates) == 1
    assert tmcu_listener.attribute_updates[0][0] == attr_id
    assert tmcu_listener.attribute_updates[0][1] == value

    assert ep.tuya_manufacturer.get(attr_id) == value


async def test_zxkwaztm_schedule_dp_round_trip(zigpy_device_from_v2_quirk, monkeypatch):
    """Test decoding and atomically writing the packed schedule payload."""
    schedule = bytes.fromhex(
        "063700af093700eb0c3700eb113700af133700af163700af0a0000f0150000b4"
    )
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    ep = quirked.endpoints[1]
    tuya_cluster = ep.tuya_manufacturer
    thermostat = ep.thermostat

    assert tuya_cluster is not None
    assert thermostat is not None
    hdr, data = tuya_cluster.deserialize(
        b"\x09\x01\x02\x00\x02\x43\x00\x00\x20" + schedule
    )
    assert hdr.command_id == 2
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    assert thermostat.get("schedule_payload") == schedule.hex()

    sensor = TuyaThermostatScheduleSensor.__new__(TuyaThermostatScheduleSensor)
    BaseEntity.__init__(sensor, unique_id=f"{quirked.ieee}-1-schedule")
    sensor._device = SimpleNamespace(ieee=quirked.ieee, available=True)
    sensor._child_device = None
    sensor._cluster = thermostat
    sensor._endpoint = SimpleNamespace(id=1, zigpy_endpoint=ep)
    sensor._attribute_name = "schedule_payload"
    sensor._attr_fallback_name = "Schedule"
    sensor._attr_translation_key = "schedule"
    sensor._attr_entity_category = "diagnostic"
    sensor._attr_primary = False
    tuya_cluster.update_attribute("working_day", WorkingDayV03.Five_Two)

    sensor_state = sensor.state
    assert sensor_state.native_value == "Configured"
    assert sensor_state.extra_state_attributes == {
        "workday_schedule": [
            {"hour": 6, "minute": 55, "temperature": 17.5},
            {"hour": 9, "minute": 55, "temperature": 23.5},
            {"hour": 12, "minute": 55, "temperature": 23.5},
            {"hour": 17, "minute": 55, "temperature": 17.5},
            {"hour": 19, "minute": 55, "temperature": 17.5},
            {"hour": 22, "minute": 55, "temperature": 17.5},
        ],
        "weekend_schedule": [
            {"hour": 10, "minute": 0, "temperature": 24.0},
            {"hour": 21, "minute": 0, "temperature": 18.0},
        ],
        "working_day": "five-two",
    }

    short_schedule = bytes.fromhex("063700af093700")
    hdr, data = tuya_cluster.deserialize(
        b"\x09\x02\x02\x00\x02\x43\x00\x00\x07" + short_schedule
    )
    assert hdr.command_id == 2
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS
    assert thermostat.get("schedule_payload") == short_schedule.hex()

    sensor_state = sensor.state
    assert sensor_state.native_value == "Invalid schedule"
    assert sensor_state.extra_state_attributes == {
        "schedule_payload": short_schedule.hex(),
        "schedule_error": "Expected 32-byte schedule, received 7",
        "working_day": "five-two",
    }

    emitted = []
    monkeypatch.setattr(
        quirked.command_bus,
        "listener_event",
        lambda signal, data: emitted.append((signal, data)),
    )
    await thermostat.write_attributes({"schedule_payload": schedule.hex()})

    assert len(emitted) == 1
    signal, cluster_data = emitted[0]
    assert signal == TUYA_MCU_COMMAND
    assert cluster_data.attr_value == schedule.hex()

    result = tuya_cluster.from_cluster_data(cluster_data)
    assert len(result) == 1
    assert len(result[0].datapoints) == 1
    datapoint = result[0].datapoints[0]
    assert datapoint.dp == 67
    assert datapoint.data.dp_type == TuyaDPType.RAW
    assert bytes(datapoint.data.raw) == schedule

    with pytest.raises(ValueError, match="Expected 32-byte schedule"):
        await thermostat.write_attributes({"schedule_payload": schedule[:-1].hex()})


async def test_zxkwaztm_set_weekly_schedule_command(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Translate standard weekly schedule commands into atomic DP 67 writes."""
    schedule = bytes.fromhex(
        "063700af093700eb0c3700eb113700af133700af163700af0a0000f0150000b4"
    )
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    ep = quirked.endpoints[1]
    tuya_cluster = ep.tuya_manufacturer
    thermostat = ep.thermostat

    assert tuya_cluster is not None
    assert thermostat is not None
    _, data = tuya_cluster.deserialize(
        b"\x09\x01\x02\x00\x02\x43\x00\x00\x20" + schedule
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    emitted = []
    monkeypatch.setattr(
        quirked.command_bus,
        "listener_event",
        lambda signal, data: emitted.append((signal, data)),
    )

    response = await thermostat.set_weekly_schedule(
        num_transitions_for_sequence=5,
        day_of_week_for_sequence=0x3E,
        mode_for_sequence=1,
        values=[
            "540",
            "2000",
            "600",
            "1700",
            "660",
            "2000",
            "1020",
            "1700",
            "1439",
            "1700",
        ],
    )

    expected_workday = (
        bytes.fromhex("090000c80a0000aa0b0000c8110000aa173b00aa") + schedule[20:]
    )
    assert response.command_id == Thermostat.ServerCommandDefs.set_weekly_schedule.id
    assert response.status == foundation.Status.SUCCESS
    assert len(emitted) == 1
    signal, cluster_data = emitted.pop()
    assert signal == TUYA_MCU_COMMAND
    assert cluster_data.attr_value == expected_workday.hex()

    response = await thermostat.set_weekly_schedule(
        num_transitions_for_sequence=2,
        day_of_week_for_sequence=0x41,
        mode_for_sequence=1,
        values=[480, 1700, 1320, 1700],
    )

    expected_schedule = expected_workday[:24] + bytes.fromhex("080000aa160000aa")
    assert response.status == foundation.Status.SUCCESS
    assert len(emitted) == 1
    signal, cluster_data = emitted.pop()
    assert signal == TUYA_MCU_COMMAND
    assert cluster_data.attr_value == expected_schedule.hex()

    response = await thermostat.set_weekly_schedule(
        num_transitions_for_sequence=2,
        day_of_week_for_sequence=0x01,
        mode_for_sequence=1,
        values=[480, 1700, 1320, 1700],
    )
    assert response.status == foundation.Status.INVALID_FIELD
    assert emitted == []


async def test_zxkwaztm_set_weekly_schedule_command_failures(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Return local ZCL status for invalid or unavailable schedule data."""
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    thermostat = quirked.endpoints[1].thermostat
    valid = {
        "num_transitions_for_sequence": 1,
        "day_of_week_for_sequence": 0x3E,
        "mode_for_sequence": 1,
        "values": [540, 2000],
    }

    response = await thermostat.set_weekly_schedule()
    assert response.status == foundation.Status.INVALID_FIELD
    response = await thermostat.set_weekly_schedule(1, 2, 3, 4, 5)
    assert response.status == foundation.Status.INVALID_FIELD
    thermostat.update_attribute("schedule_payload", bytes([6, 0, 0, 200] * 8).hex())

    response = await thermostat.set_weekly_schedule(
        **(valid | {"day_of_week_for_sequence": 0x01})
    )
    assert response.status == foundation.Status.INVALID_FIELD

    response = await thermostat.set_weekly_schedule(
        **(valid | {"mode_for_sequence": 2})
    )
    assert response.status == foundation.Status.INVALID_FIELD

    response = await thermostat.set_weekly_schedule(**(valid | {"values": [540]}))
    assert response.status == foundation.Status.INVALID_FIELD

    response = await thermostat.set_weekly_schedule(
        **(valid | {"values": [True, 2000]})
    )
    assert response.status == foundation.Status.INVALID_FIELD

    response = await thermostat.set_weekly_schedule(
        **(valid | {"values": [1440, 2000]})
    )
    assert response.status == foundation.Status.INVALID_FIELD

    response = await thermostat.set_weekly_schedule(**(valid | {"values": [540, 2001]}))
    assert response.status == foundation.Status.INVALID_FIELD

    thermostat.update_attribute("schedule_payload", None)
    response = await thermostat.set_weekly_schedule(**valid)
    assert response.status == foundation.Status.FAILURE

    schedule = bytearray([6, 0, 0, 200] * 8)
    schedule[20] = 24
    thermostat.update_attribute("schedule_payload", schedule.hex())
    response = await thermostat.set_weekly_schedule(
        **(valid | {"num_transitions_for_sequence": 5, "values": [540, 2000] * 5})
    )
    assert response.status == foundation.Status.INVALID_FIELD

    thermostat.update_attribute("schedule_payload", bytes(7).hex())
    response = await thermostat.set_weekly_schedule(**valid)
    assert response.status == foundation.Status.INVALID_FIELD

    thermostat.update_attribute("schedule_payload", bytes([6, 0, 0, 200] * 8).hex())

    async def no_write_result(*args, **kwargs):
        return []

    monkeypatch.setattr(thermostat, "write_attributes", no_write_result)
    response = await thermostat.set_weekly_schedule(**valid)
    assert response.status == foundation.Status.FAILURE


async def test_zxkwaztm_schedule_write_attribute_validation(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Pass through ordinary writes and reject mixed schedule writes."""
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    thermostat = quirked.endpoints[1].thermostat
    expected = [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    async def write_attributes(self, attributes, **kwargs):
        return expected

    monkeypatch.setattr(TuyaAttributesCluster, "write_attributes", write_attributes)
    assert (
        await thermostat.write_attributes({"occupied_heating_setpoint": 2000})
        == expected
    )

    with pytest.raises(ValueError, match="schedule_payload must be written by itself"):
        await thermostat.write_attributes(
            {"schedule_payload": bytes([6, 0, 0, 200] * 8).hex(), "other": 1}
        )


async def test_zxkwaztm_schedule_command_passes_through(
    zigpy_device_from_v2_quirk, monkeypatch
):
    """Delegate non-schedule commands to zigpy's standard implementation."""
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    thermostat = quirked.endpoints[1].thermostat

    async def command(self, command_id, *args, **kwargs):
        return command_id

    monkeypatch.setattr(Cluster, "command", command)
    assert await thermostat.command(0) == 0


def test_zxkwaztm_schedule_sensor_state_without_payload(
    zigpy_device_from_v2_quirk,
):
    """Report no schedule state or attributes before DP 67 is received."""
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    ep = quirked.endpoints[1]
    sensor = TuyaThermostatScheduleSensor.__new__(TuyaThermostatScheduleSensor)
    BaseEntity.__init__(sensor, unique_id=f"{quirked.ieee}-1-schedule")
    sensor._device = SimpleNamespace(ieee=quirked.ieee, available=True)
    sensor._child_device = None
    sensor._cluster = ep.thermostat
    sensor._endpoint = SimpleNamespace(id=1, zigpy_endpoint=ep)
    sensor._attribute_name = "schedule_payload"
    sensor._attr_fallback_name = "Schedule"
    sensor._attr_translation_key = "schedule"
    sensor._attr_entity_category = "diagnostic"
    sensor._attr_primary = False

    assert sensor.native_value is None
    assert sensor.extra_state_attributes == {}


def test_zxkwaztm_schedule_sensor_listeners(zigpy_device_from_v2_quirk, monkeypatch):
    """Register Tuya change listeners and emit state only for working-day changes."""
    quirked = zigpy_device_from_v2_quirk("_TZE204_zxkwaztm", "TS0601")
    ep = quirked.endpoints[1]
    sensor = TuyaThermostatScheduleSensor.__new__(TuyaThermostatScheduleSensor)
    BaseEntity.__init__(sensor, unique_id=f"{quirked.ieee}-1-schedule")
    sensor._device = SimpleNamespace(ieee=quirked.ieee, available=True)
    sensor._child_device = None
    sensor._cluster = ep.thermostat
    sensor._endpoint = SimpleNamespace(id=1, zigpy_endpoint=ep)
    sensor._attribute_name = "schedule_payload"
    sensor._attr_fallback_name = "Schedule"
    sensor._attr_translation_key = "schedule"
    sensor._attr_entity_category = "diagnostic"
    sensor._attr_primary = False
    sensor.on_add()
    assert len(sensor._on_remove_callbacks) == 8

    updates = []
    monkeypatch.setattr(
        sensor, "maybe_emit_state_changed_event", lambda: updates.append(True)
    )
    sensor._handle_working_day_updated(SimpleNamespace(attribute_name="working_day"))
    sensor._handle_working_day_updated(SimpleNamespace(attribute_name="other"))
    assert updates == [True]

    sensor_without_tuya = TuyaThermostatScheduleSensor.__new__(
        TuyaThermostatScheduleSensor
    )
    BaseEntity.__init__(
        sensor_without_tuya, unique_id=f"{quirked.ieee}-1-schedule-no-tuya"
    )
    sensor_without_tuya._cluster = ep.thermostat
    sensor_without_tuya._endpoint = SimpleNamespace(
        id=1, zigpy_endpoint=SimpleNamespace()
    )
    sensor_without_tuya.on_add()
    assert len(sensor_without_tuya._on_remove_callbacks) == 4


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("hour", 24, "Schedule hour must be 0-23"),
        ("minute", 60, "Schedule minute must be 0-59"),
        ("temperature", 501, "Schedule temperature must be 0-500"),
    ],
)
def test_zxkwaztm_schedule_dp_rejects_invalid_slot_values(field, value, error):
    """Reject invalid slot values in a full packed schedule."""
    schedule = bytearray([6, 0, 0, 200] * 8)
    if field == "hour":
        schedule[0] = value
    elif field == "minute":
        schedule[1] = value
    else:
        schedule[2:4] = value.to_bytes(2, "big")

    with pytest.raises(ValueError, match=error):
        _schedule_to_dp(schedule.hex())
