"""Tests for Sonoff ZBM5 switch modules."""

from typing import Any
from unittest import mock

import pytest
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import OnOff
from zigpy.zcl.foundation import ZCLAttributeDef

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.sonoff.zbm5 import (
    ZBM5_KEY_ACTION_MIN_FW_VERSION,
    SonoffCluster,
    SonoffDetachedRelayMask,
    SonoffFastClickCluster,
    SonoffFastClickMask,
    SonoffInputConfigCluster,
    SonoffKeyAction,
    SonoffWorkMode,
)

zhaquirks.setup()

# firmware that reports the key action and fast click attributes (v1.0.9 and newer)
ZBM5_NEW_FW_VERSION = ZBM5_KEY_ACTION_MIN_FW_VERSION

# v1.1.0 firmware reports the Sonoff cluster on the channel endpoints too; older
# firmware only reports it on endpoint 1.
ZBM5_V1_1_0_FW_VERSION = 0x00001100


def _cluster_ids(
    channels: int, *, sonoff_on_every_endpoint: bool = False
) -> dict[int, dict[int, ClusterType]]:
    """Return the cluster map of a ZBM5 with the given number of channels."""
    cluster_ids = {
        endpoint_id: {OnOff.cluster_id: ClusterType.Server}
        for endpoint_id in range(1, channels + 1)
    }
    cluster_ids[1][SonoffCluster.cluster_id] = ClusterType.Server

    if sonoff_on_every_endpoint:
        for endpoint_id in range(2, channels + 1):
            cluster_ids[endpoint_id][SonoffCluster.cluster_id] = ClusterType.Server

    return cluster_ids


def _successful_write() -> list:
    """Return a successful ZCL write response."""
    return [[foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]]


def _read_record(
    attribute: ZCLAttributeDef, value: Any
) -> foundation.ReadAttributeRecord:
    """Return a successful ZCL read record for the given attribute."""
    return foundation.ReadAttributeRecord(
        attrid=attribute.id,
        status=foundation.Status.SUCCESS,
        value=foundation.TypeValue(type=attribute.zcl_type, value=value),
    )


@pytest.mark.parametrize(
    ("mask", "expected_states"),
    [
        (SonoffDetachedRelayMask.Relay1, (True, False, False)),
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
async def test_zbm5_relay_mask_propagation(
    zigpy_device_from_v2_quirk, mask, expected_states
) -> None:
    """Detach relay mask updates propagate to the per-relay local attributes.

    The older 3-gang signature only has the Sonoff cluster on endpoint 1, and the
    quirk must not add it to the other channels.
    """
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBM5-3C-80/86", cluster_ids=_cluster_ids(3)
    )
    assert isinstance(device.endpoints[1].sonoff_cluster, SonoffCluster)
    assert SonoffCluster.cluster_id not in device.endpoints[2].in_clusters
    assert SonoffCluster.cluster_id not in device.endpoints[3].in_clusters

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    sonoff_listener = ClusterListener(sonoff_cluster)
    local_listener = ClusterListener(local_cluster)

    detach_mask_attr = SonoffCluster.AttributeDefs.detach_relay_mask.id
    relay_1_attr = SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id
    relay_2_attr = SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id
    relay_3_attr = SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id

    sonoff_cluster.update_attribute(detach_mask_attr, mask)

    assert len(sonoff_listener.attribute_updates) == 1
    assert sonoff_listener.attribute_updates[0][0] == detach_mask_attr
    assert local_listener.attribute_updates == [
        (relay_1_attr, expected_states[0]),
        (relay_2_attr, expected_states[1]),
        (relay_3_attr, expected_states[2]),
    ]


@pytest.mark.parametrize(
    ("mask", "expected_states"),
    [
        (SonoffFastClickMask.Relay1, (True, False, False)),
        (
            SonoffFastClickMask.Relay2 | SonoffFastClickMask.Relay3,
            (False, True, True),
        ),
        (SonoffFastClickMask(0), (False, False, False)),
    ],
    ids=["relay1", "relay2+3", "none"],
)
async def test_zbm5_fast_click_mask_propagation(
    zigpy_device_from_v2_quirk, mask, expected_states
) -> None:
    """Fast click mask updates propagate to the per-relay local attributes."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-3C-80/86",
        cluster_ids=_cluster_ids(3, sonoff_on_every_endpoint=True),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )
    sonoff_cluster = device.endpoints[1].sonoff_cluster
    assert isinstance(sonoff_cluster, SonoffFastClickCluster)
    local_listener = ClusterListener(device.endpoints[1].sonoff_input_config)

    sonoff_cluster.update_attribute(
        SonoffFastClickCluster.AttributeDefs.fast_click_mask.id, mask
    )

    assert local_listener.attribute_updates == [
        (
            SonoffInputConfigCluster.AttributeDefs.relay_1_fast_click.id,
            expected_states[0],
        ),
        (
            SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.id,
            expected_states[1],
        ),
        (
            SonoffInputConfigCluster.AttributeDefs.relay_3_fast_click.id,
            expected_states[2],
        ),
    ]


async def test_zbm5_channel_mask_report_leaves_local_states(
    zigpy_device_from_v2_quirk,
) -> None:
    """A mask on a channel endpoint doesn't update the local states of endpoint 1."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-2C-80/86",
        cluster_ids=_cluster_ids(2, sonoff_on_every_endpoint=True),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )
    local_listener = ClusterListener(device.endpoints[1].sonoff_input_config)

    device.endpoints[2].sonoff_cluster.update_attribute(
        SonoffCluster.AttributeDefs.detach_relay_mask.id,
        SonoffDetachedRelayMask.Relay2,
    )

    assert local_listener.attribute_updates == []


async def test_zbm5_write_detach_switch_translates_to_mask(
    zigpy_device_from_v2_quirk,
) -> None:
    """Writing a per-relay detach switch translates into a mask write."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBM5-3C-80/86", cluster_ids=_cluster_ids(3)
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    detach_mask_attr = SonoffCluster.AttributeDefs.detach_relay_mask.id
    relay_1_attr = SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id
    relay_2_attr = SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id
    relay_3_attr = SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id

    # Mock at the low level so real write_attributes runs and emits events
    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=_successful_write()),
    ) as mock_write:
        # no mask has been cached yet, but turning the switch off still has to reach
        # the device, which may well have the relay detached
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: False}
        )

        written_attrs = mock_write.call_args[0][0]
        assert len(written_attrs) == 1
        assert written_attrs[0].attrid == detach_mask_attr
        assert written_attrs[0].value.value == SonoffDetachedRelayMask(0)
        assert local_listener.attribute_updates == [
            (relay_1_attr, False),
            (relay_2_attr, False),
            (relay_3_attr, False),
        ]

        local_listener.attribute_updates.clear()
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: True}
        )
        assert (
            mock_write.call_args[0][0][0].value.value == SonoffDetachedRelayMask.Relay1
        )
        assert local_listener.attribute_updates == [
            (relay_1_attr, True),
            (relay_2_attr, False),
            (relay_3_attr, False),
        ]

        # writing a state that matches the cache still sends the mask
        local_listener.attribute_updates.clear()
        mock_write.reset_mock()
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: True}
        )
        assert mock_write.call_count == 1
        assert (
            mock_write.call_args[0][0][0].value.value == SonoffDetachedRelayMask.Relay1
        )


async def test_zbm5_write_fast_click_switch_translates_to_mask(
    zigpy_device_from_v2_quirk,
) -> None:
    """Writing a per-relay fast click switch translates into its own mask write."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-3C-80/86",
        cluster_ids=_cluster_ids(3, sonoff_on_every_endpoint=True),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=_successful_write()),
    ) as mock_write:
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.name: True}
        )

    written_attrs = mock_write.call_args[0][0]
    # the fast click switch only writes the fast click mask
    assert len(written_attrs) == 1
    assert (
        written_attrs[0].attrid
        == SonoffFastClickCluster.AttributeDefs.fast_click_mask.id
    )
    assert written_attrs[0].value.value == SonoffFastClickMask.Relay2

    assert local_listener.attribute_updates == [
        (SonoffInputConfigCluster.AttributeDefs.relay_1_fast_click.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_fast_click.id, False),
    ]


@pytest.mark.parametrize("firmware_version", [None, ZBM5_NEW_FW_VERSION])
async def test_zbm5_failed_write_does_not_propagate(
    zigpy_device_from_v2_quirk, firmware_version
) -> None:
    """A failed mask write does not update the local relay states."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-1C-80/86",
        cluster_ids=_cluster_ids(1),
        firmware_version=firmware_version,
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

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

    assert local_listener.attribute_updates == []


async def test_zbm5_detach_configuration_reads_detach_mask(
    zigpy_device_from_v2_quirk,
) -> None:
    """The older firmware tier only reads the detach mask during configuration."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBM5-3C-80/86", cluster_ids=_cluster_ids(3)
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    assert type(sonoff_cluster) is SonoffCluster
    local_listener = ClusterListener(device.endpoints[1].sonoff_input_config)

    detach_mask = SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay3

    with mock.patch.object(
        sonoff_cluster,
        "_read_attributes",
        mock.AsyncMock(
            return_value=[
                [
                    _read_record(
                        SonoffCluster.AttributeDefs.detach_relay_mask, detach_mask
                    )
                ]
            ]
        ),
    ) as mock_read:
        await sonoff_cluster.apply_custom_configuration()

    assert mock_read.call_count == 1

    # the fast click mask doesn't exist on this firmware, so it isn't read
    assert set(mock_read.call_args[0][0]) == {
        SonoffCluster.AttributeDefs.detach_relay_mask.id
    }

    assert local_listener.attribute_updates == [
        (SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id, True),
    ]


async def test_zbm5_apply_custom_configuration_reads_masks(
    zigpy_device_from_v2_quirk,
) -> None:
    """Applying the custom configuration reads both masks on endpoint 1."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-3C-80/86",
        cluster_ids=_cluster_ids(3, sonoff_on_every_endpoint=True),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    detach_mask = SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay2
    fast_click_mask = SonoffFastClickMask.Relay3

    # Mock raw ZCL read so the full read_attributes chain runs and fires events
    with mock.patch.object(
        sonoff_cluster,
        "_read_attributes",
        mock.AsyncMock(
            return_value=[
                [
                    _read_record(
                        SonoffCluster.AttributeDefs.detach_relay_mask, detach_mask
                    ),
                    _read_record(
                        SonoffFastClickCluster.AttributeDefs.fast_click_mask,
                        fast_click_mask,
                    ),
                ]
            ]
        ),
    ) as mock_read:
        await sonoff_cluster.apply_custom_configuration()

    assert mock_read.call_count == 1

    # both masks were read in a single request
    requested_ids = set(mock_read.call_args[0][0])
    assert requested_ids == {
        SonoffCluster.AttributeDefs.detach_relay_mask.id,
        SonoffFastClickCluster.AttributeDefs.fast_click_mask.id,
    }

    # the local relay states are populated from the read masks
    assert local_listener.attribute_updates == [
        (SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_1_fast_click.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_fast_click.id, True),
    ]


async def test_zbm5_channel_does_not_read_masks(
    zigpy_device_from_v2_quirk,
) -> None:
    """Only the cluster of endpoint 1 reads the masks during configuration."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-2C-80/86",
        cluster_ids=_cluster_ids(2, sonoff_on_every_endpoint=True),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )
    channel_cluster = device.endpoints[2].sonoff_cluster
    assert isinstance(channel_cluster, SonoffFastClickCluster)

    with mock.patch.object(
        channel_cluster, "_read_attributes", mock.AsyncMock(return_value=[[]])
    ) as mock_read:
        await channel_cluster.apply_custom_configuration()

    assert mock_read.call_count == 0


# Report_Attributes frames captured from a ZBM5-2C-80/86 on v1.1.0 with a detached
# relay; key_action (0x0028) is reported as a plain uint8 (0x20), not as an enum8.
ZBM5_DOUBLE_CLICK_REPORT = bytes.fromhex("082b0a28002002")
ZBM5_LONG_PRESS_REPORT = bytes.fromhex("083a0a28002003")


@pytest.mark.parametrize("endpoint_id", [1, 2])
@pytest.mark.parametrize(
    ("frame", "action"),
    [
        (ZBM5_DOUBLE_CLICK_REPORT, SonoffKeyAction.Double_click),
        (ZBM5_LONG_PRESS_REPORT, SonoffKeyAction.Long_press),
    ],
    ids=["double_click", "long_press"],
)
async def test_zbm5_key_action_report(
    zigpy_device_from_v2_quirk, endpoint_id, frame, action
) -> None:
    """Captured key action reports are cached as values and emit the named event."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-2C-80/86",
        cluster_ids=_cluster_ids(2, sonoff_on_every_endpoint=True),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )

    cluster = device.endpoints[endpoint_id].sonoff_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    hdr, args = cluster.deserialize(frame)
    assert hdr.command_id == foundation.GeneralCommand.Report_Attributes
    cluster.handle_message(hdr, args)

    listener.zha_send_event.assert_called_once_with(action.name, {})

    # the cached value is the enum itself, not its name
    assert cluster.get(SonoffCluster.AttributeDefs.key_action.id) is action


async def test_zbm5_unknown_key_action_value(
    zigpy_device_from_v2_quirk,
) -> None:
    """An unknown key action value is cached as is and doesn't emit an event."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-1C-80/86",
        cluster_ids=_cluster_ids(1),
        firmware_version=ZBM5_NEW_FW_VERSION,
    )

    cluster = device.endpoints[1].sonoff_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(SonoffCluster.AttributeDefs.key_action.id, 0x09)

    assert listener.zha_send_event.call_count == 0
    assert cluster.get(SonoffCluster.AttributeDefs.key_action.id) == 0x09


async def test_zbm5_non_key_action_does_not_emit_event(
    zigpy_device_from_v2_quirk,
) -> None:
    """Updates of other attributes do not emit key action events."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-1C-80/86",
        cluster_ids=_cluster_ids(1),
        firmware_version=ZBM5_NEW_FW_VERSION,
    )

    cluster = device.endpoints[1].sonoff_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(
        SonoffCluster.AttributeDefs.work_mode.id, SonoffWorkMode.Router
    )

    assert listener.zha_send_event.call_count == 0
