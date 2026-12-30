"""Validation tests for the NEO water valve quirk (V2)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from zha.quirks import DEVICE_REGISTRY
import zigpy.types as t
from zigpy.zcl import foundation

import zhaquirks
from zhaquirks.neo.neo_water_valve import (
    ATTR_BTN_FUNC,
    ATTR_NOTIF_MASK,
    ATTR_OTA_LED,
    NEO_MANUFACTURER_CODE,
    NEO_PRIVATE_CLUSTER_ID,
    VIRT_ANTI_FREEZE,
    VIRT_CHILD_LOCK,
    VIRT_CONFIGURE_BUTTON,
    VIRT_CONTROL_BUTTON,
    NeoOtaLedMode,
    NeoPrivateCluster,
    NeoValveState,
    _motor_status,
)


def _make_cluster():
    """Create a NeoPrivateCluster instance with a mock endpoint."""
    endpoint = MagicMock()
    endpoint.in_clusters = {NEO_PRIVATE_CLUSTER_ID: MagicMock()}
    cluster = NeoPrivateCluster(endpoint)
    endpoint.in_clusters[NEO_PRIVATE_CLUSTER_ID] = cluster
    return cluster


def test_v2_quirk_registers():
    """Both models must be registered in the quirk registry."""
    zhaquirks.setup()

    keys = {str(k) for k in DEVICE_REGISTRY._registry}
    assert any("NAS-WV10B6" in k for k in keys)
    assert any("NAS-WV11B6" in k for k in keys)


def test_virtual_attributes_defined():
    """All four bitmask-backed virtual booleans are defined."""
    for name in (
        "child_lock",
        "configure_button_enabled",
        "control_button_enabled",
        "anti_freeze_enabled",
    ):
        assert hasattr(NeoPrivateCluster.AttributeDefs, name)


def test_update_attribute_mirrors_button_bits():
    """button_function bits are mirrored onto virtual booleans."""
    cluster = _make_cluster()
    for virt in (VIRT_CHILD_LOCK, VIRT_CONFIGURE_BUTTON, VIRT_CONTROL_BUTTON):
        cluster._attr_cache[virt] = t.Bool(False)

    cluster._update_attribute(ATTR_BTN_FUNC, t.uint8_t(0x81))

    assert bool(cluster.get(VIRT_CHILD_LOCK)) is True
    assert bool(cluster.get(VIRT_CONFIGURE_BUTTON)) is True
    assert bool(cluster.get(VIRT_CONTROL_BUTTON)) is False


@pytest.mark.asyncio
async def test_write_child_lock_preserves_other_bits(monkeypatch):
    """Writing child_lock must read-modify-write 0x0200, keeping other bits."""
    cluster = _make_cluster()
    cluster.read_attributes = AsyncMock(
        return_value=({ATTR_BTN_FUNC: t.uint8_t(0x01)}, {})
    )
    super_write = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "zigpy.zcl.Cluster.write_attributes",
        super_write,
    )

    await cluster.write_attributes({VIRT_CHILD_LOCK: True})

    written_attrs = super_write.call_args.args[0]
    assert ATTR_BTN_FUNC in written_attrs
    assert int(written_attrs[ATTR_BTN_FUNC]) == 0x81


@pytest.mark.asyncio
async def test_write_anti_freeze_routes_to_notif_mask(monkeypatch):
    """Writing anti-freeze must target 0x0121 bit 15."""
    cluster = _make_cluster()
    cluster.read_attributes = AsyncMock(
        return_value=({ATTR_NOTIF_MASK: t.uint16_t(0x0000)}, {})
    )
    super_write = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "zigpy.zcl.Cluster.write_attributes",
        super_write,
    )

    await cluster.write_attributes({VIRT_ANTI_FREEZE: True})

    written_attrs = super_write.call_args.args[0]
    assert ATTR_NOTIF_MASK in written_attrs
    assert int(written_attrs[ATTR_NOTIF_MASK]) == 0x8000


def test_update_attribute_mirrors_notification_mask():
    """notif_mask bit 15 is mirrored onto the anti-freeze virtual boolean."""
    cluster = _make_cluster()
    cluster._attr_cache[VIRT_ANTI_FREEZE] = t.Bool(False)

    cluster._update_attribute(ATTR_NOTIF_MASK, t.uint16_t(0x8001))
    assert bool(cluster.get(VIRT_ANTI_FREEZE)) is True

    cluster._update_attribute(ATTR_NOTIF_MASK, t.uint16_t(0x0001))
    assert bool(cluster.get(VIRT_ANTI_FREEZE)) is False


@pytest.mark.asyncio
async def test_write_real_attribute_and_clear_child_lock(monkeypatch):
    """Real attributes pass through while virtual bits clear without side effects."""
    cluster = _make_cluster()
    cluster.read_attributes = AsyncMock(
        return_value=({ATTR_BTN_FUNC: t.uint8_t(0x81)}, {})
    )
    super_write = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "zigpy.zcl.Cluster.write_attributes",
        super_write,
    )

    await cluster.write_attributes(
        {
            ATTR_OTA_LED: NeoOtaLedMode.Blink,
            VIRT_CHILD_LOCK: False,
        }
    )

    assert super_write.await_count == 2
    real_attrs = super_write.await_args_list[0].args[0]
    bitmask_attrs = super_write.await_args_list[1].args[0]
    assert real_attrs == {ATTR_OTA_LED: NeoOtaLedMode.Blink}
    assert int(bitmask_attrs[ATTR_BTN_FUNC]) == 0x01
    assert (
        super_write.await_args_list[1].kwargs["manufacturer"] == NEO_MANUFACTURER_CODE
    )


@pytest.mark.asyncio
async def test_write_bitmask_failure_returns_status_record(monkeypatch, caplog):
    """A failed read-modify-write returns a FAILURE status record."""
    cluster = _make_cluster()
    cluster.read_attributes = AsyncMock(side_effect=RuntimeError("read failed"))
    super_write = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "zigpy.zcl.Cluster.write_attributes",
        super_write,
    )

    with caplog.at_level("WARNING"):
        results = await cluster.write_attributes({VIRT_CHILD_LOCK: True})

    assert len(results) == 1
    assert results[0].status == foundation.Status.FAILURE
    assert "Failed 0x200 bitmask write" in caplog.text
    super_write.assert_not_awaited()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (NeoValveState.MotorOpen, 1),
        (NeoValveState.MotorClose, 2),
        (NeoValveState(0x0000), 0),
    ],
)
def test_motor_status_mapping(value, expected):
    """Motor bitmask is mapped to HA's idle/opening/closing enum."""
    assert _motor_status(value) == expected
