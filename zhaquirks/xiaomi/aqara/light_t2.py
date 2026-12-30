"""Aqara LED Bulb T2 (E26/E27/GU10, CCT and RGB CCT), Zigbee firmware.

Adds the manufacturer-specific settings ZHA does not know about:
power-on behavior, dimming range, transition curve, initial brightness, and the
device temperature and power outage counter from the Aqara heartbeat (0x00F7).

The standard `start_up_on_off` attribute (0x4003) is unsupported by these bulbs.

Attribute ids and value ranges follow zigbee-herdsman-converters (`T2_E27_CCT`).
Note that the power-on values differ from the T1M ceiling light and the T1 strip:
on the T2, 0 is "off" and 1 is "on".
"""

from typing import Any, Final

from zha.application.helpers import write_attributes_safe
from zha.application.platforms import AttrConfig, ClusterConfig
from zha.application.platforms.number import NumberConfigurationEntity
from zigpy import types as t
from zigpy.zcl.clusters.general import DeviceTemperature
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.smartenergy import Metering
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import PERCENTAGE, EntityType, QuirkBuilder, SensorStateClass
from zhaquirks.xiaomi import AQARA, XIAOMI_ATTR_5, XiaomiAqaraE1Cluster

AQARA_MFG_CODE = 0x115F


class AqaraT2PowerOnState(t.enum8):
    """Power-on behavior of the T2 bulbs."""

    Off = 0x00
    On = 0x01
    Toggle = 0x02
    Previous = 0x03


class AqaraT2DeviceTemperature(LocalDataCluster, DeviceTemperature):
    """Device temperature, filled from the Aqara heartbeat."""

    _VALID_ATTRIBUTES = {DeviceTemperature.AttributeDefs.current_temperature.id}


class AqaraT2Diagnostics(LocalDataCluster):
    """Local cluster for heartbeat values without a standard ZCL attribute."""

    cluster_id = 0xFCF7
    name = "AqaraT2Diagnostics"
    ep_attribute = "aqara_t2_diagnostics"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        power_outage_count: Final = ZCLAttributeDef(
            id=0x0000, type=t.uint16_t, access="r"
        )

    _VALID_ATTRIBUTES = {AttributeDefs.power_outage_count.id}


class AqaraT2BulbCluster(XiaomiAqaraE1Cluster):
    """Aqara manufacturer-specific cluster of the T2 bulbs."""

    class AttributeDefs(XiaomiAqaraE1Cluster.AttributeDefs):
        """Attribute definitions."""

        min_brightness: Final = ZCLAttributeDef(
            id=0x0515, type=t.uint8_t, access="rw", manufacturer_code=AQARA_MFG_CODE
        )
        max_brightness: Final = ZCLAttributeDef(
            id=0x0516, type=t.uint8_t, access="rw", manufacturer_code=AQARA_MFG_CODE
        )
        power_on_state: Final = ZCLAttributeDef(
            id=0x0517,
            type=AqaraT2PowerOnState,
            zcl_type=DataTypeId.uint8,
            access="rw",
            manufacturer_code=AQARA_MFG_CODE,
        )
        # 0.2-1: fast to slow, 1: uniform, 1-6: slow to fast
        transition_curve: Final = ZCLAttributeDef(
            id=0x0528, type=t.Single, access="rw", manufacturer_code=AQARA_MFG_CODE
        )
        transition_initial_brightness: Final = ZCLAttributeDef(
            id=0x052C, type=t.uint8_t, access="rw", manufacturer_code=AQARA_MFG_CODE
        )

    def _parse_aqara_attributes(self, value: bytes) -> dict[str, Any]:
        """Parse the heartbeat and pick up the power outage counter."""
        attributes = super()._parse_aqara_attributes(value)

        # The bulb counts power-ups, so the first one is not an outage
        if (power_ups := attributes.get(XIAOMI_ATTR_5)) is not None:
            self.endpoint.aqara_t2_diagnostics.update_attribute(
                AqaraT2Diagnostics.AttributeDefs.power_outage_count.id,
                max(0, power_ups - 1),
            )

        return attributes


class AqaraT2TransitionCurveNumber(NumberConfigurationEntity):
    """Transition curve; ZHA's default number entity rounds to whole numbers."""

    _attribute_name = AqaraT2BulbCluster.AttributeDefs.transition_curve.name
    _attr_native_min_value = 0.2
    _attr_native_max_value = 6
    _attr_native_step = 0.1
    _server_cluster_config = {
        AqaraT2BulbCluster.cluster_id: ClusterConfig(
            attributes={
                AqaraT2BulbCluster.AttributeDefs.transition_curve: AttrConfig(
                    read_on_startup=True
                ),
            },
        ),
    }

    @property
    def native_value(self) -> float | None:
        """Return the curve value without single precision noise."""
        value = self._cluster.get(self._attribute_name)
        return None if value is None else round(float(value), 2)

    async def async_set_native_value(self, value: float) -> None:
        """Write the curve value as a float."""
        await write_attributes_safe(self._cluster, {self._attribute_name: float(value)})
        self.maybe_emit_state_changed_event()


(
    # CCT: E27 EU, E26 NA, GU10 EU, GU10 NA
    QuirkBuilder(AQARA, "lumi.light.agl004")
    .applies_to(AQARA, "lumi.light.agl002")
    .applies_to(AQARA, "lumi.light.agl006")
    .applies_to(AQARA, "lumi.light.agl008")
    # RGB CCT: E26 NA, E27 EU, GU10 EU, GU10 NA
    .applies_to(AQARA, "lumi.light.agl001")
    .applies_to(AQARA, "lumi.light.agl003")
    .applies_to(AQARA, "lumi.light.agl005")
    .applies_to(AQARA, "lumi.light.agl007")
    .friendly_name(manufacturer="Aqara", model="LED Bulb T2")
    .replaces(AqaraT2BulbCluster)
    .adds(AqaraT2DeviceTemperature)
    .adds(AqaraT2Diagnostics)
    # The bulb has both clusters, but they always read 0 W and 0 kWh
    .removes(ElectricalMeasurement.cluster_id)
    .removes(Metering.cluster_id)
    .enum(
        AqaraT2BulbCluster.AttributeDefs.power_on_state.name,
        AqaraT2PowerOnState,
        AqaraT2BulbCluster.cluster_id,
        translation_key="power_on_state",
        fallback_name="Power on state",
    )
    .number(
        AqaraT2BulbCluster.AttributeDefs.min_brightness.name,
        AqaraT2BulbCluster.cluster_id,
        min_value=1,
        max_value=99,
        step=1,
        unit=PERCENTAGE,
        translation_key="min_brightness",
        fallback_name="Minimum brightness",
    )
    .number(
        AqaraT2BulbCluster.AttributeDefs.max_brightness.name,
        AqaraT2BulbCluster.cluster_id,
        min_value=2,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        translation_key="max_brightness",
        fallback_name="Maximum brightness",
    )
    .number(
        AqaraT2BulbCluster.AttributeDefs.transition_initial_brightness.name,
        AqaraT2BulbCluster.cluster_id,
        min_value=0,
        max_value=50,
        step=1,
        unit=PERCENTAGE,
        translation_key="transition_initial_brightness",
        fallback_name="Transition initial brightness",
    )
    .adds_entity(
        AqaraT2TransitionCurveNumber,
        endpoint_id=1,
        cluster_id=AqaraT2BulbCluster.cluster_id,
        unique_id_suffix=AqaraT2BulbCluster.AttributeDefs.transition_curve.name,
        translation_key="transition_curve",
        fallback_name="Transition curve",
    )
    .sensor(
        AqaraT2Diagnostics.AttributeDefs.power_outage_count.name,
        AqaraT2Diagnostics.cluster_id,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_type=EntityType.DIAGNOSTIC,
        suggested_display_precision=0,
        translation_key="power_outage_count",
        fallback_name="Power outage count",
    )
    .add_to_registry()
)
