"""Shelly RPC and WiFi setup cluster support."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from zigpy.device import ResponseKey
from zigpy.exceptions import ZigbeeException
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.shelly import SHELLY_MANUFACTURER_CODE

SHELLY_WIFI_SETUP_ENDPOINT_ID = 239
SHELLY_WIFI_SETUP_PROFILE_ID = 0xC001
SHELLY_WIFI_SETUP_CLUSTER_ID = 0xFC02
SHELLY_RPC_CLUSTER_ID = 0xFC01


class ShellyRpcCluster(CustomCluster):
    """Shelly RPC cluster, carries Shelly RPC requests and responses in chunks."""

    cluster_id = SHELLY_RPC_CLUSTER_ID
    name = "Shelly RPC"
    ep_attribute = "shelly_rpc"

    def __init__(self, *args, **kwargs):
        """Serialize complete frames for the device's single receive buffer."""
        super().__init__(*args, **kwargs)
        self._rpc_lock = asyncio.Lock()

    async def send_rpc(self, method: str, params: dict[str, Any]) -> None:
        """Send a Shelly RPC frame, checking transport acknowledgements only.

        Shelly firmware cannot reliably return RPC results over Zigbee. Do not
        read RxCtl/Data here or interpret ZCL success as RPC application success.
        ASCII escaping makes character counts equal UTF-8 byte counts, including
        for non-ASCII parameters. Small chunks avoid APS fragmentation.
        """
        frame = json.dumps(
            {"id": 1, "method": method, "params": params},
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        async with self._rpc_lock:
            writes = [{"tx_ctl": len(frame)}]
            writes.extend(
                {"data": frame[offset : offset + 40]}
                for offset in range(0, len(frame), 40)
            )
            for attributes in writes:
                write = asyncio.create_task(
                    self.write_attributes(
                        attributes,
                        manufacturer=SHELLY_MANUFACTURER_CODE,
                        # Replaying an appended fragment corrupts the frame.
                        retries=0,
                        # Transport buffers are not device state.
                        update_cache=False,
                    )
                )
                try:
                    result = await asyncio.shield(write)
                except asyncio.CancelledError:
                    # Drivers may shield a submitted radio write. Keep the lock
                    # until it settles, even if cancellation is requested again.
                    while not write.done():
                        try:
                            await asyncio.shield(write)
                        except asyncio.CancelledError:
                            continue
                        except Exception:  # Preserve the caller's cancellation.
                            break
                    if not write.cancelled():
                        write.exception()  # Retrieve a transport error, if any.
                    raise
                if any(r.status != foundation.Status.SUCCESS for r in result[0]):
                    raise ZigbeeException(f"Shelly RPC write failed: {result}")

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


# Models with a quirk of their own add the same device class and
# clusters there, as ZHA applies a single quirk per model.
(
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
    .applies_to("Shelly", "Power Strip US")
    .zigpy_device_class(ShellyCustomProfileDevice)
    .replaces(ShellyRpcCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .replaces(ShellyWiFiSetupCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .add_to_registry()
)
