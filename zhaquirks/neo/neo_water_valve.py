"""NEO NAS-WV10B6 and NAS-WV11B6 smart water valves.

Device cluster info (confirmed from the device):

* WV10B6 EP1 input:  Basic(0x0000), PowerCfg(0x0001), Identify(0x0003),
                     Groups(0x0004), Scenes(0x0005), OnOff(0x0006),
                     Temperature(0x0402), Diagnostics(0x0B05),
                     LightLink(0x1000), Private(0xFE01)
  WV10B6 EP1 output: Identify(0x0003), Ota(0x0019)
  WV10B6 has ONE endpoint; temperature is on EP1.

* WV11B6 EP1 input:  Basic(0x0000), PowerCfg(0x0001), Identify(0x0003),
                     Groups(0x0004), Scenes(0x0005), OnOff(0x0006),
                     Private(0xFE01)
  WV11B6 EP1 output: Ota(0x0019)

Private cluster 0xFE01, manufacturer code 0x137F:

* 0x0002 ota_led_mode       (enum8,  R/W)
* 0x0003 direction_swap     (enum8,  R/W)
* 0x0120 valve_state_notify (bitmap16, R)  bits 8-9 motor, 14 charging, 15 freeze
* 0x0121 notif_mask         (bitmap16, R/W) bit 15 anti-freeze enabled
* 0x0200 button_function    (bitmap8,  R/W) bit 0 configure btn, 1 control btn,
                                            7 child lock

The bitmask-backed controls (child lock, buttons, anti-freeze) are exposed as
virtual Boolean attributes; writes perform a read-modify-write on the real
bitmask attribute so unrelated bits are preserved.
"""

import logging
from typing import Final

import zigpy.types as t
from zigpy.zcl import foundation

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster

_LOGGER = logging.getLogger(__name__)

NEO_MANUFACTURER = "NEO"
NEO_MODEL_WV10B6 = "NAS-WV10B6"
NEO_MODEL_WV11B6 = "NAS-WV11B6"

NEO_MANUFACTURER_CODE = 0x137F
NEO_PRIVATE_CLUSTER_ID = 0xFE01

ATTR_OTA_LED = 0x0002
ATTR_DIR_SWAP = 0x0003
ATTR_VALVE_STATE = 0x0120
ATTR_NOTIF_MASK = 0x0121
ATTR_BTN_FUNC = 0x0200

# Virtual attributes (vendor range) used to expose individual bitmask bits.
VIRT_CHILD_LOCK = 0x8000
VIRT_CONFIGURE_BUTTON = 0x8001
VIRT_CONTROL_BUTTON = 0x8002
VIRT_ANTI_FREEZE = 0x8003

BTN_BIT_CHILD_LOCK = 7
BTN_BIT_CONFIGURE = 0
BTN_BIT_CONTROL = 1
NOTIF_BIT_ANTI_FREEZE = 15

# Write targets for the virtual Boolean attributes.
_VIRT_WRITE_TARGET: dict[int, tuple[int, int]] = {
    VIRT_CHILD_LOCK: (ATTR_BTN_FUNC, BTN_BIT_CHILD_LOCK),
    VIRT_CONFIGURE_BUTTON: (ATTR_BTN_FUNC, BTN_BIT_CONFIGURE),
    VIRT_CONTROL_BUTTON: (ATTR_BTN_FUNC, BTN_BIT_CONTROL),
    VIRT_ANTI_FREEZE: (ATTR_NOTIF_MASK, NOTIF_BIT_ANTI_FREEZE),
}
_REAL_ATTR_TYPE: dict[int, type[t.uint8_t | t.uint16_t]] = {
    ATTR_BTN_FUNC: t.uint8_t,
    ATTR_NOTIF_MASK: t.uint16_t,
}


class NeoOtaLedMode(t.enum8):
    """OTA LED indicator behaviour."""

    Off = 0x00
    On = 0x01
    Blink = 0x02


class NeoDirection(t.enum8):
    """Motor open/close direction."""

    Normal = 0x00
    Reversed = 0x01


class NeoValveState(t.bitmap16):
    """valve_state_notify bitmask."""

    MotorOpen = 0x0200
    MotorClose = 0x0100
    BatteryCharging = 0x4000
    FreezeProtection = 0x8000


class NeoButtonFunction(t.bitmap8):
    """button_function bitmask."""

    ConfigureButton = 0x01
    ControlButton = 0x02
    ChildLock = 0x80


class NeoNotificationMask(t.bitmap16):
    """notif_mask bitmask."""

    AntiFreeze = 0x8000


class NeoPrivateCluster(CustomCluster):
    """NEO manufacturer-specific cluster 0xFE01 with bitmask-backed controls."""

    cluster_id: t.uint16_t = NEO_PRIVATE_CLUSTER_ID
    name: str = "NEO Private"
    ep_attribute: str = "neo_private"

    class AttributeDefs(foundation.BaseAttributeDefs):
        """Real attributes plus virtual per-bit Boolean attributes."""

        ota_led_mode: Final = foundation.ZCLAttributeDef(
            id=ATTR_OTA_LED,
            type=NeoOtaLedMode,
            access="rw",
            manufacturer_code=NEO_MANUFACTURER_CODE,
        )
        direction_swap: Final = foundation.ZCLAttributeDef(
            id=ATTR_DIR_SWAP,
            type=NeoDirection,
            access="rw",
            manufacturer_code=NEO_MANUFACTURER_CODE,
        )
        valve_state_notify: Final = foundation.ZCLAttributeDef(
            id=ATTR_VALVE_STATE,
            type=NeoValveState,
            access="r",
            manufacturer_code=NEO_MANUFACTURER_CODE,
        )
        notif_mask: Final = foundation.ZCLAttributeDef(
            id=ATTR_NOTIF_MASK,
            type=NeoNotificationMask,
            access="rw",
            manufacturer_code=NEO_MANUFACTURER_CODE,
        )
        button_function: Final = foundation.ZCLAttributeDef(
            id=ATTR_BTN_FUNC,
            type=NeoButtonFunction,
            access="rw",
            manufacturer_code=NEO_MANUFACTURER_CODE,
        )

        # Virtual booleans derived from bitmask bits (local, not sent on wire).
        child_lock: Final = foundation.ZCLAttributeDef(
            id=VIRT_CHILD_LOCK, type=t.Bool, access="rw"
        )
        configure_button_enabled: Final = foundation.ZCLAttributeDef(
            id=VIRT_CONFIGURE_BUTTON, type=t.Bool, access="rw"
        )
        control_button_enabled: Final = foundation.ZCLAttributeDef(
            id=VIRT_CONTROL_BUTTON, type=t.Bool, access="rw"
        )
        anti_freeze_enabled: Final = foundation.ZCLAttributeDef(
            id=VIRT_ANTI_FREEZE, type=t.Bool, access="rw"
        )

    def _update_attribute(self, attrid: int, value: object) -> None:
        """Mirror real bitmask bits onto the virtual Boolean attributes."""
        super()._update_attribute(attrid, value)

        bits = int(value) if isinstance(value, int) else None
        derived: dict[int, bool] = {}
        if attrid == ATTR_BTN_FUNC and bits is not None:
            derived = {
                VIRT_CHILD_LOCK: bool(bits & (1 << BTN_BIT_CHILD_LOCK)),
                VIRT_CONFIGURE_BUTTON: bool(bits & (1 << BTN_BIT_CONFIGURE)),
                VIRT_CONTROL_BUTTON: bool(bits & (1 << BTN_BIT_CONTROL)),
            }
        elif attrid == ATTR_NOTIF_MASK and bits is not None:
            derived = {VIRT_ANTI_FREEZE: bool(bits & (1 << NOTIF_BIT_ANTI_FREEZE))}

        for virt_id, virt_value in derived.items():
            if self.get(virt_id) is not None:
                super()._update_attribute(virt_id, t.Bool(virt_value))

    async def write_attributes(
        self,
        attributes: dict[int | str, object],
        manufacturer: int | None = None,
        **kwargs: object,
    ) -> list[foundation.WriteAttributesStatusRecord]:
        """Route virtual Boolean writes into a read-modify-write of the bitmask."""
        real_writes: dict[int | str, object] = {}
        bit_ops: list[tuple[int, int, bool]] = []

        for key, value in attributes.items():
            attr_id = key if isinstance(key, int) else self.AttributeDefs[key].id
            if attr_id in _VIRT_WRITE_TARGET:
                real_attr, bit = _VIRT_WRITE_TARGET[attr_id]
                bit_ops.append((real_attr, bit, bool(value)))
            else:
                real_writes[key] = value

        results: list[foundation.WriteAttributesStatusRecord] = []

        if real_writes:
            result = await super().write_attributes(
                real_writes, manufacturer=manufacturer, **kwargs
            )
            results.extend(result)

        # Group bit operations by their underlying bitmask attribute.
        by_attr: dict[int, list[tuple[int, bool]]] = {}
        for real_attr, bit, desired in bit_ops:
            by_attr.setdefault(real_attr, []).append((bit, desired))

        for real_attr, ops in by_attr.items():
            try:
                current, _ = await self.read_attributes(
                    [real_attr], manufacturer=NEO_MANUFACTURER_CODE
                )
                current_value = current.get(real_attr)
                new_value = int(current_value) if isinstance(current_value, int) else 0
                for bit, desired in ops:
                    if desired:
                        new_value |= 1 << bit
                    else:
                        new_value &= ~(1 << bit)

                attr_type = _REAL_ATTR_TYPE[real_attr]
                result = await super().write_attributes(
                    {real_attr: attr_type(new_value)},
                    manufacturer=NEO_MANUFACTURER_CODE,
                    **kwargs,
                )
                results.extend(result)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("Failed %s bitmask write: %s", hex(real_attr), exc)
                results.append(
                    foundation.WriteAttributesStatusRecord(foundation.Status.FAILURE)
                )

        return results


def _motor_status(value: NeoValveState | int) -> int:
    """Map motor bitmask to 0=idle, 1=opening, 2=closing."""
    bits = int(value)
    if bits & NeoValveState.MotorOpen:
        return 1
    if bits & NeoValveState.MotorClose:
        return 2
    return 0


_BASE = (
    QuirkBuilder(NEO_MANUFACTURER, NEO_MODEL_WV10B6)
    .friendly_name(manufacturer="NEO", model="NAS-WV10B6 water valve")
    .applies_to(NEO_MANUFACTURER, NEO_MODEL_WV11B6)
    .replaces(NeoPrivateCluster, endpoint_id=1)
    # --- bitmask-backed controls -------------------------------------------
    .switch(
        NeoPrivateCluster.AttributeDefs.child_lock.name,
        NEO_PRIVATE_CLUSTER_ID,
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    .switch(
        NeoPrivateCluster.AttributeDefs.configure_button_enabled.name,
        NEO_PRIVATE_CLUSTER_ID,
        translation_key="configure_button_enabled",
        fallback_name="Configure button",
    )
    .switch(
        NeoPrivateCluster.AttributeDefs.control_button_enabled.name,
        NEO_PRIVATE_CLUSTER_ID,
        translation_key="control_button_enabled",
        fallback_name="Control button",
    )
    .switch(
        NeoPrivateCluster.AttributeDefs.anti_freeze_enabled.name,
        NEO_PRIVATE_CLUSTER_ID,
        translation_key="anti_freeze_enabled",
        fallback_name="Anti-freeze",
    )
    # --- direct private attributes ----------------------------------------
    .switch(
        NeoPrivateCluster.AttributeDefs.direction_swap.name,
        NEO_PRIVATE_CLUSTER_ID,
        translation_key="direction_swap",
        fallback_name="Reverse direction",
    )
    .enum(
        NeoPrivateCluster.AttributeDefs.ota_led_mode.name,
        NeoOtaLedMode,
        NEO_PRIVATE_CLUSTER_ID,
        translation_key="ota_led_mode",
        fallback_name="OTA LED mode",
    )
    # --- read-only status from valve_state_notify --------------------------
    .sensor(
        NeoPrivateCluster.AttributeDefs.valve_state_notify.name,
        NEO_PRIVATE_CLUSTER_ID,
        attribute_converter=_motor_status,
        translation_key="valve_motor_status",
        fallback_name="Valve motor status",
    )
    .binary_sensor(
        NeoPrivateCluster.AttributeDefs.valve_state_notify.name,
        NEO_PRIVATE_CLUSTER_ID,
        attribute_converter=lambda value: bool(
            int(value) & NeoValveState.BatteryCharging
        ),
        translation_key="battery_charging",
        fallback_name="Battery charging",
    )
    .binary_sensor(
        NeoPrivateCluster.AttributeDefs.valve_state_notify.name,
        NEO_PRIVATE_CLUSTER_ID,
        attribute_converter=lambda value: bool(
            int(value) & NeoValveState.FreezeProtection
        ),
        translation_key="freeze_protection_active",
        fallback_name="Freeze protection",
    )
)

# WV10B6 and WV11B6 share all controls; temperature is handled by the standard
# TemperatureMeasurement cluster (present only on WV10B6) and needs no quirk code.
_BASE.add_to_registry()
