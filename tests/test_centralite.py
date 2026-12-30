"""Tests for CentraLite quirks."""

from unittest import mock

import pytest
from zigpy.zcl import foundation
from zigpy.zcl.clusters.security import IasAce

import zhaquirks
from zhaquirks.const import MOTION_EVENT

zhaquirks.setup()

CENTRALITE = "CentraLite"


@pytest.mark.asyncio
async def test_centralite_3400g_motion_trigger(zigpy_device_from_v2_quirk):
    """Test that GetPanelStatus command triggers motion event."""
    device = zigpy_device_from_v2_quirk(CENTRALITE, "3400-G")

    # Get the IAS ACE cluster
    ias_ace = device.endpoints[1].out_clusters[IasAce.cluster_id]

    # Mock the motion_bus listener_event to verify it gets called
    with mock.patch.object(device.motion_bus, "listener_event") as mock_listener:
        # Create GetPanelStatus command header
        hdr = foundation.ZCLHeader.cluster(
            tsn=1,
            command_id=IasAce.ServerCommandDefs.get_panel_status.id,
        )

        # Trigger the command
        ias_ace.handle_cluster_request(hdr, [])

        # Verify motion event was triggered on the bus
        mock_listener.assert_called_once_with(MOTION_EVENT)


@pytest.mark.asyncio
async def test_centralite_3400g_motion_turns_on_ias_zone(zigpy_device_from_v2_quirk):
    """Test that GetPanelStatus turns on the endpoint 1 IAS Zone."""
    device = zigpy_device_from_v2_quirk(CENTRALITE, "3400-G")
    ias_ace = device.endpoints[1].out_clusters[IasAce.cluster_id]
    ias_zone = device.endpoints[1].ias_zone

    listener = mock.Mock()
    ias_zone.add_listener(listener)

    hdr = foundation.ZCLHeader.cluster(
        tsn=1,
        command_id=IasAce.ServerCommandDefs.get_panel_status.id,
    )
    ias_ace.handle_cluster_request(hdr, [])

    listener.cluster_command.assert_called_once()
    assert listener.cluster_command.call_args.args[2] == [1, 0, 0, 0]  # alarm on
