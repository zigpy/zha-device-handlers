"""Digi XBee Series 2 module."""

from zigpy.profiles import zha

from zhaquirks.xbee import is_xbee_device, xbee_quirk

is_xbee2 = is_xbee_device(zha.DeviceType.ON_OFF_SWITCH)

builder = xbee_quirk(is_xbee2, model="XBee2")
builder.add_to_registry()
