"""Tests for Texas Instruments quirks."""

from unittest import mock

from zigpy.zcl import foundation
from zigpy.zdo.types import NodeDescriptor

import zhaquirks
from zhaquirks.texasinstruments.router import TiRouter

zhaquirks.setup()


async def test_ti_router_transmit_power_not_manufacturer_specific(
    zigpy_device_from_quirk,
):
    """Test the router's transmit power is read and written as a plain attribute.

    The Z-Stack router firmware adds 0x1337 to its Basic cluster as an ordinary
    attribute, and Z-Stack answers every manufacturer-specific global command
    with UNSUP_MANU_GENERAL_COMMAND.
    """
    device = zigpy_device_from_quirk(TiRouter)
    # The router firmware reports manufacturer code 0x0000 in its node descriptor
    device.node_desc = NodeDescriptor(manufacturer_code=0x0000)
    basic = device.endpoints[8].basic

    with mock.patch.object(basic.endpoint, "request", mock.AsyncMock()) as request_mock:
        request_mock.return_value = (foundation.Status.SUCCESS, "done")
        await basic.write_attributes({"transmit_power": 9})
        await basic.read_attributes(["transmit_power"], allow_cache=False)

    assert len(request_mock.mock_calls) == 2
    for call in request_mock.mock_calls:
        hdr, _ = foundation.ZCLHeader.deserialize(call.kwargs["data"])
        assert not hdr.frame_control.is_manufacturer_specific
        assert hdr.manufacturer is None

    write_hdr, write_data = foundation.ZCLHeader.deserialize(
        request_mock.mock_calls[0].kwargs["data"]
    )
    assert write_hdr.command_id == foundation.GeneralCommand.Write_Attributes
    # attribute 0x1337, type int8, value 9
    assert write_data == b"\x37\x13\x28\x09"
