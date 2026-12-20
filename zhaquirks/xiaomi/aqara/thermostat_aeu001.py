"""Aqara W500 floor heating thermostat (lumi.airrtc.aeu001 / UT-A01E)."""

from __future__ import annotations

import struct
from typing import Any

from zigpy import types as t
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    DataTypeId,
    WriteAttributesStatusRecord,
    ZCLAttributeDef,
)

from zhaquirks.builder import (
    EntityPlatform,
    EntityType,
    QuirkBuilder,
    UnitOfTemperature,
)
from zhaquirks.xiaomi import LUMI, XiaomiAqaraE1Cluster

XIAOMI_MFG_CODE = 0x115F

# Beta coefficient that goes with the 10k, 50k and 100k NTC sensor types.
NTC_PRESET_BETA = 3950


def encode_ntc_beta(beta: int) -> float:
    """Encode a NTC beta coefficient as the float the device expects.

    The device only accepts a float32 for the beta, but uses its two least
    significant bytes as an uint16. Pick the float closest to the beta that
    ends in those bytes, in case other firmware parses the float properly.
    Whole numbers are skipped, since the device reports the beta it uses as a
    whole number after a power cycle.
    """
    candidates = (
        struct.unpack(">f", struct.pack(">HH", high, beta))[0]
        for high in range(0x3F80, 0x4800)
    )
    return min(
        (value for value in candidates if not value.is_integer()),
        key=lambda value: abs(value - beta),
    )


class AqaraThermostatPreset(t.enum8):
    """Preset attribute values."""

    Home = 0x01
    Away = 0x02
    Sleep = 0x03
    Vacation = 0x05
    Evening = 0x06
    Manual = 0xFF


class AqaraThermostatState(t.enum8):
    """Heating state attribute values."""

    Working = 0x00
    Idle = 0x02


class AqaraSensorSource(t.enum8):
    """Temperature sensor source attribute values."""

    Internal = 0x00
    External = 0x01
    NTC = 0x02


class AqaraNTCType(t.enum32):
    """External NTC sensor resistance attribute values."""

    NTC_10k = 10
    NTC_50k = 50
    NTC_100k = 100


class AqaraThermostatW500Cluster(XiaomiAqaraE1Cluster):
    """Aqara manufacturer cluster for the W500 floor heating thermostat."""

    class AttributeDefs(BaseAttributeDefs):
        """Manufacturer specific attributes."""

        sensor_source = ZCLAttributeDef(
            id=0x0280,
            type=AqaraSensorSource,
            zcl_type=DataTypeId.uint8,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        window_detection = ZCLAttributeDef(
            id=0x0273,
            type=t.Bool,
            zcl_type=DataTypeId.uint8,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        child_lock = ZCLAttributeDef(
            id=0x0277,
            type=t.Bool,
            zcl_type=DataTypeId.uint8,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        hysteresis = ZCLAttributeDef(
            id=0x030C,
            type=t.uint8_t,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        state = ZCLAttributeDef(
            id=0x0310,
            type=AqaraThermostatState,
            zcl_type=DataTypeId.uint8,
            access="rp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        preset = ZCLAttributeDef(
            id=0x0311,
            type=AqaraThermostatPreset,
            zcl_type=DataTypeId.uint8,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        ntc_sensor_type = ZCLAttributeDef(
            id=0x0315,
            type=AqaraNTCType,
            zcl_type=DataTypeId.uint32,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

        ntc_beta = ZCLAttributeDef(
            id=0x0316,
            type=t.Single,
            access="rwp",
            manufacturer_code=XIAOMI_MFG_CODE,
        )

    async def write_attributes(
        self, attributes: dict[str | int | ZCLAttributeDef, Any], *args, **kwargs
    ) -> list[list[WriteAttributesStatusRecord]]:
        """Write the beta of the NTC sensor types along with their resistance."""
        ntc_sensor_type = self.AttributeDefs.ntc_sensor_type
        if any(self.find_attribute(attr) == ntc_sensor_type for attr in attributes):
            attributes = {
                **attributes,
                self.AttributeDefs.ntc_beta: encode_ntc_beta(NTC_PRESET_BETA),
            }
        return await super().write_attributes(attributes, *args, **kwargs)

    def _update_attribute(self, attrid, value):
        if (
            attrid == self.AttributeDefs.ntc_sensor_type.id
            and value is not None
            and value >= 1000
        ):
            # The resistance is written in kOhm, but the device reports it in Ohm
            # after a power cycle.
            value = AqaraNTCType(value // 1000)
        elif attrid == self.AttributeDefs.preset.id and value == 0x08:
            # zigbee2mqtt documents the manual preset as 8. Firmware 0x0a1a
            # reports it as 0xFF and switches to another preset when 8 is
            # written, so 8 is only accepted when reported.
            value = AqaraThermostatPreset.Manual
        super()._update_attribute(attrid, value)


(
    QuirkBuilder(LUMI, "lumi.airrtc.aeu001")
    .applies_to("Aqara", "lumi.airrtc.aeu001")
    .replaces(AqaraThermostatW500Cluster)
    .enum(
        AqaraThermostatW500Cluster.AttributeDefs.preset.name,
        AqaraThermostatPreset,
        AqaraThermostatW500Cluster.cluster_id,
        translation_key="preset",
        fallback_name="Preset",
    )
    .enum(
        AqaraThermostatW500Cluster.AttributeDefs.state.name,
        AqaraThermostatState,
        AqaraThermostatW500Cluster.cluster_id,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="thermostat_state",
        fallback_name="State",
    )
    .enum(
        AqaraThermostatW500Cluster.AttributeDefs.sensor_source.name,
        AqaraSensorSource,
        AqaraThermostatW500Cluster.cluster_id,
        translation_key="temperature_sensor_source",
        fallback_name="Temperature sensor source",
    )
    .enum(
        AqaraThermostatW500Cluster.AttributeDefs.ntc_sensor_type.name,
        AqaraNTCType,
        AqaraThermostatW500Cluster.cluster_id,
        translation_key="ntc_sensor_type",
        fallback_name="NTC sensor type",
    )
    .switch(
        AqaraThermostatW500Cluster.AttributeDefs.window_detection.name,
        AqaraThermostatW500Cluster.cluster_id,
        translation_key="window_detection",
        fallback_name="Open window detection",
    )
    .switch(
        AqaraThermostatW500Cluster.AttributeDefs.child_lock.name,
        AqaraThermostatW500Cluster.cluster_id,
        translation_key="child_lock",
        fallback_name="Child lock",
    )
    .number(
        AqaraThermostatW500Cluster.AttributeDefs.hysteresis.name,
        AqaraThermostatW500Cluster.cluster_id,
        min_value=0,
        max_value=3,
        step=0.5,
        multiplier=0.1,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="hysteresis",
        fallback_name="Hysteresis",
    )
    .add_to_registry()
)
