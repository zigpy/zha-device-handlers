"""Tests for the Aqara LED Strip T1."""

from zigpy.zcl.clusters.general import DeviceTemperature

import zhaquirks
from zhaquirks.xiaomi import AQARA
from zhaquirks.xiaomi.aqara.led_strip_t1 import LedStripT1Diagnostics

zhaquirks.setup()


def test_heartbeat(zigpy_device_from_v2_quirk) -> None:
    """Test device temperature and power outage count from the heartbeat."""
    device = zigpy_device_from_v2_quirk(AQARA, "lumi.light.acn132")
    ep = device.endpoints[1]
    cluster = ep.opple_cluster

    # 41 °C and 8 power-ups
    cluster.handle_message(
        *cluster.deserialize(bytes.fromhex("1c5f11010a f70041 07 032829 05210800"))
    )

    assert (
        ep.device_temperature.get(
            DeviceTemperature.AttributeDefs.current_temperature.id
        )
        == 4100
    )
    assert (
        ep.aqara_led_strip_diagnostics.get(
            LedStripT1Diagnostics.AttributeDefs.power_outage_count.id
        )
        == 7
    )
