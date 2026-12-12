"""Tuya TS0505B RGB+CCT light — the options Zigbee2MQTT exposes separately.

Covers ``_TZ3000_qd7hej8u``. The light itself is a plain ZCL device (OnOff,
Level, Color), so brightness, colour temperature and colour already work in
ZHA without a quirk.

Zigbee2MQTT also publishes three options for this model. All of them are
commands rather than attributes, and all of them are write-only (the Z2M
documentation states the value cannot be read), so they cannot become
``select`` or ``switch`` entities and are exposed as command buttons instead:

    effect                 Identify trigger_effect, values from the Z2M lookup
    do not disturb         Color tuyaDoNotDisturb (0xFA), a uint8 enable flag
    colour power-on state  Color tuyaOnStartUp (0xF9), mode 0/256/512

The Z2M ``colorloop`` and ``stop_colorloop`` effects are implemented there
with hue/saturation move commands rather than trigger_effect, so they are not
included here.
"""

from zigpy.types import LVList, uint8_t, uint16_t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import EffectIdentifier, EffectVariant, Identify
from zigpy.zcl.clusters.lighting import Color

from zhaquirks.tuya import CustomCluster
from zhaquirks.tuya.builder import TuyaQuirkBuilder


class TuyaLightingColorCtrl(CustomCluster, Color):
    """Color cluster with the Tuya private option commands."""

    class ServerCommandDefs(Color.ServerCommandDefs):
        """Command definitions."""

        tuya_on_start_up = foundation.ZCLCommandDef(
            id=0xF9,
            schema={"mode": uint16_t, "data": LVList[uint8_t]},
            manufacturer_code=None,
        )
        tuya_do_not_disturb = foundation.ZCLCommandDef(
            id=0xFA,
            schema={"enable": uint8_t},
            manufacturer_code=None,
        )


(
    TuyaQuirkBuilder("_TZ3000_qd7hej8u", "TS0505B")
    .replaces(TuyaLightingColorCtrl)
    .command_button(
        command_name=Identify.ServerCommandDefs.trigger_effect.name,
        cluster_id=Identify.cluster_id,
        command_args=(EffectIdentifier.Blink, EffectVariant.Default),
        translation_key="effect_blink",
        unique_id_suffix="effect_blink",
        fallback_name="Effect blink",
    )
    .command_button(
        command_name=Identify.ServerCommandDefs.trigger_effect.name,
        cluster_id=Identify.cluster_id,
        command_args=(EffectIdentifier.Breathe, EffectVariant.Default),
        translation_key="effect_breathe",
        unique_id_suffix="effect_breathe",
        fallback_name="Effect breathe",
    )
    .command_button(
        command_name=Identify.ServerCommandDefs.trigger_effect.name,
        cluster_id=Identify.cluster_id,
        command_args=(EffectIdentifier.Okay, EffectVariant.Default),
        translation_key="effect_okay",
        unique_id_suffix="effect_okay",
        fallback_name="Effect okay",
    )
    .command_button(
        command_name=Identify.ServerCommandDefs.trigger_effect.name,
        cluster_id=Identify.cluster_id,
        command_args=(EffectIdentifier.Channel_change, EffectVariant.Default),
        translation_key="effect_channel_change",
        unique_id_suffix="effect_channel_change",
        fallback_name="Effect channel change",
    )
    .command_button(
        command_name=Identify.ServerCommandDefs.trigger_effect.name,
        cluster_id=Identify.cluster_id,
        command_args=(EffectIdentifier.Finish_effect, EffectVariant.Default),
        translation_key="effect_finish",
        unique_id_suffix="effect_finish",
        fallback_name="Effect finish",
    )
    .command_button(
        command_name=Identify.ServerCommandDefs.trigger_effect.name,
        cluster_id=Identify.cluster_id,
        command_args=(EffectIdentifier.Stop_effect, EffectVariant.Default),
        translation_key="effect_stop",
        unique_id_suffix="effect_stop",
        fallback_name="Effect stop",
    )
    .command_button(
        command_name="tuya_do_not_disturb",
        cluster_id=Color.cluster_id,
        command_args=(1,),
        translation_key="do_not_disturb_on",
        unique_id_suffix="do_not_disturb_on",
        fallback_name="Do not disturb on",
    )
    .command_button(
        command_name="tuya_do_not_disturb",
        cluster_id=Color.cluster_id,
        command_args=(0,),
        translation_key="do_not_disturb_off",
        unique_id_suffix="do_not_disturb_off",
        fallback_name="Do not disturb off",
    )
    .command_button(
        command_name="tuya_on_start_up",
        cluster_id=Color.cluster_id,
        command_args=(0, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        translation_key="color_power_on_initial",
        unique_id_suffix="color_power_on_initial",
        fallback_name="Colour power-on initial",
    )
    .command_button(
        command_name="tuya_on_start_up",
        cluster_id=Color.cluster_id,
        command_args=(256, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        translation_key="color_power_on_previous",
        unique_id_suffix="color_power_on_previous",
        fallback_name="Colour power-on previous",
    )
    .command_button(
        command_name="tuya_on_start_up",
        cluster_id=Color.cluster_id,
        command_args=(512, [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        translation_key="color_power_on_customized",
        unique_id_suffix="color_power_on_customized",
        fallback_name="Colour power-on customized",
    )
    .add_to_registry()
)
