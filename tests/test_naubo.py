"""Tests for the Naubo quirks."""

import pytest
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import AnalogInput, BinaryInput, PowerConfiguration
from zigpy.zcl.clusters.measurement import TemperatureMeasurement

from zhaquirks.naubo.nanoflow_z1 import (
    NanoflowDiagnosticCluster,
    convert_amplitude,
    convert_gain,
    convert_quality,
)


def test_nanoflow_z1_clusters(zigpy_device_from_v2_quirk):
    """The diagnostic cluster is replaced on the flow endpoint."""
    server = ClusterType.Server
    device = zigpy_device_from_v2_quirk(
        "Naubo",
        "Nanoflow Z1",
        endpoint_ids=[],
        cluster_ids={
            10: {
                AnalogInput.cluster_id: server,
                BinaryInput.cluster_id: server,
                TemperatureMeasurement.cluster_id: server,
                PowerConfiguration.cluster_id: server,
                NanoflowDiagnosticCluster.cluster_id: server,
            },
            11: {AnalogInput.cluster_id: server, BinaryInput.cluster_id: server},
        },
    )

    cluster = device.endpoints[10].in_clusters[NanoflowDiagnosticCluster.cluster_id]
    assert isinstance(cluster, NanoflowDiagnosticCluster)


@pytest.mark.parametrize(
    ("converter", "raw", "expected"),
    (
        (convert_amplitude, 800, 800),
        (convert_amplitude, 0xFFFF, None),
        (convert_gain, -13, -6.5),
        (convert_gain, -128, None),
        (convert_quality, 90, 90),
        (convert_quality, 0xFF, None),
    ),
)
def test_nanoflow_z1_diagnostic_values(converter, raw, expected):
    """Raw values are scaled, "not measured" becomes unknown."""
    assert converter(raw) == expected
