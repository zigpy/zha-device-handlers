"""NODON module for custom device handlers."""

import zigpy.types as t


class NodOnSwitchType(t.enum8):
    """Type of the switch wired to the device."""

    Bistable = 0x00
    Monostable = 0x01
    AutoDetect = 0x02
