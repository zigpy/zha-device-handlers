"""Quirks for Heiman devices."""

import zigpy.types as t
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.clusters import CustomCluster

HEIMAN = "Heiman"


class SmokeSirenEnum(t.enum8):
    """Smoke siren type."""

    Stop = 0
    Smoke_siren = 1
    CO_siren = 2


class ChamberContaminationEnum(t.enum8):
    """Chamber contamination level."""

    Normal = 0
    Light_contamination = 1
    Medium_contamination = 2
    Critical_contamination = 3


class SmokeLevelUnitEnum(t.enum8):
    """Smoke level unit."""

    dbm = 0
    pct_ft_obs = 1


class HeimanCluster(CustomCluster):
    """Heiman custom cluster."""

    cluster_id = 0xFC90

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        siren_for_automation = ZCLAttributeDef(
            id=0x0012,
            type=SmokeSirenEnum,
            manufacturer_code=0x120B,
        )
        rebooted_count = ZCLAttributeDef(
            id=0x0019,
            type=t.uint16_t,
            manufacturer_code=0x120B,
        )
        rejoined_count = ZCLAttributeDef(
            id=0x001A,
            type=t.uint16_t,
            manufacturer_code=0x120B,
        )
        reported_packages = ZCLAttributeDef(
            id=0x001B,
            type=t.uint16_t,
            manufacturer_code=0x120B,
        )


class HeimanAlarmCluster(HeimanCluster):
    """Heiman custom cluster of interconnectable smoke and CO alarms."""

    class AttributeDefs(HeimanCluster.AttributeDefs):
        """Attribute definitions."""

        sensor_self_check_state = ZCLAttributeDef(
            id=0x0001,
            type=t.enum8,
            manufacturer_code=0x120B,
        )
        sensor_fault_state = ZCLAttributeDef(
            id=0x0002,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )
        remote_mute = ZCLAttributeDef(
            id=0x0008,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )
        sensor_mute_state = ZCLAttributeDef(
            id=0x0009,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )
        interconnectable = ZCLAttributeDef(
            id=0x1007,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )
        remote_test = ZCLAttributeDef(
            id=0x1009,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )


class HeimanSmokeCluster(HeimanAlarmCluster):
    """Heiman custom cluster of alarms with a smoke sensor."""

    class AttributeDefs(HeimanAlarmCluster.AttributeDefs):
        """Attribute definitions."""

        smoke_level = ZCLAttributeDef(
            id=0x0016,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )
        chamber_contamination = ZCLAttributeDef(
            id=0x0017,
            type=ChamberContaminationEnum,
            manufacturer_code=0x120B,
        )
        smoke_unit = ZCLAttributeDef(
            id=0x0018,
            type=SmokeLevelUnitEnum,
            manufacturer_code=0x120B,
        )
        heartbeat_indicator = ZCLAttributeDef(
            id=0x1004,
            type=t.uint8_t,
            manufacturer_code=0x120B,
        )


class HeimanCOIasZone(CustomCluster, IasZone):
    """IAS Zone cluster of a CO alarm that enrolls as a fire sensor."""

    # Only needed for older firmware (seen with 0x00000020 on the HS1CA-E-PLUS and
    # 0x00000010 on the HM-722ESY-E-PLUS): it reports zone type Fire Sensor (0x0028), so
    # ZHA would show a CO alarm as smoke. Newer firmware is said to report the right type.
    _CONSTANT_ATTRIBUTES = {
        IasZone.AttributeDefs.zone_type.id: IasZone.ZoneType.Carbon_Monoxide_Sensor,
    }
