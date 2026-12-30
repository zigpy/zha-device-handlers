"""ZHA support for xyzroe/DIYRuZ DIY_Zintercom firmware.

The firmware advertises its custom reporting cluster as an output cluster and
omits Power Configuration from its simple descriptor. Add their server sides
without discarding Basic or the OnOff client used for incoming-call events.

Protocol reference: xyzroe/Zintercom, commit
5b2db2f803adb25d47cef93e337922eb1e34eefe, Source/zcl_app_data.c.
"""

from typing import Final

import zigpy.types as t
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.closures import DoorLock
from zigpy.zcl.clusters.general import OnOff, PowerConfiguration
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityPlatform,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster


class ZintercomState(t.enum8):
    """Reported state of the intercom electronics, not a door-position sensor."""

    Idle = 0
    Ring = 1
    Talk = 2
    Open = 3
    Drop = 4


class ZintercomMode(t.enum8):
    """Automatic handling of an incoming call."""

    Never = 0
    Once = 1
    Always = 2
    Drop = 3


class DIYZintercomDoorLockCluster(CustomCluster):
    """The firmware's custom attributes share the DoorLock cluster ID."""

    cluster_id = DoorLock.cluster_id
    ep_attribute = "zintercom"

    class AttributeDefs(BaseAttributeDefs):
        """Use the exact ZCL types declared by the firmware."""

        state: Final = ZCLAttributeDef(
            id=0x0050,
            type=ZintercomState,
            access="rp",
            manufacturer_code=None,
        )
        mode: Final = ZCLAttributeDef(
            id=0x0051,
            type=ZintercomMode,
            access="rwp",
            manufacturer_code=None,
        )
        sound: Final = ZCLAttributeDef(
            id=0x0052,
            type=t.Bool,
            access="rwp",
            manufacturer_code=None,
        )
        time_ring: Final = ZCLAttributeDef(
            id=0x0053,
            type=t.uint8_t,
            access="rw",
            manufacturer_code=None,
        )
        time_talk: Final = ZCLAttributeDef(
            id=0x0054,
            type=t.uint8_t,
            access="rw",
            manufacturer_code=None,
        )
        time_open: Final = ZCLAttributeDef(
            id=0x0055,
            type=t.uint8_t,
            access="rw",
            manufacturer_code=None,
        )
        time_report: Final = ZCLAttributeDef(
            id=0x0056,
            type=t.uint8_t,
            access="rw",
            manufacturer_code=None,
        )
        time_bell: Final = ZCLAttributeDef(
            id=0x0057,
            type=t.uint8_t,
            access="rw",
            manufacturer_code=None,
        )


CALL_REPORTING = ReportingConfig(min_interval=0, max_interval=3600, reportable_change=0)

builder = (
    QuirkBuilder("xyzroe", "DIY_Zintercom")
    .applies_to("DIYRuZ", "DIY_Zintercom")
    .replaces(DIYZintercomDoorLockCluster)
    .adds(PowerConfiguration)
    # Preserve the old binary sensor's unique ID, but describe what it measures:
    # the firmware sends On for an active call and Off when the call ends.
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=OnOff.cluster_id,
        cluster_type=ClusterType.Client,
        function=lambda entity: entity.PLATFORM.value == "binary_sensor",
        new_translation_key="call_active",
        new_device_class=BinarySensorDeviceClass.SOUND,
        new_fallback_name="Call active",
    )
    .enum(
        attribute_name=DIYZintercomDoorLockCluster.AttributeDefs.state.name,
        enum_class=ZintercomState,
        cluster_id=DIYZintercomDoorLockCluster.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        reporting_config=CALL_REPORTING,
        translation_key="call_state",
        fallback_name="Call state",
    )
    .binary_sensor(
        attribute_name=DIYZintercomDoorLockCluster.AttributeDefs.state.name,
        cluster_id=DIYZintercomDoorLockCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        device_class=BinarySensorDeviceClass.SOUND,
        attribute_converter=lambda value: value == ZintercomState.Ring,
        reporting_config=CALL_REPORTING,
        unique_id_suffix="ringing",
        translation_key="ringing",
        fallback_name="Incoming call",
    )
    .binary_sensor(
        attribute_name=DIYZintercomDoorLockCluster.AttributeDefs.state.name,
        cluster_id=DIYZintercomDoorLockCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        attribute_converter=lambda value: value == ZintercomState.Open,
        reporting_config=CALL_REPORTING,
        unique_id_suffix="opening_signal",
        translation_key="opening_signal",
        fallback_name="Opening signal",
    )
    .enum(
        attribute_name=DIYZintercomDoorLockCluster.AttributeDefs.mode.name,
        enum_class=ZintercomMode,
        cluster_id=DIYZintercomDoorLockCluster.cluster_id,
        reporting_config=CALL_REPORTING,
        translation_key="mode",
        fallback_name="Mode",
    )
    .switch(
        attribute_name=DIYZintercomDoorLockCluster.AttributeDefs.sound.name,
        cluster_id=DIYZintercomDoorLockCluster.cluster_id,
        reporting_config=CALL_REPORTING,
        translation_key="handset_sound",
        fallback_name="Handset sound",
    )
)

# Timers are uint8 on the wire. The four second-based timers are multiplied by
# 1000 before widening to uint32 in the CC2530 firmware (16-bit int). Keep writes
# within 32 seconds to avoid overflowing that intermediate calculation.
for attribute, name in (
    (DIYZintercomDoorLockCluster.AttributeDefs.time_ring, "Delay before answering"),
    (DIYZintercomDoorLockCluster.AttributeDefs.time_talk, "Delay before opening"),
    (DIYZintercomDoorLockCluster.AttributeDefs.time_open, "Opening signal duration"),
    (DIYZintercomDoorLockCluster.AttributeDefs.time_bell, "Call end timeout"),
):
    builder.number(
        attribute_name=attribute.name,
        cluster_id=DIYZintercomDoorLockCluster.cluster_id,
        min_value=1,
        max_value=32,
        step=1,
        unit=UnitOfTime.SECONDS,
        attribute_initialized_from_cache=False,
        translation_key=attribute.name,
        fallback_name=name,
    )

builder.number(
    attribute_name=DIYZintercomDoorLockCluster.AttributeDefs.time_report.name,
    cluster_id=DIYZintercomDoorLockCluster.cluster_id,
    min_value=1,
    max_value=255,
    step=1,
    unit=UnitOfTime.MINUTES,
    attribute_initialized_from_cache=False,
    translation_key="time_report",
    fallback_name="Reporting interval",
)

ZINTERCOM_QUIRK = builder.add_to_registry()
