"""Quirk for the Heatzy Micro Duo pilot-wire controller."""

from typing import Final

import zigpy.types as t
from zigpy.zcl.foundation import BaseAttributeDefs, DataTypeId, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster


class PilotWireMode(t.enum8):
    """Pilot-wire modes supported by the Micro Duo firmware."""

    Off = 0x00
    Comfort = 0x01
    Eco = 0x02
    Frost_protection = 0x03
    Comfort_minus_1 = 0x04
    Comfort_minus_2 = 0x05


class HeatzyPilotWireCluster(CustomCluster):
    """Pilot-wire mode on endpoint 1, using standard ZCL frames."""

    cluster_id = 0xFC00
    name = "Heatzy Pilot Wire"
    ep_attribute = "heatzy_pilot_wire"

    class AttributeDefs(BaseAttributeDefs):
        """Pilot-wire attributes."""

        mode: Final = ZCLAttributeDef(
            id=0x0000,
            type=PilotWireMode,
            zcl_type=DataTypeId.uint8,
            access="rwp",
            manufacturer_code=None,
        )


# Relay, active power and cumulative energy remain on the standard clusters
# of endpoint 10 and are discovered by ZHA without custom entity definitions.
(
    QuirkBuilder("Heatzy", "micro-duo")
    .replaces(HeatzyPilotWireCluster, endpoint_id=1)
    .enum(
        attribute_name=HeatzyPilotWireCluster.AttributeDefs.mode.name,
        cluster_id=HeatzyPilotWireCluster.cluster_id,
        endpoint_id=1,
        enum_class=PilotWireMode,
        translation_key="pilot_wire_mode",
        fallback_name="Pilot wire mode",
    )
    .add_to_registry()
)
