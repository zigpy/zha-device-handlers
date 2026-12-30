"""Aqara H1 double rocker switch quirks. Also see opple_switch.py for similar double rocker switches."""

from zhaquirks.const import ENDPOINTS, MODELS_INFO
from zhaquirks.xiaomi import LUMI
from zhaquirks.xiaomi.aqara.opple_switch import (
    XiaomiOpple2ButtonSwitch1,
    XiaomiOpple2ButtonSwitch3,
    XiaomiOpple2ButtonSwitch4,
    XiaomiOpple2ButtonSwitchBase,
)


class AqaraH1DoubleRockerSwitchWithNeutral1(XiaomiOpple2ButtonSwitchBase):
    """Aqara H1 Double Rocker Switch (with neutral). Based on signature 1."""

    signature = {
        MODELS_INFO: [(LUMI, "lumi.switch.n2aeu1")],
        ENDPOINTS: XiaomiOpple2ButtonSwitch1.signature[ENDPOINTS],
    }


class AqaraH1DoubleRockerSwitchWithNeutral3(XiaomiOpple2ButtonSwitchBase):
    """Aqara H1 Double Rocker Switch (with neutral). Based on signature 3."""

    signature = {
        MODELS_INFO: [(LUMI, "lumi.switch.n2aeu1")],
        ENDPOINTS: XiaomiOpple2ButtonSwitch3.signature[ENDPOINTS],
    }


class AqaraH1DoubleRockerSwitchWithNeutral4(XiaomiOpple2ButtonSwitchBase):
    """Aqara H1 Double Rocker Switch (with neutral). Based on signature 4."""

    signature = {
        MODELS_INFO: [(LUMI, "lumi.switch.n2aeu1")],
        ENDPOINTS: XiaomiOpple2ButtonSwitch4.signature[ENDPOINTS],
    }
