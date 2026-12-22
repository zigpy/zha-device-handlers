"""Quirks for Heiman devices."""

from zigpy.zcl.clusters.security import IasZone

from zhaquirks.clusters import CustomCluster

HEIMAN = "Heiman"


class HeimanCOIasZone(CustomCluster, IasZone):
    """IAS Zone cluster of a CO alarm that enrolls as a fire sensor."""

    # The CO alarms report zone type Fire Sensor (0x0028), so ZHA would show a CO
    # alarm as smoke
    _CONSTANT_ATTRIBUTES = {
        IasZone.AttributeDefs.zone_type.id: IasZone.ZoneType.Carbon_Monoxide_Sensor,
    }
