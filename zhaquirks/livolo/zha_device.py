"""ZHA device class used by the Livolo quirks.

ZHA only calls the cluster's ``apply_custom_configuration`` when a device is
added or reconfigured, so after a Home Assistant restart the state poll would
never start: the entities would keep the last cached value (or stay
``unavailable``) until the device happened to send a frame.  Starting the poll
from ``async_initialize`` fixes that, because ZHA initializes every device on
startup.
"""

from __future__ import annotations

import logging

from zhaquirks.builder.device import QuirkV2Device

from . import CLUSTER_POWER_CONFIGURATION
from .cluster import LivoloPowerConfiguration

_LOGGER = logging.getLogger(__name__)


class LivoloZhaDevice(QuirkV2Device):
    """ZHA device that starts the Livolo state poll on initialization."""

    async def async_initialize(self, from_cache: bool = False) -> None:
        """Initialize the device and make sure the state poll is running."""
        await super().async_initialize(from_cache=from_cache)
        try:
            self._start_livolo_poll()
        except Exception:  # noqa: BLE001 - never break the ZHA setup
            _LOGGER.exception("Livolo: could not start the state poll")

    def _start_livolo_poll(self) -> None:
        """Start the poll of every Livolo cluster of the device."""
        # ``self.endpoints`` holds the ZHA endpoints; the zigpy ones (and their
        # clusters) live on ``self.device``.
        for endpoint in self.device.endpoints.values():
            # Endpoint 0 is the ZDO and has no clusters.
            in_clusters = getattr(endpoint, "in_clusters", None)
            if not in_clusters:
                continue
            cluster = in_clusters.get(CLUSTER_POWER_CONFIGURATION)
            if isinstance(cluster, LivoloPowerConfiguration):
                _LOGGER.debug(
                    "Livolo: starting the state poll on initialization (%s)",
                    self.device.ieee,
                )
                cluster.start_polling(poll_now=True)


__all__ = ["LivoloZhaDevice"]
