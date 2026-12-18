"""Namron panel heater 400/600/800/1000 W (540139X)."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.foundation import ZCLAttributeDef

from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
    UnitOfTemperature,
)
from zhaquirks.clusters import CustomCluster

# The heaters report manufacturer code 0x1224 (Shenzhen Sunricher) in their
# node descriptor. The Sunricher attributes below live in the standard
# Thermostat cluster and are read and written with that manufacturer code.
# Attribute IDs, types and value meanings follow zigbee-herdsman-converters
# (src/devices/namron.ts and src/lib/namron.ts, model 540139X).


class NamronPowerUpStatus(t.enum8):
    """Mode the heater starts in after a power cut."""

    Manual = 0x00
    Last_state = 0x01


class NamronPanelHeaterThermostat(CustomCluster, Thermostat):
    """Thermostat cluster with the Namron (Sunricher) panel heater attributes."""

    class AttributeDefs(Thermostat.AttributeDefs):
        """Attribute definitions."""

        display_brightness: Final = ZCLAttributeDef(
            id=0x1000,
            type=t.enum8,
            is_manufacturer_specific=True,
        )
        display_auto_off: Final = ZCLAttributeDef(
            id=0x1001,
            type=t.enum8,
            is_manufacturer_specific=True,
        )
        power_up_status: Final = ZCLAttributeDef(
            id=0x1004,
            type=NamronPowerUpStatus,
            is_manufacturer_specific=True,
        )
        window_open_detection: Final = ZCLAttributeDef(
            id=0x1009,
            type=t.enum8,
            is_manufacturer_specific=True,
        )
        hysteresis: Final = ZCLAttributeDef(
            id=0x100A,
            type=t.uint8_t,
            is_manufacturer_specific=True,
        )
        window_open: Final = ZCLAttributeDef(
            id=0x100B,
            type=t.enum8,
            access="rp",
            is_manufacturer_specific=True,
        )

    # The heaters answer UNSUPPORTED_ATTRIBUTE for the setpoint limits, so ZHA
    # falls back to 7-30 °C. The heater accepts 5-35 °C.
    _CONSTANT_ATTRIBUTES = {
        Thermostat.AttributeDefs.abs_min_heat_setpoint_limit.id: 500,
        Thermostat.AttributeDefs.abs_max_heat_setpoint_limit.id: 3500,
    }


SETTING_REPORTING = ReportingConfig(
    min_interval=0, max_interval=3600, reportable_change=1
)


(
    QuirkBuilder("NAMRON AS", "5401392")
    .applies_to("NAMRON AS", "5401393")
    .applies_to("NAMRON AS", "5401394")
    .applies_to("NAMRON AS", "5401395")
    .applies_to("NAMRON AS", "5401396")
    .applies_to("NAMRON AS", "5401397")
    .applies_to("NAMRON AS", "5401398")
    .applies_to("NAMRON AS", "5401399")
    .replaces(NamronPanelHeaterThermostat)
    .switch(
        attribute_name=NamronPanelHeaterThermostat.AttributeDefs.window_open_detection.name,
        cluster_id=NamronPanelHeaterThermostat.cluster_id,
        reporting_config=SETTING_REPORTING,
        translation_key="window_detection",
        fallback_name="Open window detection",
    )
    .binary_sensor(
        attribute_name=NamronPanelHeaterThermostat.AttributeDefs.window_open.name,
        cluster_id=NamronPanelHeaterThermostat.cluster_id,
        device_class=BinarySensorDeviceClass.WINDOW,
        reporting_config=SETTING_REPORTING,
        entity_type=EntityType.STANDARD,
        fallback_name="Open window",
    )
    .number(
        attribute_name=NamronPanelHeaterThermostat.AttributeDefs.hysteresis.name,
        cluster_id=NamronPanelHeaterThermostat.cluster_id,
        min_value=0.5,
        max_value=2.0,
        step=0.1,
        multiplier=0.1,
        unit=UnitOfTemperature.CELSIUS,
        reporting_config=SETTING_REPORTING,
        translation_key="hysteresis",
        fallback_name="Hysteresis",
    )
    .number(
        attribute_name=NamronPanelHeaterThermostat.AttributeDefs.display_brightness.name,
        cluster_id=NamronPanelHeaterThermostat.cluster_id,
        min_value=1,
        max_value=7,
        step=1,
        reporting_config=SETTING_REPORTING,
        translation_key="display_brightness",
        fallback_name="Display brightness",
    )
    .switch(
        attribute_name=NamronPanelHeaterThermostat.AttributeDefs.display_auto_off.name,
        cluster_id=NamronPanelHeaterThermostat.cluster_id,
        reporting_config=SETTING_REPORTING,
        translation_key="display_auto_off",
        fallback_name="Display auto off",
    )
    .enum(
        attribute_name=NamronPanelHeaterThermostat.AttributeDefs.power_up_status.name,
        enum_class=NamronPowerUpStatus,
        cluster_id=NamronPanelHeaterThermostat.cluster_id,
        reporting_config=SETTING_REPORTING,
        translation_key="power_up_status",
        fallback_name="Power up status",
    )
    .add_to_registry()
)
