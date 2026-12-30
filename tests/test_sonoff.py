"""Tests for Sonoff ZBM5 quirks."""

import asyncio
from unittest import mock

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import OnOff
from zigpy.zcl.clusters.security import IasZone

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.builder import BinarySensorDeviceClass, EntityType
from zhaquirks.const import COMMAND_DOUBLE, COMMAND_HOLD, COMMAND_SINGLE, COMMAND_TRIPLE
from zhaquirks.sonoff.snzb01m import SonoffButtonCluster
from zhaquirks.sonoff.snzb04pr2 import SonoffContactCluster
from zhaquirks.sonoff.snzb06p import IlluminationStatus, SonoffFC11Cluster
from zhaquirks.sonoff.zbm5 import (
    SonoffCluster,
    SonoffDetachedRelayMask,
    SonoffInputConfigCluster,
)

zhaquirks.setup()


@pytest.mark.parametrize(
    ("mask", "expected_states"),
    [
        (
            SonoffDetachedRelayMask.Relay1,
            (True, False, False),
        ),
        (
            SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay2,
            (True, True, False),
        ),
        (
            SonoffDetachedRelayMask.Relay1
            | SonoffDetachedRelayMask.Relay2
            | SonoffDetachedRelayMask.Relay3,
            (True, True, True),
        ),
    ],
    ids=["relay1", "relay1+2", "relay1+2+3"],
)
async def test_sonoff_zbm5_relay_mask_propagation(
    zigpy_device_from_v2_quirk, mask, expected_states
):
    """Test relay mask updates propagate to local cluster."""
    device = zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="ZBM5-3C-80/86",
        cluster_ids={
            1: {
                SonoffCluster.cluster_id: ClusterType.Server,
                SonoffInputConfigCluster.cluster_id: ClusterType.Server,
                OnOff.cluster_id: ClusterType.Server,
            },
            2: {OnOff.cluster_id: ClusterType.Server},
            3: {OnOff.cluster_id: ClusterType.Server},
        },
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    sonoff_listener = ClusterListener(sonoff_cluster)
    local_listener = ClusterListener(local_cluster)

    detach_mask_attr = sonoff_cluster.AttributeDefs.detach_relay_mask.id
    relay_1_attr = local_cluster.AttributeDefs.relay_1_detached.id
    relay_2_attr = local_cluster.AttributeDefs.relay_2_detached.id
    relay_3_attr = local_cluster.AttributeDefs.relay_3_detached.id

    sonoff_cluster.update_attribute(detach_mask_attr, mask)

    assert len(sonoff_listener.attribute_updates) == 1
    assert sonoff_listener.attribute_updates[0][0] == detach_mask_attr

    assert len(local_listener.attribute_updates) == 3
    assert local_listener.attribute_updates[0] == (relay_1_attr, expected_states[0])
    assert local_listener.attribute_updates[1] == (relay_2_attr, expected_states[1])
    assert local_listener.attribute_updates[2] == (relay_3_attr, expected_states[2])


async def test_sonoff_cluster_write_attributes_logic(zigpy_device_from_v2_quirk):
    """Test writing relay attributes translates to mask write and updates local state."""
    device = zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="ZBM5-1C-80/86",
        cluster_ids={
            1: {
                SonoffCluster.cluster_id: ClusterType.Server,
                SonoffInputConfigCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    # Mock at the low level so real write_attributes runs and emits events
    write_response = [
        [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
    ]
    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=write_response),
    ) as mock_write:
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: True}
        )

        # Verify mask was written to device
        assert mock_write.call_count == 1
        written_attrs = mock_write.call_args[0][0]
        assert len(written_attrs) == 1
        assert (
            written_attrs[0].attrid == SonoffCluster.AttributeDefs.detach_relay_mask.id
        )

        # Verify local relay states updated via AttributeWrittenEvent
        relay_1_attr = local_cluster.AttributeDefs.relay_1_detached.id
        relay_2_attr = local_cluster.AttributeDefs.relay_2_detached.id
        relay_3_attr = local_cluster.AttributeDefs.relay_3_detached.id

        assert local_listener.attribute_updates[0] == (relay_1_attr, True)
        assert local_listener.attribute_updates[1] == (relay_2_attr, False)
        assert local_listener.attribute_updates[2] == (relay_3_attr, False)

        # Write relay_1_detached = False to test clearing a bit
        local_listener.attribute_updates.clear()
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: False}
        )

        written_attrs = mock_write.call_args[0][0]
        assert written_attrs[0].value.value == SonoffDetachedRelayMask(0)

        assert local_listener.attribute_updates[0] == (relay_1_attr, False)
        assert local_listener.attribute_updates[1] == (relay_2_attr, False)
        assert local_listener.attribute_updates[2] == (relay_3_attr, False)


async def test_sonoff_cluster_failed_write_does_not_propagate(
    zigpy_device_from_v2_quirk,
):
    """Test that a failed mask write does not update local relay states."""
    device = zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="ZBM5-1C-80/86",
        cluster_ids={
            1: {
                SonoffCluster.cluster_id: ClusterType.Server,
                SonoffInputConfigCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    # Mock a failed write
    write_response = [
        [
            foundation.WriteAttributesStatusRecord(
                status=foundation.Status.FAILURE,
                attrid=SonoffCluster.AttributeDefs.detach_relay_mask.id,
            )
        ]
    ]
    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=write_response),
    ):
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: True}
        )

    # Local relay states should not have been updated
    assert len(local_listener.attribute_updates) == 0


async def test_sonoff_cluster_overlapping_writes(zigpy_device_from_v2_quirk):
    """Test that relays switched at the same time all end up in the device's mask."""
    device = zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="ZBM5-3C-80/86",
        cluster_ids={1: {SonoffCluster.cluster_id: ClusterType.Server}, 2: {}, 3: {}},
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    sonoff_cluster.update_attribute(
        SonoffCluster.AttributeDefs.detach_relay_mask.id, SonoffDetachedRelayMask.Relay3
    )

    written_masks = []

    async def write_attributes_raw(attributes, **kwargs):
        written_masks.append(attributes[0].value.value)
        await asyncio.sleep(0)  # the response arrives later
        return [
            [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
        ]

    # Home Assistant runs an action on several entities concurrently
    with mock.patch.object(
        sonoff_cluster, "write_attributes_raw", side_effect=write_attributes_raw
    ):
        await asyncio.gather(
            local_cluster.write_attributes({"relay_1_detached": True}),
            local_cluster.write_attributes({"relay_2_detached": True}),
            local_cluster.write_attributes({"relay_3_detached": False}),
        )

    assert written_masks[-1] == (
        SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay2
    )
    assert local_cluster.get("relay_1_detached")
    assert local_cluster.get("relay_2_detached")
    assert not local_cluster.get("relay_3_detached")


async def test_sonoff_cluster_apply_custom_configuration(zigpy_device_from_v2_quirk):
    """Test apply_custom_configuration reads mask and populates local relay states."""
    device = zigpy_device_from_v2_quirk(
        manufacturer="SONOFF",
        model="ZBM5-1C-80/86",
        cluster_ids={
            1: {
                SonoffCluster.cluster_id: ClusterType.Server,
                SonoffInputConfigCluster.cluster_id: ClusterType.Server,
            }
        },
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    mask_attr = SonoffCluster.AttributeDefs.detach_relay_mask
    mask = SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay2

    # Mock raw ZCL read so the full read_attributes chain runs and fires events
    read_response = foundation.ReadAttributeRecord(
        attrid=mask_attr.id,
        status=foundation.Status.SUCCESS,
        value=foundation.TypeValue(type=mask_attr.zcl_type, value=mask),
    )
    with mock.patch.object(
        sonoff_cluster,
        "_read_attributes",
        mock.AsyncMock(return_value=[[read_response]]),
    ):
        await sonoff_cluster.apply_custom_configuration()

    # Verify local relay states were populated from the read
    relay_1_attr = local_cluster.AttributeDefs.relay_1_detached.id
    relay_2_attr = local_cluster.AttributeDefs.relay_2_detached.id
    relay_3_attr = local_cluster.AttributeDefs.relay_3_detached.id

    assert local_listener.attribute_updates[0] == (relay_1_attr, True)
    assert local_listener.attribute_updates[1] == (relay_2_attr, True)
    assert local_listener.attribute_updates[2] == (relay_3_attr, False)


@pytest.mark.parametrize("endpoint_id", [1, 2, 3, 4])
@pytest.mark.parametrize(
    ("value", "expected_command"),
    [
        (1, COMMAND_SINGLE),
        (2, COMMAND_DOUBLE),
        (3, COMMAND_HOLD),
        (4, COMMAND_TRIPLE),
    ],
)
async def test_snzb01m_button_events(
    zigpy_device_from_v2_quirk, endpoint_id, value, expected_command
):
    """Correct events are emitted for each endpoint and action."""

    device = zigpy_device_from_v2_quirk("SONOFF", "SNZB-01M", endpoint_ids=[1, 2, 3, 4])
    cluster = device.endpoints[endpoint_id].sonoff_button_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(
        SonoffButtonCluster.AttributeDefs.key_action_event.id, value
    )
    assert listener.zha_send_event.call_count == 1
    listener.zha_send_event.assert_called_with(expected_command, {})


async def test_snzb01m_invalid_attribute_update(zigpy_device_from_v2_quirk):
    """Invalid attribute values should not emit events."""

    device = zigpy_device_from_v2_quirk("SONOFF", "SNZB-01M", endpoint_ids=[1, 2, 3, 4])
    cluster = device.endpoints[1].sonoff_button_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(SonoffButtonCluster.AttributeDefs.key_action_event.id, 99)
    assert listener.zha_send_event.call_count == 0


async def test_snzb01m_non_button_attribute_update(zigpy_device_from_v2_quirk):
    """Non-button attributes must not generate button events."""

    device = zigpy_device_from_v2_quirk("SONOFF", "SNZB-01M", endpoint_ids=[1, 2, 3, 4])
    cluster = device.endpoints[1].sonoff_button_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(0x0001, 1)
    assert listener.zha_send_event.call_count == 0


@pytest.mark.parametrize("model", ["ZBM5-1C-80/86", "ZBM5-1C-120"])
async def test_zbm5_1c_registration(zigpy_device_from_v2_quirk, model):
    """Test the 1-gang ZBM5 quirk applies to both models."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids={
            1: {
                SonoffCluster.cluster_id: ClusterType.Server,
                OnOff.cluster_id: ClusterType.Server,
            }
        },
    )

    assert isinstance(device.endpoints[1].sonoff_cluster, SonoffCluster)
    assert isinstance(device.endpoints[1].sonoff_input_config, SonoffInputConfigCluster)
    assert OnOff.cluster_id in device.endpoints[1].out_clusters


def _snzb06p_fc11_cluster(zigpy_device_from_v2_quirk):
    """Return the quirked 0xFC11 cluster of an SNZB-06P."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "SNZB-06P",
        cluster_ids={
            1: {
                IasZone.cluster_id: ClusterType.Server,
                SonoffFC11Cluster.cluster_id: ClusterType.Server,
            }
        },
    )
    cluster = device.endpoints[1].sonoff_manufacturer
    assert isinstance(cluster, SonoffFC11Cluster)
    return cluster


# Report Attributes, server to client, no manufacturer code:
# last_illumination_state (0x2001, enum8) = Light
SNZB06P_ILLUMINATION_REPORT = bytes.fromhex("18010a01203001")


async def test_snzb06p_illumination_report_without_manufacturer_code(
    zigpy_device_from_v2_quirk,
):
    """The device reports 0x2001 without a manufacturer code, it must be cached."""
    cluster = _snzb06p_fc11_cluster(zigpy_device_from_v2_quirk)
    listener = ClusterListener(cluster)

    hdr, args = cluster.deserialize(SNZB06P_ILLUMINATION_REPORT)
    assert not hdr.frame_control.is_manufacturer_specific
    cluster.handle_message(hdr, args)

    attr_id = SonoffFC11Cluster.AttributeDefs.last_illumination_state.id
    assert listener.attribute_updates == [(attr_id, IlluminationStatus.Light)]
    assert cluster.get("last_illumination_state") == IlluminationStatus.Light


async def test_snzb06p_illumination_read_without_manufacturer_code(
    zigpy_device_from_v2_quirk,
):
    """0x2001 is read without a manufacturer code, and a report clears its unsupported mark."""
    cluster = _snzb06p_fc11_cluster(zigpy_device_from_v2_quirk)
    attr_id = SonoffFC11Cluster.AttributeDefs.last_illumination_state.id

    # Without presence, the device answers reads of 0x2001 with UNSUPPORTED_ATTRIBUTE
    read_mock = mock.AsyncMock(
        return_value=(
            [
                foundation.ReadAttributeRecord(
                    attr_id, foundation.Status.UNSUPPORTED_ATTRIBUTE
                )
            ],
        )
    )
    with mock.patch.object(cluster, "_read_attributes", read_mock):
        await cluster.read_attributes(["last_illumination_state"])

    assert read_mock.await_count == 1
    assert read_mock.await_args.kwargs["manufacturer"] is None
    assert cluster.is_attribute_unsupported("last_illumination_state")

    # The next report from the device stores the value and clears the mark
    hdr, args = cluster.deserialize(SNZB06P_ILLUMINATION_REPORT)
    cluster.handle_message(hdr, args)

    assert not cluster.is_attribute_unsupported("last_illumination_state")
    assert cluster.get("last_illumination_state") == IlluminationStatus.Light


def _snzb04pr2(zigpy_device_from_v2_quirk):
    """Return a quirked SNZB-04PR2."""
    return zigpy_device_from_v2_quirk(
        "SONOFF",
        "SNZB-04PR2",
        cluster_ids={1: {SonoffContactCluster.cluster_id: ClusterType.Server}},
    )


def test_snzb04pr2_tamper_entity(zigpy_device_from_v2_quirk):
    """The quirk adds a tamper binary sensor without a reporting config."""
    device = _snzb04pr2(zigpy_device_from_v2_quirk)
    assert isinstance(device.endpoints[1].sonoff_contact_cluster, SonoffContactCluster)

    entry = DEVICE_REGISTRY.match_entry(device)
    (tamper,) = entry.zha_device_factory.quirk_definition.entity_metadata
    assert tamper.attribute_name == SonoffContactCluster.AttributeDefs.tamper.name
    assert tamper.cluster_id == SonoffContactCluster.cluster_id
    assert tamper.endpoint_id == 1
    assert tamper.device_class == BinarySensorDeviceClass.TAMPER
    assert tamper.entity_type == EntityType.DIAGNOSTIC
    # The device answers Configure Reporting for 0x2000 with UNSUPPORTED_ATTRIBUTE
    assert tamper.reporting_config is None


@pytest.mark.parametrize(
    ("frame", "tamper"),
    [
        # Report Attributes, server to client, no manufacturer code:
        # tamper (0x2000, uint8) = 1 (switch released) or 0 (switch pressed)
        (bytes.fromhex("18010a00202001"), 1),
        (bytes.fromhex("18020a00202000"), 0),
    ],
    ids=["released", "pressed"],
)
async def test_snzb04pr2_tamper_report_without_manufacturer_code(
    zigpy_device_from_v2_quirk, frame, tamper
):
    """The device reports 0x2000 without a manufacturer code, it must be cached."""
    device = _snzb04pr2(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[1].sonoff_contact_cluster
    listener = ClusterListener(cluster)

    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=SonoffContactCluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(frame),
        )
    )

    attr = SonoffContactCluster.AttributeDefs.tamper
    assert listener.attribute_updates == [(attr.id, tamper)]
    assert cluster.get(attr.name) == tamper


async def test_snzb04pr2_tamper_read_without_manufacturer_code(
    zigpy_device_from_v2_quirk,
):
    """0x2000 is read without a manufacturer code."""
    cluster = _snzb04pr2(zigpy_device_from_v2_quirk).endpoints[1].sonoff_contact_cluster
    attr = SonoffContactCluster.AttributeDefs.tamper

    read_mock = mock.AsyncMock(
        return_value=(
            [
                foundation.ReadAttributeRecord(
                    attrid=attr.id,
                    status=foundation.Status.SUCCESS,
                    value=foundation.TypeValue(type=attr.zcl_type, value=t.uint8_t(1)),
                )
            ],
        )
    )
    with mock.patch.object(cluster, "_read_attributes", read_mock):
        await cluster.read_attributes([attr.name])

    assert read_mock.await_count == 1
    assert read_mock.await_args.kwargs["manufacturer"] is None
    assert cluster.get(attr.name) == 1
