"""Tuya fingerbot."""

import contextlib
from typing import Any

from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.lighting import Color

from zhaquirks.builder import (
    PERCENTAGE,
    EntityFilter,
    EntityPlatform,
    EntityType,
    UnitOfTime,
)
from zhaquirks.const import BatterySize
from zhaquirks.tuya import (
    TUYA_CLUSTER_ID,
    TUYA_MCU_COMMAND,
    TUYA_SEND_DATA,
    TuyaLocalCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder
from zhaquirks.tuya.mcu import (
    DPToAttributeMapping,
    TuyaClusterData,
    TuyaLevelControl,
    TuyaMCUCluster,
    TuyaOnOff,
)


class FingerBotMode(t.enum8):
    """FingerBot mode."""

    CLICK = 0x00
    SWITCH = 0x01
    PROGRAM = 0x02


class FingerBotReverse(t.enum8):
    """FingerBot reverse."""

    UP_ON = 0x00
    UP_OFF = 0x01


(
    TuyaQuirkBuilder("_TZ3210_dse8ogfy", "TS0001")
    .applies_to("_TZ3210_j4pdtz9v", "TS0001")
    .applies_to("_TZ3210_7vgttna6", "TS0001")
    .applies_to("_TZ3210_a04acm9s", "TS0001")
    .tuya_enum(
        dp_id=101,
        attribute_name="mode",
        enum_class=FingerBotMode,
        translation_key="mode",
        fallback_name="Mode",
    )
    .tuya_number(
        dp_id=102,
        attribute_name="down_movement",
        min_value=50,
        type=t.uint16_t,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        translation_key="down_movement",
        fallback_name="Down movement",
    )
    .tuya_number(
        dp_id=103,
        attribute_name="sustain_time",
        min_value=0,
        type=t.uint16_t,
        max_value=10,
        step=1,
        unit=UnitOfTime.SECONDS,
        translation_key="sustain_time",
        fallback_name="Sustain time",
    )
    .tuya_enum(
        dp_id=104,
        attribute_name="reverse",
        enum_class=FingerBotReverse,
        translation_key="reverse",
        fallback_name="Reverse",
    )
    .tuya_battery(dp_id=105, battery_type=BatterySize.CR2, battery_qty=1)
    .tuya_number(
        dp_id=106,
        attribute_name="up_movement",
        min_value=0,
        type=t.uint16_t,
        max_value=50,
        step=1,
        unit=PERCENTAGE,
        translation_key="up_movement",
        fallback_name="Up movement",
    )
    .tuya_switch(
        dp_id=107,
        attribute_name="touch_control",
        translation_key="touch_control",
        fallback_name="Touch control",
    )
    .tuya_enchantment()
    .add_to_registry(mcu_write_command=TUYA_SEND_DATA)
)


# Fingerbot Pro (rechargeable, RGB halo, touchless trigger)
FINGERBOT_PRO_MCU = TuyaMCUCluster.ep_attribute
FINGERBOT_PRO_LED_EP = 2
FINGERBOT_PRO_PROGRAM_SLOTS = 6


class FingerBotProOperatingMode(t.enum8):
    """Fingerbot Pro operating mode."""

    Click = 0x00
    Switch = 0x01
    Program = 0x02


class FingerBotProSwitchDirection(t.enum8):
    """Fingerbot Pro switch direction."""

    UP_OFF = 0x00
    UP_ON = 0x01


class FingerBotProChargeStatus(t.enum8):
    """Fingerbot Pro charge status."""

    Not_charging = 0x00
    Charging = 0x01
    Charged = 0x02
    Uncharge = 0x03


class FingerBotProTimerAction(t.enum8):
    """Fingerbot Pro countdown timer action."""

    Off = 0x00
    Click = 0x01
    Switch_on = 0x02
    Switch_off = 0x03
    Program_on = 0x04
    Program_off = 0x05


class FingerBotProChargingEffect(t.enum8):
    """Fingerbot Pro LED charging effect."""

    Off = 0x00
    Fill_Loop = 0x05
    Run_Light = 0x02
    Classic = 0x03
    Breathe = 0x01
    Ripple = 0x07
    Wave = 0x0A
    Starry = 0x0B
    Rainbow = 0x04
    Rainbow_Breathe = 0x06
    Rainbow_Chase = 0x08
    Rainbow_Fill = 0x09


class FingerBotProTriggerEffect(t.enum8):
    """Fingerbot Pro LED trigger effect."""

    Off = 0x00
    Chase = 0x02
    Solid = 0x01
    Meteor = 0x03
    Heartbeat = 0x05
    Dual_Chase = 0x06
    Breathe_Flash = 0x07
    Firework = 0x0B
    Rainbow = 0x04
    Rainbow_Chase = 0x08
    Rainbow_Meteor = 0x09
    Rainbow_Heartbeat = 0x0A


def _gamma_expand(c: float) -> float:
    """Apply sRGB gamma expansion."""
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gamma_compress(c: float) -> float:
    """Apply sRGB gamma compression."""
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def rgb_to_xy(r: int, g: int, b: int) -> tuple[float, float]:
    """Convert an RGB color to CIE xy."""
    r, g, b = (_gamma_expand(c / 255) for c in (r, g, b))
    x = r * 0.4124 + g * 0.3576 + b * 0.1805
    y = r * 0.2126 + g * 0.7152 + b * 0.0722
    z = r * 0.0193 + g * 0.1192 + b * 0.9505
    total = x + y + z
    if total == 0:
        return 0.3127, 0.3290
    return x / total, y / total


def xy_to_rgb(x: float, y: float) -> tuple[float, float, float]:
    """Convert CIE xy to a normalized RGB color."""
    y = max(y, 1e-6)
    cx, cy, cz = x / y, 1.0, (1 - x - y) / y
    r = cx * 3.2406 - cy * 1.5372 - cz * 0.4986
    g = -cx * 0.9689 + cy * 1.8758 + cz * 0.0415
    b = cx * 0.0557 - cy * 0.2040 + cz * 1.0570
    rgb = [_gamma_compress(max(c, 0.0)) for c in (r, g, b)]
    peak = max(rgb) or 1.0
    return tuple(c / peak for c in rgb)


def led_to_dp(charging, trigger, on_off, level, cur_x, cur_y) -> t.SerializableBytes:
    """Build the LED datapoint payload."""
    rgb = (0, 0, 0)
    if (on_off is None or bool(on_off)) and (level is None or level > 0):
        x = (cur_x if cur_x is not None else 20493) / 65535
        y = (cur_y if cur_y is not None else 21561) / 65535
        scale = (254 if level is None else min(level, 254)) / 254 * 255
        rgb = tuple(round(c * scale) for c in xy_to_rgb(x, y))
    return t.SerializableBytes(bytes([int(charging or 0), int(trigger or 0), *rgb]))


def timer_to_dp(action, duration) -> t.SerializableBytes:
    """Build the countdown timer datapoint payload."""
    a = int(action or 0)
    d = 0 if a == 0 else int(duration or 0)
    return t.SerializableBytes(bytes([a]) + d.to_bytes(4, "big"))


def program_to_dp(forever, repeat, ret, ret_pos, count, *slots) -> t.SerializableBytes:
    """Build the program datapoint payload."""
    rep = 0xFFFF if forever else max(1, min(int(repeat or 1), 0xFFFE))
    pos = int(ret_pos or 0) if (ret is None or bool(ret)) else 0xFF
    n = max(0, min(int(count or 0), FINGERBOT_PRO_PROGRAM_SLOTS))
    out = bytearray([rep >> 8, rep & 0xFF, pos, n])
    for i in range(n):
        p = int(slots[i * 2] or 0)
        d = int(slots[i * 2 + 1] or 0)
        out += bytes([p, d >> 8, d & 0xFF])
    return t.SerializableBytes(bytes(out))


FINGERBOT_PRO_PROGRAM_ATTRS = [
    "program_repeat_forever",
    "program_repeat",
    "program_return",
    "program_return_position",
    "program_step_count",
] + [
    f"program_step_{i}_{f}"
    for i in range(1, FINGERBOT_PRO_PROGRAM_SLOTS + 1)
    for f in ("position", "delay")
]


class FingerBotProMCUCluster(TuyaMCUCluster):
    """Tuya MCU cluster with the Fingerbot Pro raw datapoint handling."""

    def tuya_mcu_command(self, cluster_data: TuyaClusterData):
        """Keep the timer duration local until an action is sent."""
        if (
            cluster_data.endpoint_id == 1
            and cluster_data.cluster_attr == "timer_duration"
        ):
            self.update_attribute("timer_duration", cluster_data.attr_value)
            return
        super().tuya_mcu_command(cluster_data)

    def _dp_led_update(self, datapoint) -> None:
        """Handle LED datapoint reports."""
        raw = bytes(datapoint.data.payload)
        if len(raw) < 5:
            return
        for name, enum_cls, value in (
            ("led_charging_effect", FingerBotProChargingEffect, raw[0]),
            ("led_trigger_effect", FingerBotProTriggerEffect, raw[1]),
        ):
            with contextlib.suppress(ValueError):
                self.update_attribute(name, enum_cls(value))
        ep = self.endpoint.device.endpoints[FINGERBOT_PRO_LED_EP]
        r, g, b = raw[2], raw[3], raw[4]
        if r == g == b == 0:
            ep.on_off.update_attribute("on_off", False)
            return
        x, y = rgb_to_xy(r, g, b)
        ep.on_off.update_attribute("on_off", True)
        ep.level.update_attribute(
            "current_level", max(1, round(max(r, g, b) / 255 * 254))
        )
        ep.light_color.update_attribute("current_x", round(x * 65535))
        ep.light_color.update_attribute("current_y", round(y * 65535))

    def _dp_timer_update(self, datapoint) -> None:
        """Handle countdown timer datapoint reports."""
        raw = bytes(datapoint.data.payload)
        if len(raw) < 5:
            return
        try:
            self.update_attribute("timer_action", FingerBotProTimerAction(raw[0]))
        except ValueError:
            return
        if raw[0] != 0:
            self.update_attribute("timer_duration", int.from_bytes(raw[1:5], "big"))

    def _dp_program_update(self, datapoint) -> None:
        """Handle program datapoint reports."""
        raw = bytes(datapoint.data.payload)
        if len(raw) < 4:
            return
        repeat = int.from_bytes(raw[0:2], "big")
        self.update_attribute("program_repeat_forever", repeat == 0xFFFF)
        if repeat != 0xFFFF:
            self.update_attribute("program_repeat", repeat)
        self.update_attribute("program_return", raw[2] != 0xFF)
        if raw[2] != 0xFF:
            self.update_attribute("program_return_position", raw[2])
        count = min(raw[3], FINGERBOT_PRO_PROGRAM_SLOTS)
        self.update_attribute("program_step_count", count)
        for i in range(count):
            o = 4 + i * 3
            if o + 3 > len(raw):
                break
            self.update_attribute(f"program_step_{i + 1}_position", raw[o])
            self.update_attribute(
                f"program_step_{i + 1}_delay", int.from_bytes(raw[o + 1 : o + 3], "big")
            )


class FingerBotProLedColor(Color, TuyaLocalCluster):
    """LED color on the Tuya MCU, exposed as an XY color cluster."""

    _CONSTANT_ATTRIBUTES = {
        Color.AttributeDefs.color_capabilities.id: Color.ColorCapabilities.XY_attributes,
        Color.AttributeDefs.color_mode.id: Color.ColorMode.X_and_Y,
        Color.AttributeDefs.options.id: Color.Options.Execute_if_off,
    }

    async def command(
        self,
        command_id: foundation.GeneralCommand | int | t.uint8_t,
        *args,
        manufacturer: int | t.uint16_t | None = None,
        expect_reply: bool = True,
        tsn: int | t.uint8_t | None = None,
        **kwargs: Any,
    ):
        """Translate color commands into the LED datapoint."""
        if command_id == Color.ServerCommandDefs.move_to_color.id:
            color_x = kwargs.get("color_x", args[0] if args else None)
            color_y = kwargs.get("color_y", args[1] if len(args) > 1 else None)
            self.update_attribute("current_x", color_x)
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                TuyaClusterData(
                    endpoint_id=self.endpoint.endpoint_id,
                    cluster_name=self.ep_attribute,
                    cluster_attr="current_y",
                    attr_value=color_y,
                    expect_reply=expect_reply,
                    manufacturer=manufacturer,
                ),
            )
            status = foundation.Status.SUCCESS
        else:
            status = foundation.Status.UNSUP_CLUSTER_COMMAND
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(command_id=command_id, status=status)


def _mcu(name: str) -> DPToAttributeMapping:
    """Map a datapoint to a Tuya MCU cluster attribute."""
    return DPToAttributeMapping(FINGERBOT_PRO_MCU, name)


def _led(ep_attribute: str, name: str) -> DPToAttributeMapping:
    """Map a datapoint to an LED endpoint attribute."""
    return DPToAttributeMapping(ep_attribute, name, endpoint_id=FINGERBOT_PRO_LED_EP)


FINGERBOT_PRO_RW = (
    foundation.ZCLAttributeAccess.Read | foundation.ZCLAttributeAccess.Write
)

fingerbot_pro_builder = (
    TuyaQuirkBuilder("_TZ3210_0x3s31ks", "TS0001")
    .tuya_enchantment()
    .replaces_endpoint(1, device_type=zha.DeviceType.ON_OFF_PLUG_IN_UNIT)
    .command_button(
        "toggle",
        OnOff.cluster_id,
        entity_type=EntityType.STANDARD,
        translation_key="click",
        fallback_name="Click",
    )
    .tuya_enum(
        dp_id=101,
        attribute_name="operating_mode",
        enum_class=FingerBotProOperatingMode,
        entity_type=EntityType.STANDARD,
        translation_key="operating_mode",
        fallback_name="Operating mode",
    )
    .tuya_number(
        dp_id=102,
        attribute_name="down_position",
        type=t.uint16_t,
        min_value=51,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        translation_key="down_position",
        fallback_name="Down position",
    )
    .tuya_number(
        dp_id=106,
        attribute_name="up_position",
        type=t.uint16_t,
        min_value=0,
        max_value=50,
        step=1,
        unit=PERCENTAGE,
        translation_key="up_position",
        fallback_name="Up position",
    )
    .tuya_number(
        dp_id=103,
        attribute_name="hold_time",
        type=t.uint16_t,
        min_value=0,
        max_value=10,
        step=1,
        unit=UnitOfTime.SECONDS,
        translation_key="hold_time",
        fallback_name="Hold time (Click mode)",
    )
    .tuya_enum(
        dp_id=104,
        attribute_name="switch_direction",
        enum_class=FingerBotProSwitchDirection,
        translation_key="switch_direction",
        fallback_name="Switch direction",
    )
    .tuya_switch(
        dp_id=107,
        attribute_name="touch_button_control",
        translation_key="touch_button_control",
        fallback_name="Touch button control",
    )
    .tuya_switch(
        dp_id=121,
        attribute_name="adaptive_movement",
        translation_key="adaptive_movement",
        fallback_name="Adaptive movement",
    )
    .tuya_number(
        dp_id=119,
        attribute_name="arm_resistance",
        type=t.uint16_t,
        min_value=10,
        max_value=20,
        step=1,
        translation_key="arm_resistance",
        fallback_name="Arm resistance",
    )
    .tuya_number(
        dp_id=122,
        attribute_name="arm_gain_compensation",
        type=t.uint16_t,
        min_value=70,
        max_value=120,
        step=1,
        translation_key="arm_gain_compensation",
        fallback_name="Arm gain compensation",
    )
    .tuya_battery(dp_id=105, battery_type=BatterySize.Built_in, battery_qty=1)
    .tuya_enum(
        dp_id=118,
        attribute_name="charge_status",
        enum_class=FingerBotProChargeStatus,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Report,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="charge_status",
        fallback_name="Charge status",
    )
    .tuya_sensor(
        dp_id=111,
        attribute_name="total_movement",
        type=t.uint32_t,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="total_movement",
        fallback_name="Total movement",
    )
    .tuya_attribute(
        dp_id=117, attribute_name="calibrate", type=t.Bool, access=FINGERBOT_PRO_RW
    )
    .tuya_attribute(
        dp_id=201,
        attribute_name="calibrate_start",
        type=t.Bool,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_dp_multi(
        117,
        [_mcu("calibrate"), _mcu("calibrate_start")],
        dp_converter=lambda calibrate, _start: t.Bool(not bool(calibrate)),
    )
    .write_attr_button(
        attribute_name="calibrate_start",
        attribute_value=1,
        cluster_id=TUYA_CLUSTER_ID,
        translation_key="calibrate",
        fallback_name="Calibrate",
    )
    .tuya_attribute(
        dp_id=112,
        attribute_name="timer_action",
        type=FingerBotProTimerAction,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_attribute(
        dp_id=200,
        attribute_name="timer_duration",
        type=t.uint32_t,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_dp_multi(
        112,
        [_mcu("timer_action"), _mcu("timer_duration")],
        dp_handler="_dp_timer_update",
        dp_converter=timer_to_dp,
    )
    .number(
        attribute_name="timer_duration",
        cluster_id=TUYA_CLUSTER_ID,
        min_value=0,
        max_value=86400,
        step=1,
        unit=UnitOfTime.SECONDS,
        mode="box",
        entity_type=EntityType.STANDARD,
        translation_key="timer_duration",
        fallback_name="Timer duration",
    )
    .enum(
        attribute_name="timer_action",
        enum_class=FingerBotProTimerAction,
        cluster_id=TUYA_CLUSTER_ID,
        entity_type=EntityType.STANDARD,
        translation_key="timer_action",
        fallback_name="Timer action",
    )
    .adds_endpoint(
        FINGERBOT_PRO_LED_EP, device_type=zha.DeviceType.COLOR_DIMMABLE_LIGHT
    )
    .adds(TuyaOnOff, endpoint_id=FINGERBOT_PRO_LED_EP)
    .adds(TuyaLevelControl, endpoint_id=FINGERBOT_PRO_LED_EP)
    .adds(FingerBotProLedColor, endpoint_id=FINGERBOT_PRO_LED_EP)
    .removes_entity(
        EntityFilter(endpoint_id=FINGERBOT_PRO_LED_EP, platform=EntityPlatform.NUMBER),
        EntityFilter(endpoint_id=FINGERBOT_PRO_LED_EP, platform=EntityPlatform.SELECT),
    )
    .change_entity_metadata(
        endpoint_id=FINGERBOT_PRO_LED_EP,
        function=lambda entity: entity.PLATFORM == "light",
        new_translation_key="led_color",
        new_fallback_name="LED color",
    )
    .tuya_attribute(
        dp_id=140,
        attribute_name="led_charging_effect",
        type=FingerBotProChargingEffect,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_attribute(
        dp_id=141,
        attribute_name="led_trigger_effect",
        type=FingerBotProTriggerEffect,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_dp_multi(
        140,
        [
            _mcu("led_charging_effect"),
            _mcu("led_trigger_effect"),
            _led(OnOff.ep_attribute, "on_off"),
            _led(LevelControl.ep_attribute, "current_level"),
            _led(Color.ep_attribute, "current_x"),
            _led(Color.ep_attribute, "current_y"),
        ],
        dp_handler="_dp_led_update",
        dp_converter=led_to_dp,
    )
    .enum(
        attribute_name="led_trigger_effect",
        enum_class=FingerBotProTriggerEffect,
        cluster_id=TUYA_CLUSTER_ID,
        translation_key="led_trigger_effect",
        fallback_name="LED trigger effect",
    )
    .enum(
        attribute_name="led_charging_effect",
        enum_class=FingerBotProChargingEffect,
        cluster_id=TUYA_CLUSTER_ID,
        translation_key="led_charging_effect",
        fallback_name="LED charging effect",
    )
    .tuya_attribute(
        dp_id=202,
        attribute_name="program_repeat_forever",
        type=t.Bool,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_attribute(
        dp_id=109,
        attribute_name="program_repeat",
        type=t.uint16_t,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_attribute(
        dp_id=203, attribute_name="program_return", type=t.Bool, access=FINGERBOT_PRO_RW
    )
    .tuya_attribute(
        dp_id=204,
        attribute_name="program_return_position",
        type=t.uint8_t,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_attribute(
        dp_id=205,
        attribute_name="program_step_count",
        type=t.uint8_t,
        access=FINGERBOT_PRO_RW,
    )
    .tuya_dp_multi(
        109,
        [_mcu(name) for name in FINGERBOT_PRO_PROGRAM_ATTRS],
        dp_handler="_dp_program_update",
        dp_converter=program_to_dp,
    )
    .switch(
        attribute_name="program_repeat_forever",
        cluster_id=TUYA_CLUSTER_ID,
        translation_key="program_repeat_forever",
        fallback_name="Program repeat forever",
    )
    .number(
        attribute_name="program_repeat",
        cluster_id=TUYA_CLUSTER_ID,
        min_value=1,
        max_value=65534,
        step=1,
        mode="box",
        translation_key="program_repeat",
        fallback_name="Program repeat count",
    )
    .switch(
        attribute_name="program_return",
        cluster_id=TUYA_CLUSTER_ID,
        translation_key="program_return",
        fallback_name="Program return",
    )
    .number(
        attribute_name="program_return_position",
        cluster_id=TUYA_CLUSTER_ID,
        min_value=0,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        translation_key="program_return_position",
        fallback_name="Program return position",
    )
    .number(
        attribute_name="program_step_count",
        cluster_id=TUYA_CLUSTER_ID,
        min_value=0,
        max_value=FINGERBOT_PRO_PROGRAM_SLOTS,
        step=1,
        translation_key="program_step_count",
        fallback_name="Program step count",
    )
)

for i in range(1, FINGERBOT_PRO_PROGRAM_SLOTS + 1):
    (
        fingerbot_pro_builder.tuya_attribute(
            dp_id=205 + i * 2 - 1,
            attribute_name=f"program_step_{i}_position",
            type=t.uint8_t,
            access=FINGERBOT_PRO_RW,
        )
        .tuya_attribute(
            dp_id=205 + i * 2,
            attribute_name=f"program_step_{i}_delay",
            type=t.uint16_t,
            access=FINGERBOT_PRO_RW,
        )
        .number(
            attribute_name=f"program_step_{i}_position",
            cluster_id=TUYA_CLUSTER_ID,
            min_value=0,
            max_value=100,
            step=1,
            unit=PERCENTAGE,
            translation_key=f"program_step_{i}_position",
            fallback_name=f"Program step {i} position",
        )
        .number(
            attribute_name=f"program_step_{i}_delay",
            cluster_id=TUYA_CLUSTER_ID,
            min_value=0,
            max_value=65535,
            step=1,
            unit=UnitOfTime.SECONDS,
            mode="box",
            translation_key=f"program_step_{i}_delay",
            fallback_name=f"Program step {i} delay",
        )
    )

fingerbot_pro_builder.add_to_registry(
    replacement_cluster=FingerBotProMCUCluster, mcu_write_command=TUYA_SEND_DATA
)
