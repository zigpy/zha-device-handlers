"""Xiaomi / Vima smart cylinder lock (lumi.lock.v1, model A6121).

The lock has no motor: it only reports what happens with its keys. Reports arrive
on manufacturer attribute 0xFF30 of the Basic cluster as a 64-bit value whose bytes,
from the most significant, are: status, action, key id, then 0xFF padding.

Known status / action pairs (same as the Zigbee2MQTT converter):
    0x11 / 0x01  unknown key (not paired)
    0x11 / 0x03  disabled key (reported lost)
    0x11 / 0x07  foreign object or key badly inserted
    0x12 / 0x01  paired key inserted
    0x12 / 0x11  key left in the lock
    0x13 / 0x11  key added (pairing)

Every report is decoded into three entities (last action, last key, key left in
the lock) and a ZHA event per action, usable as device triggers.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from zigpy import types as t
from zigpy.zcl.clusters.general import Basic
from zigpy.zcl.foundation import ZCLAttributeDef

from zhaquirks import CustomCluster
from zhaquirks.builder import EntityPlatform, EntityType, QuirkBuilder
from zhaquirks.const import COMMAND, ZHA_SEND_EVENT

_LOGGER = logging.getLogger(__name__)

LOCK_REPORT_ATTR: Final = 0xFF30
KEY: Final = "key"


class LockAction(t.enum8):
    """Last thing that happened with a key."""

    Idle = 0x00
    Key_inserted = 0x01
    Key_left_in_lock = 0x02
    Foreign_object = 0x03
    Unknown_key = 0x04
    Disabled_key = 0x05
    Key_added = 0x06


# (status, action) → (decoded action, event command)
ACTIONS: Final[dict[tuple[int, int], tuple[LockAction, str]]] = {
    (0x11, 0x01): (LockAction.Unknown_key, "unknown_key"),
    (0x11, 0x03): (LockAction.Disabled_key, "disabled_key"),
    (0x11, 0x07): (LockAction.Foreign_object, "foreign_object"),
    (0x12, 0x01): (LockAction.Key_inserted, "key_inserted"),
    (0x12, 0x11): (LockAction.Key_left_in_lock, "key_left_in_lock"),
    (0x13, 0x11): (LockAction.Key_added, "key_added"),
}


def report_bytes(value: Any) -> bytes:
    """Return the report as bytes, whatever form the attribute value takes."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, int):
        return (value & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
    text = str(value).strip()
    if text.isdigit():
        return (int(text) & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
    return bytes.fromhex(text)


class VimaLockBasicCluster(CustomCluster, Basic):
    """Basic cluster decoding the lock report into virtual attributes."""

    class AttributeDefs(Basic.AttributeDefs):
        """Attribute definitions."""

        lock_report: Final = ZCLAttributeDef(
            id=LOCK_REPORT_ATTR, type=t.uint64_t, is_manufacturer_specific=True
        )
        last_action: Final = ZCLAttributeDef(
            id=0xFFA0, type=LockAction, is_manufacturer_specific=True
        )
        last_key: Final = ZCLAttributeDef(
            id=0xFFA1, type=t.uint8_t, is_manufacturer_specific=True
        )
        key_left_in_lock: Final = ZCLAttributeDef(
            id=0xFFA2, type=t.Bool, is_manufacturer_specific=True
        )

    def _update_attribute(self, attrid: int, value: Any) -> None:
        super()._update_attribute(attrid, value)
        if attrid != LOCK_REPORT_ATTR:
            return
        try:
            data = report_bytes(value)
            status, action, key = data[0], data[1], data[2]
        except (ValueError, IndexError):
            _LOGGER.debug("Unreadable lock report: %r", value)
            return
        if key == 0xFF:
            key = 0
        decoded = ACTIONS.get((status, action))
        if decoded is None:
            _LOGGER.debug(
                "Unknown lock report %r (status 0x%02x, action 0x%02x, key %d)",
                value,
                status,
                action,
                key,
            )
            return
        last_action, command = decoded
        super()._update_attribute(self.AttributeDefs.last_action.id, last_action)
        super()._update_attribute(self.AttributeDefs.last_key.id, key)
        if last_action == LockAction.Key_inserted:
            super()._update_attribute(self.AttributeDefs.key_left_in_lock.id, False)
        elif last_action == LockAction.Key_left_in_lock:
            super()._update_attribute(self.AttributeDefs.key_left_in_lock.id, True)
        self.listener_event(
            ZHA_SEND_EVENT,
            command,
            {KEY: key, "status": status, "action": action},
        )


(
    QuirkBuilder("LUMI", "lumi.lock.v1")
    .friendly_name(manufacturer="Xiaomi", model="Vima smart cylinder lock")
    .replaces(VimaLockBasicCluster)
    .enum(
        VimaLockBasicCluster.AttributeDefs.last_action.name,
        LockAction,
        VimaLockBasicCluster.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="last_action",
        fallback_name="Last action",
    )
    .sensor(
        VimaLockBasicCluster.AttributeDefs.last_key.name,
        VimaLockBasicCluster.cluster_id,
        translation_key="last_key",
        fallback_name="Last key",
    )
    .binary_sensor(
        VimaLockBasicCluster.AttributeDefs.key_left_in_lock.name,
        VimaLockBasicCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        translation_key="key_left_in_lock",
        fallback_name="Key left in lock",
    )
    .device_automation_triggers(
        {(command, KEY): {COMMAND: command} for _, command in ACTIONS.values()}
    )
    .add_to_registry()
)
