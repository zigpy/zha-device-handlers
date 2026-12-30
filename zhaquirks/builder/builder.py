"""Quirks v2 builder."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum
import inspect
import logging
import pathlib
from types import FrameType
from typing import TYPE_CHECKING, Any, Self, overload

from frozendict import frozendict
from zha.application import (  # noqa: F401
    EntityPlatform,
    EntityType,
    Platform,
    # `discovery` must be imported before `zha.zigbee.device`: the platform
    # modules it loads participate in an import cycle with the device module and
    # cannot be loaded while `zha.zigbee.device` is only partially initialized.
    discovery,
)
from zha.application.platforms import PlatformEntity, ZclPlatformEntity
from zha.application.platforms.binary_sensor import DeviceValueBinarySensor
from zha.application.platforms.binary_sensor.device_class import BinarySensorDeviceClass
from zha.application.platforms.number import DeviceValueNumber
from zha.application.platforms.number.device_class import NumberDeviceClass
from zha.application.platforms.select import DeviceValueSelect
from zha.application.platforms.sensor import DeviceValueSensor
from zha.application.platforms.sensor.device_class import (
    SensorDeviceClass,
    SensorStateClass,
)
from zha.application.platforms.switch import DeviceValueSwitch
from zha.quirks import (
    DEVICE_REGISTRY,
    DeviceMatch,
    DeviceRegistry,
    FilterType,
    ModelInfo,
    QuirkRegistryEntry,
    QuirkSource,
    ReplaceZigpyDevice,
)
from zha.zigbee.child_device import DEVICE_LEVEL_CLUSTERS
from zha.zigbee.device import ZigbeeDevice
import zigpy.device
import zigpy.endpoint
import zigpy.profiles.zha
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import Cluster, ClusterType
from zigpy.zcl.foundation import ZCLAttributeDef
from zigpy.zdo.types import NodeDescriptor

from zhaquirks.builder.device import QuirkV2Device, QuirkV2Factory
from zhaquirks.builder.discovery import QUIRKS_ENTITY_META_TO_ENTITY_CLASS
from zhaquirks.builder.metadata import (
    AddedEntityMetadata,
    BinarySensorMetadata,
    ButtonEvent,
    ButtonEventMetadata,
    ChangedEntityMetadata,
    ChildDeviceMetadata,
    DeviceAlertLevel,
    DeviceAlertMetadata,
    EntityFilter,
    EntityMetadata,
    ExposesFeatureMetadata,
    FriendlyNameMetadata,
    NumberMetadata,
    QuirkDefinition,
    ReplacedEntityMetadata,
    ReportingConfig,
    SwitchMetadata,
    WriteAttributeButtonMetadata,
    ZCLCommandButtonMetadata,
    ZCLEnumMetadata,
    ZCLSensorMetadata,
    thaw_device_automation_triggers,
    validate_button_event_entities,
    validate_button_event_matches,
    validate_button_event_triggers,
)
from zhaquirks.device import BaseCustomDevice, CustomZigpyDevice

if TYPE_CHECKING:
    from zha.zigbee.store import DeviceValueWriter
    from zigpy.store import StoredValue

_LOGGER = logging.getLogger(__name__)

# pylint: disable=too-many-instance-attributes
# pylint: disable=too-many-arguments

type DeviceOp = Callable[[zigpy.device.Device], None]


@dataclass(frozen=True)
class AddCluster:
    """Add a cluster to an endpoint.

    `cluster` is either a bare cluster id or a `Cluster` subclass. When
    `constant_attributes` is provided (mapping `ZCLAttributeDef` to value), the
    values are served by the cluster without contacting the device; this
    requires `cluster` to be a `CustomCluster` subclass.
    """

    cluster: int | type[Cluster]
    endpoint_id: int = 1
    cluster_type: ClusterType = ClusterType.Server
    constant_attributes: frozendict[ZCLAttributeDef, Any] = field(
        default_factory=frozendict
    )

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        if self.endpoint_id not in device.endpoints:
            _LOGGER.warning(
                "Cannot add cluster to missing endpoint %s on %s",
                self.endpoint_id,
                device,
            )
            return device
        endpoint = device.endpoints[self.endpoint_id]
        is_server = self.cluster_type == ClusterType.Server

        if isinstance(self.cluster, int):
            cluster = None
            cluster_id = self.cluster
        else:
            cluster = self.cluster(endpoint, is_server=is_server)
            cluster_id = cluster.cluster_id

        if is_server:
            cluster = endpoint.add_input_cluster(cluster_id, cluster)
        else:
            cluster = endpoint.add_output_cluster(cluster_id, cluster)

        if self.constant_attributes:
            cluster._CONSTANT_ATTRIBUTES = {
                attribute.id: value
                for attribute, value in self.constant_attributes.items()
            }

        return device


@dataclass(frozen=True)
class RemoveCluster:
    """Remove a cluster from an endpoint."""

    cluster_id: int
    endpoint_id: int = 1
    cluster_type: ClusterType = ClusterType.Server

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        if self.endpoint_id not in device.endpoints:
            _LOGGER.warning(
                "Cannot remove cluster from missing endpoint %s on %s",
                self.endpoint_id,
                device,
            )
            return device
        endpoint = device.endpoints[self.endpoint_id]
        if self.cluster_type == ClusterType.Server:
            endpoint.in_clusters.pop(self.cluster_id, None)
        else:
            endpoint.out_clusters.pop(self.cluster_id, None)

        return device


@dataclass(frozen=True)
class ReplaceCluster:
    """Replace a cluster on an endpoint with a `Cluster` subclass.

    `cluster_id` identifies the cluster to remove and defaults to the
    replacement's own cluster id. Cached attribute values of the replaced
    cluster (e.g. restored from the database) carry over to the replacement.
    """

    cluster: type[Cluster]
    cluster_id: int | None = None
    endpoint_id: int = 1
    cluster_type: ClusterType = ClusterType.Server

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        if self.endpoint_id not in device.endpoints:
            _LOGGER.warning(
                "Cannot replace cluster on missing endpoint %s on %s",
                self.endpoint_id,
                device,
            )
            return device
        endpoint = device.endpoints[self.endpoint_id]
        is_server = self.cluster_type == ClusterType.Server
        removed_cluster_id = (
            self.cluster.cluster_id if self.cluster_id is None else self.cluster_id
        )

        clusters = endpoint.in_clusters if is_server else endpoint.out_clusters
        cluster_ids = list(clusters)
        old_cluster = clusters.pop(removed_cluster_id, None)

        new_cluster = self.cluster(endpoint, is_server=is_server)
        if old_cluster is not None:
            # A replacement whose id is already used on the endpoint overwrites
            # that cluster: drop it so the replacement takes the replaced slot
            clusters.pop(new_cluster.cluster_id, None)

        if is_server:
            endpoint.add_input_cluster(new_cluster.cluster_id, new_cluster)
        else:
            endpoint.add_output_cluster(new_cluster.cluster_id, new_cluster)

        if old_cluster is not None:
            # Keep the replacement at the replaced cluster's position: ZHA binds
            # clusters and configures reporting in this order, which matters on
            # devices with a small reporting table. Re-append the clusters that
            # followed the replaced one so they end up behind the replacement.
            index = cluster_ids.index(removed_cluster_id)
            for cluster_id in cluster_ids[index + 1 :]:
                if cluster_id != new_cluster.cluster_id:
                    clusters[cluster_id] = clusters.pop(cluster_id)

            new_cluster._attr_cache_internal = old_cluster._attr_cache.clone(
                new_cluster
            )

        return device


@dataclass(frozen=True)
class ReplaceClusterOccurrences:
    """Replace a cluster with a `Cluster` subclass on every endpoint."""

    cluster: type[Cluster]
    cluster_types: tuple[ClusterType, ...] = (ClusterType.Server, ClusterType.Client)

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        for endpoint in device.non_zdo_endpoints:
            if (
                ClusterType.Server in self.cluster_types
                and self.cluster.cluster_id in endpoint.in_clusters
            ):
                device = ReplaceCluster(
                    cluster=self.cluster,
                    endpoint_id=endpoint.endpoint_id,
                    cluster_type=ClusterType.Server,
                )(device)

            if (
                ClusterType.Client in self.cluster_types
                and self.cluster.cluster_id in endpoint.out_clusters
            ):
                device = ReplaceCluster(
                    cluster=self.cluster,
                    endpoint_id=endpoint.endpoint_id,
                    cluster_type=ClusterType.Client,
                )(device)

        return device


@dataclass(frozen=True)
class AddEndpoint:
    """Add an endpoint to a device, if it does not already exist."""

    endpoint_id: int
    profile_id: int = zigpy.profiles.zha.PROFILE_ID
    device_type: int = 0xFF

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        if self.endpoint_id in device.endpoints:
            return device
        endpoint = device.add_endpoint(self.endpoint_id)
        endpoint.profile_id = self.profile_id
        endpoint.device_type = self.device_type
        # The device doesn't report this endpoint, so the interview doesn't initialize
        # it. Mark it initialized, as v1 replacement endpoints are: otherwise the
        # quirked device doesn't count as initialized, and zigpy drops its ZCL frames
        # and runs another initialization pass after every start or join.
        endpoint.status = zigpy.endpoint.Status.ZDO_INIT

        return device


@dataclass(frozen=True)
class RemoveEndpoint:
    """Remove an endpoint from a device."""

    endpoint_id: int

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        device.endpoints.pop(self.endpoint_id, None)

        return device


@dataclass(frozen=True)
class ReplaceEndpoint:
    """Set the profile and device type of an endpoint, creating it if needed."""

    endpoint_id: int
    profile_id: int = zigpy.profiles.zha.PROFILE_ID
    device_type: int = 0xFF

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        if self.endpoint_id in device.endpoints:
            endpoint = device.endpoints[self.endpoint_id]
        else:
            endpoint = device.add_endpoint(self.endpoint_id)
            # see `AddEndpoint`: the interview doesn't initialize an endpoint the
            # device doesn't report
            endpoint.status = zigpy.endpoint.Status.ZDO_INIT
        endpoint.profile_id = self.profile_id
        endpoint.device_type = self.device_type

        return device


@dataclass(frozen=True)
class SetNodeDescriptor:
    """Replace the node descriptor of a device."""

    node_descriptor: NodeDescriptor

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        device.node_desc = self.node_descriptor.freeze()

        return device


@dataclass(frozen=True)
class SetModelInfo:
    """Override the manufacturer and/or model of a device."""

    manufacturer: str | None = None
    model: str | None = None

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        if self.manufacturer is not None:
            device.manufacturer = self.manufacturer
        if self.model is not None:
            device.model = self.model

        return device


@dataclass(frozen=True)
class SetDeviceAutomationTriggers:
    """Set the quirk-defined device automation triggers on a device."""

    triggers: frozendict[tuple[str, str], frozendict[str, str]]

    def __call__(self, device: zigpy.device.Device) -> zigpy.device.Device:
        """Apply this operation to the given zigpy device."""
        device.device_automation_triggers = thaw_device_automation_triggers(
            self.triggers
        )

        return device


def _check_child_device_id_kwarg(kwargs: dict[str, Any]) -> None:
    """Reject a `child_device_id` entity keyword that isn't a string or `None`."""
    child_device_id = kwargs.get("child_device_id")
    if child_device_id is not None and not isinstance(child_device_id, str):
        raise TypeError(
            f"`child_device_id` must be a string or None, not {child_device_id!r}"
        )


def _describe_entity(entity_metadata: EntityMetadata) -> str:
    """Describe an exposed entity for an error message."""
    name = entity_metadata.resolved_unique_id_suffix or entity_metadata.fallback_name
    return (
        f"the {entity_metadata.entity_platform} entity {name!r}"
        f" on endpoint {entity_metadata.endpoint_id}"
    )


def _filter_matches_metadata(
    entity_filter: EntityFilter,
    entity_metadata: EntityMetadata,
    *,
    unique_id_end: str | None,
    unique_id_complete: bool,
    translation_key: str | None,
) -> bool | None:
    """Return whether a filter matches the entity an `EntityMetadata` exposes.

    `unique_id_end` is the known end of the entity's unique ID (the whole unique ID if
    `unique_id_complete`) and `translation_key` its translation key, each `None` if
    it is unknown. Returns `None` when the match can't be told before the entity
    exists: the filter has a `function`, or a field the builder doesn't know for the
    entity.
    """
    if (
        entity_filter.endpoint_id is not None
        and entity_filter.endpoint_id != entity_metadata.endpoint_id
    ):
        return False
    if entity_filter.cluster_id is not None and (
        entity_filter.cluster_id != entity_metadata.cluster_id
        or (
            entity_filter.cluster_type is not None
            and entity_filter.cluster_type != entity_metadata.cluster_type
        )
    ):
        return False
    if (
        entity_filter.platform is not None
        and entity_filter.platform != entity_metadata.entity_platform
    ):
        return False

    if entity_filter.unique_id_suffix is not None:
        filter_tail = "-" + entity_filter.unique_id_suffix.removeprefix("-")
        if unique_id_end is None or (
            not unique_id_complete and len(filter_tail) > len(unique_id_end)
        ):
            return None
        if not unique_id_end.endswith(filter_tail):
            return False

    if entity_filter.entity_cls is not None:
        entity_cls = QUIRKS_ENTITY_META_TO_ENTITY_CLASS.get(
            (
                Platform(entity_metadata.entity_platform.value),
                type(entity_metadata),
            )
        )
        if entity_cls is None:
            return None
        if entity_cls is not entity_filter.entity_cls:
            return False

    if entity_filter.translation_key is not None:
        if translation_key is None:
            return None
        if translation_key != entity_filter.translation_key:
            return False

    if entity_filter.function is not None or entity_filter.device_class is not None:
        return None

    return True


class QuirkBuilder:
    """Builder compiling a declarative quirk into a registered `ZigbeeDevice` subclass."""

    def __init__(
        self,
        manufacturer: str | None | UndefinedType = UNDEFINED,
        model: str | None | UndefinedType = UNDEFINED,
        registry: DeviceRegistry = DEVICE_REGISTRY,
    ) -> None:
        """Initialize the quirk builder."""
        self.registry: DeviceRegistry = registry
        self.manufacturer_model_metadata: list[ModelInfo] = []
        self.friendly_name_metadata: FriendlyNameMetadata | None = None
        self.exposes_features: list[ExposesFeatureMetadata] = []
        self.device_alerts: list[DeviceAlertMetadata] = []
        self.disabled_default_entities: list[EntityFilter] = []
        self.changed_entity_metadata: list[ChangedEntityMetadata] = []
        self.filters: list[FilterType] = []
        self.firmware_version_min: int | None = None
        self.firmware_version_max: int | None = None
        self.firmware_version_allow_missing: bool = True
        self.custom_device_class: type[ZigbeeDevice] | None = None
        self.custom_zigpy_device_class: type[BaseCustomDevice] = CustomZigpyDevice
        self.device_node_descriptor: NodeDescriptor | None = None
        self.skip_device_configuration: bool = False
        self.removes_endpoint_ops: list[RemoveEndpoint] = []
        self.adds_endpoint_ops: list[AddEndpoint] = []
        self.replaces_endpoint_ops: list[ReplaceEndpoint] = []
        self.removes_ops: list[RemoveCluster] = []
        self.adds_ops: list[AddCluster] = []
        self.replaces_ops: list[ReplaceCluster] = []
        self.replace_occurrences_ops: list[ReplaceClusterOccurrences] = []
        self.entity_metadata: list[EntityMetadata] = []
        self.added_entities: list[AddedEntityMetadata] = []
        self.replaced_entities: list[ReplacedEntityMetadata] = []
        self.device_automation_triggers_metadata: dict[
            tuple[str, str], dict[str, str]
        ] = {}
        self.child_devices: list[ChildDeviceMetadata] | None = None

        current_frame: FrameType = inspect.currentframe()
        caller: FrameType = current_frame.f_back
        self.quirk_file = pathlib.Path(caller.f_code.co_filename)
        self.quirk_file_line = caller.f_lineno
        self.quirk_module: str = caller.f_globals["__name__"]

        if manufacturer is not UNDEFINED or model is not UNDEFINED:
            self.applies_to(
                manufacturer=manufacturer if manufacturer is not UNDEFINED else None,
                model=model if model is not UNDEFINED else None,
            )

    def _add_entity_metadata(self, entity_metadata: EntityMetadata) -> Self:
        """Register new entity metadata.

        Primary entities are validated in `add_to_registry`, once the child devices,
        which each can have a primary entity, are known.
        """
        self.entity_metadata.append(entity_metadata)
        return self

    def _resolve_child_device_id(
        self,
        entity_metadata: EntityMetadata,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> str | None:
        """Return the id of the child device an exposed entity will belong to.

        An explicit `child_device_id` overrides the one of the entity metadata.
        """
        if child_device_id is UNDEFINED:
            child_device_id = entity_metadata.child_device_id

        if child_device_id is not UNDEFINED:
            return child_device_id

        # ZHA keeps entities of device-level clusters on the main device
        if entity_metadata.cluster_id in DEVICE_LEVEL_CLUSTERS:
            return None

        for child_device in self.child_devices or ():
            if entity_metadata.endpoint_id in child_device.endpoint_ids:
                return child_device.id

        return None

    def _validate(self) -> None:
        """Validate the quirk as a whole."""
        child_device_ids = [
            child_device.id for child_device in self.child_devices or ()
        ]
        if len(child_device_ids) != len(set(child_device_ids)):
            raise ValueError(f"Duplicate child device ids: {child_device_ids}")

        endpoint_child_devices: dict[int, str] = {}
        for child_device in self.child_devices or ():
            for endpoint_id in child_device.endpoint_ids:
                if endpoint_id in endpoint_child_devices:
                    raise ValueError(
                        f"Endpoint {endpoint_id} is assigned to both child device"
                        f" {endpoint_child_devices[endpoint_id]!r} and"
                        f" {child_device.id!r}"
                    )
                endpoint_child_devices[endpoint_id] = child_device.id

        referenced_child_device_ids = (
            {
                entity.child_device_id
                for entity in self.entity_metadata
                if isinstance(entity.child_device_id, str)
            }
            | {
                change.new_child_device_id
                for change in self.changed_entity_metadata
                if isinstance(change.new_child_device_id, str)
            }
            | {
                entity.kwargs["child_device_id"]
                for entity in (*self.added_entities, *self.replaced_entities)
                if isinstance(entity.kwargs.get("child_device_id"), str)
            }
        )
        if unknown := referenced_child_device_ids - set(child_device_ids):
            raise ValueError(f"Entities refer to undefined child devices: {unknown}")

        # The main device and each child device can have a single primary entity
        primary_entities: dict[str | None, EntityMetadata] = {}
        for entity in self.entity_metadata:
            changed = self._changed_primary_and_child_device_id(entity)
            if changed is None:
                # A change ZHA applies at discovery may move or demote it
                continue

            primary, child_device_id = changed
            if not primary:
                continue

            device_id = self._resolve_child_device_id(entity, child_device_id)
            if device_id in primary_entities:
                device = (
                    "the main device"
                    if device_id is None
                    else f"child device {device_id!r}"
                )
                raise ValueError(
                    "Only one primary entity can be defined per device or child"
                    f" device, {device} has both"
                    f" {_describe_entity(primary_entities[device_id])}"
                    f" and {_describe_entity(entity)}"
                )
            primary_entities[device_id] = entity

    def _changed_primary_and_child_device_id(
        self, entity_metadata: EntityMetadata
    ) -> tuple[bool, str | None | UndefinedType] | None:
        """Return the primary flag and child device id of an exposed entity.

        ZHA applies `change_entity_metadata` to the quirk's own entities as well, so
        the matching changes are applied here in the same order, following the unique
        ID through `new_unique_id` changes for later `unique_id_suffix` filters.
        Returns `None` when a change of either value may apply but the builder can't
        tell whether it does, when `removes_entity` may remove the entity, or when a
        change makes it primary while ZHA may split the device on its own.
        """
        # The unique ID is `{ieee}-{endpoint_id}[-{suffix}]`
        suffix = entity_metadata.resolved_unique_id_suffix
        unique_id_end: str | None = f"-{entity_metadata.endpoint_id}" + (
            f"-{suffix}" if suffix is not None else ""
        )
        unique_id_complete = False
        # Without a translation key of its own, the entity may have a class default
        translation_key = entity_metadata.translation_key or None

        # ZHA drops removed entities before it applies the changes
        for entity_filter in self.disabled_default_entities:
            if (
                _filter_matches_metadata(
                    entity_filter,
                    entity_metadata,
                    unique_id_end=unique_id_end,
                    unique_id_complete=unique_id_complete,
                    translation_key=translation_key,
                )
                is not False
            ):
                return None

        primary = bool(entity_metadata.primary)
        child_device_id = entity_metadata.child_device_id

        for change in self.changed_entity_metadata:
            changes_device = (
                change.new_primary is not None
                or change.new_child_device_id is not UNDEFINED
            )
            if (
                not changes_device
                and change.new_unique_id is None
                and change.new_translation_key is None
            ):
                continue

            matches = _filter_matches_metadata(
                change.filter,
                entity_metadata,
                unique_id_end=unique_id_end,
                unique_id_complete=unique_id_complete,
                translation_key=translation_key,
            )
            if matches is None:
                if changes_device:
                    return None
                # The unique ID or translation key may have changed
                if change.new_unique_id is not None:
                    unique_id_end = None
                if change.new_translation_key is not None:
                    translation_key = None
                continue
            if not matches:
                continue

            if change.new_unique_id is not None:
                unique_id_end = change.new_unique_id
                unique_id_complete = True
            if change.new_translation_key is not None:
                translation_key = change.new_translation_key
            if change.new_primary is not None:
                primary = change.new_primary
            if change.new_child_device_id is not UNDEFINED:
                child_device_id = change.new_child_device_id

        if primary and not entity_metadata.primary and self.child_devices is None:
            # Promoted, on child devices ZHA may split off on its own
            return None

        return primary, child_device_id

    @overload
    def applies_to(self, manufacturer: str, model: str) -> Self: ...

    @overload
    def applies_to(self, manufacturer: str, model: None) -> Self: ...

    @overload
    def applies_to(self, manufacturer: None, model: str) -> Self: ...

    def applies_to(self, manufacturer: str | None, model: str | None) -> Self:
        """Register this quirk for the specified manufacturer and model."""
        if manufacturer is None and model is None:
            raise ValueError(
                "A manufacturer and/or model must be specified for a v2 quirk."
            )

        self.manufacturer_model_metadata.append(ModelInfo(manufacturer, model))
        return self

    # backward compatibility
    also_applies_to = applies_to

    def filter(self, filter_function: FilterType) -> Self:
        """Add a filter and returns self.

        The filter function should take a single argument, a zigpy.device.Device
        instance, and return a boolean if the condition the filter is testing
        passes.

        Ex: def some_filter(device: zigpy.device.Device) -> bool:
        """
        self.filters.append(filter_function)
        return self

    def firmware_version_filter(
        self,
        min_version: int | None = None,
        max_version: int | None = None,
        allow_missing: bool = True,
    ) -> Self:
        """Add a firmware version filter and returns self.

        The min_version and max_version are integers representing the firmware version,
        minimum inclusive but maximum exclusive. If allow_missing is True, the filter
        will pass if the device does not have a firmware version.
        """
        self.firmware_version_min = min_version
        self.firmware_version_max = max_version
        self.firmware_version_allow_missing = allow_missing
        return self

    def device_class(
        self, custom_device_class: type[ZigbeeDevice] | type[BaseCustomDevice]
    ) -> Self:
        """Use `zha_device_class` or `zigpy_device_class` instead (legacy compatibility)."""
        if issubclass(custom_device_class, ZigbeeDevice):
            return self.zha_device_class(custom_device_class)
        else:
            return self.zigpy_device_class(custom_device_class)

    def zha_device_class(self, custom_device_class: type[ZigbeeDevice]) -> Self:
        """Set the ZHA `ZigbeeDevice` subclass used as the base of this quirk's class."""
        self.custom_device_class = custom_device_class
        return self

    def zigpy_device_class(self, custom_device_class: type[BaseCustomDevice]) -> Self:
        """Replace the zigpy device object with an instance of the given class."""
        if not issubclass(custom_device_class, BaseCustomDevice):
            raise TypeError(
                f"{custom_device_class!r} is not a subclass of BaseCustomDevice"
            )
        self.custom_zigpy_device_class = custom_device_class
        return self

    def node_descriptor(self, node_descriptor: NodeDescriptor) -> Self:
        """Set the node descriptor and returns self."""
        self.device_node_descriptor = node_descriptor.freeze()
        return self

    def skip_configuration(self, skip_configuration: bool = True) -> Self:
        """Set the skip_configuration and returns self.

        If skip_configuration is True, reporting configuration will not be
        applied to any cluster on this device.
        """
        self.skip_device_configuration = skip_configuration
        return self

    def adds(
        self,
        cluster: int | type[Cluster],
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        constant_attributes: dict[ZCLAttributeDef, Any] | None = None,
    ) -> Self:
        """Add an `AddCluster` operation and return self.

        This method allows adding a cluster to a device when the quirk is applied.

        If cluster is an int, it will be used as the cluster_id. If cluster is a
        subclass of Cluster or CustomCluster, it will be used to create a new
        cluster instance.

        If constant_attributes is provided, it should be a dictionary of ZCLAttributeDef
        instances and their values. These attributes will be added to the cluster when
        the quirk is applied and the values will be constant.
        """
        self.adds_ops.append(
            AddCluster(
                cluster=cluster,
                endpoint_id=endpoint_id,
                cluster_type=cluster_type,
                constant_attributes=frozendict(constant_attributes or {}),
            )
        )
        return self

    def removes(
        self,
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
    ) -> Self:
        """Add a `RemoveCluster` operation and return self.

        This method allows removing a cluster from a device when the quirk is applied.
        """
        self.removes_ops.append(
            RemoveCluster(
                cluster_id=cluster_id,
                endpoint_id=endpoint_id,
                cluster_type=cluster_type,
            )
        )
        return self

    def replaces(
        self,
        replacement_cluster_class: type[Cluster],
        cluster_id: int | None = None,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
    ) -> Self:
        """Add a `ReplaceCluster` operation and return self.

        This method allows replacing a cluster on a device when the quirk is applied.

        replacement_cluster_class should be a subclass of Cluster or CustomCluster and
        will be used to create a new cluster instance to replace the existing cluster.

        If cluster_id is provided, it will be used as the cluster_id for the cluster to
        be removed. If cluster_id is not provided, the cluster_id of the replacement
        cluster will be used.
        """
        self.replaces_ops.append(
            ReplaceCluster(
                cluster=replacement_cluster_class,
                cluster_id=cluster_id,
                endpoint_id=endpoint_id,
                cluster_type=cluster_type,
            )
        )
        return self

    def replace_cluster_occurrences(
        self,
        replacement_cluster_class: type[Cluster],
        replace_server_instances: bool = True,
        replace_client_instances: bool = True,
    ) -> Self:
        """Add a `ReplaceClusterOccurrences` operation and return self.

        This method allows replacing a cluster on a device across all endpoints
        for the specified cluster types when the quirk is applied.
        """
        types = []
        if replace_server_instances:
            types.append(ClusterType.Server)
        if replace_client_instances:
            types.append(ClusterType.Client)
        self.replace_occurrences_ops.append(
            ReplaceClusterOccurrences(
                cluster=replacement_cluster_class,
                cluster_types=tuple(types),
            )
        )
        return self

    def adds_endpoint(
        self,
        endpoint_id: int,
        profile_id: int = zigpy.profiles.zha.PROFILE_ID,
        device_type: int = 0xFF,
    ) -> Self:
        """Add an `AddEndpoint` operation and return self."""
        self.adds_endpoint_ops.append(
            AddEndpoint(
                endpoint_id=endpoint_id,
                profile_id=profile_id,
                device_type=device_type,
            )
        )
        return self

    def removes_endpoint(self, endpoint_id: int) -> Self:
        """Add a `RemoveEndpoint` operation and return self."""
        self.removes_endpoint_ops.append(RemoveEndpoint(endpoint_id=endpoint_id))
        return self

    def replaces_endpoint(
        self,
        endpoint_id: int,
        profile_id: int = zigpy.profiles.zha.PROFILE_ID,
        device_type: int = 0xFF,
    ) -> Self:
        """Add a `ReplaceEndpoint` operation and return self."""
        self.replaces_endpoint_ops.append(
            ReplaceEndpoint(
                endpoint_id=endpoint_id,
                profile_id=profile_id,
                device_type=device_type,
            )
        )
        return self

    def enum(
        self,
        attribute_name: str,
        enum_class: type[Enum],
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        entity_platform: EntityPlatform = EntityPlatform.SELECT,
        entity_type: EntityType = EntityType.CONFIG,
        initially_disabled: bool = False,
        attribute_initialized_from_cache: bool = True,
        reporting_config: ReportingConfig | None = None,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing ZCLEnumMetadata and return self.

        This method allows exposing an enum based entity in Home Assistant.
        """
        self._add_entity_metadata(
            ZCLEnumMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=entity_platform,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                attribute_initialized_from_cache=attribute_initialized_from_cache,
                reporting_config=reporting_config,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                enum=enum_class,
                attribute_name=attribute_name,
                primary=primary,
            )
        )
        return self

    def sensor(
        self,
        attribute_name: str,
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        divisor: int = 1,
        multiplier: int = 1,
        suggested_display_precision: int = 1,
        entity_type: EntityType = EntityType.STANDARD,
        device_class: SensorDeviceClass | None = None,
        state_class: SensorStateClass | None = None,
        unit: str | None = None,
        initially_disabled: bool = False,
        attribute_initialized_from_cache: bool = True,
        attribute_converter: Callable[[Any], Any] | None = None,
        reporting_config: ReportingConfig | None = None,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing ZCLSensorMetadata and return self.

        This method allows exposing a sensor entity in Home Assistant.
        """
        self._add_entity_metadata(
            ZCLSensorMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=EntityPlatform.SENSOR,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                attribute_initialized_from_cache=attribute_initialized_from_cache,
                reporting_config=reporting_config,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                attribute_name=attribute_name,
                attribute_converter=attribute_converter,
                divisor=divisor,
                multiplier=multiplier,
                suggested_display_precision=suggested_display_precision,
                unit=unit,
                device_class=device_class,
                state_class=state_class,
                primary=primary,
            )
        )
        return self

    def switch(
        self,
        attribute_name: str,
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        force_inverted: bool = False,
        invert_attribute_name: str | None = None,
        off_value: int = 0,
        on_value: int = 1,
        entity_platform: EntityPlatform = EntityPlatform.SWITCH,
        entity_type: EntityType = EntityType.CONFIG,
        initially_disabled: bool = False,
        attribute_initialized_from_cache: bool = True,
        reporting_config: ReportingConfig | None = None,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing SwitchMetadata and return self.

        This method allows exposing a switch entity in Home Assistant.
        """
        self._add_entity_metadata(
            SwitchMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=entity_platform,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                attribute_initialized_from_cache=attribute_initialized_from_cache,
                reporting_config=reporting_config,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                attribute_name=attribute_name,
                force_inverted=force_inverted,
                invert_attribute_name=invert_attribute_name,
                off_value=off_value,
                on_value=on_value,
                primary=primary,
            )
        )
        return self

    def number(
        self,
        attribute_name: str,
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        min_value: float | None = None,
        max_value: float | None = None,
        step: float | None = None,
        unit: str | None = None,
        mode: str | None = None,
        multiplier: float | None = None,
        entity_type: EntityType = EntityType.CONFIG,
        device_class: NumberDeviceClass | None = None,
        initially_disabled: bool = False,
        attribute_initialized_from_cache: bool = True,
        reporting_config: ReportingConfig | None = None,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing NumberMetadata and return self.

        This method allows exposing a number entity in Home Assistant.
        """
        self._add_entity_metadata(
            NumberMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=EntityPlatform.NUMBER,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                attribute_initialized_from_cache=attribute_initialized_from_cache,
                reporting_config=reporting_config,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                attribute_name=attribute_name,
                min=min_value,
                max=max_value,
                step=step,
                unit=unit,
                mode=mode,
                multiplier=multiplier,
                device_class=device_class,
                primary=primary,
            )
        )
        return self

    def binary_sensor(
        self,
        attribute_name: str,
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        entity_type: EntityType = EntityType.DIAGNOSTIC,
        device_class: BinarySensorDeviceClass | None = None,
        initially_disabled: bool = False,
        attribute_initialized_from_cache: bool = True,
        attribute_converter: Callable[[Any], Any] | None = None,
        reporting_config: ReportingConfig | None = None,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing BinarySensorMetadata and return self.

        This method allows exposing a binary sensor entity in Home Assistant.
        """
        self._add_entity_metadata(
            BinarySensorMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=EntityPlatform.BINARY_SENSOR,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                attribute_initialized_from_cache=attribute_initialized_from_cache,
                reporting_config=reporting_config,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                attribute_name=attribute_name,
                attribute_converter=attribute_converter,
                device_class=device_class,
                primary=primary,
            )
        )
        return self

    def write_attr_button(
        self,
        attribute_name: str,
        attribute_value: int,
        cluster_id: int,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        entity_type: EntityType = EntityType.CONFIG,
        initially_disabled: bool = False,
        attribute_initialized_from_cache: bool = True,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing WriteAttributeButtonMetadata and return self.

        This method allows exposing a button entity in Home Assistant that writes
        a value to an attribute when pressed.
        """
        self._add_entity_metadata(
            WriteAttributeButtonMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=EntityPlatform.BUTTON,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                attribute_initialized_from_cache=attribute_initialized_from_cache,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                attribute_name=attribute_name,
                attribute_value=attribute_value,
                primary=primary,
            )
        )
        return self

    def command_button(
        self,
        command_name: str,
        cluster_id: int,
        command_args: tuple | None = None,
        command_kwargs: dict[str, Any] | None = None,
        cluster_type: ClusterType = ClusterType.Server,
        endpoint_id: int = 1,
        entity_type: EntityType = EntityType.CONFIG,
        initially_disabled: bool = False,
        unique_id_suffix: str | None = None,
        translation_key: str | None = None,
        fallback_name: str | None = None,
        primary: bool | None = None,
        *,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing ZCLCommandButtonMetadata and return self.

        This method allows exposing a button entity in Home Assistant that executes
        a ZCL command when pressed.
        """
        self._add_entity_metadata(
            ZCLCommandButtonMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=EntityPlatform.BUTTON,
                entity_type=entity_type,
                initially_disabled=initially_disabled,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                command_name=command_name,
                args=command_args if command_args is not None else (),
                kwargs=command_kwargs if command_kwargs is not None else frozendict(),
                primary=primary,
            )
        )
        return self

    def button_event(
        self,
        *,
        events: Sequence[ButtonEvent],
        cluster_id: int,
        cluster_type: ClusterType,
        unique_id_suffix: str,
        translation_key: str,
        fallback_name: str,
        endpoint_id: int = 1,
        initially_disabled: bool = False,
        primary: bool | None = None,
        translation_placeholders: dict[str, str] | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add an EntityMetadata containing ButtonEventMetadata and return self.

        This method allows exposing a button event entity in Home Assistant, one per
        physical button, firing standard button event types for the `zha_event`s
        the device sends. The entity is attached to the given cluster, which has to
        exist on the device, but fires for the `zha_event`s of any cluster.
        """
        self._add_entity_metadata(
            ButtonEventMetadata(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                entity_platform=EntityPlatform.EVENT,
                entity_type=EntityType.STANDARD,
                initially_disabled=initially_disabled,
                unique_id_suffix=unique_id_suffix,
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                child_device_id=child_device_id,
                fallback_name=fallback_name,
                events=events,
                primary=primary,
            )
        )
        return self

    def button_event_numbered(
        self,
        *,
        number: int,
        events: Sequence[ButtonEvent],
        cluster_id: int,
        cluster_type: ClusterType,
        endpoint_id: int = 1,
        initially_disabled: bool = False,
        primary: bool | None = None,
        child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Add a button event entity for a numbered button and return self.

        This is `button_event()` with the naming arguments derived from the button
        number: unique ID suffix `button_<number>`, translation key
        `button_numbered` with the number as placeholder, and `Button <number>` as
        fallback name.
        """
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise ValueError(f"A button number is a positive integer: {number!r}")

        return self.button_event(
            events=events,
            cluster_id=cluster_id,
            cluster_type=cluster_type,
            endpoint_id=endpoint_id,
            initially_disabled=initially_disabled,
            primary=primary,
            child_device_id=child_device_id,
            unique_id_suffix=f"button_{number}",
            translation_key="button_numbered",
            translation_placeholders={"number": str(number)},
            fallback_name=f"Button {number}",
        )

    def device_automation_triggers(
        self, device_automation_triggers: dict[tuple[str, str], dict[str, str]]
    ) -> Self:
        """Add device automation triggers and returns self."""
        self.device_automation_triggers_metadata.update(device_automation_triggers)
        return self

    def child_device(
        self,
        child_device_id: str,
        *,
        endpoint_id: int | None = None,
        endpoint_ids: list[int] | None = None,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
        fallback_name: str,
    ) -> Self:
        """Expose a logical part of the device, e.g. a gang, as a child device.

        Entities on the given endpoints belong to the child device, except entities of
        device-level clusters (e.g. battery, firmware). Single entities can be assigned
        with the `child_device_id` argument of the entity methods, or the
        `new_child_device_id` argument of `change_entity_metadata`, instead, which also
        overrides the device-level rule.

        Defining a child device replaces the automatic split of an allowlisted device
        in ZHA, and entities can only refer to child devices the quirk defines. To keep
        the child devices ZHA creates for such a device without the quirk, define one
        per split endpoint (`endpoint_id=`) the way ZHA does: id `str(endpoint_id)`,
        `translation_key="channel"`, `translation_placeholders={"index": ...}`
        (1-based, in endpoint order) and `fallback_name="Channel <index>"`. ZHA's split
        only moves entity kinds that repeat on several split endpoints, while a defined
        child device takes every entity on its endpoints, so keep the others on the
        main device with `child_device_id=None`.
        """
        if endpoint_id is not None and endpoint_ids is not None:
            raise ValueError("Use either endpoint_id or endpoint_ids, not both")

        if endpoint_id is not None:
            endpoint_ids = [endpoint_id]

        if self.child_devices is None:
            self.child_devices = []
        elif not self.child_devices:
            raise ValueError("Child devices are disabled for this quirk")

        self.child_devices.append(
            ChildDeviceMetadata(
                id=child_device_id,
                endpoint_ids=endpoint_ids or [],
                translation_key=translation_key,
                translation_placeholders=translation_placeholders or {},
                fallback_name=fallback_name,
            )
        )
        return self

    def disable_child_devices(self) -> Self:
        """Do not split the device into child devices.

        This turns off the automatic split ZHA applies to allowlisted devices.
        """
        if self.child_devices:
            raise ValueError("The quirk already defines child devices")

        self.child_devices = []
        return self

    def friendly_name(self, *, model: str, manufacturer: str) -> Self:
        """Rename the device."""
        self.friendly_name_metadata = FriendlyNameMetadata(
            model=model, manufacturer=manufacturer
        )
        return self

    def exposes_feature(
        self, feature: str, config: dict[str, Any] | None = None
    ) -> Self:
        """Add an exposed feature."""
        self.exposes_features.append(
            ExposesFeatureMetadata(feature=feature, config=config or {})
        )
        return self

    def device_alert(self, *, level: DeviceAlertLevel, message: str) -> Self:
        """Add a device alert."""
        self.device_alerts.append(DeviceAlertMetadata(level=level, message=message))
        return self

    def prevent_default_entity_creation(
        self,
        *,
        endpoint_id: int | None = None,
        cluster_id: int | None = None,
        cluster_type: ClusterType | None = None,
        unique_id_suffix: str | None = None,
        function: Callable[[Any], bool] | None = None,
    ) -> Self:
        """Do not create default entities."""
        return self.removes_entity(
            EntityFilter(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                unique_id_suffix=unique_id_suffix,
                function=function,
            )
        )

    def removes_entity(self, *filters: EntityFilter) -> Self:
        """Remove entities matching any of the filters."""
        self.disabled_default_entities.extend(filters)
        return self

    def adds_entity(
        self,
        entity_cls: type[PlatformEntity],
        *,
        endpoint_id: int | None = None,
        cluster_id: int | None = None,
        cluster_type: ClusterType = ClusterType.Server,
        **kwargs: Any,
    ) -> Self:
        """Add an entity of the given class, created with `kwargs`.

        A `ZclPlatformEntity` is bound to the given endpoint and cluster, any other
        `PlatformEntity` only to the device.
        """
        if "unique_id" in kwargs:
            raise ValueError(
                "The quirk sets the unique ID base, use `unique_id_suffix` instead"
            )

        _check_child_device_id_kwarg(kwargs)

        if issubclass(entity_cls, ZclPlatformEntity):
            if endpoint_id is None or cluster_id is None:
                raise ValueError(
                    f"{entity_cls!r} requires an `endpoint_id` and a `cluster_id`"
                )
        elif endpoint_id is not None or cluster_id is not None:
            raise ValueError(
                f"{entity_cls!r} is bound to the device, not to an endpoint or cluster"
            )

        self.added_entities.append(
            AddedEntityMetadata(
                entity_cls=entity_cls,
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
                kwargs=kwargs,
            )
        )
        return self

    def device_value_sensor(
        self,
        value: StoredValue[Any],
        *,
        unique_id_suffix: str | None = None,
        value_converter: Callable[[Any], Any] | None = None,
        divisor: int = 1,
        multiplier: int = 1,
        suggested_display_precision: int | None = None,
        entity_type: EntityType = EntityType.STANDARD,
        device_class: SensorDeviceClass | None = None,
        state_class: SensorStateClass | None = None,
        unit: str | None = None,
        initially_disabled: bool = False,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
        fallback_name: str,
        primary: bool | None = None,
    ) -> Self:
        """Add a sensor showing a device value.

        A device value is state that is not a ZCL attribute, kept in the device's
        store (`zha.zigbee.store.device_value` declares one). The quirk's cluster code
        sets it, as Tuya datapoints mapped with `DPToDeviceValueMapping` do. The
        entity is bound to the device, and its unique ID suffix defaults to the key.
        """
        if translation_key is None and device_class is None:
            raise ValueError(
                f"A device value sensor needs a translation_key or device_class: {value}"
            )

        return self.adds_entity(
            DeviceValueSensor,
            value=value,
            value_converter=value_converter,
            divisor=divisor,
            multiplier=multiplier,
            suggested_display_precision=suggested_display_precision,
            entity_type=entity_type,
            device_class=device_class,
            state_class=state_class,
            unit=unit,
            initially_disabled=initially_disabled,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
            fallback_name=fallback_name,
            primary=primary,
            unique_id_suffix=(
                unique_id_suffix if unique_id_suffix is not None else value.key
            ),
        )

    def device_value_number(
        self,
        value: StoredValue[Any],
        *,
        writer: DeviceValueWriter[Any] | None = None,
        unique_id_suffix: str | None = None,
        min_value: float | None = None,
        max_value: float | None = None,
        step: float | None = None,
        unit: str | None = None,
        mode: str | None = None,
        multiplier: float | None = None,
        entity_type: EntityType = EntityType.CONFIG,
        device_class: NumberDeviceClass | None = None,
        initially_disabled: bool = False,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
        fallback_name: str,
        primary: bool | None = None,
    ) -> Self:
        """Add a number showing and setting a device value.

        With a `writer` (`zha.zigbee.store.DeviceValueWriter`), setting the number
        sends the value to the device and the writer stores it. Without one, the value
        is a setting only the host keeps and is stored directly. The value is kept
        unscaled, and its unique ID suffix defaults to the key, as for
        `device_value_sensor`.
        """
        self._check_device_value_entity(value, translation_key, device_class)

        return self.adds_entity(
            DeviceValueNumber,
            value=value,
            writer=writer,
            min_value=min_value,
            max_value=max_value,
            step=step,
            unit=unit,
            mode=mode,
            multiplier=multiplier,
            entity_type=entity_type,
            device_class=device_class,
            initially_disabled=initially_disabled,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
            fallback_name=fallback_name,
            primary=primary,
            unique_id_suffix=(
                unique_id_suffix if unique_id_suffix is not None else value.key
            ),
        )

    def device_value_switch(
        self,
        value: StoredValue[Any],
        *,
        writer: DeviceValueWriter[Any] | None = None,
        unique_id_suffix: str | None = None,
        force_inverted: bool = False,
        off_value: int = 0,
        on_value: int = 1,
        entity_type: EntityType = EntityType.CONFIG,
        initially_disabled: bool = False,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
        fallback_name: str,
        primary: bool | None = None,
    ) -> Self:
        """Add a switch showing and setting a device value.

        The switch writes `on_value` and `off_value`; `writer` is as for
        `device_value_number`.
        """
        self._check_device_value_entity(value, translation_key, None)

        return self.adds_entity(
            DeviceValueSwitch,
            value=value,
            writer=writer,
            force_inverted=force_inverted,
            off_value=off_value,
            on_value=on_value,
            entity_type=entity_type,
            initially_disabled=initially_disabled,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
            fallback_name=fallback_name,
            primary=primary,
            unique_id_suffix=(
                unique_id_suffix if unique_id_suffix is not None else value.key
            ),
        )

    def device_value_select(
        self,
        value: StoredValue[Any],
        enum_class: type[Enum],
        *,
        writer: DeviceValueWriter[Any] | None = None,
        unique_id_suffix: str | None = None,
        entity_type: EntityType = EntityType.CONFIG,
        initially_disabled: bool = False,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
        fallback_name: str,
        primary: bool | None = None,
    ) -> Self:
        """Add a select showing and setting a device value as a member of an enum.

        Selecting an option writes the enum member, which is stored as its int
        value; `writer` is as for `device_value_number`.
        """
        self._check_device_value_entity(value, translation_key, None)

        if not issubclass(enum_class, int):
            raise TypeError(
                f"A device value select needs an int enum, not {enum_class!r}: "
                "members are stored as JSON"
            )

        return self.adds_entity(
            DeviceValueSelect,
            value=value,
            enum=enum_class,
            writer=writer,
            entity_type=entity_type,
            initially_disabled=initially_disabled,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
            fallback_name=fallback_name,
            primary=primary,
            unique_id_suffix=(
                unique_id_suffix if unique_id_suffix is not None else value.key
            ),
        )

    def device_value_binary_sensor(
        self,
        value: StoredValue[Any],
        *,
        unique_id_suffix: str | None = None,
        value_converter: Callable[[Any], Any] | None = None,
        entity_type: EntityType = EntityType.DIAGNOSTIC,
        device_class: BinarySensorDeviceClass | None = None,
        initially_disabled: bool = False,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
        fallback_name: str,
        primary: bool | None = None,
    ) -> Self:
        """Add a binary sensor showing a device value, as `device_value_sensor` does."""
        self._check_device_value_entity(value, translation_key, device_class)

        return self.adds_entity(
            DeviceValueBinarySensor,
            value=value,
            value_converter=value_converter,
            entity_type=entity_type,
            device_class=device_class,
            initially_disabled=initially_disabled,
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
            fallback_name=fallback_name,
            primary=primary,
            unique_id_suffix=(
                unique_id_suffix if unique_id_suffix is not None else value.key
            ),
        )

    @staticmethod
    def _check_device_value_entity(
        value: StoredValue[Any], translation_key: str | None, device_class: Any
    ) -> None:
        """Require a translation key or device class, as quirk entity metadata does.

        Home Assistant could name the entity by its fallback name alone, but quirk
        entities are translated, as `EntityMetadata` and `device_value_sensor` require.
        """
        if translation_key is None and device_class is None:
            raise ValueError(
                "A device value entity needs a translation_key or device_class: "
                f"{value}"
            )

    def replaces_entity(
        self,
        base_cls: type[PlatformEntity],
        new_cls: type[PlatformEntity],
        *,
        endpoint_id: int | None = None,
        cluster_id: int | None = None,
        cluster_type: ClusterType | None = None,
        filter: EntityFilter | None = None,
        **kwargs: Any,
    ) -> Self:
        """Replace the one default entity of exactly `base_cls` with one of `new_cls`.

        The entity is matched by `filter`, or by the given endpoint and cluster.
        `new_cls` is created with the unique ID base of the entity it replaces, and
        `kwargs`. It must keep the unique ID.
        """
        if "unique_id" in kwargs:
            raise ValueError(
                "A replacement keeps the unique ID of the entity it replaces"
            )

        _check_child_device_id_kwarg(kwargs)

        if issubclass(base_cls, ZclPlatformEntity) != issubclass(
            new_cls, ZclPlatformEntity
        ):
            raise TypeError(
                "A ZCL entity can only be replaced with a ZCL entity, a device-bound"
                " entity only with a device-bound entity"
            )

        if filter is None:
            filter = EntityFilter(
                endpoint_id=endpoint_id,
                cluster_id=cluster_id,
                cluster_type=cluster_type,
            )
        elif (endpoint_id, cluster_id, cluster_type) != (None, None, None):
            raise ValueError(
                "Pass either a `filter` or an `endpoint_id`/`cluster_id`/`cluster_type`"
            )

        self.replaced_entities.append(
            ReplacedEntityMetadata(
                base_cls=base_cls,
                filter=filter,
                entity_cls=new_cls,
                kwargs=kwargs,
            )
        )
        return self

    def change_entity_metadata(
        self,
        *,
        endpoint_id: int | None = None,
        cluster_id: int | None = None,
        cluster_type: ClusterType | None = None,
        unique_id_suffix: str | None = None,
        function: Callable[[Any], bool] | None = None,
        new_primary: bool | None = None,
        new_unique_id: str | None = None,
        new_translation_key: str | None = None,
        new_translation_placeholders: dict[str, str] | None = None,
        new_device_class: (
            BinarySensorDeviceClass | NumberDeviceClass | SensorDeviceClass | None
        ) = None,
        new_state_class: SensorStateClass | None = None,
        new_entity_category: EntityType | None = None,
        new_entity_registry_enabled_default: bool | None = None,
        new_fallback_name: str | None = None,
        new_child_device_id: str | None | UndefinedType = UNDEFINED,
    ) -> Self:
        """Change entity metadata for matching entities."""
        if cluster_id is not None and cluster_type is None:
            cluster_type = ClusterType.Server

        self.changed_entity_metadata.append(
            ChangedEntityMetadata(
                filter=EntityFilter(
                    endpoint_id=endpoint_id,
                    cluster_id=cluster_id,
                    cluster_type=cluster_type,
                    unique_id_suffix=unique_id_suffix,
                    function=function,
                ),
                new_primary=new_primary,
                new_unique_id=new_unique_id,
                new_translation_key=new_translation_key,
                new_translation_placeholders=new_translation_placeholders,
                new_device_class=new_device_class,
                new_state_class=new_state_class,
                new_entity_category=new_entity_category,
                new_entity_registry_enabled_default=new_entity_registry_enabled_default,
                new_fallback_name=new_fallback_name,
                new_child_device_id=new_child_device_id,
            ),
        )
        return self

    def _compile_transformations(self) -> tuple[DeviceOp, ...]:
        """Compile the accumulated cluster/endpoint operations, in v2 order."""
        ops: list[DeviceOp] = []

        if self.device_node_descriptor is not None:
            ops.append(SetNodeDescriptor(node_descriptor=self.device_node_descriptor))

        # endpoints need to be modified before clusters
        ops.extend(self.removes_endpoint_ops)
        ops.extend(self.adds_endpoint_ops)
        ops.extend(self.replaces_endpoint_ops)
        ops.extend(self.removes_ops)
        ops.extend(self.adds_ops)
        ops.extend(self.replaces_ops)
        ops.extend(self.replace_occurrences_ops)

        return tuple(ops)

    def add_to_registry(
        self, registry: DeviceRegistry | None = None
    ) -> QuirkRegistryEntry:
        """Compile the quirk into a `QuirkRegistryEntry` and register it."""
        if not self.manufacturer_model_metadata:
            raise ValueError(
                "At least one manufacturer and model must be specified for a v2 quirk."
            )

        self._validate()

        device_match = DeviceMatch(
            applies_to=tuple(self.manufacturer_model_metadata),
            filters=tuple(self.filters),
            firmware_version_min=self.firmware_version_min,
            firmware_version_max=self.firmware_version_max,
            firmware_version_allow_missing=self.firmware_version_allow_missing,
        )

        validate_button_event_entities(self.entity_metadata)
        for entity_metadata in self.entity_metadata:
            if isinstance(entity_metadata, ButtonEventMetadata):
                validate_button_event_triggers(
                    entity_metadata, self.device_automation_triggers_metadata
                )
        validate_button_event_matches(
            self.entity_metadata, self.device_automation_triggers_metadata
        )

        manufacturer, model = self.manufacturer_model_metadata[0]

        # Legacy `quirk_class` identity, now carried as provenance data.
        quirk_label = f"({manufacturer} / {model})"

        quirk_definition = QuirkDefinition(
            friendly_name=self.friendly_name_metadata,
            exposes_features=tuple(self.exposes_features),
            device_alerts=tuple(self.device_alerts),
            disabled_default_entities=tuple(self.disabled_default_entities),
            changed_entity_metadata=tuple(self.changed_entity_metadata),
            entity_metadata=tuple(self.entity_metadata),
            added_entities=tuple(self.added_entities),
            replaced_entities=tuple(self.replaced_entities),
            device_automation_triggers=self.device_automation_triggers_metadata,
            skip_configuration=self.skip_device_configuration,
            child_devices=(
                tuple(self.child_devices) if self.child_devices is not None else None
            ),
        )

        # Shared QuirkV2Device (or custom subclass) bound to this definition; no subclass minted.
        base = self.custom_device_class if self.custom_device_class else QuirkV2Device
        zha_device_factory = QuirkV2Factory(base, quirk_definition)

        # Clone the interviewed device (the first transform) before applying
        # modifications, so the bare device is left intact for persistence.
        clone = ReplaceZigpyDevice(self.custom_zigpy_device_class)

        ops = self._compile_transformations()

        # Stamp the triggers onto the resolved zigpy device (matching v1 quirks,
        # where they are a class attribute) so consumers reading only the zigpy
        # device — e.g. HA's early device trigger cache — see them too.
        if quirk_definition.device_automation_triggers:
            ops = (
                *ops,
                SetDeviceAutomationTriggers(
                    triggers=quirk_definition.device_automation_triggers
                ),
            )

        zigpy_transforms = (clone, *ops)

        entry = QuirkRegistryEntry(
            device_match=device_match,
            zigpy_transforms=zigpy_transforms,
            zha_device_factory=zha_device_factory,
            source=QuirkSource(
                module=self.quirk_module,
                file=str(self.quirk_file),
                line=self.quirk_file_line,
                label=quirk_label,
            ),
        )

        (registry or self.registry).register(entry)

        return entry

    def clone(self, omit_man_model_data: bool = True) -> Self:
        """Clone this QuirkBuilder potentially omitting manufacturer and model data."""

        # Share the registry instead of deep-copying every registered quirk
        new_builder = deepcopy(self, memo={id(self.registry): self.registry})
        if omit_man_model_data:
            new_builder.manufacturer_model_metadata = []
        return new_builder
