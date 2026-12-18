"""Third Reality Zigbee kitchen scale."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks.builder import (
    QuirkBuilder,
    ReportingConfig,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfMass,
)
from zhaquirks.clusters import CustomCluster

# private_unit value for pound:ounce mode (0 is grams)
UNIT_POUND_OUNCE = 1


def format_pound_ounce(total_oz_x10: int) -> str:
    """Format a weight in tenths of an ounce as pounds and ounces.

    E.g. 247 (24.7 oz) becomes "1lb 8.7oz" and -247 becomes "-1lb 8.7oz".
    """
    sign = "-" if total_oz_x10 < 0 else ""
    # 1 lb = 16 oz = 160 tenths of an ounce
    lb, oz_x10 = divmod(abs(total_oz_x10), 160)
    return f"{sign}{lb}lb {oz_x10 / 10:.1f}oz"


class ThirdRealityScaleCluster(CustomCluster):
    """Third Reality kitchen scale private cluster."""

    cluster_id = 0xFF0C

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions for the scale cluster."""

        scale_val: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.int16s,
            is_manufacturer_specific=False,
        )

        display_val: Final = ZCLAttributeDef(
            id=0x0002,
            type=t.int16s,
            is_manufacturer_specific=False,
        )

        private_status: Final = ZCLAttributeDef(
            id=0x0003,
            type=t.uint8_t,
            is_manufacturer_specific=False,
        )
        private_unit: Final = ZCLAttributeDef(
            id=0x0004,
            type=t.uint8_t,
            is_manufacturer_specific=False,
        )

        target_val: Final = ZCLAttributeDef(
            id=0x0005,
            type=t.uint16_t,
            is_manufacturer_specific=False,
        )

    class ServerCommandDefs(BaseCommandDefs):
        """Server command definitions for the scale cluster."""

        tare: Final = ZCLCommandDef(
            id=0x00,
            schema={},
            is_manufacturer_specific=False,
        )
        start_report: Final = ZCLCommandDef(
            id=0x01,
            schema={},
            is_manufacturer_specific=False,
        )
        stop_report: Final = ZCLCommandDef(
            id=0x02,
            schema={},
            is_manufacturer_specific=False,
        )
        set_target_val: Final = ZCLCommandDef(
            id=0x03,
            schema={"target_val": t.uint8_t},
            is_manufacturer_specific=False,
        )
        convert_gram_to_pound_ounce: Final = ZCLCommandDef(
            id=0x04,
            schema={},
            is_manufacturer_specific=False,
        )

    def _update_attribute(self, attrid, value):
        """Convert display_val to a pounds and ounces string when in lb:oz mode."""
        # The unit is read from the attribute cache, which zigpy restores after a
        # restart, so the conversion doesn't depend on in-memory state.
        if (
            attrid == self.AttributeDefs.display_val.id
            and isinstance(value, int)
            and self.get(self.AttributeDefs.private_unit.id) == UNIT_POUND_OUNCE
        ):
            # In lb:oz mode the firmware reports the weight in tenths of an ounce
            value = format_pound_ounce(value)

        super()._update_attribute(attrid, value)


(
    QuirkBuilder("Third Reality, Inc", "3RKS030Z")
    .replaces(ThirdRealityScaleCluster)
    .sensor(
        attribute_name=ThirdRealityScaleCluster.AttributeDefs.scale_val.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfMass.GRAMS,
        reporting_config=ReportingConfig(
            min_interval=0, max_interval=3600, reportable_change=1
        ),
        translation_key="scale_weight",
        fallback_name="Weight",
    )
    .sensor(
        attribute_name=ThirdRealityScaleCluster.AttributeDefs.display_val.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        translation_key="scale_weight_lb_oz",
        fallback_name="Weight in pounds and ounces",
    )
    .command_button(
        command_name=ThirdRealityScaleCluster.ServerCommandDefs.tare.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        translation_key="scale_tare",
        fallback_name="Tare",
    )
    .command_button(
        command_name=ThirdRealityScaleCluster.ServerCommandDefs.start_report.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        translation_key="scale_start_report",
        fallback_name="Start report",
    )
    .command_button(
        command_name=ThirdRealityScaleCluster.ServerCommandDefs.stop_report.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        translation_key="scale_stop_report",
        fallback_name="Stop report",
    )
    .number(
        attribute_name=ThirdRealityScaleCluster.AttributeDefs.target_val.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        min_value=0,
        max_value=65535,
        step=1,
        translation_key="set_target_val",
        fallback_name="Set target value",
    )
    .command_button(
        command_name=ThirdRealityScaleCluster.ServerCommandDefs.convert_gram_to_pound_ounce.name,
        cluster_id=ThirdRealityScaleCluster.cluster_id,
        translation_key="scale_convert_unit",
        fallback_name="Convert gram to pound ounce",
    )
    .add_to_registry()
)
