"""Third Reality plug devices."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.clusters.general import Basic
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    PERCENTAGE,
    NumberDeviceClass,
    QuirkBuilder,
    UnitOfPower,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster


class BasicClusterWithLedGen3(CustomCluster, Basic):
    """Basic cluster with red LED brightness custom attribute."""

    class AttributeDefs(Basic.AttributeDefs):
        """Attribute definitions."""

        # Red LED brightness adjustment
        red_led_brightness: Final = ZCLAttributeDef(
            id=0xFF01,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )


class ThirdRealityPlugCluster(CustomCluster):
    """Third Reality's plug private cluster."""

    cluster_id = 0xFF03

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        # reset the accumulated power of the plug
        reset_total_energy: Final = ZCLAttributeDef(
            id=0x0000,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )

        # turn off delay
        countdown_to_turn_off: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.uint16_t,
            manufacturer_code=0x1407,
        )

        # turn on delay
        countdown_to_turn_on: Final = ZCLAttributeDef(
            id=0x0002,
            type=t.uint16_t,
            manufacturer_code=0x1407,
        )

        # disable onoff
        metering_only_mode: Final = ZCLAttributeDef(
            id=0x0050,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )
        # overload protection
        overload_protection: Final = ZCLAttributeDef(
            id=0x0060,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )


class ThirdRealityPlugClusterGen2(CustomCluster):
    """Third Reality's plug private cluster."""

    cluster_id = 0xFF03

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        # LED brightness adjustment
        red_led_brightness: Final = ZCLAttributeDef(
            id=0x0010,
            type=t.uint8_t,
            manufacturer_code=0x1233,
        )

        # reset the accumulated power of the plug
        reset_total_energy: Final = ZCLAttributeDef(
            id=0x0000,
            type=t.uint8_t,
            manufacturer_code=0x1233,
        )

        # turn off delay
        countdown_to_turn_off: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.uint16_t,
            manufacturer_code=0x1233,
        )

        # turn on delay
        countdown_to_turn_on: Final = ZCLAttributeDef(
            id=0x0002,
            type=t.uint16_t,
            manufacturer_code=0x1233,
        )


class ThirdRealityPlugClusterGen3(CustomCluster):
    """Third Reality's plug gen3 private cluster."""

    cluster_id = 0xFF03

    class AttributeDefs(BaseAttributeDefs):
        """Define the attributes of a private cluster."""

        # reset the accumulated power of the plug
        reset_total_energy: Final = ZCLAttributeDef(
            id=0x0000,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )

        # turn off delay
        countdown_to_turn_off: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.uint16_t,
            manufacturer_code=0x1407,
        )

        # turn on delay
        countdown_to_turn_on: Final = ZCLAttributeDef(
            id=0x0002,
            type=t.uint16_t,
            manufacturer_code=0x1407,
        )

        # power rise threshold
        power_rise_threshold: Final = ZCLAttributeDef(
            id=0x0040,
            type=t.uint16_t,
            manufacturer_code=0x1407,
        )

        # power drop threshold
        power_drop_threshold: Final = ZCLAttributeDef(
            id=0x0041,
            type=t.uint16_t,
            manufacturer_code=0x1407,
        )
        # disable onoff
        metering_only_mode: Final = ZCLAttributeDef(
            id=0x0050,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )
        # overload protection
        overload_protection: Final = ZCLAttributeDef(
            id=0x0060,
            type=t.uint8_t,
            manufacturer_code=0x1407,
        )


# single outlet plugs
(
    QuirkBuilder("Third Reality, Inc", "3RSP02028BZ")
    .applies_to("Third Reality, Inc", "3RSPE01044BZ")
    .replaces(ThirdRealityPlugClusterGen2)
    # These three entities existed before the cluster attributes were renamed,
    # so their unique_id_suffix is pinned to the old attribute names to avoid
    # orphaning existing HA entities (the default suffix is the attribute name).
    .write_attr_button(
        attribute_name=ThirdRealityPlugClusterGen2.AttributeDefs.reset_total_energy.name,
        attribute_value=0x01,  # 1 reset total energy
        cluster_id=ThirdRealityPlugClusterGen2.cluster_id,
        unique_id_suffix="reset_summation_delivered",
        translation_key="reset_total_energy",
        fallback_name="Reset total energy",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen2.AttributeDefs.countdown_to_turn_off.name,
        cluster_id=ThirdRealityPlugClusterGen2.cluster_id,
        unique_id_suffix="on_to_off_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_off",
        fallback_name="Countdown to turn off",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen2.AttributeDefs.countdown_to_turn_on.name,
        cluster_id=ThirdRealityPlugClusterGen2.cluster_id,
        unique_id_suffix="off_to_on_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_on",
        fallback_name="Countdown to turn on",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen2.AttributeDefs.red_led_brightness.name,
        cluster_id=ThirdRealityPlugClusterGen2.cluster_id,
        unique_id_suffix="red_led_brightness",
        endpoint_id=1,
        min_value=0,
        max_value=100,
        mode="box",
        unit=PERCENTAGE,
        translation_key="red_led_brightness",
        fallback_name="Red LED brightness",
    )
    .add_to_registry()
)


(
    QuirkBuilder("Third Reality, Inc", "3RSP02064Z")
    .applies_to("Third Reality, Inc", "3RSPU01080Z")
    .applies_to("Third Reality, Inc", "3RSPE02065Z")
    .applies_to("Third Reality, Inc", "3RSP0186Z")
    .applies_to("Third Reality, Inc", "3RSPJ0187Z")
    .replaces(ThirdRealityPlugClusterGen3)
    .replaces(BasicClusterWithLedGen3)
    # The reset/countdown entities existed (for 3RSP02064Z/3RSPU01080Z/3RSPE02065Z)
    # before the cluster attributes were renamed, so their unique_id_suffix is
    # pinned to the old attribute names to avoid orphaning existing HA entities.
    .write_attr_button(
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.reset_total_energy.name,
        attribute_value=0x01,  # 1 reset total energy
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        unique_id_suffix="reset_summation_delivered",
        translation_key="reset_total_energy",
        fallback_name="Reset total energy",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.countdown_to_turn_off.name,
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        unique_id_suffix="on_to_off_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_off",
        fallback_name="Countdown to turn off",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.countdown_to_turn_on.name,
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        unique_id_suffix="off_to_on_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_on",
        fallback_name="Countdown to turn on",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.power_rise_threshold.name,
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        unique_id_suffix="power_rise_threshold",
        endpoint_id=1,
        min_value=0,
        max_value=3277,
        mode="box",
        unit=UnitOfPower.WATT,
        device_class=NumberDeviceClass.POWER,
        translation_key="power_rise_threshold",
        fallback_name="Power rise threshold",
    )
    .number(
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.power_drop_threshold.name,
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        unique_id_suffix="power_drop_threshold",
        endpoint_id=1,
        min_value=0,
        max_value=3277,
        mode="box",
        unit=UnitOfPower.WATT,
        device_class=NumberDeviceClass.POWER,
        translation_key="power_drop_threshold",
        fallback_name="Power drop threshold",
    )
    .switch(
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.metering_only_mode.name,
        unique_id_suffix="metering_only_mode",
        translation_key="metering_only_mode",
        fallback_name="Metering only mode",
    )
    .switch(
        cluster_id=ThirdRealityPlugClusterGen3.cluster_id,
        attribute_name=ThirdRealityPlugClusterGen3.AttributeDefs.overload_protection.name,
        unique_id_suffix="overload_protection",
        translation_key="overload_protection",
        fallback_name="Enable overload protection",
    )
    .number(
        attribute_name=BasicClusterWithLedGen3.AttributeDefs.red_led_brightness.name,
        cluster_id=BasicClusterWithLedGen3.cluster_id,
        unique_id_suffix="red_led_brightness",
        endpoint_id=1,
        min_value=0,
        max_value=100,
        mode="box",
        unit=PERCENTAGE,
        translation_key="red_led_brightness",
        fallback_name="Red LED brightness",
    )
    .add_to_registry()
)

# double outlet plugs
(
    QuirkBuilder("Third Reality, Inc", "3RDP01072Z")
    .replaces(ThirdRealityPlugCluster, endpoint_id=1)
    .replaces(ThirdRealityPlugCluster, endpoint_id=2)
    .replaces(BasicClusterWithLedGen3)
    # Each outlet is a child device: ep1 is the left outlet, ep2 the right one
    .child_device(
        "left",
        endpoint_id=1,
        translation_key="left",
        fallback_name="Left",
    )
    .child_device(
        "right",
        endpoint_id=2,
        translation_key="right",
        fallback_name="Right",
    )
    # The reset/countdown entities existed before the cluster attributes were
    # renamed; their unique_id_suffix is pinned to the old attribute names
    # (distinguished per outlet by endpoint_id) to avoid orphaning existing
    # HA entities on 3RDP01072Z.
    .write_attr_button(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.reset_total_energy.name,
        attribute_value=0x01,  # 1 reset total energy
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="reset_summation_delivered",
        endpoint_id=1,
        translation_key="reset_total_energy",
        fallback_name="Reset total energy",
    )
    .write_attr_button(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.reset_total_energy.name,
        attribute_value=0x01,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="reset_summation_delivered",
        endpoint_id=2,
        translation_key="reset_total_energy",
        fallback_name="Reset total energy",
    )
    .switch(
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.metering_only_mode.name,
        unique_id_suffix="metering_only_mode",
        endpoint_id=1,
        translation_key="metering_only_mode",
        fallback_name="Metering only mode",
    )
    .switch(
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.metering_only_mode.name,
        unique_id_suffix="metering_only_mode",
        endpoint_id=2,
        translation_key="metering_only_mode",
        fallback_name="Metering only mode",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_off.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="on_to_off_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_off",
        fallback_name="Countdown to turn off",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_off.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="on_to_off_delay",
        endpoint_id=2,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_off",
        fallback_name="Countdown to turn off",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_on.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="off_to_on_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_on",
        fallback_name="Countdown to turn on",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_on.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="off_to_on_delay",
        endpoint_id=2,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_on",
        fallback_name="Countdown to turn on",
    )
    .number(
        attribute_name=BasicClusterWithLedGen3.AttributeDefs.red_led_brightness.name,
        cluster_id=BasicClusterWithLedGen3.cluster_id,
        unique_id_suffix="red_led_brightness",
        endpoint_id=1,
        min_value=0,
        max_value=100,
        mode="box",
        unit=PERCENTAGE,
        translation_key="red_led_brightness",
        fallback_name="Red LED brightness",
    )
    .switch(
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.overload_protection.name,
        unique_id_suffix="overload_protection",
        endpoint_id=1,
        # Controls both outlets, so it stays on the main device
        child_device_id=None,
        translation_key="overload_protection",
        fallback_name="Enable overload protection",
    )
    .add_to_registry()
)
(
    QuirkBuilder("Third Reality, Inc", "3RWP01073Z")
    .applies_to("Third Reality, Inc", "3RWP2073Z")
    .replaces(ThirdRealityPlugCluster, endpoint_id=1)
    .replaces(ThirdRealityPlugCluster, endpoint_id=2)
    .replaces(BasicClusterWithLedGen3)
    # Each outlet is a child device: ep1 is the bottom outlet, ep2 the top one
    .child_device(
        "bottom",
        endpoint_id=1,
        translation_key="bottom",
        fallback_name="Bottom",
    )
    .child_device(
        "top",
        endpoint_id=2,
        translation_key="top",
        fallback_name="Top",
    )
    # The reset/countdown entities existed before the cluster attributes were
    # renamed; their unique_id_suffix is pinned to the old attribute names
    # (distinguished per outlet by endpoint_id) to avoid orphaning existing
    # HA entities on 3RWP01073Z.
    .write_attr_button(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.reset_total_energy.name,
        attribute_value=0x01,  # 1 reset total energy
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="reset_summation_delivered",
        endpoint_id=1,
        translation_key="reset_total_energy",
        fallback_name="Reset total energy",
    )
    .write_attr_button(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.reset_total_energy.name,
        attribute_value=0x01,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="reset_summation_delivered",
        endpoint_id=2,
        translation_key="reset_total_energy",
        fallback_name="Reset total energy",
    )
    .switch(
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.metering_only_mode.name,
        unique_id_suffix="metering_only_mode",
        endpoint_id=1,
        translation_key="metering_only_mode",
        fallback_name="Metering only mode",
    )
    .switch(
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.metering_only_mode.name,
        unique_id_suffix="metering_only_mode",
        endpoint_id=2,
        translation_key="metering_only_mode",
        fallback_name="Metering only mode",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_off.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="on_to_off_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_off",
        fallback_name="Countdown to turn off",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_off.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="on_to_off_delay",
        endpoint_id=2,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_off",
        fallback_name="Countdown to turn off",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_on.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="off_to_on_delay",
        endpoint_id=1,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_on",
        fallback_name="Countdown to turn on",
    )
    .number(
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.countdown_to_turn_on.name,
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        unique_id_suffix="off_to_on_delay",
        endpoint_id=2,
        min_value=0,
        max_value=65535,
        mode="box",
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        translation_key="countdown_to_turn_on",
        fallback_name="Countdown to turn on",
    )
    .number(
        attribute_name=BasicClusterWithLedGen3.AttributeDefs.red_led_brightness.name,
        cluster_id=BasicClusterWithLedGen3.cluster_id,
        unique_id_suffix="red_led_brightness",
        endpoint_id=1,
        min_value=0,
        max_value=100,
        mode="box",
        unit=PERCENTAGE,
        translation_key="red_led_brightness",
        fallback_name="Red LED brightness",
    )
    .switch(
        cluster_id=ThirdRealityPlugCluster.cluster_id,
        attribute_name=ThirdRealityPlugCluster.AttributeDefs.overload_protection.name,
        unique_id_suffix="overload_protection",
        endpoint_id=1,
        # Controls both outlets, so it stays on the main device
        child_device_id=None,
        translation_key="overload_protection",
        fallback_name="Enable overload protection",
    )
    .add_to_registry()
)
