"""Tests for Heiman custom quirks."""

from unittest.mock import MagicMock

import pytest
from zha.application.platforms.binary_sensor import IASZone
from zha.application.platforms.binary_sensor.device_class import BinarySensorDeviceClass
from zha.zigbee.device import ZigbeeDevice
from zigpy.profiles import zha
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import DeviceTemperature
from zigpy.zcl.clusters.security import IasZone

import zhaquirks.heiman.hs1rm_e

zhaquirks.setup()

CURRENT_TEMP_ID = DeviceTemperature.AttributeDefs.current_temperature.id
MIN_TEMP_ID = DeviceTemperature.AttributeDefs.min_temp_experienced.id


def test_heiman_hs1rm_e_temperature_scaling(zigpy_device_from_v2_quirk):
    """Test that the Heiman HS1RM-E scales raw device temperatures by 100."""
    device = zigpy_device_from_v2_quirk("HEIMAN", "RelayModule-EF-3.0")
    device_temp_cluster = device.endpoints[1].device_temperature

    # current_temperature is scaled *100 to centidegrees for ZHA's /100 divisor
    device_temp_cluster.update_attribute(CURRENT_TEMP_ID, 25)
    assert device_temp_cluster.get(CURRENT_TEMP_ID) == 2500

    # other attributes pass through unchanged
    device_temp_cluster.update_attribute(MIN_TEMP_ID, 25)
    assert device_temp_cluster.get(MIN_TEMP_ID) == 25

    # a None current_temperature must not raise (no multiplication)
    device_temp_cluster.update_attribute(CURRENT_TEMP_ID, None)
    assert device_temp_cluster.get(CURRENT_TEMP_ID) is None


@pytest.mark.parametrize(
    ("model", "device_class"),
    [
        ("HS1CA-E PLUS", BinarySensorDeviceClass.CO),
        ("HS1CA-E-PLUS", BinarySensorDeviceClass.CO),
        ("HM-722ESY-E-PLUS", BinarySensorDeviceClass.CO),
        ("HS1SA-E-PLUS", BinarySensorDeviceClass.SMOKE),
    ],
)
def test_heiman_alarm_device_class(zigpy_device_from_v2_quirk, model, device_class):
    """Test that the CO alarms, which enroll as fire sensors, are CO alarms in ZHA."""
    device = zigpy_device_from_v2_quirk(
        "HEIMAN", model, cluster_ids={1: {IasZone.cluster_id: ClusterType.Server}}
    )

    device.endpoints[1].profile_id = zha.PROFILE_ID

    # The CO alarms and the smoke alarm all report the zone type of a fire sensor
    device.endpoints[1].ias_zone.update_attribute(
        IasZone.AttributeDefs.zone_type.id, IasZone.ZoneType.Fire_Sensor
    )

    gateway = MagicMock()
    gateway.config.config.device_overrides = {}
    zha_device = ZigbeeDevice.new(device, gateway)

    (alarm,) = (
        entity
        for entity in zha_device.discover_entities()
        if isinstance(entity, IASZone)
    )
    assert alarm.device_class == device_class
