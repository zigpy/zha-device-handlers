"""Quirk for aqara lumi.motion.ac01."""

from __future__ import annotations

from typing import Any, Final

from zigpy import types
from zigpy.profiles import zha
from zigpy.zcl import AttributeReportedEvent, AttributeUpdatedEvent
from zigpy.zcl.clusters.general import Basic, DeviceTemperature, Identify, Ota
from zigpy.zcl.clusters.measurement import OccupancySensing
from zigpy.zcl.foundation import ZCLAttributeDef

from zhaquirks.const import (
    COMMAND,
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MODELS_INFO,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
    ZHA_SEND_EVENT,
)
from zhaquirks.legacy import CustomDevice
from zhaquirks.xiaomi import (
    PRESENCE_DETECTED,
    XIAOMI_AQARA_ATTRIBUTE_E1,
    XiaomiAqaraE1Cluster,
)

OCCUPANCY = 0x0000
PRESENCE = 0x0142
PRESENCE2 = 101
PRESENCE_EVENT = 0x0143
PRESENCE_EVENT2 = 102
MONITORING_MODE = 0x0144
MOTION_SENSITIVITY = 0x010C
APPROACH_DISTANCE = 0x0146
RESET_NO_PRESENCE_STATUS = 0x0157
SENSOR = "sensor"


class AqaraPresenceEvents(types.enum8):
    """Aqara presence events."""

    Enter = 0x00
    Leave = 0x01
    Enter_Left = 0x02
    Leave_Right = 0x03
    Enter_Right = 0x04
    Leave_Left = 0x05
    Approach = 0x06
    Away = 0x07
    Unknown = 0xFF


class OppleCluster(XiaomiAqaraE1Cluster):
    """Opple cluster."""

    class AttributeDefs(XiaomiAqaraE1Cluster.AttributeDefs):
        """Attribute definitions."""

        presence: Final = ZCLAttributeDef(
            id=PRESENCE, type=types.uint8_t, is_manufacturer_specific=True
        )
        monitoring_mode: Final = ZCLAttributeDef(
            id=MONITORING_MODE, type=types.uint8_t, is_manufacturer_specific=True
        )
        motion_sensitivity: Final = ZCLAttributeDef(
            id=MOTION_SENSITIVITY, type=types.uint8_t, is_manufacturer_specific=True
        )
        approach_distance: Final = ZCLAttributeDef(
            id=APPROACH_DISTANCE, type=types.uint8_t, is_manufacturer_specific=True
        )
        reset_no_presence_status: Final = ZCLAttributeDef(
            id=RESET_NO_PRESENCE_STATUS,
            type=types.uint8_t,
            is_manufacturer_specific=True,
        )

    def _handle_attribute_event(
        self, event: AttributeReportedEvent | AttributeUpdatedEvent
    ) -> None:
        """Update occupancy from the presence state included in heartbeats."""
        super()._handle_attribute_event(event)
        if event.attribute_id != XIAOMI_AQARA_ATTRIBUTE_E1:
            return
        presence = self._parse_aqara_attributes(event.value).get(PRESENCE_DETECTED)
        if presence in (0, 1):
            self.endpoint.occupancy.update_attribute(OCCUPANCY, presence)

    def _update_attribute(self, attrid: int, value: Any) -> None:
        super()._update_attribute(attrid, value)
        if attrid in (PRESENCE, PRESENCE2):
            if value != 0xFF:
                self.endpoint.occupancy.update_attribute(OCCUPANCY, value)
        elif attrid in (PRESENCE_EVENT, PRESENCE_EVENT2):
            self.listener_event(ZHA_SEND_EVENT, AqaraPresenceEvents(value).name, {})


class AqaraLumiMotionAc01(CustomDevice):
    """Aqara lumi.motion.ac01 custom device implementation."""

    signature = {
        MODELS_INFO: [("aqara", "lumi.motion.ac01")],
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: 0xFFF0,
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    Identify.cluster_id,
                    OppleCluster.cluster_id,
                ],
                OUTPUT_CLUSTERS: [
                    Identify.cluster_id,
                    Ota.cluster_id,
                ],
            }
        },
    }

    replacement = {
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: 0xFFF0,
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    Identify.cluster_id,
                    DeviceTemperature.cluster_id,
                    OccupancySensing.cluster_id,
                    OppleCluster,
                ],
                OUTPUT_CLUSTERS: [
                    Identify.cluster_id,
                    Ota.cluster_id,
                ],
            }
        }
    }

    device_automation_triggers = {
        (AqaraPresenceEvents.Enter.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Enter.name
        },
        (AqaraPresenceEvents.Leave.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Leave.name
        },
        (AqaraPresenceEvents.Enter_Left.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Enter_Left.name
        },
        (AqaraPresenceEvents.Leave_Right.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Leave_Right.name
        },
        (AqaraPresenceEvents.Enter_Right.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Enter_Right.name
        },
        (AqaraPresenceEvents.Leave_Left.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Leave_Left.name
        },
        (AqaraPresenceEvents.Approach.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Approach.name
        },
        (AqaraPresenceEvents.Away.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Away.name
        },
        (AqaraPresenceEvents.Unknown.name, SENSOR): {
            COMMAND: AqaraPresenceEvents.Unknown.name
        },
    }
