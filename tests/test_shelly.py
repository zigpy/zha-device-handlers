"""Tests for Shelly quirks."""

import asyncio

import pytest
from zha.quirks import DEVICE_REGISTRY, QUIRK_REGISTRY_ENTRY_ATTR
from zigpy.device import Device
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import Basic

import zhaquirks
from zhaquirks.shelly import SHELLY_MANUFACTURER_CODE
from zhaquirks.shelly.wifi import (
    SHELLY_ROUTING_ISSUE_MESSAGE,
    SHELLY_RPC_CLUSTER_ID,
    SHELLY_WIFI_SETUP_CLUSTER_ID,
    SHELLY_WIFI_SETUP_ENDPOINT_ID,
    SHELLY_WIFI_SETUP_PROFILE_ID,
    ShellyRpcCluster,
    ShellyWiFiSetupCluster,
    _has_shelly_routing_issue,
)

zhaquirks.setup()


def _attribute_report_data(
    attribute: foundation.ZCLAttributeDef, value: object
) -> bytes:
    """Build a typed ZCL attribute report payload for Shelly WiFi attributes."""

    header = foundation.ZCLHeader.general(
        tsn=1,
        command_id=foundation.GeneralCommand.Report_Attributes,
        manufacturer=SHELLY_MANUFACTURER_CODE,
        direction=foundation.Direction.Server_to_Client,
    ).serialize()
    response = foundation.Attribute(
        attrid=attribute.id,
        value=foundation.TypeValue(type=attribute.zcl_type, value=value),
    )
    command = (
        foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Report_Attributes]
        .schema([response])
        .serialize()
    )
    return t.SerializableBytes(header + command).serialize()


@pytest.mark.parametrize("model", ["1PM", "2PM"])
def test_shelly_wifi_custom_profile_packet_processed(
    zigpy_device_from_v2_quirk, model
) -> None:
    """Ensure Shelly custom profile packets are processed as ZCL for WiFi reads."""

    quirked = zigpy_device_from_v2_quirk(
        "Shelly",
        model,
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids={
            SHELLY_WIFI_SETUP_ENDPOINT_ID: {
                SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
            }
        },
    )

    cluster = quirked.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters[
        SHELLY_WIFI_SETUP_CLUSTER_ID
    ]

    async def deliver_packet() -> None:
        quirked.packet_received(
            t.ZigbeePacket(
                profile_id=SHELLY_WIFI_SETUP_PROFILE_ID,
                cluster_id=SHELLY_WIFI_SETUP_CLUSTER_ID,
                src_ep=SHELLY_WIFI_SETUP_ENDPOINT_ID,
                dst_ep=SHELLY_WIFI_SETUP_ENDPOINT_ID,
                data=t.SerializableBytes(
                    _attribute_report_data(
                        cluster.AttributeDefs.status,
                        t.CharacterString("got ip"),
                    )
                ),
            )
        )

    asyncio.run(deliver_packet())

    assert cluster.get("status") == "got ip"


@pytest.mark.parametrize("model", ["1PM", "2PM"])
def test_shelly_wifi_standard_profile_packet_delegated(
    zigpy_device_from_v2_quirk, model
) -> None:
    """Ensure standard ZHA profile packets fall through to normal zigpy parsing."""

    quirked = zigpy_device_from_v2_quirk(
        "Shelly",
        model,
        endpoint_ids=[1, SHELLY_WIFI_SETUP_ENDPOINT_ID],
        cluster_ids={
            SHELLY_WIFI_SETUP_ENDPOINT_ID: {
                SHELLY_WIFI_SETUP_CLUSTER_ID: ClusterType.Server,
            }
        },
    )

    # Standard ZHA profile packet should delegate to super()
    zha_packet = t.ZigbeePacket(
        profile_id=zha.PROFILE_ID,
        cluster_id=Basic.cluster_id,
        src_ep=1,
        dst_ep=1,
        data=t.SerializableBytes(
            _attribute_report_data(
                Basic.AttributeDefs.model,
                t.CharacterString("1PM"),
            )
        ),
    )

    hdr, rsp_key = quirked._parse_packet_header(zha_packet)

    assert hdr is not None
    assert rsp_key is not None
    assert rsp_key.endpoint_id == 1
    assert rsp_key.cluster_id == Basic.cluster_id


@pytest.mark.parametrize(
    ("model", "allow_alert"),
    [("1PM", True), ("2PM", True), ("Mini1PM", True), ("Plug C", False)],
)
@pytest.mark.parametrize(
    ("software_build_id", "expect_alert"),
    [
        (None, False),
        ("1.7.5", False),
        ("2.0.0", True),
        ("2.0.1-beta1", True),
        ("2.1.1", True),
        ("2.2.0", False),
        ("invalid", False),
    ],
)
def test_shelly_routing_issue_alert(
    MockAppController, ieee_mock, model, allow_alert, software_build_id, expect_alert
) -> None:
    """Warn only for Shelly models and firmware affected by the routing issue."""
    raw_device = Device(MockAppController, ieee_mock, t.NWK(0x1234))
    raw_device.manufacturer = "Shelly"
    raw_device.model = model
    endpoint = raw_device.add_endpoint(1)
    endpoint.add_input_cluster(Basic.cluster_id)
    wifi_endpoint = raw_device.add_endpoint(SHELLY_WIFI_SETUP_ENDPOINT_ID)
    wifi_endpoint.add_input_cluster(SHELLY_WIFI_SETUP_CLUSTER_ID)
    wifi_endpoint.add_input_cluster(SHELLY_RPC_CLUSTER_ID)

    if software_build_id is not None:
        raw_device.endpoints[1].in_clusters[Basic.cluster_id].update_attribute(
            Basic.AttributeDefs.sw_build_id.id, software_build_id
        )

    quirked = DEVICE_REGISTRY.resolve(raw_device)
    clusters = quirked.endpoints[SHELLY_WIFI_SETUP_ENDPOINT_ID].in_clusters
    assert isinstance(clusters[SHELLY_RPC_CLUSTER_ID], ShellyRpcCluster)
    assert isinstance(clusters[SHELLY_WIFI_SETUP_CLUSTER_ID], ShellyWiFiSetupCluster)

    entry = getattr(quirked, QUIRK_REGISTRY_ENTRY_ATTR)
    alerts = entry.zha_device_factory.quirk_definition.device_alerts

    if expect_alert and allow_alert:
        assert len(alerts) == 1
        assert alerts[0].message == SHELLY_ROUTING_ISSUE_MESSAGE
        assert alerts[0].level.value == "warning"
    else:
        assert alerts == ()


def test_shelly_routing_issue_filter_without_basic_cluster(
    MockAppController, ieee_mock
) -> None:
    """Do not warn when a device has no Basic cluster firmware information."""
    raw_device = Device(MockAppController, ieee_mock, t.NWK(0x1234))

    assert _has_shelly_routing_issue(raw_device) is False
