"""ZHA quirk for the Aqara Curtain Controller C3 (lumi.curtain.acn04 / ZNCLDJ01LM).

Mains-powered rail curtain motor. Two jobs:

1. Fix the open/close/stop buttons. The motor HONORS the standard WindowCovering
   discrete commands (up_open / down_close) but INVERTED -- up_open physically closes
   and down_close physically opens -- while go_to_lift_percentage and the position
   slider are NOT inverted and work correctly. (Verified on hardware 2026-11-30 by
   watching the carriage move while firing raw commands.) We therefore remap open/close
   onto go_to_lift_percentage (open -> 0, close -> 100); stop and go_to_lift_percentage
   pass through unchanged. This matches the sibling driver_curtain_e1 quirk.

2. Expose the configurable settings the firmware supports on the Aqara manufacturer
   cluster 0xFCC0 (mfr code 0x115F) as HA entities: assisted (hand) open/close, motor
   speed, adaptive pulling speed, manual-stop, calibration triggers, a beep, plus
   read-only status/diagnostic sensors.

NOTE on reverse direction: this model exposes NO working reverse over Zigbee --
0xFCC0:0x0400 (curtainReverse) returns UNSUPPORTED_ATTRIBUTE and the standard
window_covering_mode (0x0017) is silently ignored (both verified on hardware; see also
zigbee2mqtt issue #30768). Direction is reversed on the motor itself: hold the reset
button ~5s until the blue light, or via the Aqara app, then re-open/close to recalibrate.
So no reverse_direction entity is provided.

Attribute IDs/types confirmed against the merged Zigbee2MQTT definition for
lumi.curtain.acn04 (zigbee-herdsman-converters src/lib/lumi.ts) and verified by write on
the real unit. Built against zigpy 2.4.1 / zha-quirks 2.4.1.
"""

from __future__ import annotations

from typing import Any

from zigpy import types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import WindowCovering
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks import CustomCluster
from zhaquirks.builder import QuirkBuilder
from zhaquirks.xiaomi import LUMI, XiaomiAqaraE1Cluster


def _enum_label(enum_cls):
    """Return a converter that maps a raw/enum value to its member name.

    An unknown value is surfaced as zigpy's ``undefined_0x..`` member name rather
    than a bare integer; ``enum8`` never raises for an out-of-range value.
    """

    def convert(value):
        if value is None:
            return None
        return enum_cls(value).name

    return convert


# Open/close remap target percentages for go_to_lift_percentage.
# Verified on hardware: open -> 0 opens, close -> 100 closes. Matches driver_curtain_e1.
OPEN_PCT = 0
CLOSE_PCT = 100

# hand_open (assisted open/close): verified on hardware that attribute value 1 = enabled,
# 0 = disabled (matches z2m's modern lumiCurtainManualOpenClose; only the legacy z2m
# converter inverted it).
HAND_OPEN_ON = 1
HAND_OPEN_OFF = 0


class CurtainStatus(t.enum8):
    """0xFCC0:0x0421 live motion status.

    NOTE: verified empirically on a real unit (2026-11-30) that 0=opening,
    1=closing -- the OPPOSITE of what the Zigbee2MQTT converter documents
    (z2m: 0 closing / 1 opening). Confirmed by watching position move while
    each value was reported.
    """

    Opening = 0x00
    Closing = 0x01
    Stopped = 0x02
    Blocked = 0x03


class LastManualOperation(t.enum8):
    """0xFCC0:0x0425 last manual (hand) operation.

    z2m maps only 1/2/3; the device also reports 0 (seen at rest / after a
    non-manual move), surfaced here as ``NoOperation`` rather than a raw undefined.
    """

    NoOperation = 0x00
    Open = 0x01
    Close = 0x02
    Stop = 0x03


class CalibrationStatus(t.enum8):
    """0xFCC0:0x0426 calibration progress."""

    NotCalibrated = 0x00
    HalfCalibrated = 0x01
    FullyCalibrated = 0x02


class AqaraCurtainC3Cluster(XiaomiAqaraE1Cluster):
    """Aqara manufacturer cluster (0xFCC0) for the Curtain Controller C3."""

    class AttributeDefs(BaseAttributeDefs):
        """Manufacturer-specific attributes (all mfr code 0x115F)."""

        # --- writable config ---
        # (reverse_direction / 0x0400 is NOT implemented on this model -- see module
        # docstring -- so it is deliberately omitted.)
        hand_open = ZCLAttributeDef(  # assisted open/close
            id=0x0401, type=t.Bool, access="rwp", is_manufacturer_specific=True
        )
        manual_stop = ZCLAttributeDef(  # type 0x10 bool (verified writable)
            id=0x043A, type=t.Bool, access="rwp", is_manufacturer_specific=True
        )
        adaptive_pulling_speed = ZCLAttributeDef(
            # type 0x20 uint8 -- NOT bool (bool write -> INVALID_DATA_TYPE on hardware)
            id=0x0442,
            type=t.uint8_t,
            access="rwp",
            is_manufacturer_specific=True,
        )
        curtain_speed = ZCLAttributeDef(
            id=0x043B, type=t.uint8_t, access="rwp", is_manufacturer_specific=True
        )
        # --- write-only actions ---
        calibration = ZCLAttributeDef(  # 0 reset / 1 set-end-1 / 2 set-end-2
            id=0x0407, type=t.uint8_t, access="w", is_manufacturer_specific=True
        )
        beep = ZCLAttributeDef(  # beep for N seconds (0/1/2)
            id=0x0404, type=t.uint8_t, access="w", is_manufacturer_specific=True
        )
        # --- read-only status / diagnostics ---
        calibrated = ZCLAttributeDef(
            id=0x0402, type=t.Bool, access="rp", is_manufacturer_specific=True
        )
        traverse_time = ZCLAttributeDef(
            id=0x0403, type=t.uint16_t, access="rp", is_manufacturer_specific=True
        )
        curtain_position = ZCLAttributeDef(
            id=0x041F, type=t.uint8_t, access="rp", is_manufacturer_specific=True
        )
        status = ZCLAttributeDef(
            id=0x0421,
            type=CurtainStatus,
            zcl_type=DataTypeId.uint8,
            access="rp",
            is_manufacturer_specific=True,
        )
        last_manual_operation = ZCLAttributeDef(
            id=0x0425,
            type=LastManualOperation,
            zcl_type=DataTypeId.uint8,
            access="rp",
            is_manufacturer_specific=True,
        )
        calibration_status = ZCLAttributeDef(
            id=0x0426,
            type=CalibrationStatus,
            zcl_type=DataTypeId.uint8,
            access="rp",
            is_manufacturer_specific=True,
        )
        # Aqara heartbeat / bulk-report attribute (carries several values packed).
        aqara_attributes = ZCLAttributeDef(
            id=0x00F7, type=t.LVBytes, is_manufacturer_specific=True
        )


class WindowCoveringC3(CustomCluster, WindowCovering):
    """WindowCovering that remaps open/close onto go_to_lift_percentage.

    The motor honors up_open/down_close but *inverted* (up_open closes, down_close
    opens); go_to_lift_percentage and stop are correct. Remapping open/close to a
    go_to_lift_percentage of the right end sidesteps the inversion.
    """

    async def command(
        self,
        command_id: foundation.GeneralCommand | int | t.uint8_t,
        *args: Any,
        manufacturer: int | t.uint16_t | None = None,
        expect_reply: bool = True,
        tsn: int | t.uint8_t | None = None,
        **kwargs: Any,
    ) -> Any:
        """Translate discrete open/close into go_to_lift_percentage."""
        if command_id == WindowCovering.ServerCommandDefs.up_open.id:
            command_id = WindowCovering.ServerCommandDefs.go_to_lift_percentage.id
            args = (OPEN_PCT,)
        elif command_id == WindowCovering.ServerCommandDefs.down_close.id:
            command_id = WindowCovering.ServerCommandDefs.go_to_lift_percentage.id
            args = (CLOSE_PCT,)

        return await super().command(
            command_id,
            *args,
            manufacturer=manufacturer,
            expect_reply=expect_reply,
            tsn=tsn,
            **kwargs,
        )


(
    QuirkBuilder("Aqara", "lumi.curtain.acn04")
    .also_applies_to(LUMI, "lumi.curtain.acn04")
    .replaces(WindowCoveringC3, endpoint_id=1)
    .replaces(AqaraCurtainC3Cluster, endpoint_id=1)
    # ---- assisted (hand) open/close: the headline setting ----
    .switch(
        AqaraCurtainC3Cluster.AttributeDefs.hand_open.name,
        AqaraCurtainC3Cluster.cluster_id,
        on_value=HAND_OPEN_ON,
        off_value=HAND_OPEN_OFF,
        translation_key="hand_open",
        fallback_name="Assisted open/close",
    )
    .switch(
        AqaraCurtainC3Cluster.AttributeDefs.manual_stop.name,
        AqaraCurtainC3Cluster.cluster_id,
        translation_key="manual_stop",
        fallback_name="Manual stop",
    )
    .switch(
        AqaraCurtainC3Cluster.AttributeDefs.adaptive_pulling_speed.name,
        AqaraCurtainC3Cluster.cluster_id,
        on_value=1,
        off_value=0,
        translation_key="adaptive_pulling_speed",
        fallback_name="Adaptive pulling speed",
    )
    .number(
        AqaraCurtainC3Cluster.AttributeDefs.curtain_speed.name,
        AqaraCurtainC3Cluster.cluster_id,
        min_value=1,
        max_value=100,
        step=1,
        unit="%",
        translation_key="curtain_speed",
        fallback_name="Motor speed",
    )
    # ---- calibration / beep actions (momentary writes) ----
    .write_attr_button(
        AqaraCurtainC3Cluster.AttributeDefs.calibration.name,
        1,
        AqaraCurtainC3Cluster.cluster_id,
        translation_key="set_end_1",
        fallback_name="Set limit: end 1",
    )
    .write_attr_button(
        AqaraCurtainC3Cluster.AttributeDefs.calibration.name,
        2,
        AqaraCurtainC3Cluster.cluster_id,
        unique_id_suffix="set_end_2",
        translation_key="set_end_2",
        fallback_name="Set limit: end 2",
    )
    .write_attr_button(
        AqaraCurtainC3Cluster.AttributeDefs.calibration.name,
        0,
        AqaraCurtainC3Cluster.cluster_id,
        unique_id_suffix="reset_calibration",
        translation_key="reset_calibration",
        fallback_name="Reset calibration",
    )
    .write_attr_button(
        AqaraCurtainC3Cluster.AttributeDefs.beep.name,
        1,
        AqaraCurtainC3Cluster.cluster_id,
        translation_key="beep",
        fallback_name="Beep",
    )
    # ---- read-only status / diagnostics ----
    .sensor(
        AqaraCurtainC3Cluster.AttributeDefs.status.name,
        AqaraCurtainC3Cluster.cluster_id,
        attribute_converter=_enum_label(CurtainStatus),
        translation_key="status",
        fallback_name="Status",
    )
    .sensor(
        AqaraCurtainC3Cluster.AttributeDefs.last_manual_operation.name,
        AqaraCurtainC3Cluster.cluster_id,
        attribute_converter=_enum_label(LastManualOperation),
        translation_key="last_manual_operation",
        fallback_name="Last manual operation",
    )
    .sensor(
        AqaraCurtainC3Cluster.AttributeDefs.calibration_status.name,
        AqaraCurtainC3Cluster.cluster_id,
        attribute_converter=_enum_label(CalibrationStatus),
        translation_key="calibration_status",
        fallback_name="Calibration status",
    )
    .sensor(
        AqaraCurtainC3Cluster.AttributeDefs.traverse_time.name,
        AqaraCurtainC3Cluster.cluster_id,
        unit="s",
        translation_key="traverse_time",
        fallback_name="Traverse time",
    )
    .binary_sensor(
        AqaraCurtainC3Cluster.AttributeDefs.calibrated.name,
        AqaraCurtainC3Cluster.cluster_id,
        translation_key="calibrated",
        fallback_name="Calibrated",
    )
    .add_to_registry()
)
