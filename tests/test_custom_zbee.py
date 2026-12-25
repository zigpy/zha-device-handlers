"""Tests for steanlab ZBee e-paper ESL quirks."""

import pytest
from zigpy.zcl import ClusterType

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.custom.zbee import (
    RawBytes,
    ZBee154PanelCluster,
    ZBeePanelCluster,
)

zhaquirks.setup()


@pytest.mark.parametrize(
    ("model", "expected_cluster", "has_image_cmds"),
    [
        ("ZBee154", ZBee154PanelCluster, False),
        ("ZBee213", ZBeePanelCluster, True),
        ("ZBee350", ZBeePanelCluster, True),
        ("ZBee420", ZBeePanelCluster, True),
        ("ZBee437", ZBeePanelCluster, True),
    ],
)
async def test_zbee_panel_quirks(
    zigpy_device_from_v2_quirk,
    model: str,
    expected_cluster: type[ZBee154PanelCluster],
    has_image_cmds: bool,
) -> None:
    """Test cluster replacement and attribute updates for all ZBee models."""
    device = zigpy_device_from_v2_quirk(
        "steanlab",
        model,
        cluster_ids={1: {0xFC00: ClusterType.Server}},
    )

    cluster = device.endpoints[1].in_clusters[0xFC00]
    assert isinstance(cluster, expected_cluster)
    assert device.endpoints[1].zbee_panel is cluster
    assert bool(cluster.server_commands) is has_image_cmds

    listener = ClusterListener(cluster)
    temp_attr_id = expected_cluster.AttributeDefs.panel_temp_raw.id
    status_attr_id = expected_cluster.AttributeDefs.panel_status.id

    cluster.update_attribute(temp_attr_id, 0x1780)
    cluster.update_attribute(status_attr_id, 1)

    assert len(listener.attribute_updates) == 2
    assert listener.attribute_updates[0] == (temp_attr_id, 0x1780)
    assert listener.attribute_updates[1] == (status_attr_id, 1)


def test_raw_bytes_roundtrip() -> None:
    """Test RawBytes serialization and deserialization without length prefix."""
    raw = RawBytes(b"\x01\x02\x03\x04")
    assert raw.serialize() == b"\x01\x02\x03\x04"
    parsed, rest = RawBytes.deserialize(b"\x01\x02\x03\x04")
    assert parsed == b"\x01\x02\x03\x04"
    assert rest == b""
