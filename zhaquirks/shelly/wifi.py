"""Shelly RPC and WiFi setup cluster support."""

from __future__ import annotations

from zigpy.device import ResponseKey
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


# Models with a quirk of their own (Presence) add the same device class and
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
    .applies_to("Shelly", "Power Strip")
    .applies_to("Shelly", "Power Strip US")
    .zigpy_device_class(ShellyCustomProfileDevice)
    .replaces(ShellyRpcCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .replaces(ShellyWiFiSetupCluster, endpoint_id=SHELLY_WIFI_SETUP_ENDPOINT_ID)
    .add_to_registry()
)
