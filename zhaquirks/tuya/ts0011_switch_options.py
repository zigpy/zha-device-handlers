"""Tuya 1 gang switch module without neutral — switch options.

The v1 ``ts001x`` quirks match these modules by endpoint signature and only map
on/off. This v2 quirk matches ``_TZ3000_ji4araar`` by manufacturer, carries the
Tuya enchantment spell these modules need, and exposes the two options that
Zigbee2MQTT publishes for them:

    switch type        cluster 0xE001, attribute 0xD030
    power-on behavior  OnOff cluster, attribute 0x8002

Both attributes are written without a manufacturer code; sending them with the
Tuya manufacturer code makes this firmware answer MAC_PAN_ACCESS_DENIED. The
zigbee-herdsman-converters definition for the same manufacturer also maps a
countdown, but that is implemented with the ZCL ``onWithTimedOff`` command
rather than an attribute, so it has no plain ZHA entity equivalent.
"""

from zigpy.zcl.clusters.general import OnOff

from zhaquirks.tuya import (
    ExternalSwitchType,
    PowerOnState,
    TuyaZBExternalSwitchTypeCluster,
    TuyaZBOnOffAttributeCluster,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder

(
    TuyaQuirkBuilder("_TZ3000_ji4araar", "TS0011")
    .replaces(TuyaZBOnOffAttributeCluster)
    .adds(TuyaZBExternalSwitchTypeCluster)
    .enum(
        attribute_name=TuyaZBOnOffAttributeCluster.AttributeDefs.power_on_state.name,
        enum_class=PowerOnState,
        cluster_id=OnOff.cluster_id,
        translation_key="power_on_state",
        fallback_name="Power on state",
    )
    .enum(
        attribute_name=(
            TuyaZBExternalSwitchTypeCluster.AttributeDefs.external_switch_type.name
        ),
        enum_class=ExternalSwitchType,
        cluster_id=TuyaZBExternalSwitchTypeCluster.cluster_id,
        translation_key="external_switch_type",
        fallback_name="External switch type",
    )
    .tuya_enchantment()
    .add_to_registry()
)
