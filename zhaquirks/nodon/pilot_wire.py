"""NodOn pilot wire heating module."""

from zha.application.platforms.sensor import DeviceTemperature
import zigpy.types as t
from zigpy.zcl.clusters.general import (
    DeviceTemperature as DeviceTemperatureCluster,
    OnOff,
)
from zigpy.zcl.clusters.measurement import RelativeHumidity
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks.builder import EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.develco.power_plug import WholeDegreeDeviceTemperature

NODON = "NodOn"
NODON_MANUFACTURER_ID = 4747
NODON_PILOT_WIRE_CLUSTER_ID = 0xFC00  # 64512
ADEO = "Adeo"


class NodOnPilotWireMode(t.enum8):
    """Pilot wire mode."""

    # Codes taken from
    # https://github.com/Koenkk/zigbee-herdsman-converters/blob/0f4833340a20db3dae625a61c41d9be0a6f952be/src/converters/fromZigbee.ts#L5285.

    Off = 0x00
    Comfort = 0x01
    Eco = 0x02
    FrostProtection = 0x03
    ComfortMinus1 = 0x04
    ComfortMinus2 = 0x05


class NodOnPilotWireCluster(CustomCluster):
    """NodOn manufacturer specific cluster to set Pilot Wire mode."""

    name: str = "PilotWireCluster"
    cluster_id: t.uint16_t = NODON_PILOT_WIRE_CLUSTER_ID
    ep_attribute: str = "pilot_wire_cluster"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        pilot_wire_mode = ZCLAttributeDef(
            id=0x0000,
            type=NodOnPilotWireMode,
            # need to explicitly set ZCL type
            zcl_type=DataTypeId.uint8,
            is_manufacturer_specific=True,
        )


class AdeoPilotWireCluster(NodOnPilotWireCluster):
    """Adeo manufacturer specific cluster to set Pilot Wire mode."""

    # Adeo SIN-4-FP-21_EQU has a weird setup where it reports 4727
    # manufacturer_code in node_descriptor(), but requires NodOn's (4747)
    # manufacturer_id to execute commands and get/set attributes.
    manufacturer_id_override: t.uint16_t = NODON_MANUFACTURER_ID


nodon = (
    QuirkBuilder(NODON, "SIN-4-FP-21")
    .replaces(NodOnPilotWireCluster)
    # Disable the On/Off switch by default: the heater is controlled through the
    # pilot wire mode. The "start-up behavior" select (start_up_on_off) on the
    # same cluster stays enabled: recent firmware uses it to set the pilot wire
    # mode after a power loss (Off: frost protection, On: comfort, Toggle,
    # Previous: last mode).
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=OnOff.cluster_id,
        function=lambda entity: entity.__class__.__name__ == "Switch",
        new_entity_registry_enabled_default=False,
    )
    .enum(
        attribute_name=NodOnPilotWireCluster.AttributeDefs.pilot_wire_mode.name,
        enum_class=NodOnPilotWireMode,
        cluster_id=NodOnPilotWireCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        # The heater's main control, primary instead of the disabled switch
        primary=True,
        translation_key="pilot_wire_mode",
        fallback_name="Pilot wire mode",
    )
)


adeo = (
    nodon.clone(omit_man_model_data=True)
    .applies_to(ADEO, "SIN-4-FP-21_EQU")
    .replaces(AdeoPilotWireCluster)
)


fps = (
    QuirkBuilder(NODON, "FPS-4-1-00")
    .replaces(NodOnPilotWireCluster)
    # The humidity cluster is declared, but the firmware always reports an
    # invalid measured value (0xFFFF)
    .removes(RelativeHumidity.cluster_id)
    # Device temperature is reported in whole degrees Celsius (ZCL), but ZHA's
    # default sensor divides it by 100
    .replaces_entity(
        DeviceTemperature,
        WholeDegreeDeviceTemperature,
        endpoint_id=1,
        cluster_id=DeviceTemperatureCluster.cluster_id,
    )
    # Like the SIN-4-FP-21: the heater is controlled through the pilot wire mode,
    # so the On/Off switch is disabled by default. The start-up behavior select
    # stays enabled.
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=OnOff.cluster_id,
        function=lambda entity: entity.__class__.__name__ == "Switch",
        new_entity_registry_enabled_default=False,
    )
    .enum(
        attribute_name=NodOnPilotWireCluster.AttributeDefs.pilot_wire_mode.name,
        enum_class=NodOnPilotWireMode,
        cluster_id=NodOnPilotWireCluster.cluster_id,
        entity_type=EntityType.STANDARD,
        # The heater's main control, primary instead of the disabled switch
        primary=True,
        translation_key="pilot_wire_mode",
        fallback_name="Pilot wire mode",
    )
)


nodon.add_to_registry()
adeo.add_to_registry()
fps.add_to_registry()
