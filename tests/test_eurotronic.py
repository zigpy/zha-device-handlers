"""Tests for Eurotronic quirks."""

import pytest
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.hvac import Thermostat

import zhaquirks
from zhaquirks.eurotronic import ThermostatCluster
from zhaquirks.eurotronic.spzb0001 import SPZB0001
from zhaquirks.legacy import signature_matches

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


@pytest.mark.parametrize(
    "in_clusters, out_clusters, matches",
    [
        # Spirit
        (
            [0x0000, 0x0001, 0x0003, 0x0201, 0x0019, 0x000A],
            [0x0000, 0x0001, 0x0003, 0x0004, 0x0201, 0x0019, 0x000A],
            True,
        ),
        # Comet, which also identifies as SPZB0001 but reports 0-100 %
        ([0x0000, 0x0001, 0x0003, 0x000A, 0x0201], [0x0019], False),
    ],
)
def test_spzb0001_signature_excludes_comet(
    zigpy_device_mock, in_clusters, out_clusters, matches
):
    """Only the Spirit gets its heating demand scaled, not the Comet."""
    device = zigpy_device_mock()
    device.manufacturer = "Eurotronic"
    device.model = "SPZB0001"
    endpoint = device.add_endpoint(1)
    endpoint.profile_id = 260
    endpoint.device_type = 0x0301
    for cluster_id in in_clusters:
        endpoint.add_input_cluster(cluster_id)
    for cluster_id in out_clusters:
        endpoint.add_output_cluster(cluster_id)

    assert signature_matches(SPZB0001.signature)(device) is matches
