"""Zigpy device used by the Livolo quirks.

Livolo devices send their state as proprietary raw frames on cluster 0x0001,
which zigpy cannot deserialize.  The device class intercepts those packets
before zigpy tries to parse them, and also decodes the bitfield that some
devices report on the standard OnOff cluster.
"""

from __future__ import annotations

import logging

import zigpy.types as t
from zigpy.zcl import foundation

from zhaquirks.device import CustomZigpyDevice

from . import CLUSTER_ON_OFF, CLUSTER_POWER_CONFIGURATION, ONOFF_ATTRIBUTE_ID
from .cluster import LivoloPowerConfiguration

_LOGGER = logging.getLogger(__name__)


#: ZCL data types (id -> payload size in bytes) that the OnOff report may use.
_ONE_BYTE_TYPES = frozenset({0x08, 0x10, 0x18, 0x20, 0x30})
_TWO_BYTE_TYPES = frozenset({0x09, 0x19, 0x21, 0x29, 0x31})


def _type_size(data_type: int) -> int | None:
    """Return the payload size of a ZCL data type, if it is a simple integer."""
    if data_type in _ONE_BYTE_TYPES:
        return 1
    if data_type in _TWO_BYTE_TYPES:
        return 2
    return None


def _packet_data(packet: t.ZigbeePacket) -> bytes:
    """Return the raw ZCL payload of a packet."""
    data = packet.data
    if isinstance(data, bytes):
        return data
    return data.serialize()


class LivoloDevice(CustomZigpyDevice):
    """Custom zigpy device that understands the Livolo raw frames."""

    def packet_received(self, packet: t.ZigbeePacket) -> None:
        """Intercept Livolo frames before zigpy tries to parse them."""
        # Any traffic from the device proves it is alive: make sure the state
        # poll is running.  ZHA only applies the custom configuration when a
        # device is (re)configured, so after a Home Assistant restart nothing
        # would poll the device otherwise.
        self._start_polling()

        try:
            if self._handle_livolo_packet(packet):
                # zigpy updates these before parsing; keep the device "alive"
                # even for frames we consume ourselves.
                self._record_packet(packet)
                return
        except Exception:  # noqa: BLE001 - never break packet processing
            _LOGGER.exception("Failed to process Livolo packet: %r", packet)

        super().packet_received(packet)

    def _start_polling(self) -> None:
        """Make sure the periodic state poll is running."""
        cluster = self._livolo_cluster()
        if cluster is not None:
            cluster.start_polling(poll_now=True)

    def _record_packet(self, packet: t.ZigbeePacket) -> None:
        """Update the link metrics for a packet consumed by the quirk."""
        self.last_seen = packet.timestamp
        if packet.lqi is not None:
            self.lqi = packet.lqi
        if packet.rssi is not None:
            self.rssi = packet.rssi

    def _livolo_cluster(self) -> LivoloPowerConfiguration | None:
        """Return the quirk's Livolo cluster."""
        for endpoint in self.endpoints.values():
            if not hasattr(endpoint, "in_clusters"):
                continue
            cluster = endpoint.in_clusters.get(CLUSTER_POWER_CONFIGURATION)
            if isinstance(cluster, LivoloPowerConfiguration):
                return cluster
        return None

    def _handle_livolo_packet(self, packet: t.ZigbeePacket) -> bool:
        """Handle a proprietary or OnOff packet.  Return True if consumed."""
        data = _packet_data(packet)

        if packet.cluster_id in (CLUSTER_POWER_CONFIGURATION, CLUSTER_ON_OFF):
            _LOGGER.debug(
                "Livolo packet from %s on cluster 0x%04x (ep %s -> %s): %s",
                self.ieee,
                packet.cluster_id,
                packet.src_ep,
                packet.dst_ep,
                data.hex(),
            )

        # The proprietary frames are documented on cluster 0x0001, but some
        # firmwares send them on the OnOff cluster.  Recognise them first,
        # whatever the cluster, so the state is never lost.
        if self._handle_raw_frame(data):
            return True

        if packet.cluster_id == CLUSTER_ON_OFF:
            # Let zigpy update the standard OnOff cache first.  Its parsed value
            # is not used for the gangs: some firmwares answer with the gang
            # bitfield typed as a bool (e.g. value 0x07), which must not
            # overwrite the optimistic state of a command.
            try:
                super().packet_received(packet)
            except Exception:  # noqa: BLE001 - never skip the raw decoding
                _LOGGER.debug("zigpy could not parse the OnOff frame")

            self._handle_onoff_frame(data)
            return True

        return False

    def _handle_raw_frame(self, data: bytes) -> bool:
        """Parse a raw Livolo frame from cluster 0x0001."""
        if len(data) < 16 or data[0] not in (0x7A, 0x7C):
            return False

        cluster = self._livolo_cluster()
        if cluster is None:
            _LOGGER.debug("Livolo frame received but the Livolo cluster is missing")
            return False

        consumed = cluster.handle_livolo_frame(data)
        if not consumed:
            _LOGGER.debug("Unhandled Livolo frame: %s", data.hex())
        return consumed

    def _handle_onoff_frame(self, data: bytes) -> bool:
        """Decode the OnOff bitfield report sent by some Livolo devices."""
        try:
            header, payload = foundation.ZCLHeader.deserialize(data)
        except Exception:  # noqa: BLE001 - not a standard frame
            _LOGGER.debug("Not a standard ZCL OnOff frame: %s", data.hex())
            return False

        if header.command_id == foundation.GeneralCommand.Report_Attributes:
            status = self._extract_report_value(payload)
        elif header.command_id == foundation.GeneralCommand.Read_Attributes_rsp:
            status = self._extract_read_response_value(payload)
        else:
            return False

        if status is None:
            if header.command_id == foundation.GeneralCommand.Report_Attributes:
                _LOGGER.debug(
                    "OnOff report without a usable on/off attribute: %s", data.hex()
                )
            return False

        cluster = self._livolo_cluster()
        if cluster is None:
            _LOGGER.debug("OnOff report received but the Livolo cluster is missing")
            return False

        _LOGGER.debug("Applying Livolo OnOff bitfield 0x%02x", status)
        cluster.apply_onoff_bits(
            status,
            from_read=(
                header.command_id == foundation.GeneralCommand.Read_Attributes_rsp
            ),
        )
        return True

    @staticmethod
    def _extract_report_value(payload: bytes) -> int | None:
        """Extract attribute 0x0000 from a Report Attributes payload."""
        index = 0
        while index + 4 <= len(payload):
            attrid = payload[index] | (payload[index + 1] << 8)
            datatype = payload[index + 2]
            size = _type_size(datatype)
            if size is None or index + 3 + size > len(payload):
                return None

            value = int.from_bytes(payload[index + 3 : index + 3 + size], "little")
            if attrid == ONOFF_ATTRIBUTE_ID:
                return value
            index += 3 + size

        return None

    @staticmethod
    def _extract_read_response_value(payload: bytes) -> int | None:
        """Extract attribute 0x0000 from a Read Attributes Response payload."""
        index = 0
        while index + 3 <= len(payload):
            attrid = payload[index] | (payload[index + 1] << 8)
            status = payload[index + 2]

            if status != 0:
                index += 3
                continue

            if index + 5 > len(payload):
                return None

            datatype = payload[index + 3]
            size = _type_size(datatype)
            if size is None or index + 4 + size > len(payload):
                return None

            value = int.from_bytes(payload[index + 4 : index + 4 + size], "little")
            if attrid == ONOFF_ATTRIBUTE_ID:
                return value
            index += 4 + size

        return None


__all__ = ["LivoloDevice"]
