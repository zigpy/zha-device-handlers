"""Tests for the NodOn roller shutter quirk."""

from unittest import mock

import pytest
from zha.application import Platform
from zha.exceptions import ZHAException
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import WindowCovering

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway

MODE_NAME = WindowCovering.AttributeDefs.window_covering_mode.name


async def test_nodon_sin_4_rs_20_start_calibration():
    """Test that the calibration button only sets the calibration bit."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "nodon-sin-4-rs-20-0x00030104.json", DEVICE_REGISTRY
        )
        window_covering = device.device.endpoints[1].window_covering
        mode = (
            WindowCovering.WindowCoveringMode.Motor_direction_reversed
            | WindowCovering.WindowCoveringMode.LEDs_display_feedback
        )

        button = device.get_platform_entity(
            Platform.BUTTON, unique_id=f"{device.ieee}-1-start_calibration"
        )
        with (
            mock.patch.object(
                window_covering,
                "read_attributes",
                return_value=({MODE_NAME: mode}, {}),
            ) as read_attributes,
            mock.patch.object(
                window_covering,
                "write_attributes",
                return_value=[
                    [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
                ],
            ) as write_attributes,
        ):
            await button.async_press()

        assert read_attributes.call_args.args[0] == [MODE_NAME]
        assert write_attributes.call_args.args[0] == {
            MODE_NAME: mode | WindowCovering.WindowCoveringMode.Run_in_calibration_mode
        }


async def test_nodon_sin_4_rs_20_start_calibration_read_failure():
    """Test that the calibration button doesn't write when the mode read fails."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "nodon-sin-4-rs-20-0x00030104.json", DEVICE_REGISTRY
        )
        window_covering = device.device.endpoints[1].window_covering

        button = device.get_platform_entity(
            Platform.BUTTON, unique_id=f"{device.ieee}-1-start_calibration"
        )
        with (
            mock.patch.object(
                window_covering,
                "read_attributes",
                return_value=({}, {MODE_NAME: foundation.Status.UNSUPPORTED_ATTRIBUTE}),
            ),
            mock.patch.object(window_covering, "write_attributes") as write_attributes,
            pytest.raises(ZHAException),
        ):
            await button.async_press()

        write_attributes.assert_not_called()
