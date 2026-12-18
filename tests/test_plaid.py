"""Tests for PLAID SYSTEMS quirks."""

import pytest
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import PowerConfiguration

import zhaquirks
from zhaquirks.plaid import PLAID_SYSTEMS
from zhaquirks.plaid.soil import PowerConfigurationClusterMains

zhaquirks.setup()


@pytest.mark.parametrize(
    "mains_voltage, battery_voltage, bpr",
    (
        (3100, 31, 200),  # over the max
        (2990, 30, 200),  # max, a fresh CR123A
        (2900, 29, 160),
        (2700, 27, 80),
        (2500, 25, 0),  # min
        (2400, 24, 0),  # below min
    ),
)
def test_soil_sensor_battery(
    zigpy_device_from_v2_quirk, mains_voltage, battery_voltage, bpr
):
    """Test that the battery percentage follows the CR123A's 2.5-3.0 V range."""

    device = zigpy_device_from_v2_quirk(
        PLAID_SYSTEMS,
        "PS-SPRZMS-SLP3",
        cluster_ids={1: {PowerConfiguration.cluster_id: ClusterType.Server}},
    )
    power_cluster = device.endpoints[1].power
    assert isinstance(power_cluster, PowerConfigurationClusterMains)

    # The sensor reports its battery voltage in mV as mains_voltage
    power_cluster.update_attribute(
        PowerConfiguration.AttributeDefs.mains_voltage.id, mains_voltage
    )
    assert power_cluster["battery_voltage"] == battery_voltage
    assert power_cluster["battery_percentage_remaining"] == bpr
