"""Quirks for Heiman devices."""

from zigpy.zcl.clusters.security import IasZone

from zhaquirks.clusters import CustomCluster

HEIMAN = "Heiman"


class HeimanCOIasZone(CustomCluster, IasZone):
    """IAS Zone cluster of a CO alarm that enrolls as a fire sensor."""

    # Only needed for older firmware (seen with 0x00000020 on the HS1CA-E-PLUS and
    # 0x00000010 on the HM-722ESY-E-PLUS): it reports zone type Fire Sensor (0x0028), so
    # ZHA would show a CO alarm as smoke. Newer firmware is said to report the right type.
    _CONSTANT_ATTRIBUTES = {
        IasZone.AttributeDefs.zone_type.id: IasZone.ZoneType.Carbon_Monoxide_Sensor,
    }
