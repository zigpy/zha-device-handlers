"""Quirk for LUMI lumi.sensor_smoke.acn03 smoke sensor."""

from typing import Any, Final

from zigpy import types
from zigpy.profiles import zha
from zigpy.zcl.clusters.general import Basic, Identify, Ota, PowerConfiguration
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.foundation import ZCLAttributeDef
from zigpy.zdo.types import NodeDescriptor

from zhaquirks import LocalDataCluster
from zhaquirks.const import (
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MODELS_INFO,
    NODE_DESCRIPTOR,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
    ZONE_STATUS,
)
from zhaquirks.legacy import CustomDevice
from zhaquirks.xiaomi import LUMI, XiaomiAqaraE1Cluster, XiaomiPowerConfiguration

BUZZER_MANUAL_MUTE = 0x0126
SELF_TEST = 0x0127
SMOKE = 0x013A
SMOKE_DENSITY = 0x013B
HEARTBEAT_INDICATOR = 0x013C
BUZZER_MANUAL_ALARM = 0x013D
BUZZER = 0x013E
LINKAGE_ALARM = 0x014B
LINKAGE_ALARM_STATE = 0x014C
SMOKE_DENSITY_DBM = 0x1403  # fake attribute for smoke density in dB/m

SMOKE_DENSITY_DBM_MAP = {
    0: 0,
    1: 0.085,
    2: 0.088,
    3: 0.093,
    4: 0.095,
    5: 0.100,
    6: 0.105,
    7: 0.110,
    8: 0.115,
    9: 0.120,
    10: 0.125,
}


class OppleCluster(XiaomiAqaraE1Cluster):
    """Opple cluster."""

    class AttributeDefs(XiaomiAqaraE1Cluster.AttributeDefs):
        """Attribute definitions."""

        buzzer_manual_mute: Final = ZCLAttributeDef(
            id=BUZZER_MANUAL_MUTE, type=types.uint8_t, is_manufacturer_specific=True
        )
        self_test: Final = ZCLAttributeDef(
            id=SELF_TEST, type=types.Bool, is_manufacturer_specific=True
        )
        smoke: Final = ZCLAttributeDef(
            id=SMOKE, type=types.uint8_t, is_manufacturer_specific=True
        )
        smoke_density: Final = ZCLAttributeDef(
            id=SMOKE_DENSITY, type=types.uint8_t, is_manufacturer_specific=True
        )
        heartbeat_indicator: Final = ZCLAttributeDef(
            id=HEARTBEAT_INDICATOR, type=types.uint8_t, is_manufacturer_specific=True
        )
        buzzer_manual_alarm: Final = ZCLAttributeDef(
            id=BUZZER_MANUAL_ALARM, type=types.uint8_t, is_manufacturer_specific=True
        )
        buzzer: Final = ZCLAttributeDef(
            id=BUZZER, type=types.uint32_t, is_manufacturer_specific=True
        )
        linkage_alarm: Final = ZCLAttributeDef(
            id=LINKAGE_ALARM, type=types.uint8_t, is_manufacturer_specific=True
        )
        linkage_alarm_state: Final = ZCLAttributeDef(
            id=LINKAGE_ALARM_STATE, type=types.uint8_t, is_manufacturer_specific=True
        )
        smoke_density_dbm: Final = ZCLAttributeDef(
            id=SMOKE_DENSITY_DBM, type=types.Single, is_manufacturer_specific=True
        )

    def _update_attribute(self, attrid: int, value: Any) -> None:
        """Pass attribute update to another cluster if necessary."""
        super()._update_attribute(attrid, value)
        if attrid == SMOKE:
            self.endpoint.ias_zone.update_attribute(ZONE_STATUS, value)
        elif attrid == SMOKE_DENSITY:
            self.update_attribute(SMOKE_DENSITY_DBM, SMOKE_DENSITY_DBM_MAP[value])


class LocalIasZone(LocalDataCluster, IasZone):
    """Local IAS Zone cluster."""

    _CONSTANT_ATTRIBUTES = {
        IasZone.attributes_by_name["zone_type"].id: IasZone.ZoneType.Fire_Sensor
    }


class XiaomiSmokePowerConfiguration(XiaomiPowerConfiguration):
    """Xiaomi Smoke Power Configuration cluster."""

    MIN_VOLTS_MV = 2475
    MAX_VOLTS_MV = 3000


class LumiSensorSmokeAcn03(CustomDevice):
    """lumi.sensor_smoke.acn03 smoke sensor."""

    signature = {
        MODELS_INFO: [(LUMI, "lumi.sensor_smoke.acn03")],
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.IAS_ZONE,
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    PowerConfiguration.cluster_id,
                    Identify.cluster_id,
                    IasZone.cluster_id,
                ],
                OUTPUT_CLUSTERS: [
                    Ota.cluster_id,
                ],
            }
        },
    }

    replacement = {
        NODE_DESCRIPTOR: NodeDescriptor(
            0x02, 0x40, 0x80, 0x115F, 0x7F, 0x0064, 0x2C00, 0x0064, 0x00
        ),
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.IAS_ZONE,
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    XiaomiSmokePowerConfiguration,
                    Identify.cluster_id,
                    LocalIasZone,
                    OppleCluster,
                ],
                OUTPUT_CLUSTERS: [
                    Ota.cluster_id,
                ],
            }
        },
    }
