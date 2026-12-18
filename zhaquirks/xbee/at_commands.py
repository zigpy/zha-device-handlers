"""AT commands of XBee modules, from the XBee 3 and S2C Zigbee user guides."""

from __future__ import annotations

from dataclasses import dataclass

import zigpy.types as t

from zhaquirks.xbee.types import ATString, IOSample, NetworkReset, PinMode


@dataclass(frozen=True, kw_only=True)
class ATCommandDef:
    """An AT command."""

    name: str
    # The ID of the ZCL command that the quirk used for the AT command before
    compat_zcl_command_id: int


@dataclass(frozen=True, kw_only=True)
class ATSettingDef[T](ATCommandDef):
    """A setting: reading it returns a `T`, writing it takes a `T` and returns nothing."""

    type: type[T]
    writable: bool = True


@dataclass(frozen=True, kw_only=True)
class ATActionDef[P, R](ATCommandDef):
    """An action: it takes an optional `P` and returns an `R`, if it has a response."""

    parameter: type[P] | None = None
    response: type[R] | None = None


class ATCommands:
    """The AT commands the quirk exposes, in the order of their legacy command IDs."""

    # Addressing
    DH = ATSettingDef(name="DH", compat_zcl_command_id=1, type=t.uint32_t_be)
    DL = ATSettingDef(name="DL", compat_zcl_command_id=2, type=t.uint32_t_be)
    MY = ATSettingDef(
        name="MY", compat_zcl_command_id=3, type=t.uint16_t_be, writable=False
    )
    MP = ATSettingDef(
        name="MP", compat_zcl_command_id=4, type=t.uint16_t_be, writable=False
    )
    NC = ATSettingDef(
        name="NC", compat_zcl_command_id=5, type=t.uint8_t, writable=False
    )
    SH = ATSettingDef(
        name="SH", compat_zcl_command_id=6, type=t.uint32_t_be, writable=False
    )
    SL = ATSettingDef(
        name="SL", compat_zcl_command_id=7, type=t.uint32_t_be, writable=False
    )
    NI = ATSettingDef(name="NI", compat_zcl_command_id=8, type=ATString)
    TO = ATSettingDef(name="TO", compat_zcl_command_id=9, type=t.uint8_t)
    NP = ATSettingDef(
        name="NP", compat_zcl_command_id=10, type=t.uint16_t_be, writable=False
    )
    DD = ATSettingDef(name="DD", compat_zcl_command_id=11, type=t.uint32_t_be)
    CR = ATSettingDef(name="CR", compat_zcl_command_id=12, type=t.uint8_t)

    # Networking
    CH = ATSettingDef(
        name="CH", compat_zcl_command_id=13, type=t.uint8_t, writable=False
    )
    # Not in the Zigbee user guides
    DA = ATActionDef(name="DA", compat_zcl_command_id=14)
    OP = ATSettingDef(
        name="OP", compat_zcl_command_id=15, type=t.uint64_t_be, writable=False
    )
    NH = ATSettingDef(name="NH", compat_zcl_command_id=16, type=t.uint8_t)
    BH = ATSettingDef(name="BH", compat_zcl_command_id=17, type=t.uint8_t)
    OI = ATSettingDef(
        name="OI", compat_zcl_command_id=18, type=t.uint16_t_be, writable=False
    )
    NT = ATSettingDef(name="NT", compat_zcl_command_id=19, type=t.uint8_t)
    NO = ATSettingDef(name="NO", compat_zcl_command_id=20, type=t.uint8_t)
    SC = ATSettingDef(name="SC", compat_zcl_command_id=21, type=t.uint16_t_be)
    SD = ATSettingDef(name="SD", compat_zcl_command_id=22, type=t.uint8_t)
    NJ = ATSettingDef(name="NJ", compat_zcl_command_id=23, type=t.uint8_t)
    JV = ATSettingDef(name="JV", compat_zcl_command_id=24, type=t.Bool)
    NW = ATSettingDef(name="NW", compat_zcl_command_id=25, type=t.uint16_t_be)
    JN = ATSettingDef(name="JN", compat_zcl_command_id=26, type=t.Bool)
    AR = ATSettingDef(name="AR", compat_zcl_command_id=27, type=t.uint8_t)
    DJ = ATSettingDef(name="DJ", compat_zcl_command_id=28, type=t.Bool)
    II = ATSettingDef(name="II", compat_zcl_command_id=29, type=t.uint16_t_be)

    # RF interfacing
    PL = ATSettingDef(name="PL", compat_zcl_command_id=30, type=t.uint8_t)
    # Only on S2C modules
    PM = ATSettingDef(name="PM", compat_zcl_command_id=31, type=t.Bool)
    DB = ATSettingDef(name="DB", compat_zcl_command_id=32, type=t.uint8_t)
    PP = ATSettingDef(
        name="PP", compat_zcl_command_id=33, type=t.uint8_t, writable=False
    )

    # Serial interfacing
    AP = ATSettingDef(name="AP", compat_zcl_command_id=34, type=t.uint8_t)
    AO = ATSettingDef(name="AO", compat_zcl_command_id=35, type=t.uint8_t)
    BD = ATSettingDef(name="BD", compat_zcl_command_id=36, type=t.uint8_t)
    NB = ATSettingDef(name="NB", compat_zcl_command_id=37, type=t.uint8_t)
    SB = ATSettingDef(name="SB", compat_zcl_command_id=38, type=t.uint8_t)
    RO = ATSettingDef(name="RO", compat_zcl_command_id=39, type=t.uint8_t)
    D6 = ATSettingDef(name="D6", compat_zcl_command_id=40, type=PinMode)
    D7 = ATSettingDef(name="D7", compat_zcl_command_id=41, type=PinMode)
    P3 = ATSettingDef(name="P3", compat_zcl_command_id=42, type=PinMode)
    P4 = ATSettingDef(name="P4", compat_zcl_command_id=43, type=PinMode)

    # I/O settings
    IR = ATSettingDef(name="IR", compat_zcl_command_id=44, type=t.uint16_t_be)
    IC = ATSettingDef(name="IC", compat_zcl_command_id=45, type=t.uint16_t_be)
    D0 = ATSettingDef(name="D0", compat_zcl_command_id=46, type=PinMode)
    D1 = ATSettingDef(name="D1", compat_zcl_command_id=47, type=PinMode)
    D2 = ATSettingDef(name="D2", compat_zcl_command_id=48, type=PinMode)
    D3 = ATSettingDef(name="D3", compat_zcl_command_id=49, type=PinMode)
    D4 = ATSettingDef(name="D4", compat_zcl_command_id=50, type=PinMode)
    D5 = ATSettingDef(name="D5", compat_zcl_command_id=51, type=PinMode)
    D8 = ATSettingDef(name="D8", compat_zcl_command_id=52, type=PinMode)
    D9 = ATSettingDef(name="D9", compat_zcl_command_id=53, type=PinMode)
    P0 = ATSettingDef(name="P0", compat_zcl_command_id=54, type=PinMode)
    P1 = ATSettingDef(name="P1", compat_zcl_command_id=55, type=PinMode)
    P2 = ATSettingDef(name="P2", compat_zcl_command_id=56, type=PinMode)
    P5 = ATSettingDef(name="P5", compat_zcl_command_id=57, type=PinMode)
    P6 = ATSettingDef(name="P6", compat_zcl_command_id=58, type=PinMode)
    P7 = ATSettingDef(name="P7", compat_zcl_command_id=59, type=PinMode)
    P8 = ATSettingDef(name="P8", compat_zcl_command_id=60, type=PinMode)
    P9 = ATSettingDef(name="P9", compat_zcl_command_id=61, type=PinMode)
    LT = ATSettingDef(name="LT", compat_zcl_command_id=62, type=t.uint8_t)
    PR = ATSettingDef(name="PR", compat_zcl_command_id=63, type=t.uint16_t_be)
    RP = ATSettingDef(name="RP", compat_zcl_command_id=64, type=t.uint8_t)
    PERCENT_V = ATSettingDef(
        name="%V", compat_zcl_command_id=65, type=t.uint16_t_be, writable=False
    )
    V_PLUS = ATSettingDef(name="V+", compat_zcl_command_id=66, type=t.uint16_t_be)
    TP = ATSettingDef(
        name="TP", compat_zcl_command_id=67, type=t.int16s_be, writable=False
    )
    M0 = ATSettingDef(name="M0", compat_zcl_command_id=68, type=t.uint16_t_be)
    M1 = ATSettingDef(name="M1", compat_zcl_command_id=69, type=t.uint16_t_be)

    # Diagnostics
    VR = ATSettingDef(
        name="VR", compat_zcl_command_id=70, type=t.uint16_t_be, writable=False
    )
    HV = ATSettingDef(
        name="HV", compat_zcl_command_id=71, type=t.uint16_t_be, writable=False
    )
    AI = ATSettingDef(
        name="AI", compat_zcl_command_id=72, type=t.uint8_t, writable=False
    )

    # Command mode options
    CT = ATSettingDef(name="CT", compat_zcl_command_id=73, type=t.uint16_t_be)
    CN = ATActionDef(name="CN", compat_zcl_command_id=74)
    GT = ATSettingDef(name="GT", compat_zcl_command_id=75, type=t.uint16_t_be)
    CC = ATSettingDef(name="CC", compat_zcl_command_id=76, type=t.uint8_t)

    # Sleep
    SM = ATSettingDef(name="SM", compat_zcl_command_id=77, type=t.uint8_t)
    SN = ATSettingDef(name="SN", compat_zcl_command_id=78, type=t.uint16_t_be)
    SP = ATSettingDef(name="SP", compat_zcl_command_id=79, type=t.uint16_t_be)
    ST = ATSettingDef(name="ST", compat_zcl_command_id=80, type=t.uint16_t_be)
    SO = ATSettingDef(name="SO", compat_zcl_command_id=81, type=t.uint8_t)
    WH = ATSettingDef(name="WH", compat_zcl_command_id=82, type=t.uint16_t_be)
    SI = ATActionDef(name="SI", compat_zcl_command_id=83)
    PO = ATSettingDef(name="PO", compat_zcl_command_id=84, type=t.uint16_t_be)

    # Execution
    AC = ATActionDef(name="AC", compat_zcl_command_id=85)
    WR = ATActionDef(name="WR", compat_zcl_command_id=86)
    RE = ATActionDef(name="RE", compat_zcl_command_id=87)
    FR = ATActionDef(name="FR", compat_zcl_command_id=88)
    NR = ATActionDef(name="NR", compat_zcl_command_id=89, parameter=NetworkReset)
    CB = ATActionDef(name="CB", compat_zcl_command_id=90, parameter=t.uint8_t)
    DN = ATActionDef(name="DN", compat_zcl_command_id=91, parameter=ATString)
    IS = ATActionDef(name="IS", compat_zcl_command_id=92, response=IOSample)
    # A module sends the results to its own serial port, a remote request gets no
    # response
    AS = ATActionDef(name="AS", compat_zcl_command_id=93)


AT_COMMANDS: tuple[ATCommandDef, ...] = tuple(
    value for value in vars(ATCommands).values() if isinstance(value, ATCommandDef)
)


# The types zigpy-xbee serializes the parameters of remote AT commands with, from
# `zigpy_xbee.api.AT_COMMANDS`. They serialize like the types of the AT command
# definitions, except for NC and TP, which are read-only, and NI and DA, whose
# parameters zigpy-xbee fails to serialize.
ZIGPY_XBEE_PARAMETER_TYPES: dict[str, type | None] = {
    "DH": t.uint32_t_be,
    "DL": t.uint32_t_be,
    "MY": t.uint16_t_be,
    "MP": t.uint16_t_be,
    "NC": t.uint32_t_be,
    "SH": t.uint32_t_be,
    "SL": t.uint32_t_be,
    "NI": None,  # The `zigpy.types` module in zigpy-xbee
    "TO": t.uint8_t,
    "NP": t.uint16_t_be,
    "DD": t.uint32_t_be,
    "CR": t.uint8_t,
    "CH": t.uint8_t,
    "DA": None,  # The `zigpy.types` module in zigpy-xbee
    "OP": t.uint64_t_be,
    "NH": t.uint8_t,
    "BH": t.uint8_t,
    "OI": t.uint16_t_be,
    "NT": t.uint8_t,
    "NO": t.uint8_t,
    "SC": t.uint16_t_be,
    "SD": t.uint8_t,
    "NJ": t.uint8_t,
    "JV": t.Bool,
    "NW": t.uint16_t_be,
    "JN": t.Bool,
    "AR": t.uint8_t,
    "DJ": t.Bool,
    "II": t.uint16_t_be,
    "PL": t.uint8_t,
    "PM": t.Bool,
    "DB": t.uint8_t,
    "PP": t.uint8_t,
    "AP": t.uint8_t,
    "AO": t.uint8_t,
    "BD": t.uint8_t,
    "NB": t.uint8_t,
    "SB": t.uint8_t,
    "RO": t.uint8_t,
    "D6": t.uint8_t,
    "D7": t.uint8_t,
    "P3": t.uint8_t,
    "P4": t.uint8_t,
    "IR": t.uint16_t_be,
    "IC": t.uint16_t_be,
    "D0": t.uint8_t,
    "D1": t.uint8_t,
    "D2": t.uint8_t,
    "D3": t.uint8_t,
    "D4": t.uint8_t,
    "D5": t.uint8_t,
    "D8": t.uint8_t,
    "D9": t.uint8_t,
    "P0": t.uint8_t,
    "P1": t.uint8_t,
    "P2": t.uint8_t,
    "P5": t.uint8_t,
    "P6": t.uint8_t,
    "P7": t.uint8_t,
    "P8": t.uint8_t,
    "P9": t.uint8_t,
    "LT": t.uint8_t,
    "PR": t.uint16_t_be,
    "RP": t.uint8_t,
    "%V": t.uint16_t_be,
    "V+": t.uint16_t_be,
    "TP": t.uint16_t_be,
    "M0": t.uint16_t_be,
    "M1": t.uint16_t_be,
    "VR": t.uint16_t_be,
    "HV": t.uint16_t_be,
    "AI": t.uint8_t,
    "CT": t.uint16_t_be,
    "CN": None,
    "GT": t.uint16_t_be,
    "CC": t.uint8_t,
    "SM": t.uint8_t,
    "SN": t.uint16_t_be,
    "SP": t.uint16_t_be,
    "ST": t.uint16_t_be,
    "SO": t.uint8_t,
    "WH": t.uint16_t_be,
    "SI": None,
    "PO": t.uint16_t_be,
    "AC": None,
    "WR": None,
    "RE": None,
    "FR": None,
    "NR": t.Bool,
    "CB": t.uint8_t,
    "DN": t.Bytes,
    "IS": None,
    "AS": None,
}
