"""Tuya MCU communications."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import dataclasses
import datetime
import logging
import time
from typing import Any, Final

import zigpy.types as t
from zigpy.typing import UNDEFINED, UndefinedType
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import WindowCovering
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.foundation import ZCLAttributeDef

from zhaquirks import Bus, DoublingPowerConfigurationCluster

# add EnchantedDevice import for custom quirks backwards compatibility
from zhaquirks.tuya import (
    TUYA_MCU_COMMAND,
    TUYA_MCU_VERSION_RSP,
    TUYA_SET_TIME,
    DPToAttributeMapping as DpToAttributeMappingBase,
    EnchantedDevice,  # noqa: F401
    NoManufacturerCluster,
    PowerOnState,
    TuyaCommand,
    TuyaDatapointData,
    TuyaLocalCluster,
    TuyaNewManufCluster,
    TuyaTimePayload,
)

_LOGGER = logging.getLogger(__name__)

# New manufacturer attributes
ATTR_MCU_VERSION = 0xEF00

# manufacturer commands
TUYA_MCU_CONNECTION_STATUS = 0x25


class DPToAttributeMapping(DpToAttributeMappingBase):
    """Container for datapoint to cluster attribute update mapping."""

    def __init__(
        self,
        ep_attribute: str,
        attribute_name: str | tuple[str, ...],
        converter: Callable[[Any], Any] | None = None,
        dp_converter: Callable[[Any], Any] | None = None,
        endpoint_id: int | None = None,
    ):
        """Init method for compatibility with previous quirks using positional arguments."""
        super().__init__(ep_attribute, attribute_name, converter, endpoint_id)
        self.dp_converter = dp_converter
        if dp_converter:
            _LOGGER.debug(
                "DPToAttributeMapping with dp_converter is deprecated, use TuyaQuirkBuilder "
                "(or TuyaMCUCluster.attributes_to_dp_converters) instead. attribute_name: %s",
                attribute_name,
            )


class TuyaClusterData(t.Struct):
    """Tuya cluster data."""

    endpoint_id: int
    cluster_name: str
    cluster_attr: str
    attr_value: int  # Maybe also others types?
    expect_reply: bool
    manufacturer: int | UndefinedType | None


class MoesBacklight(t.enum8):
    """MOES switch backlight mode enum."""

    off = 0x00
    light_when_on = 0x01
    light_when_off = 0x02
    freeze = 0x03


class TuyaPowerConfigurationCluster(
    TuyaLocalCluster, DoublingPowerConfigurationCluster
):
    """PowerConfiguration cluster for battery-operated tuya devices reporting percentage."""


class TuyaAttributesCluster(TuyaLocalCluster):
    """Manufacturer specific cluster for Tuya converting attributes <-> commands."""

    async def read_attributes(
        self,
        attributes: list[int | str | foundation.ZCLAttributeDef],
        **kwargs,
    ) -> Any:
        """Ignore remote reads as the "get_data" command doesn't seem to do anything."""

        self.debug("read_attributes --> attrs: %s", attributes)
        # Pop from kwargs to avoid duplicate keyword argument errors
        kwargs.pop("allow_cache", None)
        kwargs.pop("only_cache", None)
        return await super().read_attributes(
            attributes, allow_cache=True, only_cache=True, **kwargs
        )

    async def write_attributes(
        self,
        attributes: dict[str | int | foundation.ZCLAttributeDef, Any],
        manufacturer: int | UndefinedType | None = UNDEFINED,  # XXX: default in quirks
        **kwargs,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Defer attributes writing to the set_data tuya command."""

        await super().write_attributes(attributes, manufacturer=manufacturer, **kwargs)

        records = self._write_attr_records(attributes)

        for record in records:
            self.debug("write_attributes --> record: %s", record)

            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr=self.attributes[record.attrid].name,
                attr_value=record.value.value,
                expect_reply=False,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )

        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]


class MCUVersion(t.Struct):
    """Tuya MCU version response Zcl payload."""

    status: t.uint8_t
    tsn: t.uint8_t
    version_raw: t.uint8_t

    @property
    def version(self) -> str:
        """Format the raw version to X.Y.Z."""

        if self.version_raw:
            # MCU version is 1 byte length
            # is converted from HEX -> BIN -> XX.XX.XXXX -> DEC (x.y.z)
            # example: 0x98 -> 10011000 -> 10.01.1000 -> 2.1.8
            # https://developer.tuya.com/en/docs/iot-device-dev/firmware-version-description?id=K9zzuc5n2gff8#title-1-Zigbee%20firmware%20versions
            major = self.version_raw >> 6
            minor = (self.version_raw & 63) >> 4
            release = self.version_raw & 15

            return f"{major}.{minor}.{release}"

        return None


class TuyaConnectionStatusRequest(t.Struct):
    """Tuya connection status request: the MCU's 16-bit sequence number."""

    tsn: t.uint16_t


class TuyaConnectionStatus(t.Struct):
    """Tuya connection status reply: the request's sequence number, then the status."""

    tsn: t.uint16_t
    status: t.uint8_t


class TuyaMCUCluster(TuyaAttributesCluster, TuyaNewManufCluster):
    """Manufacturer specific cluster for sending Tuya MCU commands."""

    attributes_to_dp_converters: dict[int, Callable[[Any], Any]] = {}
    set_time_offset = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
    set_time_local_offset = datetime.datetime(1970, 1, 1)

    # TODO: Backwards compatibility, remove
    MCUVersion = MCUVersion
    TuyaConnectionStatus = TuyaConnectionStatus

    class AttributeDefs(TuyaNewManufCluster.AttributeDefs):
        """Attribute Definitions."""

        mcu_version = foundation.ZCLAttributeDef(
            id=ATTR_MCU_VERSION,
            type=t.uint48_t,
            access=foundation.ZCLAttributeAccess.Read,
            is_manufacturer_specific=True,
        )

    class ClientCommandDefs(TuyaNewManufCluster.ClientCommandDefs):
        """Client command definitions."""

        mcu_version_response = foundation.ZCLCommandDef(
            id=TUYA_MCU_VERSION_RSP,
            schema={"version": MCUVersion},
            is_manufacturer_specific=True,
        )
        mcu_connection_status = foundation.ZCLCommandDef(
            id=TUYA_MCU_CONNECTION_STATUS,
            schema={"payload": TuyaConnectionStatusRequest},
            is_manufacturer_specific=True,
        )

    class ServerCommandDefs(TuyaNewManufCluster.ServerCommandDefs):
        """Server command definitions."""

        mcu_connection_status_rsp = foundation.ZCLCommandDef(
            id=TUYA_MCU_CONNECTION_STATUS,
            schema={"payload": TuyaConnectionStatus},
            manufacturer_code=None,
        )

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)

        self._attributes_to_dp_converters: dict[int, Callable[[Any], Any]]
        if self.attributes_to_dp_converters:
            self._attributes_to_dp_converters = self.attributes_to_dp_converters
        else:
            # convert from legacy DP2AttributeMapping with attribute_name tuple to new
            # DP2AttributeMapping with single attribute_name
            self._attributes_to_dp_converters = {}
            for dp, mappings in self.dp_to_attribute.items():
                if not isinstance(mappings, list):
                    mappings = [mappings]
                for dp_mapping in mappings:
                    # DPToAttributeMapping from the base Tuya module doesn't have `dp_converter`
                    # only the MCU DPToAttributeMapping has dp_converter, so check hasattr before
                    if hasattr(dp_mapping, "dp_converter") and dp_mapping.dp_converter:
                        self._attributes_to_dp_converters[dp] = dp_mapping.dp_converter

        # Cluster for endpoint: 1 (listen MCU commands)
        self.endpoint.device.command_bus = Bus()
        self.endpoint.device.command_bus.add_listener(self)

    def from_cluster_data(self, data: TuyaClusterData) -> list[TuyaCommand]:
        """Convert from cluster data to a tuya data payload."""

        dp_mapping = self.get_dp_mapping(data.endpoint_id, data.cluster_attr)
        self.debug("from_cluster_data: %s", dp_mapping)
        if len(dp_mapping) == 0:
            self.warning(
                "No cluster_dp found for %s, %s",
                data.endpoint_id,
                data.cluster_attr,
            )
            return []

        tuya_commands: list[TuyaCommand] = []
        for dp in dp_mapping:
            val = data.attr_value

            if attr_to_dp_converter := self._attributes_to_dp_converters.get(dp):
                args = []
                for dp_attr in self._dp_to_attributes[dp]:
                    if dp_attr.attribute_name == data.cluster_attr:
                        args.append(val)
                        continue
                    endpoint = self.endpoint
                    if dp_attr.endpoint_id:
                        endpoint = endpoint.device.endpoints[dp_attr.endpoint_id]
                    cluster = getattr(endpoint, dp_attr.ep_attribute)
                    args.append(cluster.get(dp_attr.attribute_name))
                val = attr_to_dp_converter(*args)
            self.debug("value: %s", val)

            dpd = TuyaDatapointData(dp, val)
            self.debug("raw: %s", dpd.data.raw)

            tuya_commands.append(
                TuyaCommand(
                    status=0,
                    tsn=self.endpoint.device.application.get_sequence(),
                    datapoints=[dpd],
                )
            )

        return tuya_commands

    def tuya_mcu_command(self, cluster_data: TuyaClusterData):
        """Tuya MCU command listener. Only manufacturer endpoint must listen to MCU commands."""

        self.debug(
            "tuya_mcu_command: cluster_data=%s",
            cluster_data,
        )

        tuya_commands = self.from_cluster_data(cluster_data)
        self.debug("tuya_commands: %s", tuya_commands)
        if len(tuya_commands) == 0:
            self.warning(
                "no MCU command for data %s",
                cluster_data,
            )
            return

        for tuya_command in tuya_commands:
            self.create_catching_task(
                self.command(
                    self.mcu_write_command,
                    tuya_command,
                    expect_reply=cluster_data.expect_reply,
                    manufacturer=cluster_data.manufacturer,
                )
            )

        endpoint = self.endpoint.device.endpoints[cluster_data.endpoint_id]
        cluster = getattr(endpoint, cluster_data.cluster_name)
        cluster.update_attribute(cluster_data.cluster_attr, cluster_data.attr_value)

    def get_dp_mapping(
        self, endpoint_id: int, attribute_name: str
    ) -> dict[int, DPToAttributeMapping]:
        """Search for the DP in _dp_to_attributes."""

        result: dict[int, DPToAttributeMapping] = {}
        for dp, dp_mapping in self._dp_to_attributes.items():
            for mapped_attr in dp_mapping:
                if attribute_name != mapped_attr.attribute_name:
                    continue
                if not (
                    (
                        mapped_attr.endpoint_id is None
                        and endpoint_id == self.endpoint.endpoint_id
                    )
                    or (endpoint_id == mapped_attr.endpoint_id)
                ):
                    continue
                self.debug("get_dp_mapping --> found DP: %s", dp)
                result[dp] = mapped_attr
                break

        return result

    def handle_mcu_version_response(self, payload: MCUVersion) -> foundation.Status:  # type:ignore[valid-type]
        """Handle MCU version response."""

        self.debug("MCU version: %s", payload.version)
        self.update_attribute("mcu_version", payload.version)
        return foundation.Status.SUCCESS

    def handle_set_time_request(self, payload: t.uint16_t) -> foundation.Status:
        """Handle set_time requests (0x24)."""

        self.debug("handle_set_time_request payload: %s", payload)
        payload_rsp = TuyaTimePayload()

        utc_timestamp = int(
            (datetime.datetime.now(datetime.UTC) - self.set_time_offset).total_seconds()
        )
        local_timestamp = int(
            (datetime.datetime.now() - self.set_time_local_offset).total_seconds()
        )

        payload_rsp.extend(utc_timestamp.to_bytes(4, "big", signed=False))
        payload_rsp.extend(local_timestamp.to_bytes(4, "big", signed=False))

        self.debug("handle_set_time_request response: %s", payload_rsp)
        self.create_catching_task(
            super().command(TUYA_SET_TIME, payload_rsp, expect_reply=False)
        )

        return foundation.Status.SUCCESS

    def handle_mcu_connection_status(
        self,
        payload: TuyaConnectionStatusRequest,
    ) -> foundation.Status:
        """Handle gateway connection status requests (0x25)."""

        payload_rsp = TuyaMCUCluster.TuyaConnectionStatus()
        payload_rsp.tsn = payload.tsn
        payload_rsp.status = 0x01  # 0x00 not connected to internet | 0x01 connected to internet | 0x02 time out

        self.create_catching_task(
            super().command(
                TUYA_MCU_CONNECTION_STATUS,
                payload_rsp,
                expect_reply=False,
                disable_default_response=True,
            )
        )

        return foundation.Status.SUCCESS


class TuyaOnOff(OnOff, TuyaLocalCluster):
    """Tuya MCU OnOff cluster."""

    class AttributeDefs(OnOff.AttributeDefs):
        """Cluster attributes."""

    class ServerCommandDefs(OnOff.ServerCommandDefs):
        """Server command definitions."""

    async def command(
        self,
        command_id: foundation.GeneralCommand | int | t.uint8_t,
        *args,
        manufacturer: int | t.uint16_t | None = None,
        expect_reply: bool = True,
        tsn: int | t.uint8_t | None = None,
        **kwargs: Any,
    ):
        """Override the default Cluster command."""

        self.debug(
            "Sending Tuya Cluster Command... Cluster Command is %x, Arguments are %s",
            command_id,
            args,
        )

        # (off, on)
        if command_id in (0x0000, 0x0001):
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr="on_off",
                attr_value=bool(command_id),
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        self.warning("Unsupported command_id: %s", command_id)
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(command_id=command_id, status=foundation.Status.UNSUP_CLUSTER_COMMAND)


class TuyaOnOffNM(NoManufacturerCluster, TuyaOnOff):
    """Tuya OnOff cluster with NoManufacturerID."""


class TuyaCoverControl(t.enum8):
    """Tuya cover control command values."""

    Open = 0x00
    Stop = 0x01
    Close = 0x02


class TuyaWindowCovering(WindowCovering, TuyaLocalCluster):
    """Tuya MCU WindowCovering cluster."""

    class AttributeDefs(WindowCovering.AttributeDefs):
        """Attribute definitions."""

        tuya_cover_command: Final = ZCLAttributeDef(
            id=0xEF01, type=TuyaCoverControl, is_manufacturer_specific=True
        )

    async def command(
        self,
        command_id: foundation.GeneralCommand | int | t.uint8_t,
        *args,
        manufacturer: int | t.uint16_t | None = None,
        expect_reply: bool = True,
        tsn: int | t.uint8_t | None = None,
        **kwargs: Any,
    ):
        """Override the default Cluster command."""

        self.debug(
            "Sending Tuya Cluster Command... Cluster Command is %x, Arguments are %s",
            command_id,
            args,
        )

        # up_open
        if command_id == WindowCovering.ServerCommandDefs.up_open.id:
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr=self.AttributeDefs.tuya_cover_command.name,
                attr_value=TuyaCoverControl.Open,
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        # down_close
        if command_id == WindowCovering.ServerCommandDefs.down_close.id:
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr=self.AttributeDefs.tuya_cover_command.name,
                attr_value=TuyaCoverControl.Close,
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        # stop
        if command_id == WindowCovering.ServerCommandDefs.stop.id:
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr=self.AttributeDefs.tuya_cover_command.name,
                attr_value=TuyaCoverControl.Stop,
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        # go_to_lift_percentage
        if command_id == WindowCovering.ServerCommandDefs.go_to_lift_percentage.id:
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr=WindowCovering.AttributeDefs.current_position_lift_percentage.name,
                attr_value=args[0] if args else kwargs["percentage_lift_value"],
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        self.warning("Unsupported command_id: %s", command_id)
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(command_id=command_id, status=foundation.Status.UNSUP_CLUSTER_COMMAND)


@dataclasses.dataclass(eq=False)
class _OnOffCommand:
    """An on/off command sent to a gang that the switch may not have answered yet."""

    sent_at: float
    value: bool
    send: Coroutine[Any, Any, None] | None = None
    task: asyncio.Task | None = None
    started: bool = False


class TuyaOnOffManufCluster(TuyaMCUCluster):
    """Tuya with On/Off data points."""

    dp_to_attribute: dict[int, DPToAttributeMapping] = {
        1: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
        ),
        2: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=2,
        ),
        3: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=3,
        ),
        4: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=4,
        ),
        5: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=5,
        ),
        6: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=6,
        ),
        0x65: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=7,
        ),
        0x66: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=8,
        ),
        0x67: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=9,
        ),
        0x68: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=10,
        ),
        0x69: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=11,
        ),
        0x6A: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=12,
        ),
        0x6B: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=13,
        ),
        0x6C: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=14,
        ),
        0x6D: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=15,
        ),
        0x6E: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=16,
        ),
    }

    data_point_handlers = {
        1: "_dp_2_attr_update",
        2: "_dp_2_attr_update",
        3: "_dp_2_attr_update",
        4: "_dp_2_attr_update",
        5: "_dp_2_attr_update",
        6: "_dp_2_attr_update",
        0x65: "_dp_2_attr_update",
        0x66: "_dp_2_attr_update",
        0x67: "_dp_2_attr_update",
        0x68: "_dp_2_attr_update",
        0x69: "_dp_2_attr_update",
        0x6A: "_dp_2_attr_update",
        0x6B: "_dp_2_attr_update",
        0x6C: "_dp_2_attr_update",
        0x6D: "_dp_2_attr_update",
        0x6E: "_dp_2_attr_update",
        # Current, power and voltage, which some switches report every few seconds.
        # They are acknowledged without an entity here: an unhandled datapoint makes
        # the cluster answer each report with UNSUPPORTED_ATTRIBUTE, which floods the
        # coordinator. A quirk that wants the values overrides these handlers.
        21: "_dp_ignore",
        22: "_dp_ignore",
        23: "_dp_ignore",
    }

    def _dp_ignore(self, datapoint: TuyaDatapointData) -> None:
        """Acknowledge a datapoint that has no attribute."""

    # How long a switch can take to report a gang's state after an on/off command
    ON_OFF_ANSWER_WINDOW: Final = 15
    # How long a report that answers a replaced command is held back before it is
    # taken as the real state
    ON_OFF_SETTLE_TIME: Final = 11

    def __init__(self, *args, **kwargs):
        """Init."""
        super().__init__(*args, **kwargs)
        # Per data point: the on/off command being sent, the commands the switch has
        # not answered yet, oldest first, and the timer of a held back report
        self._on_off_sending: dict[int, _OnOffCommand] = {}
        self._on_off_unanswered: dict[int, list[_OnOffCommand]] = {}
        self._on_off_settle: dict[int, asyncio.TimerHandle] = {}

    def _is_on_off_dp(self, dp: int) -> bool:
        """Return whether the data point is the on/off state of a gang."""
        return any(
            mapping.attribute_name == "on_off"
            for mapping in self._dp_to_attributes.get(dp, [])
        )

    def _stop_on_off_settle(self, dp: int) -> None:
        if (handle := self._on_off_settle.pop(dp, None)) is not None:
            handle.cancel()

    async def _send_on_off_command(
        self,
        command: _OnOffCommand,
        tuya_command: TuyaCommand,
        cluster_data: TuyaClusterData,
    ) -> None:
        """Send an on/off command that a newer one may cancel.

        Being cancelled is expected here, so it ends the command quietly instead of
        being logged as an error by `catching_coro`.
        """
        command.started = True
        try:
            await self.command(
                self.mcu_write_command,
                tuya_command,
                expect_reply=cluster_data.expect_reply,
                manufacturer=cluster_data.manufacturer,
            )
        except asyncio.CancelledError:
            self.debug("On/off command replaced by a newer one")

    def tuya_mcu_command(self, cluster_data: TuyaClusterData):
        """Send an on/off command, cancelling the older one of the same gang.

        Without this, an older command that the coordinator retries can reach the
        switch after a newer one, and the light goes back to the old state.
        """
        if cluster_data.cluster_attr != "on_off":
            return super().tuya_mcu_command(cluster_data)

        tuya_commands = self.from_cluster_data(cluster_data)
        if not tuya_commands:
            self.warning("no MCU command for data %s", cluster_data)
            return None

        loop = asyncio.get_running_loop()
        for tuya_command in tuya_commands:
            dp = tuya_command.datapoints[0].dp
            self._stop_on_off_settle(dp)
            command = _OnOffCommand(time.monotonic(), bool(cluster_data.attr_value))
            unanswered = self._on_off_unanswered.setdefault(dp, [])
            older = self._on_off_sending.get(dp)
            if older is not None and older.task is not None and not older.task.done():
                self.debug("Cancelling the older on/off command of dp %s", dp)
                older.task.cancel()
                if not older.started and older.send is not None:
                    # Its task never ran, so close it to not leave it unawaited
                    older.send.close()
                # An older command that never started will never be answered, and one
                # with the same value gets the same answer as the new one
                if (not older.started or older.value == command.value) and (
                    older in unanswered
                ):
                    unanswered.remove(older)
            unanswered.append(command)
            command.send = self._send_on_off_command(
                command, tuya_command, cluster_data
            )
            command.task = loop.create_task(self.catching_coro(command.send))
            self._tasks.add(command.task)
            command.task.add_done_callback(self._tasks.discard)
            self._on_off_sending[dp] = command

        endpoint = self.endpoint.device.endpoints[cluster_data.endpoint_id]
        cluster = getattr(endpoint, cluster_data.cluster_name)
        cluster.update_attribute(cluster_data.cluster_attr, cluster_data.attr_value)
        return None

    def _dp_2_attr_update(self, datapoint: TuyaDatapointData) -> None:
        """Apply a report, unless it answers an on/off command that was replaced.

        The switch answers every on/off command with a report of the gang's state,
        sometimes seconds late. A late answer to an older command is held back while
        the answer to a newer one is still due. If nothing newer arrives within
        `ON_OFF_SETTLE_TIME`, the held back report is the real state and is applied.
        """
        dp = datapoint.dp
        if not self._is_on_off_dp(dp):
            return super()._dp_2_attr_update(datapoint)

        self._stop_on_off_settle(dp)
        value = bool(datapoint.data.payload)
        oldest = time.monotonic() - self.ON_OFF_ANSWER_WINDOW
        unanswered = [
            command
            for command in self._on_off_unanswered.get(dp, [])
            if command.sent_at > oldest
        ]
        # The report answers the first unanswered command with the same value, and
        # every command before it
        answered = next(
            (i for i, command in enumerate(unanswered) if command.value == value),
            None,
        )
        if answered is not None:
            del unanswered[: answered + 1]
        self._on_off_unanswered[dp] = unanswered

        if not unanswered:
            return super()._dp_2_attr_update(datapoint)

        self.debug("Holding back report %s of dp %s, a newer answer is due", value, dp)

        def settled() -> None:
            self._on_off_settle.pop(dp, None)
            self._on_off_unanswered[dp] = []
            super(TuyaOnOffManufCluster, self)._dp_2_attr_update(datapoint)

        self._on_off_settle[dp] = asyncio.get_running_loop().call_later(
            self.ON_OFF_SETTLE_TIME, settled
        )
        return None


class MoesSwitchManufCluster(TuyaOnOffManufCluster):
    """On/Off Tuya cluster with extra device attributes."""

    class AttributeDefs(TuyaOnOffManufCluster.AttributeDefs):
        """Attribute definitions."""

        backlight_mode: Final = ZCLAttributeDef(id=0x8001, type=MoesBacklight)
        power_on_state: Final = ZCLAttributeDef(id=0x8002, type=PowerOnState)

    dp_to_attribute: dict[int, DPToAttributeMapping] = (
        TuyaOnOffManufCluster.dp_to_attribute.copy()
    )
    dp_to_attribute.update(
        {
            14: DPToAttributeMapping(
                TuyaMCUCluster.ep_attribute,
                "power_on_state",
                converter=PowerOnState,
            )
        }
    )
    dp_to_attribute.update(
        {
            15: DPToAttributeMapping(
                TuyaMCUCluster.ep_attribute,
                "backlight_mode",
                converter=MoesBacklight,
            ),
        }
    )

    data_point_handlers = TuyaOnOffManufCluster.data_point_handlers.copy()
    data_point_handlers.update({14: "_dp_2_attr_update"})
    data_point_handlers.update({15: "_dp_2_attr_update"})


class TuyaLevelControl(LevelControl, TuyaLocalCluster):
    """Tuya MCU Level cluster for dimmable device."""

    class AttributeDefs(LevelControl.AttributeDefs):
        """Cluster attributes."""

    async def command(
        self,
        command_id: foundation.GeneralCommand | int | t.uint8_t,
        *args,
        manufacturer: int | t.uint16_t | None = None,
        expect_reply: bool = True,
        tsn: int | t.uint8_t | None = None,
        **kwargs: Any,
    ):
        """Override the default Cluster command."""
        self.debug(
            "Sending Tuya Cluster Command. Cluster Command is %x, Arguments are %s, %s",
            command_id,
            args,
            kwargs,
        )

        # getting the level value
        if kwargs and "level" in kwargs:
            level = kwargs["level"]
        elif args:
            level = args[0]
        else:
            level = 0

        on_off = bool(level)  # maybe must be compared against `minimum_level` attribute

        # (move_to_level_with_on_off --> send the on_off command first, but only if needed)
        if command_id == 0x0004 and self.endpoint.on_off.get("on_off") != on_off:
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name="on_off",
                cluster_attr="on_off",
                attr_value=on_off,
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )

        # level 0 --> switched off
        if command_id == 0x0004 and not on_off:
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        # (move_to_level, move, move_to_level_with_on_off)
        if command_id in (0x0000, 0x0001, 0x0004):
            cluster_data = TuyaClusterData(
                endpoint_id=self.endpoint.endpoint_id,
                cluster_name=self.ep_attribute,
                cluster_attr="current_level",
                attr_value=level,
                expect_reply=expect_reply,
                manufacturer=manufacturer,
            )
            self.endpoint.device.command_bus.listener_event(
                TUYA_MCU_COMMAND,
                cluster_data,
            )
            return foundation.GENERAL_COMMANDS[
                foundation.GeneralCommand.Default_Response
            ].schema(command_id=command_id, status=foundation.Status.SUCCESS)

        self.warning("Unsupported command_id: %s", command_id)
        return foundation.GENERAL_COMMANDS[
            foundation.GeneralCommand.Default_Response
        ].schema(command_id=command_id, status=foundation.Status.UNSUP_CLUSTER_COMMAND)


class TuyaInWallLevelControl(TuyaAttributesCluster, TuyaLevelControl):
    """Tuya Level cluster for inwall dimmable device."""

    class AttributeDefs(TuyaLevelControl.AttributeDefs):
        """Attribute definitions."""

        minimum_level: Final = ZCLAttributeDef(
            id=0xEF01, type=t.uint32_t, is_manufacturer_specific=True
        )
        bulb_type: Final = ZCLAttributeDef(
            id=0xEF02, type=t.enum8, is_manufacturer_specific=True
        )


class TuyaLevelControlManufCluster(TuyaMCUCluster):
    """Tuya with Level Control data points."""

    dp_to_attribute: dict[int, DPToAttributeMapping] = {
        1: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
        ),
        2: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "current_level",
            converter=lambda x: (x * 255) // 1000,
            dp_converter=lambda x: (x * 1000) // 255,
        ),
        3: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "minimum_level",
            converter=lambda x: (x * 255) // 1000,
            dp_converter=lambda x: (x * 1000) // 255,
        ),
        4: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "bulb_type",
        ),
        7: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=2,
        ),
        8: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "current_level",
            converter=lambda x: (x * 255) // 1000,
            dp_converter=lambda x: (x * 1000) // 255,
            endpoint_id=2,
        ),
        9: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "minimum_level",
            converter=lambda x: (x * 255) // 1000,
            dp_converter=lambda x: (x * 1000) // 255,
            endpoint_id=2,
        ),
        10: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "bulb_type",
            endpoint_id=2,
        ),
        15: DPToAttributeMapping(
            TuyaOnOff.ep_attribute,
            "on_off",
            endpoint_id=3,
        ),
        16: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "current_level",
            converter=lambda x: (x * 255) // 1000,
            dp_converter=lambda x: (x * 1000) // 255,
            endpoint_id=3,
        ),
        17: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "minimum_level",
            converter=lambda x: (x * 255) // 1000,
            dp_converter=lambda x: (x * 1000) // 255,
            endpoint_id=3,
        ),
        18: DPToAttributeMapping(
            TuyaLevelControl.ep_attribute,
            "bulb_type",
            endpoint_id=3,
        ),
    }

    data_point_handlers = {
        1: "_dp_2_attr_update",
        2: "_dp_2_attr_update",
        3: "_dp_2_attr_update",
        4: "_dp_2_attr_update",
        7: "_dp_2_attr_update",
        8: "_dp_2_attr_update",
        9: "_dp_2_attr_update",
        10: "_dp_2_attr_update",
        15: "_dp_2_attr_update",
        16: "_dp_2_attr_update",
        17: "_dp_2_attr_update",
        18: "_dp_2_attr_update",
    }
