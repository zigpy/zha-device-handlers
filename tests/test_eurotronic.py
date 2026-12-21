"""Tests for Eurotronic quirks."""

import pytest
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.hvac import Thermostat

import zhaquirks
from zhaquirks.eurotronic import ThermostatCluster
from zhaquirks.eurotronic.spzb0001 import SPZB0001

zhaquirks.setup()


@pytest.mark.parametrize(
    "raw, expected",
    [(0, 0), (1, 1), (122, 48), (136, 53), (143, 56), (255, 100)],
)
async def test_spirit_pi_heating_demand_is_scaled_to_percent(
    zigpy_device_from_quirk, raw, expected
):
    """The Spirit reports its heating demand as 0-255, ZHA expects 0-100 %."""
    device = zigpy_device_from_quirk(SPZB0001)
    cluster = device.endpoints[1].in_clusters[Thermostat.cluster_id]
    assert isinstance(cluster, ThermostatCluster)

    hdr = foundation.ZCLHeader.general(
        tsn=0x10,
        command_id=foundation.GeneralCommand.Report_Attributes,
        direction=foundation.Direction.Server_to_Client,
    )
    payload = foundation.GENERAL_COMMANDS[
        foundation.GeneralCommand.Report_Attributes
    ].schema(
        attribute_reports=[
            foundation.Attribute(
                attrid=Thermostat.AttributeDefs.pi_heating_demand.id,
                value=foundation.TypeValue(type=0x20, value=t.uint8_t(raw)),
            )
        ]
    )
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=Thermostat.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(hdr.serialize() + payload.serialize()),
        )
    )

    assert cluster.get(Thermostat.AttributeDefs.pi_heating_demand.name) == expected
