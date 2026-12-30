"""Tuya TS0001 water/gas valve controllers.

These single relay modules drive a motorised water or gas valve, but their
endpoint reports the On/Off Light device type, so ZHA exposes the valve as a
light. This v2 quirk matches them by manufacturer and takes precedence over the
v1 ``ts000x`` switch quirks. It reports the endpoint as an On/Off Output, so ZHA
creates a switch, and carries the same Tuya plug features and spell.
"""

from zha.quirks import TUYA_PLUG_ONOFF
from zigpy.profiles import zha

from zhaquirks.tuya import (
    TuyaZBE000Cluster,
    TuyaZBExternalSwitchTypeCluster,
    TuyaZBOnOffAttributeCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder

(
    TuyaQuirkBuilder("_TZ3000_cmcjbqup", "TS0001")
    .applies_to("_TZ3000_o4cjetlm", "TS0001")
    .applies_to("_TZ3000_iedbgyxt", "TS0001")
    .applies_to("_TZ3000_h3noz0a5", "TS0001")
    .applies_to("_TYZB01_4tlksk8a", "TS0001")
    .applies_to("_TZ3000_5ucujjts", "TS0001")
    .applies_to("_TZ3000_h8ngtlxy", "TS0001")
    .applies_to("_TZ3000_w0ypwa1f", "TS0001")
    .applies_to("_TZ3000_wpueorev", "TS0001")
    # The valve endpoint reports the On/Off Light device type.
    .replaces_endpoint(1, device_type=zha.DeviceType.ON_OFF_OUTPUT)
    .replaces(TuyaZBOnOffAttributeCluster)
    .replaces(TuyaZBE000Cluster)
    .replaces(TuyaZBExternalSwitchTypeCluster)
    .exposes_feature(TUYA_PLUG_ONOFF)
    .tuya_enchantment()
    .add_to_registry()
)
