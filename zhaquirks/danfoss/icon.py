"""ZHA quirk (v2) for the Danfoss Icon Zigbee module, model 0x0200.

Replaces the Thermostat and Diagnostic clusters on every endpoint that has
them, so it keeps working if rooms are added or removed. On top of the
standard climate entities it exposes, per room:

- Battery (the room thermostat's battery; ZHA hides this by default because
  the Icon module itself is mains powered)
- Heating output (on/off), with reporting configured for 0x4110
- Room status (no_error, missing_rt, floor_sensor_disconnected, ...)
- Floor sensor mode
- Floor min/max temperature (writable, only for rooms with a floor sensor)
- Room temperature (the room thermostat's reading of the room air)

and for the main controller (endpoint 232):

- System status, water status, multimaster role, application

Each room is its own child device, holding its climate entity, floor sensor
and the room entities above. Entities are only made for rooms that exist.

Thermostat 0x4110 (output status) is also mapped to the standard
running_state, so the climate entities show hvac_action heating, cooling or
idle. A room counts as cooling when its system mode is cool or, without a heat
or cool system mode, when the controller reports cool water flow (0x4200).

In floor only mode the controller regulates the floor temperature, so the
climate entity then shows the floor sensor's temperature instead of the room
air.

The controller reports local_temperature 0x8000 (-327.68 degrees) for a room
it has lost contact with. That value is dropped, so the room shows unknown
instead of a temperature far below zero.

Attribute IDs, types and value tables follow Danfoss' "Zigbee API Danfoss
Icon Zigbee Radio Module and Icon2 Main Controller" (AM535029985638en).
"""

from typing import Final

from zha.application.platforms import AttrConfig, ClusterConfig
from zha.application.platforms.climate import Thermostat as ThermostatEntity
from zha.application.platforms.number import NumberConfigurationEntity
from zigpy import types as t
import zigpy.exceptions
from zigpy.zcl import (
    AttributeReadEvent,
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    AttributeWrittenEvent,
)
from zigpy.zcl.clusters.general import PowerConfiguration
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.foundation import DataTypeId, ZCLAttributeDef

from zhaquirks.builder import (
    PERCENTAGE,
    BinarySensorDeviceClass,
    EntityPlatform,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
    SensorDeviceClass,
    SensorStateClass,
    UnitOfTemperature,
)
from zhaquirks.clusters import UNDEFINED, CustomCluster
from zhaquirks.danfoss.thermostat import DANFOSS

DANFOSS_MANUFACTURER_CODE: Final = 0x1246

# Each Icon module has up to 15 room endpoints, but only rooms that are set up
# on the controller are present.
ROOM_ENDPOINTS: Final = range(1, 16)
MAIN_CONTROLLER_ENDPOINT: Final = 232


# --- Value tables -----------------------------------------------------------


class DanfossOutputStatus(t.enum8):
    """Thermostat 0x4110: room actuator output."""

    Inactive = 0x00
    Active = 0x01


class DanfossRoomStatusCode(t.enum16):
    """Thermostat 0x4100 (bitmap16 on the wire, used as a status code)."""

    No_error = 0x0000
    Missing_rt = 0x0101
    Rt_touch_error = 0x0201
    Floor_sensor_short_circuit = 0x0401
    Floor_sensor_disconnected = 0x0801
    Battery_low = 0x1001
    Battery_critical = 0x2001


class DanfossFloorSensorMode(t.enum8):
    """Thermostat 0x4120."""

    Comfort = 0x00
    Floor_only = 0x01
    Dual_mode = 0x02


class DanfossScheduleType(t.enum8):
    """Thermostat 0x4130."""

    Regular = 0x00
    Vacation = 0x01


class DanfossSystemStatusCode(t.enum16):
    """Diagnostic 0x4000 (bitmap16 on the wire, used as a status code)."""

    No_error = 0x0000
    Missing_expansion_board = 0x0101
    Error_on_one_or_more_outputs = 0x0102
    Missing_radio_module = 0x0201
    Missing_command_module = 0x0401
    Missing_master_rail = 0x0801
    Missing_slave_rail_1 = 0x1001
    Missing_slave_rail_2 = 0x2001
    Pt1000_input_short_circuit = 0x4001
    Pt1000_input_open_circuit = 0x8001


class DanfossSystemStatusWater(t.enum8):
    """Diagnostic 0x4200."""

    Hot_water_flow = 0x00
    Cool_water_flow = 0x01
    No_flow = 0x02


class DanfossMultimasterRole(t.enum8):
    """Diagnostic 0x4201."""

    Invalid_unused = 0x00
    Master = 0x01
    Slave_1 = 0x02
    Slave_2 = 0x03
    Secondary_3 = 0x04


class DanfossForcedHeatingCooling(t.enum8):
    """Diagnostic 0x4220."""

    Force_heating = 0x00
    Force_cooling = 0x01
    No_force = 0x02


# --- Clusters ---------------------------------------------------------------


class DanfossIconThermostatCluster(CustomCluster, Thermostat):
    """Thermostat cluster with Danfoss Icon attributes and running_state."""

    class AttributeDefs(Thermostat.AttributeDefs):
        """Standard Thermostat attributes plus Danfoss Icon attributes."""

        danfoss_room_status_code: Final = ZCLAttributeDef(
            id=0x4100,
            type=DanfossRoomStatusCode,
            zcl_type=DataTypeId.map16,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_output_status: Final = ZCLAttributeDef(
            id=0x4110,
            type=DanfossOutputStatus,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_room_floor_sensor_mode: Final = ZCLAttributeDef(
            id=0x4120,
            type=DanfossFloorSensorMode,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_floor_min_setpoint: Final = ZCLAttributeDef(
            id=0x4121,
            type=t.int16s,
            access="rwp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_floor_max_setpoint: Final = ZCLAttributeDef(
            id=0x4122,
            type=t.int16s,
            access="rwp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_schedule_type_used: Final = ZCLAttributeDef(
            id=0x4130,
            type=DanfossScheduleType,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )

    _OUTPUT_STATUS: Final = AttributeDefs.danfoss_output_status.id
    _RUNNING_STATE: Final = Thermostat.AttributeDefs.running_state.id
    _LOCAL_TEMPERATURE: Final = Thermostat.AttributeDefs.local_temperature.id
    _INVALID_TEMPERATURE: Final = -0x8000

    _SYSTEM_MODE: Final = Thermostat.AttributeDefs.system_mode.id

    def _cooling(self) -> bool:
        """Return True if the room is cooling rather than heating.

        The room's system mode decides when it is heat or cool. Otherwise the
        controller's water flow does (cool water during a cooling period).
        """
        system_mode = self.get(self._SYSTEM_MODE)
        if system_mode == Thermostat.SystemMode.Cool:
            return True
        if system_mode == Thermostat.SystemMode.Heat:
            return False

        controller = self.endpoint.device.endpoints.get(MAIN_CONTROLLER_ENDPOINT)
        diagnostic = getattr(controller, Diagnostic.ep_attribute, None)
        if diagnostic is None:
            return False
        water = diagnostic.get(
            DanfossIconDiagnosticsCluster.AttributeDefs.danfoss_system_status_water.id
        )
        return water == DanfossSystemStatusWater.Cool_water_flow

    def _to_running_state(self, output_status):
        """Translate Danfoss output status to standard running_state."""
        if output_status is None:
            return None
        if int(output_status) == DanfossOutputStatus.Active:
            if self._cooling():
                return Thermostat.RunningState.Cool_State_On
            return Thermostat.RunningState.Heat_State_On
        if int(output_status) == DanfossOutputStatus.Inactive:
            return Thermostat.RunningState.Idle
        return None

    def update_running_state(self) -> None:
        """Derive running_state from the cached output status."""
        running_state = self._to_running_state(self.get(self._OUTPUT_STATUS))
        if running_state is not None:
            super()._update_attribute(self._RUNNING_STATE, running_state)

    def _update_attribute(self, attrid, value):
        """Cache reports, drop invalid temperatures, derive running_state."""
        attr_id = attrid.id if isinstance(attrid, ZCLAttributeDef) else attrid
        if attr_id == self._LOCAL_TEMPERATURE and value == self._INVALID_TEMPERATURE:
            self._clear_local_temperature()
            return
        super()._update_attribute(attrid, value)
        if attr_id in (self._OUTPUT_STATUS, self._SYSTEM_MODE):
            self.update_running_state()

    def _clear_local_temperature(self):
        """Forget the room temperature and tell ZHA, which ignores clears."""
        super()._update_attribute(self._LOCAL_TEMPERATURE, None)
        self.emit(
            AttributeUpdatedEvent.event_type,
            AttributeUpdatedEvent(
                device_ieee=str(self.endpoint.device.ieee),
                endpoint_id=self.endpoint.endpoint_id,
                cluster_type=self._type,
                cluster_id=self.cluster_id,
                attribute_name=Thermostat.AttributeDefs.local_temperature.name,
                attribute_id=self._LOCAL_TEMPERATURE,
                manufacturer_code=None,
                value=None,
            ),
        )

    async def read_attributes(
        self,
        attributes,
        allow_cache=False,
        only_cache=False,
        manufacturer=UNDEFINED,
        **kwargs,
    ):
        """Serve running_state from 0x4110; the device has no 0x0029."""
        requested = list(attributes)
        rs_keys = [a for a in requested if a in (self._RUNNING_STATE, "running_state")]
        if not rs_keys:
            success, failure = await super().read_attributes(
                requested,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
            return self._drop_invalid_temperature(success, failure)

        rest = [a for a in requested if a not in rs_keys]
        success, failure = {}, {}
        if rest:
            ok, bad = await super().read_attributes(
                rest,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
            success.update(ok)
            failure.update(bad)

        running_state = None
        error = "No value"

        # Cached 0x4110 survives restarts (zigpy persists the attribute cache).
        if allow_cache or only_cache:
            ok, _ = await super().read_attributes(
                [self._OUTPUT_STATUS], allow_cache=True, only_cache=True
            )
            running_state = self._to_running_state(ok.get(self._OUTPUT_STATUS))

        if running_state is None and not only_cache:
            try:
                ok, bad = await super().read_attributes(
                    [self._OUTPUT_STATUS], allow_cache=False, **kwargs
                )
            except (TimeoutError, zigpy.exceptions.ZigbeeException) as exc:
                error = repr(exc)
            else:
                running_state = self._to_running_state(ok.get(self._OUTPUT_STATUS))
                error = bad.get(self._OUTPUT_STATUS, error)

        for key in rs_keys:
            if running_state is not None:
                success[key] = running_state
            else:
                failure[key] = error

        if running_state is not None:
            super()._update_attribute(self._RUNNING_STATE, running_state)

        return self._drop_invalid_temperature(success, failure)

    def _drop_invalid_temperature(self, success, failure):
        """Report an invalid room temperature as missing, also from the cache."""
        for key in (self._LOCAL_TEMPERATURE, "local_temperature"):
            if success.get(key) == self._INVALID_TEMPERATURE:
                del success[key]
                failure[key] = "Invalid temperature"
                self._clear_local_temperature()
        return success, failure


class DanfossIconDiagnosticsCluster(CustomCluster, Diagnostic):
    """Standard Diagnostics (0x0B05) plus Danfoss Icon system attributes."""

    class AttributeDefs(Diagnostic.AttributeDefs):
        """Standard Diagnostic attributes plus Danfoss Icon attributes."""

        danfoss_system_status_code: Final = ZCLAttributeDef(
            id=0x4000,
            type=DanfossSystemStatusCode,
            zcl_type=DataTypeId.map16,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_system_status_water: Final = ZCLAttributeDef(
            id=0x4200,
            type=DanfossSystemStatusWater,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_multimaster_role: Final = ZCLAttributeDef(
            id=0x4201,
            type=DanfossMultimasterRole,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_icon_application: Final = ZCLAttributeDef(
            id=0x4210,
            type=t.uint8_t,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        danfoss_icon_forced_heating_cooling: Final = ZCLAttributeDef(
            id=0x4220,
            type=DanfossForcedHeatingCooling,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )

    def _update_attribute(self, attrid, value):
        """Update the rooms' running_state when the water flow changes."""
        super()._update_attribute(attrid, value)
        attr_id = attrid.id if isinstance(attrid, ZCLAttributeDef) else attrid
        if attr_id == self.AttributeDefs.danfoss_system_status_water.id:
            for endpoint in self.endpoint.device.non_zdo_endpoints:
                thermostat = endpoint.in_clusters.get(Thermostat.cluster_id)
                if isinstance(thermostat, DanfossIconThermostatCluster):
                    thermostat.update_running_state()


# --- Entities ---------------------------------------------------------------

INVALID_FLOOR_TEMPERATURE: Final = -0x8000


class DanfossFloorLimitNumber(NumberConfigurationEntity):
    """Floor min/max temperature, only created for rooms with a floor sensor.

    Every room reports a floor min/max, but they only matter with a floor sensor.
    The room's TemperatureMeasurement cluster is the floor sensor, which reports
    0x8000 when the room has none.
    """

    _attr_native_step = 0.5
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _multiplier = 0.01
    _server_cluster_config = {
        Thermostat.cluster_id: ClusterConfig(
            attributes={
                DanfossIconThermostatCluster.AttributeDefs.danfoss_floor_min_setpoint: (
                    AttrConfig(read_on_startup=True)
                ),
                DanfossIconThermostatCluster.AttributeDefs.danfoss_floor_max_setpoint: (
                    AttrConfig(read_on_startup=True)
                ),
            },
        ),
        TemperatureMeasurement.cluster_id: ClusterConfig(
            attributes={
                TemperatureMeasurement.AttributeDefs.measured_value: AttrConfig(
                    read_on_startup=True
                ),
            },
        ),
    }

    def _is_supported(self) -> bool:
        """Only create the entity for a room with a floor sensor."""
        if _floor_temperature(self._cluster) is None:
            return False
        return super()._is_supported()


def _floor_temperature(thermostat) -> int | None:
    """Return a room's floor temperature, or None without a valid reading."""
    floor_sensor = thermostat.endpoint.in_clusters.get(
        TemperatureMeasurement.cluster_id
    )
    floor_temperature = (
        floor_sensor.get(TemperatureMeasurement.AttributeDefs.measured_value.id)
        if floor_sensor is not None
        else None
    )
    if floor_temperature in (None, INVALID_FLOOR_TEMPERATURE):
        return None
    return floor_temperature


class DanfossIconThermostat(ThermostatEntity):
    """Room thermostat that shows the floor temperature in floor only mode.

    In floor only mode the controller regulates the floor temperature, so the
    current temperature is the floor sensor's instead of the room air.
    """

    _server_cluster_config = {
        **ThermostatEntity._server_cluster_config,
        TemperatureMeasurement.cluster_id: ClusterConfig(
            attributes={
                TemperatureMeasurement.AttributeDefs.measured_value: AttrConfig(
                    read_on_startup=True
                ),
            },
        ),
    }

    def _floor_only(self) -> bool:
        """Return True if the room regulates the floor temperature."""
        return (
            self._cluster.get(
                DanfossIconThermostatCluster.AttributeDefs.danfoss_room_floor_sensor_mode.id
            )
            == DanfossFloorSensorMode.Floor_only
        )

    @property
    def current_temperature(self) -> float | None:
        """Return the floor temperature in floor only mode, else the room's."""
        if not self._floor_only():
            return super().current_temperature
        floor_temperature = _floor_temperature(self._cluster)
        if floor_temperature is None:
            return None
        return floor_temperature / 100

    def on_add(self) -> None:
        """Also follow the floor sensor."""
        super().on_add()
        floor_sensor = self._cluster.endpoint.in_clusters.get(
            TemperatureMeasurement.cluster_id
        )
        event_types = (
            AttributeReadEvent,
            AttributeReportedEvent,
            AttributeUpdatedEvent,
            AttributeWrittenEvent,
        )
        for event_type in event_types if floor_sensor is not None else ():
            self._on_remove_callbacks.append(
                floor_sensor.on_event(event_type.event_type, self._floor_updated)
            )

    def _floor_updated(self, event) -> None:
        """Update the current temperature when the floor temperature changes."""
        if self._floor_only():
            self.maybe_emit_state_changed_event()


# --- Quirk ------------------------------------------------------------------

TH: Final = Thermostat.cluster_id
DIAG: Final = Diagnostic.cluster_id
FLOOR_MIN: Final = (
    DanfossIconThermostatCluster.AttributeDefs.danfoss_floor_min_setpoint.name
)
FLOOR_MAX: Final = (
    DanfossIconThermostatCluster.AttributeDefs.danfoss_floor_max_setpoint.name
)
HOURLY_ON_CHANGE: Final = ReportingConfig(
    min_interval=0, max_interval=3600, reportable_change=1
)


def _room_count(device) -> int:
    """Return the highest room endpoint that the controller has."""
    return max((ep for ep in device.endpoints if ep in ROOM_ENDPOINTS), default=0)


def _add_room(builder: QuirkBuilder, ep: int) -> QuirkBuilder:
    """Add a room's child device and its entities."""
    room = str(ep)
    return (
        builder.child_device(
            room,
            endpoint_id=ep,
            translation_key="channel",
            translation_placeholders={"index": room},
            fallback_name=f"Channel {ep}",
        )
        .replaces_entity(
            ThermostatEntity, DanfossIconThermostat, endpoint_id=ep, cluster_id=TH
        )
        .sensor(
            PowerConfiguration.AttributeDefs.battery_percentage_remaining.name,
            PowerConfiguration.cluster_id,
            endpoint_id=ep,
            divisor=2,
            suggested_display_precision=0,
            unit=PERCENTAGE,
            device_class=SensorDeviceClass.BATTERY,
            state_class=SensorStateClass.MEASUREMENT,
            entity_type=EntityType.DIAGNOSTIC,
            reporting_config=ReportingConfig(
                min_interval=3600, max_interval=21600, reportable_change=2
            ),
            translation_key="battery",
            fallback_name="Battery",
            # Each room thermostat has its own battery
            child_device_id=room,
        )
        .sensor(
            Thermostat.AttributeDefs.local_temperature.name,
            TH,
            endpoint_id=ep,
            divisor=100,
            suggested_display_precision=1,
            unit=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="room_temperature",
            fallback_name="Room temperature",
        )
        .binary_sensor(
            DanfossIconThermostatCluster.AttributeDefs.danfoss_output_status.name,
            TH,
            endpoint_id=ep,
            device_class=BinarySensorDeviceClass.HEAT,
            entity_type=EntityType.STANDARD,
            reporting_config=HOURLY_ON_CHANGE,
            translation_key="heating_output",
            fallback_name="Heating output",
        )
        .enum(
            DanfossIconThermostatCluster.AttributeDefs.danfoss_room_status_code.name,
            DanfossRoomStatusCode,
            TH,
            endpoint_id=ep,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.DIAGNOSTIC,
            reporting_config=HOURLY_ON_CHANGE,
            translation_key="room_status",
            fallback_name="Room status",
        )
        .enum(
            DanfossIconThermostatCluster.AttributeDefs.danfoss_room_floor_sensor_mode.name,
            DanfossFloorSensorMode,
            TH,
            endpoint_id=ep,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="floor_sensor_mode",
            fallback_name="Floor sensor mode",
        )
        .adds_entity(
            DanfossFloorLimitNumber,
            endpoint_id=ep,
            cluster_id=TH,
            attribute_name=FLOOR_MIN,
            min_value=5,
            max_value=35,
            mode="box",
            unique_id_suffix=FLOOR_MIN,
            translation_key="floor_min_temperature",
            fallback_name="Floor min temperature",
        )
        .adds_entity(
            DanfossFloorLimitNumber,
            endpoint_id=ep,
            cluster_id=TH,
            attribute_name=FLOOR_MAX,
            min_value=15,
            max_value=35,
            mode="box",
            unique_id_suffix=FLOOR_MAX,
            translation_key="floor_max_temperature",
            fallback_name="Floor max temperature",
        )
    )


def _add_controller(builder: QuirkBuilder) -> QuirkBuilder:
    """Add the main controller's entities."""
    return (
        builder.enum(
            DanfossIconDiagnosticsCluster.AttributeDefs.danfoss_system_status_code.name,
            DanfossSystemStatusCode,
            DIAG,
            endpoint_id=MAIN_CONTROLLER_ENDPOINT,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.DIAGNOSTIC,
            reporting_config=HOURLY_ON_CHANGE,
            translation_key="system_status",
            fallback_name="System status",
        )
        .enum(
            DanfossIconDiagnosticsCluster.AttributeDefs.danfoss_system_status_water.name,
            DanfossSystemStatusWater,
            DIAG,
            endpoint_id=MAIN_CONTROLLER_ENDPOINT,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="water_status",
            fallback_name="Water status",
        )
        .enum(
            DanfossIconDiagnosticsCluster.AttributeDefs.danfoss_multimaster_role.name,
            DanfossMultimasterRole,
            DIAG,
            endpoint_id=MAIN_CONTROLLER_ENDPOINT,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.DIAGNOSTIC,
            initially_disabled=True,
            translation_key="multimaster_role",
            fallback_name="Multimaster role",
        )
        .sensor(
            DanfossIconDiagnosticsCluster.AttributeDefs.danfoss_icon_application.name,
            DIAG,
            endpoint_id=MAIN_CONTROLLER_ENDPOINT,
            entity_type=EntityType.DIAGNOSTIC,
            initially_disabled=True,
            translation_key="icon_application",
            fallback_name="Icon application",
        )
    )


# One variant per room count, so that entities are only made for rooms that
# exist and ZHA doesn't warn about the missing endpoints on every start.
for rooms in ROOM_ENDPOINTS:
    builder = (
        QuirkBuilder(DANFOSS, "0x0200")
        .filter(lambda device, rooms=rooms: _room_count(device) == rooms)
        .friendly_name(manufacturer=DANFOSS, model="Icon main controller")
        .replace_cluster_occurrences(
            DanfossIconThermostatCluster, replace_client_instances=False
        )
        .replace_cluster_occurrences(
            DanfossIconDiagnosticsCluster, replace_client_instances=False
        )
    )
    for ep in range(1, rooms + 1):
        builder = _add_room(builder, ep)
    _add_controller(builder).add_to_registry()
