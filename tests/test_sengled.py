"""Tests for Sengled quirks."""

from collections.abc import Mapping
from typing import Any

import pytest
from zha.application.const import ZHA_EVENT
from zha.quirks import DeviceRegistry
import zigpy.types as t

from tests.common import ButtonEventRecorder
from zhaquirks import _legacy_quirk_to_registry_entry
from zhaquirks.builder import ButtonEventType
from zhaquirks.const import (
    DIM_DOWN,
    DIM_UP,
    DOUBLE_PRESS,
    LONG_PRESS,
    SHORT_PRESS,
    TURN_OFF,
    TURN_ON,
)
from zhaquirks.sengled.e1e_g7f import (
    SengledE1EG7F,
    SengledE1EG7FManufacturerSpecificCluster,
)


def _trigger_matches(expected: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    """Match `zha_event` data like a ZHA device trigger in Home Assistant.

    Every key of the trigger data has to be present with an equal value, also
    inside nested mappings such as `params`; the event may carry more keys.
    """
    return all(
        key in data
        and (
            isinstance(data[key], Mapping) and _trigger_matches(value, data[key])
            if isinstance(value, Mapping)
            else data[key] == value
        )
        for key, value in expected.items()
    )


async def _press(
    zigpy_device_from_quirk, action: int, repeat: int
) -> tuple[list[dict[str, Any]], list]:
    """Receive one button command; return the `zha_event` data and button events.

    The switch sends manufacturer-specific command 0x00 on its 0xFC10 client
    cluster: param1 is the button action, param3 is 1 for a press and 2 for each
    repeat while a dim button is held.
    """
    registry = DeviceRegistry()
    registry.register(_legacy_quirk_to_registry_entry(SengledE1EG7F))
    device = registry.resolve(zigpy_device_from_quirk(SengledE1EG7F, apply_quirk=False))
    assert isinstance(device, SengledE1EG7F)
    recorder = await ButtonEventRecorder.create(device)
    zha_events: list[dict[str, Any]] = []
    recorder.zha_device.on_event(ZHA_EVENT, lambda event: zha_events.append(event.data))

    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=SengledE1EG7FManufacturerSpecificCluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(
                bytes([0x15, 0x60, 0x11, 0x01, 0x00, action, 0x00, repeat, 0x00])
            ),
        )
    )
    return zha_events, recorder.pop()


@pytest.mark.parametrize(
    ("action", "repeat", "trigger"),
    [
        (1, 1, (SHORT_PRESS, TURN_ON)),
        (2, 1, (SHORT_PRESS, DIM_UP)),
        (2, 2, (SHORT_PRESS, DIM_UP)),
        (3, 1, (SHORT_PRESS, DIM_DOWN)),
        (3, 2, (SHORT_PRESS, DIM_DOWN)),
        (4, 1, (SHORT_PRESS, TURN_OFF)),
        (5, 1, (DOUBLE_PRESS, TURN_ON)),
        (6, 1, (LONG_PRESS, TURN_ON)),
        (7, 1, (DOUBLE_PRESS, TURN_OFF)),
        (8, 1, (LONG_PRESS, TURN_OFF)),
    ],
)
async def test_e1e_g7f_device_triggers(
    zigpy_device_from_quirk, action, repeat, trigger
):
    """Each button command fires exactly its own device trigger."""
    zha_events, _ = await _press(zigpy_device_from_quirk, action, repeat)

    assert len(zha_events) == 1
    matching = [
        key
        for key, data in SengledE1EG7F.device_automation_triggers.items()
        if _trigger_matches(data, zha_events[0])
    ]
    assert matching == [trigger]


@pytest.mark.parametrize(
    ("action", "repeat", "button_event"),
    [
        (2, 1, ("button_dim_up", ButtonEventType.PRESS_START)),
        (2, 2, ("button_dim_up", ButtonEventType.LONG_PRESS_START)),
        (3, 1, ("button_dim_down", ButtonEventType.PRESS_START)),
        (3, 2, ("button_dim_down", ButtonEventType.LONG_PRESS_START)),
    ],
)
async def test_e1e_g7f_dim_button_events(
    zigpy_device_from_quirk, action, repeat, button_event
):
    """The dim buttons' event entities tell a press from a hold."""
    _, button_events = await _press(zigpy_device_from_quirk, action, repeat)

    assert button_events == [button_event]
