"""Device handler for CentraLite 3400-G."""

import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.security import IasAce

from zhaquirks import Bus, MotionOnEvent, PowerConfigurationCluster
from zhaquirks.builder import QuirkBuilder
from zhaquirks.centralite import CENTRALITE
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import MOTION_EVENT
from zhaquirks.device import CustomZigpyDevice


class CustomPowerConfigurationCluster(PowerConfigurationCluster):
    """Custom PowerConfigurationCluster for CR123A batteries."""

    MIN_VOLTS = 2.1
    MAX_VOLTS = 3.0


class MotionIasZone(MotionOnEvent):
    """Keypad IAS Zone that reports motion on GetPanelStatus."""

    # Reset motion after 90 seconds
    reset_s = 90


class CustomIasAce(CustomCluster, IasAce):
    """Custom IAS ACE cluster to detect GetPanelStatus as motion trigger."""

    def handle_cluster_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list,
        *,
        dst_addressing: t.Addressing.Group
        | t.Addressing.IEEE
        | t.Addressing.NWK
        | None = None,
    ):
        """Handle cluster request - detect GetPanelStatus (0x07) as motion event."""
        # GetPanelStatus command - keypad sends this when it wakes up from motion
        if hdr.command_id == IasAce.ServerCommandDefs.get_panel_status.id:
            self.endpoint.device.motion_bus.listener_event(MOTION_EVENT)

        return super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)


class CentraLiteDevice(CustomZigpyDevice):
    """Custom device class for CentraLite 3400-G with motion bus."""

    def __init__(self, *args, **kwargs):
        """Init device with motion bus."""
        self.motion_bus = Bus()
        super().__init__(*args, **kwargs)


(
    QuirkBuilder(CENTRALITE, "3400-G")
    .replaces(CustomPowerConfigurationCluster)
    .replaces(CustomIasAce, cluster_type=ClusterType.Client)
    .replaces(MotionIasZone)
    .zigpy_device_class(CentraLiteDevice)
    .add_to_registry()
)
