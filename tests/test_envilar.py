"""Tests for ENVILAR devices."""

from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks

zhaquirks.setup()


async def test_555853_child_devices() -> None:
    """Test the ENVILAR 555853 is split into its two real outputs."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "envilar-555853-0x00000037.json", DEVICE_REGISTRY
        )

        assert set(device.child_devices) == {"1", "2"}

        lights = sorted(
            (
                entity
                for entity in device.platform_entities.values()
                if entity.PLATFORM is Platform.LIGHT
            ),
            key=lambda entity: entity.endpoint.id,
        )
        assert [entity.state.child_device_id for entity in lights] == ["1", "2"]
        assert all(entity.primary for entity in lights)
