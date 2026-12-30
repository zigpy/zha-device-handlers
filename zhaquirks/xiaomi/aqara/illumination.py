"""Quirk for Aqara illumination sensor."""

from zigpy import types
from zigpy.profiles import zha
from zigpy.zcl.clusters.general import Basic, Identify, PowerConfiguration
from zigpy.zcl.clusters.measurement import IlluminanceMeasurement
from zigpy.zdo.types import NodeDescriptor

from zhaquirks.const import (
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MODELS_INFO,
    NODE_DESCRIPTOR,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
    BatterySize,
)
from zhaquirks.xiaomi import (
    LUMI,
    BasicCluster,
    XiaomiAqaraE1Cluster,
    XiaomiCustomDevice,
    XiaomiPowerConfiguration,
)


class VoltagePowerConfiguration(XiaomiPowerConfiguration):
    """Power cluster that also maps ZCL battery voltage reports to a percentage.

    lumi.sen_ill.mgl01 reports its battery voltage as the standard ZCL attribute
    instead of the Xiaomi attribute report, so XiaomiPowerConfiguration alone never
    sets the battery percentage for it.
    """

    # One CR2450 cell, reported in 100 mV steps. The sensor keeps working down to
    # about 2.1 V, and starting at 2.85 V would only leave 0, 33 and 100%.
    MAX_VOLTS_MV = 3000
    MIN_VOLTS_MV = 2100

    def _update_attribute(self, attrid, value):
        """Update the battery percentage when the battery voltage is reported."""
        super()._update_attribute(attrid, value)
        if attrid == self.BATTERY_VOLTAGE_ATTR and value not in (0, 0xFF, None):
            self._update_battery_percentage(round(value * 100))


class Illumination(XiaomiCustomDevice):
    """Aqara LUMI lumi.sen_ill.mgl01 illumination sensor."""

    def __init__(self, *args, **kwargs):
        """Init."""
        self.battery_size = BatterySize.CR2450
        super().__init__(*args, **kwargs)

    signature = {
        # <SimpleDescriptor endpoint=1 profile=260 device_type=262
        # device_version=1
        # input_clusters=[0, 1, 3, 1024]
        # output_clusters=[3]>
        MODELS_INFO: [(LUMI, "lumi.sen_ill.mgl01"), ("XIAOMI", "lumi.sen_ill.mgl01")],
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.LIGHT_SENSOR,
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    PowerConfiguration.cluster_id,
                    Identify.cluster_id,
                    IlluminanceMeasurement.cluster_id,
                ],
                OUTPUT_CLUSTERS: [Identify.cluster_id],
            }
        },
    }

    replacement = {
        NODE_DESCRIPTOR: NodeDescriptor(
            0x02, 0x40, 0x80, 0x115F, 0x7F, 0x0064, 0x2C00, 0x0064, 0x00
        ),
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.LIGHT_SENSOR,
                INPUT_CLUSTERS: [
                    BasicCluster,
                    Identify.cluster_id,
                    IlluminanceMeasurement.cluster_id,
                    VoltagePowerConfiguration,
                ],
                OUTPUT_CLUSTERS: [Identify.cluster_id],
            }
        },
    }


class OppleCluster(XiaomiAqaraE1Cluster):
    """Opple cluster with configurable detection interval."""

    attributes = {
        0x0000: ("detection_interval", types.uint16_t, True),
    }


class IlluminationT1(XiaomiCustomDevice):
    """Aqara LUMI T1 illumination sensor with configurable detection interval."""

    signature = {
        MODELS_INFO: [(LUMI, "lumi.sen_ill.agl01")],
        ENDPOINTS: Illumination.signature[ENDPOINTS],
    }

    replacement = {
        NODE_DESCRIPTOR: Illumination.replacement[NODE_DESCRIPTOR],
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.LIGHT_SENSOR,
                INPUT_CLUSTERS: [
                    BasicCluster,
                    Identify.cluster_id,
                    IlluminanceMeasurement.cluster_id,
                    XiaomiPowerConfiguration,
                    OppleCluster,
                ],
                OUTPUT_CLUSTERS: [Identify.cluster_id],
            }
        },
    }
