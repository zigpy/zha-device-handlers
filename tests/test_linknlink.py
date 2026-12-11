"""Tests for LinknLink quirks."""

from __future__ import annotations

import asyncio
import struct
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from zigpy.exceptions import DeliveryError
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic, Ota, PowerConfiguration
from zigpy.zcl.clusters.measurement import (
    IlluminanceMeasurement,
    OccupancySensing,
    RelativeHumidity,
    TemperatureMeasurement,
)

from tests.common import ClusterListener
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import (
    BUTTON,
    COMMAND,
    DOUBLE_PRESS,
    ENDPOINT_ID,
    LONG_PRESS,
    SHORT_PRESS,
    TRIPLE_PRESS,
)
from zhaquirks.linknlink import LINKNLINK
from zhaquirks.linknlink.emotion_air import (
    AIR_CONFIG_CLUSTER_ID,
    AIR_CONFIG_CMD_GET,
    AIR_CONFIG_CMD_GET_RSP,
    AIR_CONFIG_CMD_SET,
    AIR_CONFIG_CMD_STATUS,
    AIR_CONFIG_PAYLOAD_FMT,
    AIR_CONFIG_PROTOCOL_VERSION,
    BUTTON_ACTION_CLUSTER_ID,
    LINKNLINK_MANUFACTURER_CODE,
    AirConfigCluster,
    AirConfigParams,
    AirConfigStatusPayload,
    ButtonAction,
    ButtonActionCluster,
    RadarFrequency,
    _ep1_in_clusters,
)

BASE_SERVER_CLUSTERS = {
    Basic.cluster_id: ClusterType.Server,
    PowerConfiguration.cluster_id: ClusterType.Server,
    IlluminanceMeasurement.cluster_id: ClusterType.Server,
    TemperatureMeasurement.cluster_id: ClusterType.Server,
    RelativeHumidity.cluster_id: ClusterType.Server,
    OccupancySensing.cluster_id: ClusterType.Server,
}


def _make_emotion_air_device(
    zigpy_device_from_v2_quirk,
    extra_server_clusters: dict[int, ClusterType],
    firmware_version: int | None = None,
):
    """Build a mock eMotion Air device with the specified extra endpoint 1 clusters."""
    cluster_ids = {
        1: {
            **BASE_SERVER_CLUSTERS,
            **extra_server_clusters,
            Ota.cluster_id: ClusterType.Client,
        }
    }
    return zigpy_device_from_v2_quirk(
        manufacturer=LINKNLINK,
        model="eMotion Air",
        cluster_ids=cluster_ids,
        firmware_version=firmware_version,
    )


def test_emotion_air_firmware_variant_matching(zigpy_device_from_v2_quirk) -> None:
    """Only match proprietary clusters actually exposed by each firmware version."""
    assert _ep1_in_clusters(SimpleNamespace(endpoints={})) == set()

    # < V1.2.4: neither 0xFC00 nor 0xFC01 -> no proprietary clusters attached
    dev_old = _make_emotion_air_device(zigpy_device_from_v2_quirk, {})
    assert AIR_CONFIG_CLUSTER_ID not in dev_old.endpoints[1].in_clusters
    assert BUTTON_ACTION_CLUSTER_ID not in dev_old.endpoints[1].in_clusters

    # V1.2.4..V1.2.6: 0xFC00 only
    dev_cfg_only = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
    )
    assert isinstance(
        dev_cfg_only.endpoints[1].in_clusters[AIR_CONFIG_CLUSTER_ID],
        AirConfigCluster,
    )
    assert BUTTON_ACTION_CLUSTER_ID not in dev_cfg_only.endpoints[1].in_clusters

    # >= V1.2.7: 0xFC00 + 0xFC01
    dev_full = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {
            AIR_CONFIG_CLUSTER_ID: ClusterType.Server,
            BUTTON_ACTION_CLUSTER_ID: ClusterType.Server,
        },
    )
    assert isinstance(
        dev_full.endpoints[1].in_clusters[AIR_CONFIG_CLUSTER_ID],
        AirConfigCluster,
    )
    assert isinstance(
        dev_full.endpoints[1].in_clusters[BUTTON_ACTION_CLUSTER_ID],
        ButtonActionCluster,
    )
    assert not hasattr(dev_cfg_only, "device_automation_triggers")
    assert dev_full.device_automation_triggers == {
        (SHORT_PRESS, BUTTON): {COMMAND: "single", ENDPOINT_ID: 1},
        (DOUBLE_PRESS, BUTTON): {COMMAND: "double", ENDPOINT_ID: 1},
        (TRIPLE_PRESS, BUTTON): {COMMAND: "triple", ENDPOINT_ID: 1},
        (LONG_PRESS, BUTTON): {COMMAND: "hold", ENDPOINT_ID: 1},
    }

    # With explicit firmware versions matching hardware releases
    dev_old_fw = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
        firmware_version=0x10233001,
    )
    assert (
        type(dev_old_fw.endpoints[1].in_clusters[AIR_CONFIG_CLUSTER_ID])
        is not AirConfigCluster
    )

    dev_cfg_fw = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
        firmware_version=0x10253001,
    )
    assert isinstance(
        dev_cfg_fw.endpoints[1].in_clusters[AIR_CONFIG_CLUSTER_ID],
        AirConfigCluster,
    )

    dev_full_fw = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {
            AIR_CONFIG_CLUSTER_ID: ClusterType.Server,
            BUTTON_ACTION_CLUSTER_ID: ClusterType.Server,
        },
        firmware_version=0x10303001,
    )
    assert isinstance(
        dev_full_fw.endpoints[1].in_clusters[AIR_CONFIG_CLUSTER_ID],
        AirConfigCluster,
    )
    assert isinstance(
        dev_full_fw.endpoints[1].in_clusters[BUTTON_ACTION_CLUSTER_ID],
        ButtonActionCluster,
    )


@pytest.mark.parametrize(
    ("action_id", "action_str", "expected_enum"),
    [
        (1, "single", ButtonAction.single),
        (2, "double", ButtonAction.double),
        (3, "triple", ButtonAction.triple),
        (4, "hold", ButtonAction.hold),
    ],
)
def test_button_action_cluster_raw_frames(
    zigpy_device_from_v2_quirk,
    action_id: int,
    action_str: str,
    expected_enum: ButtonAction,
) -> None:
    """Button action wire frames update last_action and emit zha_event."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {
            AIR_CONFIG_CLUSTER_ID: ClusterType.Server,
            BUTTON_ACTION_CLUSTER_ID: ClusterType.Server,
        },
    )
    cluster = device.endpoints[1].linknlink_button_action
    assert isinstance(cluster, ButtonActionCluster)

    listener = ClusterListener(cluster)
    zha_listener = mock.MagicMock()
    cluster.add_listener(zha_listener)
    raw_action = action_str.encode("utf-8")
    # Manufacturer-specific cluster command 0x00, server -> client (FC=0x0D)
    zcl_header = struct.pack("<BHBB", 0x0D, LINKNLINK_MANUFACTURER_CODE, 1, 0x00)
    payload = bytes([action_id, len(raw_action)]) + raw_action
    hdr, args = cluster.deserialize(zcl_header + payload)
    cluster.handle_message(hdr, args)

    attr = cluster.find_attribute("last_action")
    assert attr.manufacturer_code == LINKNLINK_MANUFACTURER_CODE
    assert cluster.get("last_action") == expected_enum
    assert listener.attribute_updates == [(attr.id, expected_enum)]
    zha_listener.zha_send_event.assert_called_once_with(
        action_str, {"action_id": action_id, "action": action_str}
    )


def test_button_action_ignores_other_commands(zigpy_device_from_v2_quirk) -> None:
    """Ignore non-0x00 commands on 0xFC01."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {
            AIR_CONFIG_CLUSTER_ID: ClusterType.Server,
            BUTTON_ACTION_CLUSTER_ID: ClusterType.Server,
        },
    )
    cluster = device.endpoints[1].linknlink_button_action
    listener = ClusterListener(cluster)
    zha_listener = mock.MagicMock()
    cluster.add_listener(zha_listener)

    hdr = foundation.ZCLHeader.cluster(
        tsn=1,
        command_id=0x05,
        manufacturer=LINKNLINK_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    )
    cluster.handle_cluster_request(hdr, [1, "single"])
    assert listener.attribute_updates == []
    zha_listener.zha_send_event.assert_not_called()


def test_air_config_status_decoding(zigpy_device_from_v2_quirk) -> None:
    """CONFIG_STATUS / GET_CONFIG_RSP frames populate all config attributes."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
    )
    cluster = device.endpoints[1].linknlink_air_config
    assert isinstance(cluster, AirConfigCluster)

    status_payload = AirConfigStatusPayload(
        status=foundation.Status.SUCCESS,
        format_version=AIR_CONFIG_PROTOCOL_VERSION,
        mask=0x00FF,
        freq=RadarFrequency.Freq_2Hz,
        trith=6,
        absence_timeout=120,
        radar_enable=1,
        lx_interval=30,
        sht_interval=90,
        lx_thread1=15,
        lx_thread2=250,
    )
    hdr = foundation.ZCLHeader.cluster(
        tsn=2,
        command_id=AIR_CONFIG_CMD_STATUS,
        manufacturer=LINKNLINK_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    )
    cluster.handle_cluster_request(hdr, [status_payload])

    assert cluster.get("protocol_version") == AIR_CONFIG_PROTOCOL_VERSION
    assert cluster.get("freq") == RadarFrequency.Freq_2Hz
    assert cluster.get("trith") == 6
    assert cluster.get("absence_timeout") == 120
    assert cluster.get("radar_enable") == 1
    assert cluster.get("lx_interval") == 30
    assert cluster.get("sht_interval") == 90
    assert cluster.get("lx_thread1") == 15
    assert cluster.get("lx_thread2") == 250

    # Raw 17-byte status+params fallback path via _decode
    raw = bytes([foundation.Status.SUCCESS]) + struct.pack(
        AIR_CONFIG_PAYLOAD_FMT,
        AIR_CONFIG_PROTOCOL_VERSION,
        0x00FF,
        RadarFrequency.Freq_4Hz,
        8,
        256,
        0,
        45,
        120,
        20,
        300,
    )
    cluster.handle_cluster_request(hdr, [raw])
    assert cluster.get("freq") == RadarFrequency.Freq_4Hz
    assert cluster.get("trith") == 8
    assert cluster.get("absence_timeout") == 256
    assert cluster.get("radar_enable") == 0
    assert cluster.get("lx_thread2") == 300


async def test_air_config_write_and_read_attributes(
    zigpy_device_from_v2_quirk,
) -> None:
    """Writing translates to SET_CONFIG and reading refreshes via GET_CONFIG."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
    )
    cluster = device.endpoints[1].linknlink_air_config
    assert isinstance(cluster, AirConfigCluster)

    # Seed initial state via CONFIG_STATUS
    cluster.handle_cluster_request(
        foundation.ZCLHeader.cluster(
            tsn=1,
            command_id=AIR_CONFIG_CMD_STATUS,
            manufacturer=LINKNLINK_MANUFACTURER_CODE,
            direction=foundation.Direction.Server_to_Client,
        ),
        [
            AirConfigStatusPayload(
                status=foundation.Status.SUCCESS,
                format_version=AIR_CONFIG_PROTOCOL_VERSION,
                mask=0x00FF,
                freq=RadarFrequency.Freq_1Hz,
                trith=4,
                absence_timeout=256,
                radar_enable=1,
                lx_interval=21,
                sht_interval=60,
                lx_thread1=10,
                lx_thread2=100,
            )
        ],
    )

    with mock.patch.object(
        CustomCluster,
        "command",
        new=mock.AsyncMock(return_value=[foundation.Status.SUCCESS]),
    ) as cmd_mock:
        with pytest.raises(ValueError, match="not writable"):
            await cluster.write_attributes({"protocol_version": 2})

        result = await cluster.write_attributes(
            {"trith": 7, "lx_thread2": 500},
            manufacturer=LINKNLINK_MANUFACTURER_CODE,
        )

    assert result == [
        [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0x0002),
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0x0008),
        ]
    ]
    cmd_mock.assert_awaited_once()
    args, kwargs = cmd_mock.call_args
    assert args[0] == AIR_CONFIG_CMD_SET
    sent_payload: AirConfigParams = args[1]
    assert sent_payload.format_version == AIR_CONFIG_PROTOCOL_VERSION
    assert sent_payload.mask == (1 << 1) | (1 << 7)
    assert sent_payload.trith == 7
    assert sent_payload.lx_thread2 == 500
    assert sent_payload.absence_timeout == 256
    assert kwargs["manufacturer"] == LINKNLINK_MANUFACTURER_CODE
    assert kwargs["expect_reply"] is False
    assert cluster.get("trith") == 7
    assert cluster.get("lx_thread2") == 500

    # read_attributes sends GET_CONFIG and waits for GET_CONFIG_RSP
    async def _send_get_rsp(cmd_id, *args, **kwargs):
        assert cmd_id == AIR_CONFIG_CMD_GET
        cluster.handle_cluster_request(
            foundation.ZCLHeader.cluster(
                tsn=9,
                command_id=AIR_CONFIG_CMD_GET_RSP,
                manufacturer=LINKNLINK_MANUFACTURER_CODE,
                direction=foundation.Direction.Server_to_Client,
            ),
            [
                AirConfigStatusPayload(
                    status=foundation.Status.SUCCESS,
                    format_version=AIR_CONFIG_PROTOCOL_VERSION,
                    mask=0x00FF,
                    freq=RadarFrequency.Freq_8Hz,
                    trith=9,
                    absence_timeout=180,
                    radar_enable=0,
                    lx_interval=15,
                    sht_interval=45,
                    lx_thread1=5,
                    lx_thread2=800,
                )
            ],
        )
        return [foundation.Status.SUCCESS]

    with mock.patch.object(
        CustomCluster,
        "command",
        side_effect=_send_get_rsp,
    ):
        success, failure = await cluster.read_attributes(
            ["freq", "trith", "lx_thread2"],
            manufacturer=LINKNLINK_MANUFACTURER_CODE,
        )

    assert failure == {}
    assert success == {
        "freq": RadarFrequency.Freq_8Hz,
        "trith": 9,
        "lx_thread2": 800,
    }


async def test_air_config_write_retries_on_delivery_error(
    zigpy_device_from_v2_quirk,
) -> None:
    """SET_CONFIG retries on DeliveryError and raises if all attempts fail."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
    )
    cluster = device.endpoints[1].linknlink_air_config

    cmd_mock = mock.AsyncMock(
        side_effect=[DeliveryError("sleep"), [foundation.Status.SUCCESS]]
    )
    with (
        mock.patch.object(CustomCluster, "command", cmd_mock),
        mock.patch.object(asyncio, "sleep", mock.AsyncMock()) as sleep_mock,
    ):
        result = await cluster.write_attributes({"radar_enable": False})

    assert cmd_mock.await_count == 2
    sleep_mock.assert_awaited_once()
    assert result == [
        [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0x0004)]
    ]

    fail_mock = mock.AsyncMock(side_effect=DeliveryError("unreachable"))
    with (
        mock.patch.object(CustomCluster, "command", fail_mock),
        mock.patch.object(asyncio, "sleep", mock.AsyncMock()),
        pytest.raises(DeliveryError, match="did not receive the configuration"),
    ):
        await cluster.write_attributes({"radar_enable": True})


def test_button_action_edge_cases(zigpy_device_from_v2_quirk) -> None:
    """Handle attribute-style args, bytes action names, empty actions, and legacy handle_message."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {
            AIR_CONFIG_CLUSTER_ID: ClusterType.Server,
            BUTTON_ACTION_CLUSTER_ID: ClusterType.Server,
        },
    )
    cluster = device.endpoints[1].linknlink_button_action
    zha_listener = mock.MagicMock()
    cluster.add_listener(zha_listener)

    hdr = foundation.ZCLHeader.cluster(
        tsn=3,
        command_id=0x00,
        manufacturer=LINKNLINK_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    )
    cluster.handle_cluster_request(
        hdr, SimpleNamespace(action_id=0, action_str=b"double")
    )
    zha_listener.zha_send_event.assert_called_once_with(
        "double", {"action_id": 0, "action": "double"}
    )

    zha_listener.reset_mock()
    cluster.handle_cluster_request(hdr, SimpleNamespace(action_id=0, action_str=""))
    zha_listener.zha_send_event.assert_not_called()

    # Legacy zigpy fallback where CustomCluster.handle_message rejects dst_addressing
    calls: list[tuple[Any, Any]] = []

    def _legacy_handle_message(_self, _hdr, _args):
        calls.append((_hdr, _args))

    with mock.patch.object(CustomCluster, "handle_message", new=_legacy_handle_message):
        cluster.handle_message(hdr, [1, "single"], dst_addressing=None)
    assert calls == [(hdr, [1, "single"])]


async def test_air_config_edge_cases_and_errors(
    zigpy_device_from_v2_quirk,
) -> None:
    """Cover malformed payloads, rejected status, empty writes, and GET_CONFIG error paths."""
    device = _make_emotion_air_device(
        zigpy_device_from_v2_quirk,
        {AIR_CONFIG_CLUSTER_ID: ClusterType.Server},
    )
    cluster = device.endpoints[1].linknlink_air_config

    bad_cmd_hdr = foundation.ZCLHeader.cluster(
        tsn=1,
        command_id=0x99,
        manufacturer=LINKNLINK_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    )
    cluster.handle_cluster_request(bad_cmd_hdr, [])

    status_hdr = foundation.ZCLHeader.cluster(
        tsn=2,
        command_id=AIR_CONFIG_CMD_STATUS,
        manufacturer=LINKNLINK_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    )
    cluster.handle_cluster_request(status_hdr, None)
    cluster.handle_cluster_request(status_hdr, SimpleNamespace(payload=None))
    cluster.handle_cluster_request(status_hdr, [b"\x01\x02"])  # invalid length

    # Rejected status in both struct payload and raw 17-byte payload, plus version != 1
    rejected_struct = AirConfigStatusPayload(
        status=foundation.Status.FAILURE,
        format_version=2,
        mask=0x00FF,
        freq=RadarFrequency.Freq_1Hz,
        trith=5,
        absence_timeout=100,
        radar_enable=1,
        lx_interval=20,
        sht_interval=60,
        lx_thread1=10,
        lx_thread2=100,
    )
    cluster.handle_cluster_request(status_hdr, SimpleNamespace(payload=rejected_struct))
    assert cluster.get("protocol_version") == 2

    rejected_raw = bytes([foundation.Status.FAILURE]) + struct.pack(
        AIR_CONFIG_PAYLOAD_FMT,
        AIR_CONFIG_PROTOCOL_VERSION,
        0x00FF,
        RadarFrequency.Freq_0_5Hz,
        3,
        60,
        0,
        10,
        30,
        5,
        50,
    )
    cluster.handle_cluster_request(status_hdr, [rejected_raw])
    assert cluster.get("trith") == 3

    # Empty write_attributes returns [[]] without sending a command
    with mock.patch.object(CustomCluster, "command", mock.AsyncMock()) as cmd_mock:
        assert await cluster.write_attributes({}) == [[]]
        cmd_mock.assert_not_awaited()

    # Non-DeliveryError exception in write_attributes breaks retry loop and raises DeliveryError
    err_mock = mock.AsyncMock(side_effect=RuntimeError("boom"))
    with (
        mock.patch.object(CustomCluster, "command", err_mock),
        pytest.raises(DeliveryError, match="last error: boom"),
    ):
        await cluster.write_attributes({"radar_enable": True})
    assert err_mock.await_count == 1

    # _refresh_config / read_attributes timeout and unexpected exception paths
    with (
        mock.patch.object(
            CustomCluster, "command", mock.AsyncMock(side_effect=TimeoutError)
        ),
    ):
        success, _ = await cluster.read_attributes(["trith"])
    assert success == {"trith": 3}

    with (
        mock.patch.object(
            CustomCluster,
            "command",
            mock.AsyncMock(side_effect=RuntimeError("tx fail")),
        ),
    ):
        success, _ = await cluster.read_attributes(["trith"])
    assert success == {"trith": 3}
