"""Aqara Wall Outlet H2 EU (WP-P01D)."""

from typing import Any, Final

from zha.application.helpers import write_attributes_safe
from zha.application.platforms import AttrConfig, ClusterConfig
from zha.application.platforms.number import NumberConfigurationEntity
from zha.units import UnitOfPower
from zigpy import types as t
from zigpy.zcl.clusters.general import DeviceTemperature
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import EntityType, QuirkBuilder, SensorStateClass
from zhaquirks.xiaomi import (
    AQARA,
    XIAOMI_ATTR_5,
    AnalogInputCluster,
    BasicCluster,
    ElectricalMeasurementCluster,
    MeteringCluster,
    XiaomiAqaraE1Cluster,
)

# Heartbeat (0x00F7) tag, as `XiaomiCluster` names the ones it does not know
TAG_CURRENT = "0xff01-151"  # mA


class AqaraH2OutletPowerOnState(t.enum8):
    """Power-on behavior of the outlet."""

    On = 0x00
    Previous = 0x01
    Off = 0x02
    Toggle = 0x03


class AqaraH2OutletDeviceTemperature(LocalDataCluster, DeviceTemperature):
    """Device temperature, filled from the Aqara heartbeat."""

    _VALID_ATTRIBUTES = {DeviceTemperature.AttributeDefs.current_temperature.id}


class AqaraH2OutletElectricalMeasurement(ElectricalMeasurementCluster):
    """Electrical measurement with current in mA."""

    _CONSTANT_ATTRIBUTES = {
        **ElectricalMeasurementCluster._CONSTANT_ATTRIBUTES,
        ElectricalMeasurement.AttributeDefs.ac_current_multiplier.id: 1,
        ElectricalMeasurement.AttributeDefs.ac_current_divisor.id: 1000,
    }
    # Unknown until the first heartbeat
    _VALID_ATTRIBUTES = {ElectricalMeasurement.AttributeDefs.rms_current.id}


class AqaraH2OutletDiagnostics(LocalDataCluster):
    """Local cluster for heartbeat values without a standard ZCL attribute."""

    cluster_id = 0xFCF7
    name = "AqaraH2OutletDiagnostics"
    ep_attribute = "aqara_h2_outlet_diagnostics"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        power_outage_count: Final = ZCLAttributeDef(
            id=0x0000, type=t.uint16_t, access="r"
        )

    _VALID_ATTRIBUTES = {AttributeDefs.power_outage_count.id}


class AqaraH2OutletCluster(XiaomiAqaraE1Cluster):
    """Manufacturer-specific cluster of the outlet."""

    class AttributeDefs(XiaomiAqaraE1Cluster.AttributeDefs):
        """Attribute definitions."""

        button_lock: Final = ZCLAttributeDef(
            id=0x0200, type=t.uint8_t, access="rw", manufacturer_code=0x115F
        )
        charging_protection: Final = ZCLAttributeDef(
            id=0x0202, type=t.Bool, access="rw", manufacturer_code=0x115F
        )
        led_indicator: Final = ZCLAttributeDef(
            id=0x0203, type=t.Bool, access="rw", manufacturer_code=0x115F
        )
        charging_limit: Final = ZCLAttributeDef(
            id=0x0206, type=t.Single, access="rw", manufacturer_code=0x115F
        )
        overload_protection: Final = ZCLAttributeDef(
            id=0x020B, type=t.Single, access="rw", manufacturer_code=0x115F
        )
        power_on_state: Final = ZCLAttributeDef(
            id=0x0517,
            type=AqaraH2OutletPowerOnState,
            zcl_type=DataTypeId.uint8,
            access="rw",
            manufacturer_code=0x115F,
        )

    def _parse_aqara_attributes(self, value: bytes) -> dict[str, Any]:
        """Parse the heartbeat and pass on current and power outage counter."""
        attributes = super()._parse_aqara_attributes(value)
        endpoint = self.endpoint

        if (current := attributes.get(TAG_CURRENT)) is not None:
            endpoint.electrical_measurement.update_attribute(
                ElectricalMeasurement.AttributeDefs.rms_current.id, round(current)
            )
        # The outlet counts power-ups, so the first one is not an outage
        if (power_ups := attributes.get(XIAOMI_ATTR_5)) is not None:
            endpoint.aqara_h2_outlet_diagnostics.update_attribute(
                AqaraH2OutletDiagnostics.AttributeDefs.power_outage_count.id,
                max(0, power_ups - 1),
            )

        return attributes


class AqaraH2OutletChargingLimit(NumberConfigurationEntity):
    """Charging limit; ZHA's default number entity rounds to whole numbers."""

    _attribute_name = AqaraH2OutletCluster.AttributeDefs.charging_limit.name
    _attr_native_min_value = 0.1
    _attr_native_max_value = 2
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _server_cluster_config = {
        AqaraH2OutletCluster.cluster_id: ClusterConfig(
            attributes={
                AqaraH2OutletCluster.AttributeDefs.charging_limit: AttrConfig(
                    read_on_startup=True
                ),
            },
        ),
    }

    @property
    def native_value(self) -> float | None:
        """Return the limit without single precision noise."""
        value = self._cluster.get(self._attribute_name)
        return None if value is None else round(float(value), 1)

    async def async_set_native_value(self, value: float) -> None:
        """Write the limit as a float."""
        await write_attributes_safe(self._cluster, {self._attribute_name: float(value)})
        self.maybe_emit_state_changed_event()


(
    QuirkBuilder(AQARA, "lumi.plug.aeu001")
    .friendly_name(manufacturer="Aqara", model="Wall Outlet H2 EU")
    # Both OnOff clusters are kept: on firmware 0x00000021 it is endpoint 2 that
    # switches the outlet, endpoint 1 does nothing
    # Always 0 °C, the heartbeat has the real device temperature
    .removes(TemperatureMeasurement.cluster_id)
    .adds(AqaraH2OutletDeviceTemperature)
    .adds(AqaraH2OutletDiagnostics)
    .replaces(BasicCluster)
    .replaces(MeteringCluster)
    .replaces(AqaraH2OutletElectricalMeasurement)
    .replaces(AqaraH2OutletCluster)
    .replaces(AnalogInputCluster, endpoint_id=21)
    .enum(
        AqaraH2OutletCluster.AttributeDefs.power_on_state.name,
        AqaraH2OutletPowerOnState,
        AqaraH2OutletCluster.cluster_id,
        translation_key="power_on_state",
        fallback_name="Power on state",
    )
    .switch(
        AqaraH2OutletCluster.AttributeDefs.button_lock.name,
        AqaraH2OutletCluster.cluster_id,
        on_value=0,
        off_value=1,
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    .switch(
        AqaraH2OutletCluster.AttributeDefs.led_indicator.name,
        AqaraH2OutletCluster.cluster_id,
        translation_key="led_indicator",
        fallback_name="LED indicator",
    )
    .number(
        AqaraH2OutletCluster.AttributeDefs.overload_protection.name,
        AqaraH2OutletCluster.cluster_id,
        min_value=100,
        max_value=3840,
        step=1,
        unit=UnitOfPower.WATT,
        translation_key="overload_protection",
        fallback_name="Overload protection",
    )
    # Turns the outlet off when the load stays below the limit for half an hour
    .switch(
        AqaraH2OutletCluster.AttributeDefs.charging_protection.name,
        AqaraH2OutletCluster.cluster_id,
        translation_key="charging_protection",
        fallback_name="Charging protection",
    )
    .adds_entity(
        AqaraH2OutletChargingLimit,
        endpoint_id=1,
        cluster_id=AqaraH2OutletCluster.cluster_id,
        unique_id_suffix=AqaraH2OutletCluster.AttributeDefs.charging_limit.name,
        translation_key="charging_limit",
        fallback_name="Charging limit",
    )
    .sensor(
        AqaraH2OutletDiagnostics.AttributeDefs.power_outage_count.name,
        AqaraH2OutletDiagnostics.cluster_id,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_type=EntityType.DIAGNOSTIC,
        suggested_display_precision=0,
        translation_key="power_outage_count",
        fallback_name="Power outage count",
    )
    .add_to_registry()
)
