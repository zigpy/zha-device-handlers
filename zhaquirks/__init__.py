"""Quirks implementations for the ZHA component of Homeassistant."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import logging
import pathlib
import pkgutil
import sys
import typing
from typing import Any

from zha.quirks import (
    DEVICE_REGISTRY as ZHA_DEVICE_REGISTRY,
    DeviceMatch,
    DeviceRegistry,
    ModelInfo,
    QuirkRegistryEntry,
    QuirkSource,
    ReplaceZigpyDevice,
)
from zigpy.const import SIG_MANUFACTURER, SIG_MODEL, SIG_MODELS_INFO
import zigpy.device
import zigpy.endpoint
import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.util import ListenableMixin
from zigpy.zcl import (
    AttributeClearedEvent,
    AttributeReportedEvent,
    AttributeUnsupportedEvent,
    AttributeUpdatedEvent,
    foundation,
)
from zigpy.zcl.clusters.general import LevelControl, PowerConfiguration
from zigpy.zcl.clusters.measurement import OccupancySensing
from zigpy.zcl.clusters.security import IasZone
from zigpy.zdo import types as zdotypes

from zhaquirks.builder.device import QuirkV2Device, QuirkV2Factory
from zhaquirks.builder.metadata import (
    QuirkDefinition,
    validate_button_event_entities,
    validate_button_event_matches,
    validate_button_event_triggers,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.legacy import (
    DEVICE_REGISTRY,
    PENDING_LEGACY_QUIRKS,
    CustomDevice,
    signature_matches,
)

from .const import (
    ATTRIBUTE_ID,
    ATTRIBUTE_NAME,
    CLUSTER_COMMAND,
    COMMAND_ATTRIBUTE_UPDATED,
    COMMAND_MOVE_DOWN_RELEASE,
    COMMAND_MOVE_UP_RELEASE,
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MANUFACTURER,
    MODEL,
    MODELS_INFO,
    MOTION_EVENT,
    NODE_DESCRIPTOR,
    OCCUPANCY_EVENT,
    OCCUPANCY_STATE,
    OFF,
    ON,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
    UNKNOWN,
    VALUE,
    ZHA_SEND_EVENT,
    ZONE_STATUS_CHANGE_COMMAND,
)

_LOGGER = logging.getLogger(__name__)


class Bus(ListenableMixin):
    """Event bus implementation."""

    def __init__(self, *args, **kwargs):
        """Init event bus."""
        super().__init__(*args, **kwargs)
        self._listeners = {}


class LocalDataCluster(CustomCluster):
    """Cluster meant to prevent remote calls.

    Set _CONSTANT_ATTRIBUTES to provide constant values for attribute ids.
    Set _DEFAULT_VALUES to provide default values for attribute ids. These are
    returned when no value is cached yet, but are overridden by any cached value.
    Set _VALID_ATTRIBUTES to provide a list of valid attribute ids that will never be shown as unsupported.
    These are attributes that should be populated later.
    """

    _DEFAULT_VALUES: dict[int, typing.Any] = {}
    _VALID_ATTRIBUTES: set[int] = set()

    def get(self, key: int | str, default: typing.Any | None = None) -> typing.Any:
        """Get cached attribute, falling back to _DEFAULT_VALUES then default."""
        try:
            attr_def = self.find_attribute(key)
        except KeyError:
            return default
        result = super().get(key)
        if result is not None:
            return result
        return self._DEFAULT_VALUES.get(attr_def.id, default)

    async def bind(self, **kwargs):
        """Prevent bind."""
        self.debug("binding LocalDataCluster")
        return (foundation.Status.SUCCESS,)

    async def unbind(self):
        """Prevent unbind."""
        self.debug("unbinding LocalDataCluster")
        return (foundation.Status.SUCCESS,)

    async def _configure_reporting(self, *args, **kwargs):  # pylint: disable=W0221
        """Prevent remote configure reporting."""
        self.debug("configuring reporting for LocalDataCluster")
        return (foundation.ConfigureReportingResponse.deserialize(b"\x00")[0],)

    async def read_attributes_raw(self, attributes, manufacturer=None, **kwargs):
        """Prevent remote reads."""
        msg = "reading attributes for LocalDataCluster"
        self.debug(f"{msg}: attributes={attributes} manufacturer={manufacturer}")
        records = [
            foundation.ReadAttributeRecord(
                attr, foundation.Status.UNSUPPORTED_ATTRIBUTE, foundation.TypeValue()
            )
            for attr in attributes
        ]
        for record in records:
            record.value.value = self._attr_cache.get(
                record.attrid, self._DEFAULT_VALUES.get(record.attrid)
            )
            if (
                record.value.value is not None
                or record.attrid in self._VALID_ATTRIBUTES
            ):
                record.status = foundation.Status.SUCCESS
        return (records,)

    async def _read_non_constant_attributes(
        self,
        attributes: dict[
            int | str | foundation.ZCLAttributeDef, foundation.ZCLAttributeDef
        ],
        *,
        allow_cache: bool,
        only_cache: bool,
        manufacturer: int | UndefinedType | None,
        **kwargs,
    ) -> typing.Any:
        """Serve attributes locally, without feeding the values back into the cache.

        zigpy stores every successful read result via `_update_attribute`. For a
        local cluster, the result already comes from the cache or `_DEFAULT_VALUES`,
        so that would persist defaults as if the device reported them, and convert
        values a second time on clusters that convert in `_update_attribute`.
        """
        success: dict[typing.Any, typing.Any] = {}
        failure: dict[typing.Any, typing.Any] = {}

        if allow_cache or only_cache:
            # Reads served from the cache have no side effects in zigpy
            success, failure = await super()._read_non_constant_attributes(
                attributes,
                allow_cache=True,
                only_cache=True,
                manufacturer=manufacturer,
                **kwargs,
            )

            if only_cache:
                return success, failure

            attributes = {
                attribute: attr_def
                for attribute, attr_def in attributes.items()
                if attribute not in success and attribute not in failure
            }

            if not attributes:
                return success, failure

        # Local reads are not split into separate requests
        kwargs.pop("split_requests", None)

        result = await self.read_attributes_raw(
            [attr_def.id for attr_def in attributes.values()],
            manufacturer=None if manufacturer is UNDEFINED else manufacturer,
            **kwargs,
        )

        if not isinstance(result[0], list):
            for attribute in attributes:
                failure[attribute] = result[0]

            return success, failure

        records = {record.attrid: record for record in result[0]}

        for attribute, attr_def in attributes.items():
            record = records.get(attr_def.id)

            if record is None:
                # Omitted from the response. zigpy re-reads such attributes alone, but
                # that can't help for a local read, so fail them right away
                failure[attribute] = foundation.Status.INSUFFICIENT_SPACE
                continue

            if record.status == foundation.Status.SUCCESS:
                value = record.value.value
                success[attribute] = value if value is None else attr_def.type(value)

                if self._attr_cache.is_unsupported(attr_def):
                    # Drop a stale unsupported mark, like zigpy does on a read
                    self._attr_cache.remove_unsupported(attr_def)
                    self.emit(
                        AttributeClearedEvent.event_type,
                        AttributeClearedEvent(
                            device_ieee=str(self.endpoint.device.ieee),
                            endpoint_id=self.endpoint.endpoint_id,
                            cluster_type=self.cluster_type,
                            cluster_id=self.cluster_id,
                            attribute_name=attr_def.name,
                            attribute_id=attr_def.id,
                            manufacturer_code=self._get_effective_manufacturer_code(
                                attr_def
                            ),
                        ),
                    )

                continue

            failure[attribute] = record.status

            if record.status == foundation.Status.UNSUPPORTED_ATTRIBUTE:
                # Keep marking attributes without a value as unsupported, like zigpy
                self.emit(
                    AttributeUnsupportedEvent.event_type,
                    AttributeUnsupportedEvent(
                        device_ieee=str(self.endpoint.device.ieee),
                        endpoint_id=self.endpoint.endpoint_id,
                        cluster_type=self.cluster_type,
                        cluster_id=self.cluster_id,
                        attribute_name=attr_def.name,
                        attribute_id=attr_def.id,
                        manufacturer_code=self._get_effective_manufacturer_code(
                            attr_def
                        ),
                    ),
                )

        return success, failure

    def _write_attr_records(self, attributes: dict) -> list[foundation.Attribute]:
        """Convert attributes dict to list of Attribute records."""
        records = []
        for attr, value in attributes.items():
            attr_def = self.find_attribute(attr)
            record = foundation.Attribute(
                attrid=attr_def.id, value=foundation.TypeValue()
            )
            record.value.value = attr_def.type(value)
            records.append(record)
        return records

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,  # XXX: default in quirks
        **kwargs,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Prevent remote writes."""
        msg = "writing attributes for LocalDataCluster"
        self.debug(f"{msg}: attributes={attributes} manufacturer={manufacturer}")
        for attrid, value in attributes.items():
            if isinstance(attrid, str):
                attrid = self.attributes_by_name[attrid].id
            elif attrid not in self.attributes:
                self.error("%d is not a valid attribute id", attrid)
                continue
            self._update_attribute(attrid, value)
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]


class EventableCluster(CustomCluster):
    """Cluster that generates events."""

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self.on_event(AttributeReportedEvent.event_type, self._handle_attribute_report)
        self.on_event(AttributeUpdatedEvent.event_type, self._handle_attribute_report)

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list[Any],
        *,
        dst_addressing: t.AddrMode | None = None,
    ):
        """Send cluster requests as events."""
        if (
            self.server_commands is not None
            and self.server_commands.get(hdr.command_id) is not None
        ):
            self.listener_event(
                ZHA_SEND_EVENT,
                self.server_commands.get(hdr.command_id, (hdr.command_id)).name,
                args,
            )

    def _handle_attribute_report(
        self, event: AttributeReportedEvent | AttributeUpdatedEvent
    ) -> None:
        """Handle attribute report or update event."""
        self.listener_event(
            ZHA_SEND_EVENT,
            COMMAND_ATTRIBUTE_UPDATED,
            {
                ATTRIBUTE_ID: event.attribute_id,
                ATTRIBUTE_NAME: event.attribute_name or UNKNOWN,
                VALUE: event.value,
            },
        )


class LevelControlWithMoveDirection(CustomCluster, LevelControl):
    """LevelControl cluster that tells the release of a dim button hold apart.

    Several remotes send the same stop command for both dim buttons, so the stop alone
    does not say which button was released. This tracks the direction of the move that
    started the hold and emits a `move_up_release` or `move_down_release` event for the
    stop, which a quirk's long release triggers can match. No event is emitted for a
    stop that follows no move, for instance after a restart in the middle of a hold.
    """

    def __init__(self, *args, **kwargs):
        """Initialize instance."""
        super().__init__(*args, **kwargs)
        self._last_move_direction: int | None = None

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list[Any],
        *,
        # This parameter is unused and kept only for backwards compatibility
        dst_addressing: t.AddrMode | None = None,
    ):
        """Handle cluster specific commands.

        Track move commands to remember direction for stop commands.
        """
        if hdr.command_id in (
            LevelControl.ServerCommandDefs.move.id,
            LevelControl.ServerCommandDefs.move_with_on_off.id,
        ):
            move_mode = args[0]
            self._last_move_direction = move_mode
        elif (
            hdr.command_id
            in (
                LevelControl.ServerCommandDefs.stop.id,
                LevelControl.ServerCommandDefs.stop_with_on_off.id,
            )
            and self._last_move_direction is not None
        ):
            event = (
                COMMAND_MOVE_UP_RELEASE
                if self._last_move_direction == LevelControl.MoveMode.Up
                else COMMAND_MOVE_DOWN_RELEASE
            )
            self.listener_event(ZHA_SEND_EVENT, event, [])
            self._last_move_direction = None

        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)


class GroupBoundCluster(CustomCluster):
    """Cluster that can only bind to a group instead of direct to hub.

    Binding this cluster results in binding to a group that the coordinator
    is a member of.
    """

    COORDINATOR_GROUP_ID = 0x30  # Group id with only coordinator as a member

    async def bind(self):
        """Bind cluster to a group."""
        # Ensure coordinator is a member of the group
        application = self._endpoint.device.application
        coordinator = application.get_device(application.state.node_info.ieee)
        await coordinator.add_to_group(
            self.COORDINATOR_GROUP_ID,
            name="Coordinator Group - Created by ZHAQuirks",
        )

        # Bind cluster to group
        dstaddr = zdotypes.MultiAddress()
        dstaddr.addrmode = 1
        dstaddr.nwk = self.COORDINATOR_GROUP_ID
        dstaddr.endpoint = self._endpoint.endpoint_id
        return await self._endpoint.device.zdo.Bind_req(
            self._endpoint.device.ieee,
            self._endpoint.endpoint_id,
            self.cluster_id,
            dstaddr,
        )


class DoublingPowerConfigurationCluster(CustomCluster, PowerConfiguration):
    """PowerConfiguration cluster implementation.

    This implementation doubles battery pct remaining for non standard devices
    that don't follow the reporting spec.
    """

    BATTERY_PERCENTAGE_REMAINING = 0x0021

    def _update_attribute(self, attrid, value):
        if attrid == self.BATTERY_PERCENTAGE_REMAINING:
            value = value * 2
        super()._update_attribute(attrid, value)


class PowerConfigurationCluster(CustomCluster, PowerConfiguration):
    """Common use power configuration cluster."""

    BATTERY_VOLTAGE_ATTR = 0x0020
    BATTERY_PERCENTAGE_REMAINING = 0x0021
    MIN_VOLTS = 1.5  # old 2.1
    MAX_VOLTS = 2.8  # old 3.2

    def _update_attribute(self, attrid, value):
        super()._update_attribute(attrid, value)
        if attrid == self.BATTERY_VOLTAGE_ATTR and value not in (0, 255):
            super()._update_attribute(
                self.BATTERY_PERCENTAGE_REMAINING,
                self._calculate_battery_percentage(value),
            )

    def emit(self, event_name: str, data=None) -> None:
        """Suppress unsupported event for battery percentage remaining.

        This attribute is computed from battery voltage by this quirk, so
        an unsupported response from the device should not clear the cache.
        """
        if (
            event_name == AttributeUnsupportedEvent.event_type
            and data is not None
            and data.attribute_id == self.BATTERY_PERCENTAGE_REMAINING
        ):
            return
        super().emit(event_name, data)

    def _calculate_battery_percentage(self, raw_value):
        volts = raw_value / 10
        volts = max(volts, self.MIN_VOLTS)
        volts = min(volts, self.MAX_VOLTS)

        percent = round(
            ((volts - self.MIN_VOLTS) / (self.MAX_VOLTS - self.MIN_VOLTS)) * 200
        )

        self.debug(
            "Voltage [RAW]:%s [Max]:%s [Min]:%s, Battery Percent: %s",
            raw_value,
            self.MAX_VOLTS,
            self.MIN_VOLTS,
            percent / 2,
        )

        return percent


class _Motion(CustomCluster, IasZone):
    """Self reset Motion cluster."""

    reset_s: int = 30

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self._loop = asyncio.get_running_loop()
        self._timer_handle = None

    @property
    def reset_after(self) -> int:
        """Seconds before resetting motion; override to derive from an attribute."""
        return self.reset_s

    def _turn_off(self):
        self._timer_handle = None
        self.debug("%s - Resetting motion sensor", self.endpoint.device.ieee)
        self.listener_event(
            CLUSTER_COMMAND, 253, ZONE_STATUS_CHANGE_COMMAND, [OFF, 0, 0, 0]
        )


class MotionWithReset(_Motion):
    """Self reset Motion cluster.

    Optionally send event over device bus.
    """

    send_occupancy_event: bool = False

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list[Any],
        *,
        dst_addressing: t.AddrMode | None = None,
    ):
        """Handle the cluster command."""
        # check if the command is for a zone status change of ZoneStatus.Alarm_1 or ZoneStatus.Alarm_2
        if hdr.command_id == ZONE_STATUS_CHANGE_COMMAND and args[0] & 3:
            if self._timer_handle:
                self._timer_handle.cancel()
            self._timer_handle = self._loop.call_later(self.reset_after, self._turn_off)
            if self.send_occupancy_event:
                self.endpoint.device.occupancy_bus.listener_event(OCCUPANCY_EVENT)


class MotionOnEvent(_Motion):
    """Motion based on received events from occupancy."""

    reset_s: int = 120

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self.endpoint.device.motion_bus.add_listener(self)

    def motion_event(self):
        """Motion event."""
        super().listener_event(
            CLUSTER_COMMAND, 254, ZONE_STATUS_CHANGE_COMMAND, [ON, 0, 0, 0]
        )

        self.debug("%s - Received motion event message", self.endpoint.device.ieee)

        if self._timer_handle:
            self._timer_handle.cancel()

        self._timer_handle = self._loop.call_later(self.reset_after, self._turn_off)


class _Occupancy(CustomCluster, OccupancySensing):
    """Self reset Occupancy cluster."""

    reset_s: int = 600

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self._timer_handle = None
        self._loop = asyncio.get_running_loop()

    def _turn_off(self):
        self._timer_handle = None
        self._update_attribute(OCCUPANCY_STATE, OFF)


class OccupancyOnEvent(_Occupancy):
    """Self reset occupancy from bus."""

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self.endpoint.device.occupancy_bus.add_listener(self)

    def occupancy_event(self):
        """Occupancy event."""
        self._update_attribute(OCCUPANCY_STATE, ON)

        if self._timer_handle:
            self._timer_handle.cancel()

        self._timer_handle = self._loop.call_later(self.reset_s, self._turn_off)


class OccupancyWithReset(_Occupancy):
    """Self reset Occupancy cluster and send event on motion bus."""

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        self.on_event(AttributeReportedEvent.event_type, self._handle_attribute_event)
        self.on_event(AttributeUpdatedEvent.event_type, self._handle_attribute_event)

    def _handle_attribute_event(
        self, event: AttributeReportedEvent | AttributeUpdatedEvent
    ) -> None:
        """Handle attribute report/update event."""
        if event.attribute_id == OCCUPANCY_STATE and event.value == ON:
            if self._timer_handle:
                self._timer_handle.cancel()
            self.endpoint.device.motion_bus.listener_event(MOTION_EVENT)
            self._timer_handle = self._loop.call_later(self.reset_s, self._turn_off)


class QuickInitDevice(CustomDevice):
    """Devices with quick initialization from quirk signature."""

    signature: dict[str, Any] | None = None

    @classmethod
    def from_signature(
        cls, device: zigpy.device.Device, model: str | None = None
    ) -> zigpy.device.Device:
        """Update device accordingly to quirk signature."""

        assert isinstance(cls.signature, dict)
        if model is None:
            model = cls.signature[MODEL]
        manufacturer = cls.signature.get(MANUFACTURER)
        if manufacturer is None:
            manufacturer = cls.signature[MODELS_INFO][0][0]

        device.node_desc = cls.signature[NODE_DESCRIPTOR]

        endpoints = cls.signature[ENDPOINTS]
        for ep_id, ep_data in endpoints.items():
            endpoint = device.add_endpoint(ep_id)
            endpoint.profile_id = ep_data[PROFILE_ID]
            endpoint.device_type = ep_data[DEVICE_TYPE]
            for cluster_id in ep_data[INPUT_CLUSTERS]:
                cluster = endpoint.add_input_cluster(cluster_id)
                if cluster.ep_attribute == "basic":
                    manuf_attr_id = cluster.attributes_by_name[MANUFACTURER].id
                    cluster._update_attribute(  # pylint: disable=W0212
                        manuf_attr_id, manufacturer
                    )
                    cluster._update_attribute(  # pylint: disable=W0212
                        cluster.attributes_by_name[MODEL].id, model
                    )
            for cluster_id in ep_data[OUTPUT_CLUSTERS]:
                endpoint.add_output_cluster(cluster_id)
            endpoint.status = zigpy.endpoint.Status.ZDO_INIT

        device.status = zigpy.device.Status.ENDPOINTS_INIT
        device.manufacturer = manufacturer
        device.model = model

        return device


class NoReplyMixin:
    """A simple mixin.

    Allows a cluster to have configurable list of command
    ids that do not generate an explicit reply.
    """

    void_input_commands: set[int] = {}

    async def command(self, command, *args, expect_reply=None, **kwargs):
        """Override the default Cluster command.

        expect_reply behavior is based on void_input_commands.
        Note that this method changes the default value of
        expect_reply to None. This allows the caller to explicitly force
        expect_reply to true.
        """

        if expect_reply is None and command in self.void_input_commands:
            cmd_expect_reply = False
        elif expect_reply is None:
            cmd_expect_reply = True  # the default
        else:
            cmd_expect_reply = expect_reply

        rsp = await super().command(
            command, *args, expect_reply=cmd_expect_reply, **kwargs
        )

        if expect_reply is None and command in self.void_input_commands:
            # Pretend we received a default reply
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command, status=foundation.Status.SUCCESS)

        return rsp


def _legacy_quirk_to_registry_entry(cls: type[CustomDevice]) -> QuirkRegistryEntry:
    """Compile a legacy v1 `CustomDevice` subclass into a ZHA registry entry."""
    signature = cls.signature
    models_info = signature.get(SIG_MODELS_INFO)

    if models_info:
        applies_to = tuple(
            ModelInfo(manufacturer=manuf, model=model) for manuf, model in models_info
        )
    else:
        manufacturer = signature.get(SIG_MANUFACTURER)
        model = signature.get(SIG_MODEL)

        # A v1 quirk with neither manufacturer nor model matches on endpoint
        # signature alone; an empty `applies_to` makes it a wildcard entry.
        if manufacturer is None and model is None:
            applies_to = ()
        else:
            applies_to = (ModelInfo(manufacturer=manufacturer, model=model),)

    return QuirkRegistryEntry(
        device_match=DeviceMatch(
            applies_to=applies_to,
            filters=(signature_matches(signature),),
        ),
        zigpy_transforms=(ReplaceZigpyDevice(cls),),
        zha_device_factory=_legacy_zha_device_factory(cls),
        source=QuirkSource.from_class(cls),
    )


def _legacy_zha_device_factory(cls: type[CustomDevice]) -> QuirkV2Factory | None:
    """Return the ZHA device factory exposing a v1 quirk's button event entities.

    v1 quirks have no ZHA-level metadata otherwise, so a quirk without button event
    entities keeps the plain ZHA device.
    """
    entities = tuple(cls.button_event_entities)
    if not entities:
        return None

    triggers = getattr(cls, "device_automation_triggers", {})
    validate_button_event_entities(entities)
    for entity_metadata in entities:
        validate_button_event_triggers(entity_metadata, triggers)
    validate_button_event_matches(entities, triggers)

    return QuirkV2Factory(QuirkV2Device, QuirkDefinition(entity_metadata=entities))


def _register_pending_quirks(*, swallow_errors: bool = False) -> None:
    """Drain legacy v1 quirks queued by imports into ZHA's unified registry.

    With `swallow_errors`, a quirk that fails to register is logged and skipped instead
    of raising, so one broken custom quirk cannot keep ZHA from starting.
    """

    for cls in PENDING_LEGACY_QUIRKS:
        try:
            entry = _legacy_quirk_to_registry_entry(cls)
            if swallow_errors:
                # `register` can index some of an entry's models before it rejects
                # another one, so try it on an empty registry first: a skipped
                # quirk must not stay registered for part of its models
                DeviceRegistry().register(entry)
            ZHA_DEVICE_REGISTRY.register(entry)
        except Exception:
            if not swallow_errors:
                raise
            _LOGGER.exception("Failed to register custom quirk %r", cls)

    PENDING_LEGACY_QUIRKS.clear()


def setup(custom_quirks_path: str | None = None) -> None:
    """Register all quirks with zigpy and ZHA, including optional custom quirks.

    Imports every `zhaquirks` module (firing the registration side effects of v1
    `CustomDevice` subclasses into zigpy's registry and v2 `QuirkBuilder`
    definitions into ZHA's) and loads custom quirks from `custom_quirks_path`.
    Owned here (rather than ZHA's gateway) so ZHA never imports zhaquirks.
    """
    if custom_quirks_path is not None:
        path = pathlib.Path(custom_quirks_path)
        # Remove stale custom quirks from both the v1 (zigpy) and v2 (ZHA)
        # registries before re-importing.
        DEVICE_REGISTRY.purge_custom_quirks(path)
        ZHA_DEVICE_REGISTRY.purge_custom_quirks(path)

    # Import all quirks in the `zhaquirks` package first
    for _importer, modname, _ispkg in pkgutil.walk_packages(
        path=__path__,
        prefix=__name__ + ".",
    ):
        _LOGGER.debug("Loading quirks module %r", modname)
        importlib.import_module(modname)

    # Drain the quirks queued by the imports above into ZHA's registry.
    _register_pending_quirks()

    if custom_quirks_path is None:
        return

    path = pathlib.Path(custom_quirks_path)
    _LOGGER.debug("Loading custom quirks from %r", path)

    loaded = False

    # Treat the custom quirk path (e.g. `/config/custom_quirks/`) itself as a module
    for importer, modname, _ispkg in pkgutil.walk_packages(path=[str(path)]):
        _LOGGER.debug("Loading custom quirk module %r", modname)

        try:
            spec = importer.find_spec(modname)
            module = importlib.util.module_from_spec(spec)
            sys.modules[modname] = module
            spec.loader.exec_module(module)
        except Exception:
            _LOGGER.exception("Unexpected exception importing custom quirk %r", modname)
        else:
            loaded = True

    # Custom quirks queued new v1/v2 registrations during the import above; drain
    # them too, or they never reach ZHA's registry and silently fail to resolve.
    # A broken custom quirk is logged and skipped rather than failing startup.
    _register_pending_quirks(swallow_errors=True)

    if loaded:
        _LOGGER.warning(
            "Loaded custom quirks. Please contribute them to"
            " https://github.com/zigpy/zha-device-handlers"
        )
