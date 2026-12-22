"""Tests for the Aqara H1 EU wall switches without neutral."""

import pytest

import zhaquirks
from zhaquirks.xiaomi import LUMI
from zhaquirks.xiaomi.aqara.switch_h1_no_neutral import AqaraH1Diagnostics

zhaquirks.setup()


# The signatures the v1 quirks matched


@pytest.mark.parametrize("model", ["lumi.switch.l1aeu1", "lumi.switch.l2aeu1"])
def test_heartbeat(zigpy_device_from_v2_quirk, model: str) -> None:
    """Test the power outage count from the heartbeat."""
    device = zigpy_device_from_v2_quirk(LUMI, model)
    ep = device.endpoints[1]

    # 8 power-ups
    ep.opple_cluster.handle_message(
        *ep.opple_cluster.deserialize(bytes.fromhex("1c5f11010a f70041 04 05210800"))
    )

    assert (
        ep.aqara_h1_diagnostics.get(
            AqaraH1Diagnostics.AttributeDefs.power_outage_count.id
        )
        == 7
    )
