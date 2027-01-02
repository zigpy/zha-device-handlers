"""Naubo Nanoflow Z1 ultrasonic water flow sensor.

Endpoint 10: flow (Analog Input), temperature, battery, leak (Binary Input),
             signal diagnostics (manufacturer specific cluster 0xFC70)
Endpoint 11: total volume (Analog Input), empty pipe (Binary Input)
"""

from typing import Final

from zha.units import UnitOfTemperature, UnitOfVolume, UnitOfVolumeFlowRate
import zigpy.types as t
from zigpy.zcl.clusters.general import AnalogInput, BinaryInput
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityType,
    QuirkBuilder,
    ReportingConfig,
    SensorDeviceClass,
    SensorStateClass,
)
from zhaquirks.clusters import CustomCluster

FLOW_ENDPOINT = 10
VOLUME_ENDPOINT = 11

# Values the device uses for "not measured"
AMPLITUDE_UNKNOWN = 0xFFFF
GAIN_UNKNOWN = -128
QUALITY_UNKNOWN = 0xFF

# The device keeps its own reporting intervals; configuring them also binds the clusters
HEARTBEAT_S = 4 * 3600
REPORT_ANY_CHANGE = ReportingConfig(
    min_interval=0, max_interval=HEARTBEAT_S, reportable_change=0
)
REPORT_BINARY = ReportingConfig(
    min_interval=0, max_interval=HEARTBEAT_S, reportable_change=1
)

# Entities of this quirk, everything else on the replaced clusters is removed
QUIRK_ENTITY_SUFFIXES = ("-flow", "-volume", "-leak", "-empty_pipe", "-temperature")


def is_default_entity(entity) -> bool:
    """Return True for ZHA's default entities, False for the ones of this quirk."""
    return not entity.unique_id.endswith(QUIRK_ENTITY_SUFFIXES)


def convert_amplitude(value: int) -> int | None:
    """Signal amplitude in ADC counts."""
    return None if value == AMPLITUDE_UNKNOWN else int(value)


def convert_gain(value: int) -> float | None:
    """Receive gain, the device sends 0.5 dB steps."""
    return None if value == GAIN_UNKNOWN else value / 2


def convert_quality(value: int) -> int | None:
    """Signal quality in percent."""
    return None if value == QUALITY_UNKNOWN else int(value)


class NanoflowDiagnosticCluster(CustomCluster):
    """Signal diagnostics, attributes without a manufacturer code."""

    cluster_id = 0xFC70
    name = "Nanoflow diagnostics"
    ep_attribute = "nanoflow_diagnostics"

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        amplitude: Final = ZCLAttributeDef(
            id=0x0000, type=t.uint16_t, access="rp", is_manufacturer_specific=False
        )
        gain: Final = ZCLAttributeDef(
            id=0x0001, type=t.int8s, access="rp", is_manufacturer_specific=False
        )
        quality: Final = ZCLAttributeDef(
            id=0x0002, type=t.uint8_t, access="rp", is_manufacturer_specific=False
        )


(
    QuirkBuilder("Naubo", "Nanoflow Z1")
    .replaces(NanoflowDiagnosticCluster, endpoint_id=FLOW_ENDPOINT)
    .prevent_default_entity_creation(
        endpoint_id=FLOW_ENDPOINT,
        cluster_id=AnalogInput.cluster_id,
        function=is_default_entity,
    )
    .prevent_default_entity_creation(
        endpoint_id=VOLUME_ENDPOINT,
        cluster_id=AnalogInput.cluster_id,
        function=is_default_entity,
    )
    .prevent_default_entity_creation(
        endpoint_id=FLOW_ENDPOINT,
        cluster_id=BinaryInput.cluster_id,
        function=is_default_entity,
    )
    .prevent_default_entity_creation(
        endpoint_id=VOLUME_ENDPOINT,
        cluster_id=BinaryInput.cluster_id,
        function=is_default_entity,
    )
    .prevent_default_entity_creation(
        endpoint_id=FLOW_ENDPOINT,
        cluster_id=TemperatureMeasurement.cluster_id,
        function=is_default_entity,
    )
    .sensor(
        AnalogInput.AttributeDefs.present_value.name,
        AnalogInput.cluster_id,
        endpoint_id=FLOW_ENDPOINT,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
        suggested_display_precision=3,
        reporting_config=REPORT_ANY_CHANGE,
        unique_id_suffix="flow",
        translation_key="current_flow",
        fallback_name="Current flow",
    )
    .sensor(
        AnalogInput.AttributeDefs.present_value.name,
        AnalogInput.cluster_id,
        endpoint_id=VOLUME_ENDPOINT,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        unit=UnitOfVolume.LITERS,
        suggested_display_precision=3,
        reporting_config=REPORT_ANY_CHANGE,
        unique_id_suffix="volume",
        translation_key="total_volume",
        fallback_name="Total volume",
    )
    .sensor(
        TemperatureMeasurement.AttributeDefs.measured_value.name,
        TemperatureMeasurement.cluster_id,
        endpoint_id=FLOW_ENDPOINT,
        divisor=100,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        reporting_config=REPORT_ANY_CHANGE,
        unique_id_suffix="temperature",
        translation_key="water_temperature",
        fallback_name="Water temperature",
    )
    .binary_sensor(
        BinaryInput.AttributeDefs.present_value.name,
        BinaryInput.cluster_id,
        endpoint_id=FLOW_ENDPOINT,
        entity_type=EntityType.STANDARD,
        device_class=BinarySensorDeviceClass.PROBLEM,
        reporting_config=REPORT_BINARY,
        unique_id_suffix="leak",
        translation_key="leakage_warning",
        fallback_name="Leakage warning",
    )
    .binary_sensor(
        BinaryInput.AttributeDefs.present_value.name,
        BinaryInput.cluster_id,
        endpoint_id=VOLUME_ENDPOINT,
        entity_type=EntityType.STANDARD,
        device_class=BinarySensorDeviceClass.PROBLEM,
        reporting_config=REPORT_BINARY,
        unique_id_suffix="empty_pipe",
        translation_key="empty_pipe_warning",
        fallback_name="Empty pipe warning",
    )
    .sensor(
        NanoflowDiagnosticCluster.AttributeDefs.amplitude.name,
        NanoflowDiagnosticCluster.cluster_id,
        endpoint_id=FLOW_ENDPOINT,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        state_class=SensorStateClass.MEASUREMENT,
        attribute_converter=convert_amplitude,
        suggested_display_precision=0,
        reporting_config=REPORT_ANY_CHANGE,
        unique_id_suffix="us_amplitude",
        translation_key="us_amplitude",
        fallback_name="Signal amplitude",
    )
    .sensor(
        NanoflowDiagnosticCluster.AttributeDefs.gain.name,
        NanoflowDiagnosticCluster.cluster_id,
        endpoint_id=FLOW_ENDPOINT,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        state_class=SensorStateClass.MEASUREMENT,
        unit="dB",
        attribute_converter=convert_gain,
        suggested_display_precision=1,
        reporting_config=REPORT_ANY_CHANGE,
        unique_id_suffix="us_gain",
        translation_key="us_gain",
        fallback_name="Receive gain",
    )
    .sensor(
        NanoflowDiagnosticCluster.AttributeDefs.quality.name,
        NanoflowDiagnosticCluster.cluster_id,
        endpoint_id=FLOW_ENDPOINT,
        entity_type=EntityType.DIAGNOSTIC,
        initially_disabled=True,
        state_class=SensorStateClass.MEASUREMENT,
        unit="%",
        attribute_converter=convert_quality,
        suggested_display_precision=0,
        reporting_config=REPORT_ANY_CHANGE,
        unique_id_suffix="us_quality",
        translation_key="us_quality",
        fallback_name="Signal quality",
    )
    .add_to_registry()
)
