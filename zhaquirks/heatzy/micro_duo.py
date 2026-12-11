"""Quirk for the Heatzy Micro Duo pilot-wire controller."""

from typing import Final

from zha.application import EntityPlatform, EntityType
from zha.application.platforms.sensor import DeviceTemperature
from zha.application.platforms.switch import ConfigurableAttributeSwitch
from zha.exceptions import ZHAException
import zigpy.types as t
from zigpy.zcl.clusters.general import DeviceTemperature as DeviceTemperatureCluster
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    DataTypeId,
    Status,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks.builder import QuirkBuilder, UnitOfPower, UnitOfTemperature
from zhaquirks.clusters import CustomCluster


class PilotWireMode(t.enum8):
    """Pilot-wire modes supported by the Micro Duo firmware."""

    Off = 0x00
    Comfort = 0x01
    Eco = 0x02
    Frost_protection = 0x03
    Comfort_minus_1 = 0x04
    Comfort_minus_2 = 0x05


class BleOtaState(t.enum8):
    """States of the temporary Bluetooth OTA service."""

    Disabled = 0x00
    Advertising = 0x01
    Connected = 0x02
    Receiving = 0x03
    Verifying = 0x04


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


class HeatzyBleOtaCluster(CustomCluster):
    """Bluetooth OTA state and commands on endpoint 11."""

    cluster_id = 0xFC01
    name = "Heatzy BLE OTA"
    ep_attribute = "heatzy_ble_ota"

    class AttributeDefs(BaseAttributeDefs):
        """Bluetooth OTA attributes."""

        state: Final = ZCLAttributeDef(
            id=0x0000,
            type=BleOtaState,
            zcl_type=DataTypeId.uint8,
            access="rp",
            manufacturer_code=None,
        )

    class ServerCommandDefs(BaseCommandDefs):
        """Commands received by the device."""

        start_ble_ota: Final = ZCLCommandDef(id=0x00, schema={}, manufacturer_code=None)
        stop_ble_ota: Final = ZCLCommandDef(id=0x01, schema={}, manufacturer_code=None)


class WholeDegreeDeviceTemperature(DeviceTemperature):
    """Micro Duo sends internal temperature in whole degrees Celsius."""

    _divisor = None
    _attr_suggested_display_precision = 0
    _attr_fallback_name = "Device temperature"


class BleOtaSwitch(ConfigurableAttributeSwitch):
    """Control BLE OTA using commands while reflecting the device's state."""

    _attribute_name = HeatzyBleOtaCluster.AttributeDefs.state.name

    async def async_turn_on_off(self, state: bool) -> None:
        """Send a command and read back the actual device state."""

        command = (
            HeatzyBleOtaCluster.ServerCommandDefs.start_ble_ota
            if state
            else HeatzyBleOtaCluster.ServerCommandDefs.stop_ble_ota
        )
        response = await self._cluster.command(command.id)
        if response[1] != Status.SUCCESS:
            raise ZHAException(f"BLE OTA command failed: {response[1]}")

        values, failures = await self._cluster.read_attributes([self._attribute_name])
        actual = values.get(self._attribute_name)
        if actual is None:
            raise ZHAException(f"Failed to read BLE OTA state: {failures}")
        if bool(actual) != state:
            raise ZHAException(f"BLE OTA state did not change: {actual}")
        self.maybe_emit_state_changed_event()


# Relay, active power and cumulative energy remain on the standard clusters
# of endpoint 10 and are discovered by ZHA without custom entity definitions.
(
    QuirkBuilder("Heatzy", "micro-duo")
    .replaces(HeatzyPilotWireCluster, endpoint_id=1)
    .replaces(HeatzyBleOtaCluster, endpoint_id=11)
    .replaces_entity(
        DeviceTemperature,
        WholeDegreeDeviceTemperature,
        endpoint_id=10,
        cluster_id=DeviceTemperatureCluster.cluster_id,
    )
    .enum(
        attribute_name=HeatzyPilotWireCluster.AttributeDefs.mode.name,
        cluster_id=HeatzyPilotWireCluster.cluster_id,
        endpoint_id=1,
        enum_class=PilotWireMode,
        translation_key="pilot_wire_mode",
        fallback_name="Pilot wire mode",
    )
    .sensor(
        attribute_name=DeviceTemperatureCluster.AttributeDefs.high_temp_thres.name,
        cluster_id=DeviceTemperatureCluster.cluster_id,
        endpoint_id=10,
        unit=UnitOfTemperature.CELSIUS,
        entity_type=EntityType.DIAGNOSTIC,
        attribute_initialized_from_cache=False,
        suggested_display_precision=0,
        translation_key="overheat_threshold",
        fallback_name="Overheat threshold",
    )
    .sensor(
        attribute_name=ElectricalMeasurement.AttributeDefs.ac_active_power_overload.name,
        cluster_id=ElectricalMeasurement.cluster_id,
        endpoint_id=10,
        unit=UnitOfPower.WATT,
        entity_type=EntityType.DIAGNOSTIC,
        attribute_initialized_from_cache=False,
        suggested_display_precision=0,
        translation_key="power_overload_threshold",
        fallback_name="Power overload threshold",
    )
    .enum(
        attribute_name=HeatzyBleOtaCluster.AttributeDefs.state.name,
        cluster_id=HeatzyBleOtaCluster.cluster_id,
        endpoint_id=11,
        enum_class=BleOtaState,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        attribute_initialized_from_cache=False,
        translation_key="ble_ota_status",
        fallback_name="Bluetooth OTA status",
    )
    .adds_entity(
        BleOtaSwitch,
        endpoint_id=11,
        cluster_id=HeatzyBleOtaCluster.cluster_id,
        force_create=True,
        unique_id_suffix="ble_ota",
        translation_key="ble_ota",
        fallback_name="Bluetooth OTA",
    )
    .add_to_registry()
)
