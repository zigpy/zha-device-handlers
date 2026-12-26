"""Danfoss Icon2 floor heating main controller.

The Icon2 main controller exposes one endpoint per configured room (zone),
numbered from 1 and up to 15, each with a Thermostat cluster. Endpoint 232 is
the controller itself.

Without a quirk, the standard ``pi_heating_demand`` and ``running_state``
attributes are not available on the zone endpoints, so ZHA cannot tell whether
a zone is heating. Danfoss reports this in the manufacturer specific
``output_status`` attribute instead. This quirk:

- adds the Danfoss attributes to the Thermostat cluster of every zone,
- groups each zone's entities in a child device,
- exposes ``output_status`` as a running binary sensor per zone, plus the room
  thermostat's battery and a problem sensor from ``room_status_code``. The
  room status is not reported, so a zone reads it when its output status is
  reported and the cached value is older than an hour,
- derives ``running_state`` from ``output_status`` so the climate entities get
  an HVAC action (heating / cooling / idle), also from the attribute cache
  after a restart. Cooling is used when the controller reports cool water flow
  (``system_status_water`` on endpoint 232). That attribute is not reported
  either, so it is read when a zone becomes active and the cached value is
  missing or older than an hour,
- adds the controller's diagnostic attributes on endpoint 232 (not exposed as
  entities: the controller has little room for attribute reporting, and the
  heat supply request stayed inactive while zones were heating).

Attribute ids and types follow the Zigbee2MQTT Danfoss Icon2 converter. The
controller rejects reporting configuration for ``output_status`` unless the
attribute is declared as enum8.
"""

import time
from typing import Any, Final

import zigpy.types as t
from zigpy.zcl.clusters.general import PowerConfiguration
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.foundation import ZCLAttributeDef

from zhaquirks.builder import (
    PERCENTAGE,
    BinarySensorDeviceClass,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
    SensorDeviceClass,
    SensorStateClass,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.danfoss.thermostat import DANFOSS

DANFOSS_MANUFACTURER_CODE = 0x1246

ICON2_BASIC_CONTROLLER = "0x0210"
ICON2_ADVANCED_CONTROLLER = "0x0211"
# Model of the 24V room thermostats (with and without floor sensor). ZHA can keep
# a room endpoint's model instead of the controller's (endpoint 232) when pairing.
# The original Icon uses these thermostats too, but its zones work the same way.
ROOM_THERMOSTAT_24V = "0x8020"
ROOM_THERMOSTAT_24V_FLOOR_SENSOR = "0x8021"

# Rooms are numbered from endpoint 1. Only configured rooms are present on the
# device.
MAX_ZONES = 15
ZONE_ENDPOINTS = tuple(range(1, MAX_ZONES + 1))
CONTROLLER_ENDPOINT = 232

# Attributes that aren't reported (the controller has little room for attribute
# reporting) are read again when their cached value is older than this. The
# water flow direction only changes with a heating/cooling changeover, and a
# room fault doesn't need to show up within minutes.
REFRESH_MAX_AGE = 3600
# Wait between reads while the controller hasn't answered
REFRESH_RETRY = 300


class DanfossOutputStatus(t.enum8):
    """Zone actuator output."""

    Inactive = 0x00
    Active = 0x01


class DanfossHeatSupplyRequest(t.enum8):
    """Heat supply request from the controller to the heat source."""

    No_Request = 0x00
    Request = 0x01


class DanfossRoomStatusCode(t.bitmap16):
    """Room (zone) status code."""

    No_Error = 0x0000
    Missing_Room_Thermostat = 0x0101
    Room_Thermostat_Touch_Error = 0x0201
    Floor_Sensor_Short_Circuit = 0x0401
    Floor_Sensor_Disconnected = 0x0801
    Battery_Low = 0x1001
    Battery_Critical = 0x2001


class DanfossRoomFloorSensorMode(t.enum8):
    """Room / floor sensor regulation mode."""

    Comfort = 0x00
    Floor_Only = 0x01
    Dual_Mode = 0x02


class DanfossSystemStatusWater(t.enum8):
    """Water flow direction in the system."""

    Hot_Water_Flow = 0x00
    Cool_Water_Flow = 0x01


class DanfossMultimasterRole(t.enum8):
    """Role of the controller in a multi-master installation."""

    Invalid_Unused = 0x00
    Master = 0x01
    Slave_1 = 0x02
    Slave_2 = 0x03


class RefreshingCluster(CustomCluster):
    """Cluster that reads unreported attributes again when they get old."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the refresh times."""
        super().__init__(*args, **kwargs)
        self._refresh_updated: dict[int, float] = {}
        self._refresh_read: dict[int, float] = {}

    def refresh_attribute(self, attribute: ZCLAttributeDef) -> None:
        """Read the attribute if it is missing or older than the max age."""
        if self.is_attribute_unsupported(attribute):
            return

        now = time.monotonic()
        updated = self._refresh_updated.get(attribute.id)
        read = self._refresh_read.get(attribute.id)
        if (updated is not None and now - updated < REFRESH_MAX_AGE) or (
            read is not None and now - read < REFRESH_RETRY
        ):
            return

        # Limits the reads while one is pending or the device doesn't answer
        self._refresh_read[attribute.id] = now
        self.create_catching_task(self.read_attributes([attribute.name]))

    def _update_attribute(
        self, attrid: int | t.uint16_t | ZCLAttributeDef, value: Any
    ) -> None:
        """Remember when an attribute was last received."""
        super()._update_attribute(attrid, value)

        if isinstance(attrid, ZCLAttributeDef):
            attrid = attrid.id
        self._refresh_updated[attrid] = time.monotonic()


class DanfossIcon2ThermostatCluster(RefreshingCluster, Thermostat):
    """Thermostat cluster of an Icon2 zone."""

    class AttributeDefs(Thermostat.AttributeDefs):
        """Danfoss Icon2 zone attributes."""

        room_status_code: Final = ZCLAttributeDef(
            id=0x4100,
            type=DanfossRoomStatusCode,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        output_status: Final = ZCLAttributeDef(
            id=0x4110,
            type=DanfossOutputStatus,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        room_floor_sensor_mode: Final = ZCLAttributeDef(
            id=0x4120,
            type=DanfossRoomFloorSensorMode,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        floor_min_setpoint: Final = ZCLAttributeDef(
            id=0x4121,
            type=t.int16s,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        floor_max_setpoint: Final = ZCLAttributeDef(
            id=0x4122,
            type=t.int16s,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )

    def _update_attribute(
        self, attrid: int | t.uint16_t | ZCLAttributeDef, value: Any
    ) -> None:
        """Mirror the output status into running_state for the HVAC action."""
        super()._update_attribute(attrid, value)

        if isinstance(attrid, ZCLAttributeDef):
            attrid = attrid.id

        if attrid == self.AttributeDefs.output_status.id:
            self.update_running_state()
            self.refresh_attribute(self.AttributeDefs.room_status_code)

    def get(self, key: int | str, default: Any | None = None) -> Any:
        """Return running_state derived from the cached output status.

        The attribute cache restored at startup doesn't go through
        `_update_attribute`, so running_state is derived when it's read.
        """
        if key in (
            Thermostat.AttributeDefs.running_state.id,
            Thermostat.AttributeDefs.running_state.name,
        ):
            running_state = self._derive_running_state()
            if running_state is not None:
                return running_state
        return super().get(key, default)

    def _controller_diagnostic(self) -> "DanfossIcon2DiagnosticCluster | None":
        """Return the controller's Diagnostic cluster."""
        controller = self.endpoint.device.endpoints.get(CONTROLLER_ENDPOINT)
        diagnostic = getattr(controller, Diagnostic.ep_attribute, None)
        if not isinstance(diagnostic, DanfossIcon2DiagnosticCluster):
            return None
        return diagnostic

    def _derive_running_state(self) -> int | None:
        """Derive running_state from the output status and the water flow."""
        output_status = super().get(self.AttributeDefs.output_status.name)
        if output_status is None:
            return None

        if output_status != DanfossOutputStatus.Active:
            return Thermostat.RunningState.Idle

        diagnostic = self._controller_diagnostic()
        if diagnostic is not None and diagnostic.cooling:
            return Thermostat.RunningState.Cool_State_On
        return Thermostat.RunningState.Heat_State_On

    def update_running_state(self) -> None:
        """Update running_state and refresh the water flow for an active zone."""
        running_state = self._derive_running_state()
        if running_state is None:
            return

        super()._update_attribute(
            Thermostat.AttributeDefs.running_state.id, running_state
        )

        if running_state != Thermostat.RunningState.Idle:
            diagnostic = self._controller_diagnostic()
            if diagnostic is not None:
                diagnostic.refresh_attribute(
                    diagnostic.AttributeDefs.system_status_water
                )


class DanfossIcon2DiagnosticCluster(RefreshingCluster, Diagnostic):
    """Diagnostic cluster of the Icon2 main controller."""

    class AttributeDefs(Diagnostic.AttributeDefs):
        """Danfoss Icon2 controller attributes."""

        system_status_code: Final = ZCLAttributeDef(
            id=0x4000,
            type=t.bitmap16,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        heat_supply_request: Final = ZCLAttributeDef(
            id=0x4031,
            type=DanfossHeatSupplyRequest,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        system_status_water: Final = ZCLAttributeDef(
            id=0x4200,
            type=DanfossSystemStatusWater,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )
        multimaster_role: Final = ZCLAttributeDef(
            id=0x4201,
            type=DanfossMultimasterRole,
            access="rp",
            manufacturer_code=DANFOSS_MANUFACTURER_CODE,
        )

    @property
    def cooling(self) -> bool:
        """Return True if the controller reports cool water flow."""
        return (
            self.get(self.AttributeDefs.system_status_water.name)
            == DanfossSystemStatusWater.Cool_Water_Flow
        )

    def _update_attribute(
        self, attrid: int | t.uint16_t | ZCLAttributeDef, value: Any
    ) -> None:
        """Update the zones' running_state when the water flow changes."""
        super()._update_attribute(attrid, value)

        if isinstance(attrid, ZCLAttributeDef):
            attrid = attrid.id

        if attrid == self.AttributeDefs.system_status_water.id:
            for endpoint in self.endpoint.device.non_zdo_endpoints:
                thermostat = endpoint.in_clusters.get(Thermostat.cluster_id)
                if isinstance(thermostat, DanfossIcon2ThermostatCluster):
                    thermostat.update_running_state()


# Only configured rooms are present as endpoints, but quirks are static and a
# model may only have one quirk, so entities are declared for all possible zones.
# ZHA skips (and logs) the ones whose endpoint doesn't exist.
builder = (
    QuirkBuilder(DANFOSS, ICON2_BASIC_CONTROLLER)
    .applies_to(DANFOSS, ICON2_ADVANCED_CONTROLLER)
    .applies_to(DANFOSS, ROOM_THERMOSTAT_24V)
    .applies_to(DANFOSS, ROOM_THERMOSTAT_24V_FLOOR_SENSOR)
    .friendly_name(manufacturer=DANFOSS, model="Icon2 main controller")
    # Only zone endpoints have a Thermostat cluster
    .replace_cluster_occurrences(
        DanfossIcon2ThermostatCluster, replace_client_instances=False
    )
    .replaces(DanfossIcon2DiagnosticCluster, endpoint_id=CONTROLLER_ENDPOINT)
)

for zone in ZONE_ENDPOINTS:
    builder = (
        # Each zone is a child device, so its climate entity and sensors are
        # grouped. ZHA only creates the child devices that get entities.
        builder.child_device(
            str(zone),
            endpoint_id=zone,
            translation_key="zone",
            translation_placeholders={"index": str(zone)},
            fallback_name=f"Zone {zone}",
        )
        .binary_sensor(
            attribute_name=DanfossIcon2ThermostatCluster.AttributeDefs.output_status.name,
            cluster_id=DanfossIcon2ThermostatCluster.cluster_id,
            endpoint_id=zone,
            entity_type=EntityType.STANDARD,
            device_class=BinarySensorDeviceClass.RUNNING,
            reporting_config=ReportingConfig(
                min_interval=0, max_interval=900, reportable_change=1
            ),
            fallback_name="Running",
        )
        .binary_sensor(
            attribute_name=DanfossIcon2ThermostatCluster.AttributeDefs.room_status_code.name,
            cluster_id=DanfossIcon2ThermostatCluster.cluster_id,
            endpoint_id=zone,
            entity_type=EntityType.DIAGNOSTIC,
            device_class=BinarySensorDeviceClass.PROBLEM,
            # Not reported, so read on startup and refreshed by the zone
            attribute_initialized_from_cache=False,
            attribute_converter=lambda value: value != DanfossRoomStatusCode.No_Error,
            fallback_name="Problem",
        )
        # ZHA only adds battery entities to battery powered devices, but its
        # battery cluster config still binds PowerConfiguration, reads the
        # battery on startup and configures reporting
        .sensor(
            attribute_name=PowerConfiguration.AttributeDefs.battery_percentage_remaining.name,
            cluster_id=PowerConfiguration.cluster_id,
            endpoint_id=zone,
            entity_type=EntityType.DIAGNOSTIC,
            divisor=2,
            device_class=SensorDeviceClass.BATTERY,
            state_class=SensorStateClass.MEASUREMENT,
            unit=PERCENTAGE,
            # PowerConfiguration is a device-level cluster
            child_device_id=str(zone),
            fallback_name="Battery",
        )
    )

builder.add_to_registry()
