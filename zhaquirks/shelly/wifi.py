"""Shelly RPC and WiFi setup cluster support."""

from __future__ import annotations

import asyncio
from typing import Any
from weakref import WeakKeyDictionary

from zha.application.helpers import safe_read, write_attributes_safe
from zha.application.platforms import ClusterConfig
from zha.application.platforms.switch import ConfigurableAttributeSwitch
from zha.exceptions import ZHAException
from zigpy.device import ResponseKey
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import EntityType, QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.shelly import SHELLY_MANUFACTURER_CODE

SHELLY_WIFI_SETUP_ENDPOINT_ID = 239
SHELLY_WIFI_SETUP_PROFILE_ID = 0xC001
SHELLY_WIFI_SETUP_CLUSTER_ID = 0xFC02
SHELLY_RPC_CLUSTER_ID = 0xFC01
SHELLY_WIFI_STATUS_REFRESH_DELAY = 8
SHELLY_WIFI_STATUS_REFRESH_MAX_RETRY_DELAY = 60
SHELLY_WIFI_INITIALIZATION_MAX_RETRY_DELAY = 60


class ShellyRpcCluster(CustomCluster):
    """Shelly RPC cluster, carries Shelly RPC requests and responses in chunks."""

    cluster_id = SHELLY_RPC_CLUSTER_ID
    name = "Shelly RPC"
    ep_attribute = "shelly_rpc"

    class AttributeDefs(BaseAttributeDefs):
        """Shelly RPC attribute definitions."""

        data = ZCLAttributeDef(
            id=0x0000,
            type=t.CharacterString,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        tx_ctl = ZCLAttributeDef(
            id=0x0001,
            type=t.uint32_t,
            access="w",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        rx_ctl = ZCLAttributeDef(
            id=0x0002,
            type=t.uint32_t,
            access="r",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )


class ShellyWiFiSetupCluster(CustomCluster):
    """Shelly WiFi setup cluster."""

    cluster_id = SHELLY_WIFI_SETUP_CLUSTER_ID
    name = "Shelly WiFi Setup"
    ep_attribute = "shelly_wifi_setup"

    class AttributeDefs(BaseAttributeDefs):
        """Shelly WiFi setup attribute definitions."""

        status = ZCLAttributeDef(
            id=0x0000,
            type=t.CharacterString,
            access="r",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        ip = ZCLAttributeDef(
            id=0x0001,
            type=t.CharacterString,
            access="r",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        action = ZCLAttributeDef(
            id=0x0002,
            type=t.uint8_t,
            access="w",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        dhcp = ZCLAttributeDef(
            id=0x0003,
            type=t.Bool,
            access="r",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        enable = ZCLAttributeDef(
            id=0x0004,
            type=t.Bool,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        ssid = ZCLAttributeDef(
            id=0x0005,
            type=t.CharacterString,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        password = ZCLAttributeDef(
            id=0x0006,
            type=t.CharacterString,
            access="w",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        static_ip = ZCLAttributeDef(
            id=0x0007,
            type=t.CharacterString,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        netmask = ZCLAttributeDef(
            id=0x0008,
            type=t.CharacterString,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        gateway = ZCLAttributeDef(
            id=0x0009,
            type=t.CharacterString,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )
        nameserver = ZCLAttributeDef(
            id=0x000A,
            type=t.CharacterString,
            access="rw",
            manufacturer_code=SHELLY_MANUFACTURER_CODE,
        )


_WIFI_SETUP_LOCKS: WeakKeyDictionary[ShellyWiFiSetupCluster, asyncio.Lock] = (
    WeakKeyDictionary()
)


def _get_wifi_setup_lock(cluster: ShellyWiFiSetupCluster) -> asyncio.Lock:
    """Return a lock shared by all operations on one Wi-Fi setup cluster."""
    lock = _WIFI_SETUP_LOCKS.get(cluster)
    if lock is None:
        lock = asyncio.Lock()
        _WIFI_SETUP_LOCKS[cluster] = lock
    return lock


async def set_wifi_enabled(cluster: ShellyWiFiSetupCluster, enabled: bool) -> None:
    """Apply a WiFi enable setting while preserving the other stored settings."""
    await write_attributes_safe(
        cluster, {ShellyWiFiSetupCluster.AttributeDefs.action.name: 0}
    )
    await write_attributes_safe(
        cluster, {ShellyWiFiSetupCluster.AttributeDefs.enable.name: enabled}
    )
    await write_attributes_safe(
        cluster, {ShellyWiFiSetupCluster.AttributeDefs.action.name: 1}
    )


def _wifi_diagnostics_are_complete(
    readback: dict[str, Any], cached_enable: bool | None = None
) -> bool:
    """Return whether Status and IP form a settled Wi-Fi state."""
    status = readback.get(ShellyWiFiSetupCluster.AttributeDefs.status.name)
    ip_address = readback.get(ShellyWiFiSetupCluster.AttributeDefs.ip.name)
    enabled = readback.get(ShellyWiFiSetupCluster.AttributeDefs.enable.name)
    if enabled is None:
        enabled = cached_enable

    if not status or status == "connecting" or ip_address is None:
        return False
    if status in ("got ip", "connected") and ip_address in ("", "0.0.0.0"):
        return False
    if status == "disconnected" and (enabled is None or bool(enabled)):
        return False

    return True


class ShellyWiFiEnableSwitch(ConfigurableAttributeSwitch):
    """Configuration switch for the Shelly WiFi setup cluster."""

    _wifi_setup_initialized = False
    _attribute_name = ShellyWiFiSetupCluster.AttributeDefs.enable.name
    _unique_id_suffix = "wifi_enabled"
    _server_cluster_config = {
        SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterConfig(),
    }

    @property
    def available(self) -> bool:
        """Keep the switch unavailable until saved Wi-Fi settings are reloaded."""
        return super().available and self._wifi_setup_initialized

    @property
    def is_on(self) -> bool:
        """Reflect an active or connecting Wi-Fi link despite a stale Enable value."""
        status = self._cluster.get(ShellyWiFiSetupCluster.AttributeDefs.status.name)
        return super().is_on or status in {"connecting", "connected", "got ip"}

    async def async_initialize_cluster(self, cluster: ShellyWiFiSetupCluster) -> None:
        """Schedule a background reload before exposing the staged Enable value."""
        target = self
        try:
            registered_entity = self.device.get_platform_entity(
                self.PLATFORM, self.unique_id
            )
        except (AttributeError, KeyError):
            pass
        else:
            if isinstance(registered_entity, ShellyWiFiEnableSwitch):
                target = registered_entity

        target._wifi_setup_initialized = False
        target.maybe_emit_state_changed_event()

        if not target.device.available:
            target.debug(
                "Deferring Shelly Wi-Fi initialization until device is available"
            )
            return

        ShellyWiFiEnableSwitch._schedule_wifi_initialization(target, cluster)

    async def async_turn_on_off(self, state: bool) -> None:
        """Apply a staged WiFi setting, then refresh the reported cluster values."""
        if not getattr(self, "_wifi_setup_initialized", True):
            raise ZHAException("Shelly Wi-Fi setup is still initializing")

        async with _get_wifi_setup_lock(self._cluster):
            if not getattr(self, "_wifi_setup_initialized", True):
                raise ZHAException("Shelly Wi-Fi setup is still initializing")

            previous_enabled = self._cluster.get(
                ShellyWiFiSetupCluster.AttributeDefs.enable.name
            )
            try:
                await set_wifi_enabled(self._cluster, state)
            except (asyncio.CancelledError, Exception):
                self._wifi_setup_initialized = False
                self.maybe_emit_state_changed_event()
                if not await self._recover_wifi_settings(previous_enabled):
                    try:
                        if self.device.available:
                            ShellyWiFiEnableSwitch._schedule_wifi_initialization(
                                self, self._cluster
                            )
                    except Exception as exc:
                        self.debug(
                            "Could not schedule Shelly Wi-Fi initialization retry: %s",
                            exc,
                        )
                try:
                    ShellyWiFiEnableSwitch._schedule_wifi_status_refresh(self)
                except Exception as exc:
                    self.debug(
                        "Could not schedule Shelly Wi-Fi status refresh: %s", exc
                    )
                raise

            try:
                await self._refresh_wifi_attributes()
            finally:
                try:
                    ShellyWiFiEnableSwitch._schedule_wifi_status_refresh(self)
                except Exception as exc:
                    self.debug(
                        "Could not schedule Shelly Wi-Fi status refresh: %s", exc
                    )

    async def _recover_wifi_settings(self, previous_enabled: bool | None) -> bool:
        """Reload stored settings and restore the cached Enable value if needed."""
        reset_succeeded = False
        try:
            await write_attributes_safe(
                self._cluster, {ShellyWiFiSetupCluster.AttributeDefs.action.name: 0}
            )
            reset_succeeded = True
        except Exception as recovery_exc:
            self.debug(
                "Could not reload stored Shelly Wi-Fi settings: %s", recovery_exc
            )

        try:
            readback = await self._refresh_wifi_attributes()
        except Exception as recovery_exc:
            readback = {}
            self.debug("Could not read back Shelly Wi-Fi settings: %s", recovery_exc)

        enable_attribute = ShellyWiFiSetupCluster.AttributeDefs.enable
        if not reset_succeeded:
            self._restore_cached_wifi_enabled(previous_enabled)
            self.debug(
                "Shelly Wi-Fi recovery reset failed; restored cached Enable if available"
            )
            return False

        if readback.get(enable_attribute.name) is None:
            self._restore_cached_wifi_enabled(previous_enabled)
            self.debug("Shelly Wi-Fi Enable readback missing after recovery")
            return False

        self._wifi_setup_initialized = True
        self.maybe_emit_state_changed_event()
        return True

    def _restore_cached_wifi_enabled(self, value: bool | None) -> None:
        """Restore or clear the cached Enable value after an unconfirmed recovery."""
        try:
            self._cluster.update_attribute(
                ShellyWiFiSetupCluster.AttributeDefs.enable, value
            )
        except Exception as restore_exc:
            self.debug("Could not restore cached Shelly Wi-Fi Enable: %s", restore_exc)

    def _schedule_wifi_status_refresh(self) -> None:
        """Keep one delayed status refresh and release its task when complete."""
        previous_task = getattr(self, "_wifi_status_refresh_task", None)
        if previous_task is not None and not previous_task.done():
            previous_task.cancel()

        coroutine = self._refresh_wifi_attributes_after_delay()
        try:
            task = self.device.gateway.async_create_background_task(
                coroutine,
                name=f"shelly_wifi_status_refresh_{self.unique_id}",
            )
        except Exception:
            coroutine.close()
            raise
        ShellyWiFiEnableSwitch._track_wifi_task(self, task, "_wifi_status_refresh_task")

    def _schedule_wifi_initialization(self, cluster: ShellyWiFiSetupCluster) -> None:
        """Keep only the newest background reload for this entity."""
        previous_task = getattr(self, "_wifi_initialization_task", None)
        if previous_task is not None and not previous_task.done():
            previous_task.cancel()

        coroutine = ShellyWiFiEnableSwitch._initialize_wifi_setup(self, cluster)
        try:
            task = self.device.gateway.async_create_background_task(
                coroutine,
                name=f"shelly_wifi_initialize_{self.unique_id}",
            )
        except Exception:
            coroutine.close()
            raise
        ShellyWiFiEnableSwitch._track_wifi_task(self, task, "_wifi_initialization_task")

    def _track_wifi_task(self, task: asyncio.Task, task_attribute: str) -> None:
        """Track background Wi-Fi tasks and discard their references on completion."""
        self._tracked_tasks.append(task)
        setattr(self, task_attribute, task)
        task.add_done_callback(
            lambda completed_task: ShellyWiFiEnableSwitch._cleanup_wifi_task(
                self, completed_task
            )
        )

    def _cleanup_wifi_task(self, task: asyncio.Task) -> None:
        """Remove completed tasks from entity tracking and clear their handles."""
        if task in self._tracked_tasks:
            self._tracked_tasks.remove(task)
        for task_attribute in (
            "_wifi_status_refresh_task",
            "_wifi_initialization_task",
        ):
            if getattr(self, task_attribute, None) is task:
                setattr(self, task_attribute, None)

    async def _initialize_wifi_setup(self, cluster: ShellyWiFiSetupCluster) -> None:
        """Reload stored settings in the background before enabling the switch."""
        retry_delay = 0
        settings_reloaded = False
        while self.device.available:
            if retry_delay:
                await asyncio.sleep(retry_delay)
                if not self.device.available:
                    return

            try:
                async with _get_wifi_setup_lock(cluster):
                    if not settings_reloaded:
                        await write_attributes_safe(
                            cluster,
                            {ShellyWiFiSetupCluster.AttributeDefs.action.name: 0},
                        )
                        settings_reloaded = True
                    readback = await self._refresh_wifi_attributes()
            except Exception as exc:
                self.debug("Could not refresh staged Shelly Wi-Fi settings: %s", exc)
            else:
                if (
                    readback.get(ShellyWiFiSetupCluster.AttributeDefs.enable.name)
                    is not None
                ):
                    self._wifi_setup_initialized = True
                    self.maybe_emit_state_changed_event()
                    if not _wifi_diagnostics_are_complete(readback):
                        try:
                            self._schedule_wifi_status_refresh()
                        except Exception as exc:
                            self.debug(
                                "Could not schedule Shelly Wi-Fi status refresh: %s",
                                exc,
                            )
                    return

                self.debug("Shelly Wi-Fi Enable readback missing during initialization")

            retry_delay = min(
                retry_delay * 2 or 1, SHELLY_WIFI_INITIALIZATION_MAX_RETRY_DELAY
            )

    async def _refresh_wifi_attributes(self) -> dict[str, Any]:
        """Refresh current WiFi configuration and connection diagnostics."""
        result = await safe_read(
            self._cluster,
            [
                ShellyWiFiSetupCluster.AttributeDefs.enable.name,
                ShellyWiFiSetupCluster.AttributeDefs.status.name,
                ShellyWiFiSetupCluster.AttributeDefs.ip.name,
            ],
            allow_cache=False,
            only_cache=False,
        )
        self.maybe_emit_state_changed_event()
        return result

    async def _refresh_wifi_attributes_after_delay(self) -> None:
        """Refresh partial or transient diagnostics until Wi-Fi state settles."""
        delay = SHELLY_WIFI_STATUS_REFRESH_DELAY
        while self.device.available:
            await asyncio.sleep(delay)
            if not self.device.available:
                return

            try:
                async with _get_wifi_setup_lock(self._cluster):
                    readback = await self._refresh_wifi_attributes()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.debug(
                    "Could not refresh Shelly Wi-Fi diagnostics during delayed refresh: %s",
                    exc,
                )
                if not self.device.available:
                    return
                delay = min(delay * 2, SHELLY_WIFI_STATUS_REFRESH_MAX_RETRY_DELAY)
                continue

            cached_enable = self._cluster.get(
                ShellyWiFiSetupCluster.AttributeDefs.enable.name
            )
            if _wifi_diagnostics_are_complete(readback, cached_enable):
                return

            status = readback.get(ShellyWiFiSetupCluster.AttributeDefs.status.name)
            ip_address = readback.get(ShellyWiFiSetupCluster.AttributeDefs.ip.name)
            enable = readback.get(ShellyWiFiSetupCluster.AttributeDefs.enable.name)
            if enable is None:
                enable = cached_enable
            if not self.device.available:
                return

            if not status:
                self.debug(
                    "Shelly Wi-Fi Status readback missing during delayed refresh"
                )
            elif status == "disconnected" and (enable is None or bool(enable)):
                self.debug(
                    "Shelly Wi-Fi remains enabled but disconnected during delayed refresh"
                )
            elif ip_address is None or (
                status in ("got ip", "connected") and ip_address in ("", "0.0.0.0")
            ):
                self.debug(
                    "Shelly Wi-Fi IP readback missing or unassigned during delayed refresh"
                )

            delay = min(delay * 2, SHELLY_WIFI_STATUS_REFRESH_MAX_RETRY_DELAY)


def add_wifi_setup_entities(builder: QuirkBuilder) -> QuirkBuilder:
    """Add WiFi configuration and diagnostic entities to a Shelly quirk."""
    return (
        builder.adds_entity(
            ShellyWiFiEnableSwitch,
            endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID,
            cluster_id=SHELLY_WIFI_SETUP_CLUSTER_ID,
            cluster_type=ClusterType.Server,
            attribute_name=ShellyWiFiSetupCluster.AttributeDefs.enable.name,
            force_create=True,
            unique_id_suffix="wifi_enabled",
            translation_key="wifi_enabled",
            fallback_name="Wi-Fi enabled",
        )
        .sensor(
            attribute_name=ShellyWiFiSetupCluster.AttributeDefs.status.name,
            cluster_id=SHELLY_WIFI_SETUP_CLUSTER_ID,
            endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID,
            entity_type=EntityType.DIAGNOSTIC,
            attribute_initialized_from_cache=False,
            translation_key="wifi_status",
            fallback_name="Wi-Fi status",
        )
        .sensor(
            attribute_name=ShellyWiFiSetupCluster.AttributeDefs.ip.name,
            cluster_id=SHELLY_WIFI_SETUP_CLUSTER_ID,
            endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID,
            entity_type=EntityType.DIAGNOSTIC,
            attribute_initialized_from_cache=False,
            translation_key="wifi_ip",
            fallback_name="Wi-Fi IP",
        )
    )


class ShellyCustomProfileDevice(CustomZigpyDevice):
    """Handle Shelly responses sent on their custom endpoint profile."""

    def _parse_packet_header(
        self, packet: t.ZigbeePacket
    ) -> tuple[foundation.ZCLHeader, ResponseKey] | tuple[None, None]:
        """Parse Shelly custom-profile packets as ZCL for normal zigpy matching."""
        if packet.profile_id != SHELLY_WIFI_SETUP_PROFILE_ID:
            return super()._parse_packet_header(packet)

        hdr, _ = foundation.ZCLHeader.deserialize(packet.data.serialize())
        rsp_key = ResponseKey(
            endpoint_id=packet.src_ep,
            cluster_id=packet.cluster_id,
            direction=hdr.frame_control.direction,
            tsn=hdr.tsn,
        )
        return hdr, rsp_key


# Models with a quirk of their own (Presence) add the same device class and
# clusters there, as ZHA applies a single quirk per model.
(
    add_wifi_setup_entities(
        QuirkBuilder("Shelly", "1PM")
        .applies_to("Shelly", "1")
        .applies_to("Shelly", "1L")
        .applies_to("Shelly", "2L")
        .applies_to("Shelly", "2PM")
        .applies_to("Shelly", "Dimmer")
        .applies_to("Shelly", "Dimmer 0-1/10")
        .applies_to("Shelly", "Dimmer US")
        .applies_to("Shelly", "EM")
        .applies_to("Shelly", "EM Mini")
        .applies_to("Shelly", "Fil Pilote")
        .applies_to("Shelly", "I4")
        .applies_to("Shelly", "I4 Mini")
        .applies_to("Shelly", "Mini1")
        .applies_to("Shelly", "Mini1PM")
        .applies_to("Shelly", "Plug C")
        .applies_to("Shelly", "Plug C PM")
        .applies_to("Shelly", "Plug US")
        .applies_to("Shelly", "Power Strip")
        .applies_to("Shelly", "Power Strip US")
        .zigpy_device_class(ShellyCustomProfileDevice)
        .replaces(ShellyRpcCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
        .replaces(ShellyWiFiSetupCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    ).add_to_registry()
)
