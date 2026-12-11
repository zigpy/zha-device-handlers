"""Tests for the Heatzy Micro Duo quirk's custom behavior."""

from unittest import mock

import pytest
from zha.exceptions import ZHAException
from zigpy.zcl.clusters.general import DeviceTemperature
from zigpy.zcl.foundation import Status

from zhaquirks.heatzy.micro_duo import (
    BleOtaState,
    BleOtaSwitch,
    WholeDegreeDeviceTemperature,
)


def test_device_temperature_uses_whole_degrees() -> None:
    """The firmware's whole-degree values must not be divided by 100."""
    sensor = object.__new__(WholeDegreeDeviceTemperature)
    sensor._cluster = mock.Mock()
    sensor._cluster.attributes_by_name = {"current_temperature": object()}
    sensor._cluster.get.return_value = 49
    sensor._attr_def = DeviceTemperature.AttributeDefs.current_temperature

    assert sensor.native_value == 49


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        (BleOtaState.Disabled, False),
        (BleOtaState.Advertising, True),
        (BleOtaState.Connected, True),
        (BleOtaState.Receiving, True),
        (BleOtaState.Verifying, True),
    ],
)
def test_ble_ota_switch_follows_device_state(
    reported: BleOtaState, expected: bool
) -> None:
    """All active OTA states keep the switch on, including while receiving."""
    switch = object.__new__(BleOtaSwitch)
    switch._cluster = mock.Mock()
    switch._cluster.get.return_value = reported

    assert switch.is_on is expected


@pytest.mark.parametrize(
    ("requested", "command_id", "reported"),
    [(True, 0x00, BleOtaState.Advertising), (False, 0x01, BleOtaState.Disabled)],
)
async def test_ble_ota_switch_reads_confirmed_state(
    requested: bool, command_id: int, reported: BleOtaState
) -> None:
    """Control uses device commands and checks the state read back."""
    switch = object.__new__(BleOtaSwitch)
    switch._cluster = mock.Mock()
    switch._cluster.command = mock.AsyncMock(return_value=[command_id, Status.SUCCESS])
    switch._cluster.read_attributes = mock.AsyncMock(
        return_value=({"state": reported}, {})
    )
    switch.maybe_emit_state_changed_event = mock.Mock()

    await switch.async_turn_on_off(requested)

    switch._cluster.command.assert_awaited_once_with(command_id)
    switch._cluster.read_attributes.assert_awaited_once_with(["state"])
    switch.maybe_emit_state_changed_event.assert_called_once_with()


@pytest.mark.parametrize(
    ("response", "read_result"),
    [
        ([0, Status.FAILURE], ({"state": BleOtaState.Advertising}, {})),
        ([0, Status.SUCCESS], ({}, {"state": Status.FAILURE})),
        ([0, Status.SUCCESS], ({"state": BleOtaState.Disabled}, {})),
    ],
)
async def test_ble_ota_switch_does_not_claim_unconfirmed_success(
    response: list, read_result: tuple
) -> None:
    """A rejected command, failed read or unchanged state is not success."""
    switch = object.__new__(BleOtaSwitch)
    switch._cluster = mock.Mock()
    switch._cluster.command = mock.AsyncMock(return_value=response)
    switch._cluster.read_attributes = mock.AsyncMock(return_value=read_result)
    switch.maybe_emit_state_changed_event = mock.Mock()

    with pytest.raises(ZHAException):
        await switch.async_turn_on_off(True)

    switch.maybe_emit_state_changed_event.assert_not_called()
