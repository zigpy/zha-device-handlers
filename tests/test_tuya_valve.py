"""Tests for Tuya quirks."""

from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest
import time_machine
from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import foundation

from tests.common import ClusterListener, wait_for_zigpy_tasks
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.builder import BinarySensorDeviceClass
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


@pytest.mark.parametrize(
    "frame,active",
    [
        (b"\x09\x56\x02\x00\x21\x6c\x01\x00\x01\x01", True),
        (b"\x09\x56\x02\x00\x21\x6c\x01\x00\x01\x00", False),
    ],
)
async def test_parkside_frost_lock_inverted(zigpy_device_from_v2_quirk, frame, active):
    """DP 108 is True while the frost guard is active; LOCK entity shows inverse."""
    quirked = zigpy_device_from_v2_quirk("_TZE200_htnnfasr", "TS0601")
    tuya_cluster = quirked.endpoints[1].tuya_manufacturer

    hdr, data = tuya_cluster.deserialize(frame)
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    # The attribute keeps the device's own value.
    assert tuya_cluster.get("frost_lock") == active

    entry = DEVICE_REGISTRY.match_entry(quirked)
    (entity,) = (
        metadata
        for metadata in entry.zha_device_factory.quirk_definition.entity_metadata
        if getattr(metadata, "attribute_name", None) == "frost_lock"
    )
    # On means unlocked for the LOCK device class.
    assert entity.device_class is BinarySensorDeviceClass.LOCK
    assert entity.attribute_converter(tuya_cluster.get("frost_lock")) is not active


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
    assert zhaquirks.tuya.tuya_valve.giex_string_to_iso("--:--:--") is None

    with time_machine.travel("2024-10-02 12:10:23 +0100"):
        assert zhaquirks.tuya.tuya_valve.giex_string_to_dt(
            "20:12:01"
        ) == datetime.fromisoformat("2024-10-02T20:12:01+04:00")


async def test_giex_02_timestamp_sensors():
    """Test the Giex GX02 start/end time sensors return timezone-aware datetimes."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "tze200-7ytb3h8u-ts0601-0x00000048.json", DEVICE_REGISTRY
        )
        tuya_cluster = device.device.endpoints[1].tuya_manufacturer
        start_time = tuya_cluster.AttributeDefs.irrigation_start_time
        entity = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{device.ieee}-1-irrigation_start_time"
        )

        # A device report is cached as an ISO 8601 string, which persists unchanged
        with time_machine.travel("2024-10-02 12:10:23 +0100", tick=False):
            hdr, data = tuya_cluster.deserialize(
                b"\x09\x5d\x02\x00\x4c\x65\x03\x00\x0821:40:15"
            )
            assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

        assert tuya_cluster.get(start_time.name) == "2024-10-02T21:40:15+04:00"
        assert entity.native_value == datetime(
            2024, 10, 2, 21, 40, 15, tzinfo=timezone(timedelta(hours=4))
        )

        # Values persisted by earlier quirk versions are restored as strings or ints
        tuya_cluster._attr_cache.set_value(
            start_time, "2026-08-26 21:40:15.955856+04:00"
        )
        assert entity.native_value == datetime(
            2026, 8, 26, 21, 40, 15, 955856, tzinfo=timezone(timedelta(hours=4))
        )

        # Neither a pre-#4047 ZCL epoch timestamp nor a bare device time string
        for value in (781134015, "05:36:38"):
            tuya_cluster._attr_cache.set_value(start_time, value)
            assert entity.native_value is None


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
