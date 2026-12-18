"""Tests for OSRAM quirks."""

import pytest
from zigpy.zcl.clusters.general import PowerConfiguration

import zhaquirks
import zhaquirks.osram.lightifyx4

zhaquirks.setup()


@pytest.mark.parametrize(
    "quirk",
    (zhaquirks.osram.lightifyx4.LightifyX4, zhaquirks.osram.lightifyx4.LightifySwitch),
)
@pytest.mark.parametrize(
    "voltage, bpr",
    (
        (31, 200),  # over the max
        (30, 200),  # max
        (29, 160),
        (27, 80),
        (25, 0),  # min
        (24, 0),  # below min
    ),
)
async def test_lightify_switch_battery(zigpy_device_from_quirk, quirk, voltage, bpr):
    """Test that the battery percentage is derived from the battery voltage."""

    device = zigpy_device_from_quirk(quirk)
    power_cluster = device.endpoints[1].power
    power_cluster.update_attribute(
        PowerConfiguration.AttributeDefs.battery_voltage.id, voltage
    )
    assert power_cluster["battery_percentage_remaining"] == bpr
