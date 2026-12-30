"""Event entities shared by quirks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from zha.application.const import ZHA_EVENT
from zha.application.platforms import ZclPlatformEntity
from zha.application.platforms.event import BaseEvent
from zigpy.zcl.clusters.general import LevelControl

from zhaquirks.const import CLUSTER_ID, COMMAND, ENDPOINT_ID, PARAMS

if TYPE_CHECKING:
    from zha.zigbee.device import ZHAEvent

ATTR_LEVEL: Final = "level"
EVENT_TYPE_LEVEL: Final = "level"

MOVE_TO_LEVEL_COMMANDS: Final = frozenset(
    {
        LevelControl.ServerCommandDefs.move_to_level.name,
        LevelControl.ServerCommandDefs.move_to_level_with_on_off.name,
    }
)


class LevelEvent(BaseEvent, ZclPlatformEntity):
    """Event entity for controls that only send the absolute level they moved to.

    The control keeps the level itself, so its commands have neither a direction nor
    an amount of movement. The entity passes on the level as sent, from 0 to 255.
    """

    _attr_event_types = [EVENT_TYPE_LEVEL]

    def on_add(self) -> None:
        """Listen to the `zha_event`s of the device."""
        super().on_add()
        self._on_remove_callbacks.append(
            self.device.on_event(ZHA_EVENT, self._handle_zha_event)
        )

    def _handle_zha_event(self, event: ZHAEvent) -> None:
        """Fire an event for a level sent on this entity's cluster."""
        if (
            event.data.get(ENDPOINT_ID) != self.endpoint.id
            or event.data.get(CLUSTER_ID) != self.cluster.cluster_id
            or event.data.get(COMMAND) not in MOVE_TO_LEVEL_COMMANDS
        ):
            return

        level = int(event.data[PARAMS]["level"])
        self._trigger_event(EVENT_TYPE_LEVEL, {ATTR_LEVEL: level})
