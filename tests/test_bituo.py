"""Tests for the BITUO TECHNIK SPM01X energy meter."""  # codespell:ignore technik

from zha.application import Platform
from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement

from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks

zhaquirks.setup()

# The placeholder values the firmware actually reports for each phantom attribute.
PHANTOM_ATTR_VALUES = {
    ElectricalMeasurement.AttributeDefs.total_active_power.id: 0,
    ElectricalMeasurement.AttributeDefs.active_power_ph_b.id: -1,
    ElectricalMeasurement.AttributeDefs.active_power_ph_c.id: -1,
    ElectricalMeasurement.AttributeDefs.rms_current_ph_b.id: 0xFFFF,
    ElectricalMeasurement.AttributeDefs.rms_current_ph_c.id: 0xFFFF,
    ElectricalMeasurement.AttributeDefs.rms_voltage_ph_b.id: 0xFFFF,
    ElectricalMeasurement.AttributeDefs.rms_voltage_ph_c.id: 0xFFFF,
    ElectricalMeasurement.AttributeDefs.power_factor_ph_b.id: 0,
    ElectricalMeasurement.AttributeDefs.power_factor_ph_c.id: 0,
}


async def test_spm01x_phantom_attrs_unsupported(zigpy_device_from_v2_quirk):
    """Phantom attributes always report as unsupported.

    The firmware reports these attributes (with placeholder values) even though
    the device is single phase. They must stay unsupported so ZHA does not create
    the phantom entities, even after a value has been cached.
    """
    manufacturer = "BITUO TECHNIK"  # codespell:ignore technik
    device = zigpy_device_from_v2_quirk(manufacturer, "SPM01X")
    electrical_cluster = device.endpoints[1].electrical_measurement

    for attr_id, value in PHANTOM_ATTR_VALUES.items():
        assert electrical_cluster.is_attribute_unsupported(attr_id)
        # A device report caches a value but must not flip them to supported.
        electrical_cluster.update_attribute(attr_id, value)
        assert electrical_cluster.is_attribute_unsupported(attr_id)

    # Phase A / single-phase attributes remain supported.
    assert not electrical_cluster.is_attribute_unsupported(
        ElectricalMeasurement.AttributeDefs.active_power.id
    )


async def test_spm01x001_power_in_watts():
    """The SPM01X001 reports power in W, with an AC power divisor of 1000.

    ZHA would divide every power value by that divisor, so 1500 W showed as 1.5 W.
    """
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "bituo-technik-spm01x001.json", DEVICE_REGISTRY
        )
        electrical_cluster = device.device.endpoints[1].electrical_measurement
        attrs = ElectricalMeasurement.AttributeDefs

        electrical_cluster.update_attribute(attrs.active_power.id, 1500)
        electrical_cluster.update_attribute(attrs.apparent_power.id, 1600)

        unique_id = "ab:cd:ef:12:8d:c2:0c:51-1-2820"
        active_power = device.get_platform_entity(Platform.SENSOR, unique_id=unique_id)
        apparent_power = device.get_platform_entity(
            Platform.SENSOR, unique_id=f"{unique_id}-apparent_power"
        )
        assert active_power.native_value == 1500
        assert apparent_power.native_value == 1600

        # Single-phase meter: no "Total active power" sensor next to the power sensor
        assert not any(
            entity.unique_id == f"{unique_id}-total_active_power"
            for entity in device.platform_entities.values()
        )
