"""Tests for quirks v2 device commands."""

from typing import Any
from unittest import mock

import probatio as vol
import pytest
from zha.quirks import DeviceRegistry
from zigpy.zcl import ClusterType

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
from zhaquirks.builder import LegacyZCLCommand, QuirkBuilder

LEGACY_ZCL_COMMAND = LegacyZCLCommand(
    endpoint_id=1,
    cluster_id=0xFC00,
    cluster_type=ClusterType.Server,
    command_type=ClusterType.Server,
    command_id=0x01,
)


async def test_device_command() -> None:
    """Test running a device command with validated params."""
    handler = mock.AsyncMock(return_value="result")

    registry = DeviceRegistry()
    (
        QuirkBuilder("CentraLite", "3405-L")
        .device_command(
            name="set_value",
            handler=handler,
            schema=vol.Schema({vol.Required("value"): vol.Coerce(int)}),
            legacy_zcl_command=LEGACY_ZCL_COMMAND,
        )
        .add_to_registry(registry)
    )

    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "centralite-3405-l-0x10025310.json", registry
        )

        assert (
            device.device_commands["set_value"].legacy_zcl_command == LEGACY_ZCL_COMMAND
        )

        result = await device.async_issue_device_command("set_value", {"value": "5"})
        assert result == "result"
        assert handler.mock_calls == [mock.call(device, value=5)]

        with pytest.raises(vol.Invalid):
            await device.async_issue_device_command("set_value", {"other": 5})

        assert len(handler.mock_calls) == 1


async def test_device_command_without_params() -> None:
    """Test running a device command that takes no params."""

    async def handler(device: Any) -> None:
        """Handle the command."""

    registry = DeviceRegistry()
    (
        QuirkBuilder("CentraLite", "3405-L")
        .device_command(name="reset", handler=handler, schema=vol.Schema({}))
        .add_to_registry(registry)
    )

    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "centralite-3405-l-0x10025310.json", registry
        )

        assert await device.async_issue_device_command("reset", {}) is None


def test_device_command_duplicate_name() -> None:
    """Test that device command names must be unique."""
    handler = mock.AsyncMock()

    with pytest.raises(ValueError, match="Duplicate device command names"):
        (
            QuirkBuilder("CentraLite", "3405-L")
            .device_command(name="reset", handler=handler, schema=vol.Schema({}))
            .device_command(name="reset", handler=handler, schema=vol.Schema({}))
            .add_to_registry(DeviceRegistry())
        )


def test_device_command_duplicate_legacy_zcl_command() -> None:
    """Test that the legacy ZCL commands of device commands must be unique."""
    handler = mock.AsyncMock()

    with pytest.raises(ValueError, match="Duplicate legacy ZCL commands"):
        (
            QuirkBuilder("CentraLite", "3405-L")
            .device_command(
                name="reset",
                handler=handler,
                schema=vol.Schema({}),
                legacy_zcl_command=LEGACY_ZCL_COMMAND,
            )
            .device_command(
                name="restart",
                handler=handler,
                schema=vol.Schema({}),
                legacy_zcl_command=LEGACY_ZCL_COMMAND,
            )
            .add_to_registry(DeviceRegistry())
        )
