"""Tuya vibration sensors."""

import zigpy.types as t
from zigpy.zcl import foundation

from zhaquirks.builder import EntityType
from zhaquirks.tuya import TUYA_CLUSTER_ID, TuyaPowerConfigurationCluster2AAA
from zhaquirks.tuya.builder import TuyaQuirkBuilder


class TuyaVibrationSensitivity(t.enum8):
    """Tuya vibration sensitivity enum."""

    Low = 0x00
    Medium = 0x01
    High = 0x02


# NOUS E14 vibration sensor with siren
(
    TuyaQuirkBuilder("_TZE284_7trh4ihp", "TS0601")
    .applies_to("_TZE2841000000_7trh4ihp", "TS0601")
    .tuya_vibration(dp_id=1)
    .tuya_dp(
        dp_id=3,
        ep_attribute=TuyaPowerConfigurationCluster2AAA.ep_attribute,
        attribute_name="battery_percentage_remaining",
        converter=lambda x: {0: 10, 1: 100, 2: 200}[x],
    )
    .adds(TuyaPowerConfigurationCluster2AAA)
    .tuya_enum(
        dp_id=101,
        attribute_name="sensitivity",
        enum_class=TuyaVibrationSensitivity,
        translation_key="detection_sensitivity",
        fallback_name="Detection sensitivity",
    )
    .tuya_dp_attribute(
        dp_id=102,
        attribute_name="dismiss_alarm",
        type=t.enum8,
        access=foundation.ZCLAttributeAccess.Write,
    )
    .write_attr_button(
        attribute_name="dismiss_alarm",
        attribute_value=0x00,  # 0 stops the siren for the current alarm
        cluster_id=TUYA_CLUSTER_ID,
        entity_type=EntityType.STANDARD,
        translation_key="reset_alarm",
        fallback_name="Reset alarm",
    )
    .tuya_switch(
        dp_id=103,
        attribute_name="mute_siren",
        translation_key="mute_siren",
        fallback_name="Mute siren",
    )
    .tuya_enchantment(data_query_spell=True)
    .skip_configuration()
    .add_to_registry()
)
