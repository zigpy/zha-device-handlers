"""Tests for Phoscon quirks."""

from zha.quirks import DEVICE_REGISTRY
from zigpy.zcl.clusters.general import PowerConfiguration

import zhaquirks
from zhaquirks.builder.device import QuirkV2Factory
import zhaquirks.phoscon.hive  # noqa: F401

zhaquirks.setup()


def test_hive_battery_sensor() -> None:
    """Test the Hive exposes a battery sensor with reporting configured."""

    (definition,) = (
        entry.zha_device_factory.quirk_definition
        for entry in DEVICE_REGISTRY
        if isinstance(entry.zha_device_factory, QuirkV2Factory)
        and entry.source.module == "zhaquirks.phoscon.hive"
    )

    (entity,) = definition.entity_metadata
    assert entity.cluster_id == PowerConfiguration.cluster_id
    assert entity.attribute_name == "battery_percentage_remaining"
    assert entity.divisor == 2
    assert entity.reporting_config.min_interval == 3600
    assert entity.reporting_config.max_interval == 14400
    assert entity.reporting_config.reportable_change == 2
