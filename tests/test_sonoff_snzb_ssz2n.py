"""Tests for the SONOFF SNZB-SSZ2N soil sensor."""

from unittest import mock

import pytest
from zigpy.zcl import Cluster, ClusterType, foundation

import zhaquirks
from zhaquirks.sonoff.snzb_ssz2n import SonoffSoilCluster

zhaquirks.setup()


def _snzb_ssz2n_device(zigpy_device_from_v2_quirk, model="SS-Z2N"):
    """Return a quirked SNZB-SSZ2N device."""
    return zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids={
            1: {
                0x0402: ClusterType.Server,
                0x0408: ClusterType.Server,
                SonoffSoilCluster.cluster_id: ClusterType.Server,
            }
        },
    )

def _snzb_ssz2n_device(zigpy_device_from_v2_quirk, model="SS-Z2N"):
    """Return a quirked SNZB-SSZ2N device."""
    return zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids={
            1: {
                0x0402: ClusterType.Server,
                0x0408: ClusterType.Server,
                SonoffSoilCluster.cluster_id: ClusterType.Server,
            }
        },
    )


async def test_snzb_ssz2n_matches_alternate_model_identifier(
    zigpy_device_from_v2_quirk,
):
    """Match the quirk using the current SONOFF model identifier."""
    device = _snzb_ssz2n_device(
        zigpy_device_from_v2_quirk,
        model="SNZB-SSZ2N",
    )

    assert isinstance(device.endpoints[1].sonoff_soil_cluster, SonoffSoilCluster)

@pytest.mark.parametrize(
    ("temperature", "expected_temperature", "expected_frost"),

@pytest.mark.parametrize(
    ("temperature", "expected_temperature", "expected_frost"),
    [
        (500, "cold", "warning"),
        (1500, "normal", "normal"),
        (3500, "hot", "normal"),
    ],
)
async def test_snzb_ssz2n_temperature_status(
    zigpy_device_from_v2_quirk,
    temperature,
    expected_temperature,
    expected_frost,
):
    """Test locally-derived temperature and frost statuses."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    soil.update_attribute(0x0004, 1000)
    soil.update_attribute(0x0003, 3000)
    soil.update_attribute(0x6002, 800)
    soil.update_attribute(0x202A, 1)
    soil.update_attribute(0x202C, 1)

    endpoint.temperature.update_attribute(0x0000, temperature)

    assert soil.get(0xF001) == expected_temperature
    assert soil.get(0xF003) == expected_frost


@pytest.mark.parametrize(
    ("moisture", "expected_status"),
    [
        (1000, "dry"),
        (2000, "normal"),
        (4000, "wet"),
    ],
)
async def test_snzb_ssz2n_soil_moisture_status(
    zigpy_device_from_v2_quirk,
    moisture,
    expected_status,
):
    """Test locally-derived soil moisture status."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    soil.update_attribute(0x0005, 1500)
    soil.update_attribute(0x0006, 3000)
    soil.update_attribute(0x202B, 1)

    endpoint.soil_moisture.update_attribute(0x0000, moisture)

    assert soil.get(0xF002) == expected_status


async def test_snzb_ssz2n_invalid_temperature_threshold_range(
    zigpy_device_from_v2_quirk,
):
    """Reject a temperature lower threshold above the upper threshold."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    with mock.patch.object(
        soil,
        "write_attributes_raw",
        mock.AsyncMock(),
    ) as mock_write:
        result = await soil.write_attributes(
            {
                SonoffSoilCluster.AttributeDefs.temperature_threshold_low.name: 4000,
                SonoffSoilCluster.AttributeDefs.temperature_threshold_high.name: 3000,
            }
        )

    assert result[0][0].status == foundation.Status.INVALID_VALUE
    assert (
        result[0][0].attrid
        == SonoffSoilCluster.AttributeDefs.temperature_threshold_low.id
    )
    mock_write.assert_not_called()


async def test_snzb_ssz2n_invalid_soil_moisture_threshold_range(
    zigpy_device_from_v2_quirk,
):
    """Reject a dry threshold above the damp threshold."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    with mock.patch.object(
        soil,
        "write_attributes_raw",
        mock.AsyncMock(),
    ) as mock_write:
        result = await soil.write_attributes(
            {
                SonoffSoilCluster.AttributeDefs.humidity_threshold_dry.name: 4000,
                SonoffSoilCluster.AttributeDefs.humidity_threshold_damp.name: 3000,
            }
        )

    assert result[0][0].status == foundation.Status.INVALID_VALUE
    assert (
        result[0][0].attrid == SonoffSoilCluster.AttributeDefs.humidity_threshold_dry.id
    )
    mock_write.assert_not_called()


@pytest.mark.parametrize(
    ("lower_name", "upper_name", "lower_value", "upper_value", "failed_name"),
    [
        (
            "temperature_threshold_low",
            "temperature_threshold_high",
            4000,
            3000,
            "temperature_threshold_low",
        ),
        (
            "humidity_threshold_dry",
            "humidity_threshold_damp",
            4000,
            3000,
            "humidity_threshold_dry",
        ),
    ],
)
async def test_snzb_ssz2n_threshold_validation_uses_cached_value(
    zigpy_device_from_v2_quirk,
    *,
    lower_name,
    upper_name,
    lower_value,
    upper_value,
    failed_name,
):
    """Validate a requested lower threshold against the cached upper value."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    lower = getattr(SonoffSoilCluster.AttributeDefs, lower_name)
    upper = getattr(SonoffSoilCluster.AttributeDefs, upper_name)
    failed = getattr(SonoffSoilCluster.AttributeDefs, failed_name)

    soil.update_attribute(upper.id, upper_value)

    with mock.patch.object(
        soil,
        "write_attributes_raw",
        mock.AsyncMock(),
    ) as mock_write:
        result = await soil.write_attributes({lower.name: lower_value})

    assert result[0][0].status == foundation.Status.INVALID_VALUE
    assert result[0][0].attrid == failed.id
    mock_write.assert_not_called()


@pytest.mark.parametrize(
    ("lower_name", "upper_name", "lower_value", "upper_value"),
    [
        (
            "temperature_threshold_low",
            "temperature_threshold_high",
            3000,
            2000,
        ),
        (
            "humidity_threshold_dry",
            "humidity_threshold_damp",
            3000,
            2000,
        ),
    ],
)
async def test_snzb_ssz2n_threshold_validation_reads_missing_value(
    zigpy_device_from_v2_quirk,
    lower_name,
    upper_name,
    lower_value,
    upper_value,
):
    """Read the missing threshold before validating a partial write."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    lower = getattr(SonoffSoilCluster.AttributeDefs, lower_name)
    upper = getattr(SonoffSoilCluster.AttributeDefs, upper_name)

    with (
        mock.patch.object(
            soil,
            "read_attributes",
            mock.AsyncMock(return_value=({upper: upper_value}, {})),
        ) as mock_read,
        mock.patch.object(
            soil,
            "write_attributes_raw",
            mock.AsyncMock(),
        ) as mock_write,
    ):
        result = await soil.write_attributes({lower.name: lower_value})

    assert result[0][0].status == foundation.Status.INVALID_VALUE
    assert result[0][0].attrid == lower.id
    mock_read.assert_awaited_once_with([upper])
    mock_write.assert_not_called()


@pytest.mark.parametrize(
    ("read_result", "read_failure", "read_error", "expected_status"),
    [
        ({}, {}, TimeoutError(), foundation.Status.FAILURE),
        (
            {
                SonoffSoilCluster.AttributeDefs.humidity_threshold_damp: foundation.DataType.uint16.non_value
            },
            {},
            None,
            None,
        ),
        (
            {},
            {
                SonoffSoilCluster.AttributeDefs.humidity_threshold_damp: foundation.Status.UNSUPPORTED_ATTRIBUTE
            },
            None,
            None,
        ),
    ],
)
async def test_snzb_ssz2n_threshold_validation_read_failure(
    zigpy_device_from_v2_quirk,
    read_result,
    read_failure,
    read_error,
    expected_status,
):
    """Allow threshold writes when the other value is unavailable."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    lower = SonoffSoilCluster.AttributeDefs.humidity_threshold_dry
    upper = SonoffSoilCluster.AttributeDefs.humidity_threshold_damp

    write_response = [
        [
            foundation.WriteAttributesStatusRecord(
                status=foundation.Status.SUCCESS,
                attrid=lower.id,
            )
        ]
    ]

    with (
        mock.patch.object(
            soil,
            "read_attributes",
            mock.AsyncMock(
                side_effect=read_error,
                return_value=(read_result, read_failure),
            ),
        ) as mock_read,
        mock.patch.object(
            soil,
            "write_attributes_raw",
            mock.AsyncMock(return_value=write_response),
        ) as mock_write,
    ):
        result = await soil.write_attributes({lower.name: 2000})

    mock_read.assert_awaited_once_with([upper])

    if read_error is not None:
        assert result[0][0].status == expected_status
        assert result[0][0].attrid == lower.id
        mock_write.assert_not_called()
    else:
        assert result[0][0].status == foundation.Status.SUCCESS
        mock_write.assert_awaited_once()


async def test_snzb_ssz2n_disabled_statuses(
    zigpy_device_from_v2_quirk,
):
    """Disabled threshold features expose disabled status values."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    soil.update_attribute(0x0004, 1000)
    soil.update_attribute(0x0003, 3000)
    soil.update_attribute(0x6002, 800)
    soil.update_attribute(0x0005, 1500)
    soil.update_attribute(0x0006, 3000)

    soil.update_attribute(0x202A, 0)
    soil.update_attribute(0x202B, 0)
    soil.update_attribute(0x202C, 0)

    endpoint.temperature.update_attribute(0x0000, 500)
    endpoint.soil_moisture.update_attribute(0x0000, 1000)

    assert soil.get(0xF001) == "disabled"
    assert soil.get(0xF002) == "disabled"
    assert soil.get(0xF003) == "disabled"


async def test_snzb_ssz2n_unknown_statuses(
    zigpy_device_from_v2_quirk,
):
    """Missing threshold values produce unknown statuses."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    soil.update_attribute(0x202A, 1)
    soil.update_attribute(0x202B, 1)
    soil.update_attribute(0x202C, 1)

    endpoint.temperature.update_attribute(0x0000, 2000)
    endpoint.soil_moisture.update_attribute(0x0000, 2000)

    assert soil.get(0xF001) == "unknown"
    assert soil.get(0xF002) == "unknown"
    assert soil.get(0xF003) == "unknown"


async def test_snzb_ssz2n_equal_thresholds(
    zigpy_device_from_v2_quirk,
):
    """Equal lower and upper thresholds accept a measurement at that value."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    soil.update_attribute(0x0004, 1500)
    soil.update_attribute(0x0003, 1500)
    soil.update_attribute(0x6002, 800)
    soil.update_attribute(0x0005, 3000)
    soil.update_attribute(0x0006, 3000)

    soil.update_attribute(0x202A, 1)
    soil.update_attribute(0x202B, 1)
    soil.update_attribute(0x202C, 1)

    endpoint.temperature.update_attribute(0x0000, 1500)
    endpoint.soil_moisture.update_attribute(0x0000, 3000)

    assert soil.get(0xF001) == "normal"
    assert soil.get(0xF002) == "normal"


async def test_snzb_ssz2n_threshold_change_refreshes_status(
    zigpy_device_from_v2_quirk,
):
    """Changing a threshold recalculates the corresponding status."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    soil.update_attribute(0x0004, 1000)
    soil.update_attribute(0x0003, 3000)
    soil.update_attribute(0x202A, 1)
    endpoint.temperature.update_attribute(0x0000, 2000)

    assert soil.get(0xF001) == "normal"

    soil.update_attribute(0x0003, 1500)

    assert soil.get(0xF001) == "hot"


async def test_snzb_ssz2n_local_status_read(
    zigpy_device_from_v2_quirk,
):
    """Read derived status attributes locally without a device read."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    soil.update_attribute(0x0004, 1000)
    soil.update_attribute(0x0003, 3000)
    soil.update_attribute(0x202A, 1)
    device.endpoints[1].temperature.update_attribute(0x0000, 2000)

    status_attr = SonoffSoilCluster.AttributeDefs.temperature_threshold_status

    with mock.patch.object(
        soil,
        "_read_attributes",
        mock.AsyncMock(),
    ) as mock_read:
        success, failure = await soil.read_attributes([status_attr])

    assert success[status_attr] == "normal"
    assert failure == {}
    mock_read.assert_not_called()


async def test_snzb_ssz2n_read_attributes_forwards_remote_attribute(
    zigpy_device_from_v2_quirk,
):
    """Forward regular attribute reads to the base Cluster implementation."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    attr = SonoffSoilCluster.AttributeDefs.humidity_offset
    expected_value = 125

    with mock.patch.object(
        Cluster,
        "read_attributes",
        mock.AsyncMock(return_value=({attr: expected_value}, {})),
    ) as mock_read:
        success, failure = await soil.read_attributes([attr])

    assert success == {attr: expected_value}
    assert failure == {}
    mock_read.assert_awaited_once_with(
        [attr],
        allow_cache=False,
        only_cache=False,
        manufacturer=None,
    )


async def test_snzb_ssz2n_refresh_measurements_command(
    zigpy_device_from_v2_quirk,
):
    """The refresh button sends command 0x00 without expecting a reply."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    soil = device.endpoints[1].sonoff_soil_cluster

    with mock.patch.object(
        soil,
        "command",
        mock.AsyncMock(),
    ) as mock_command:
        await soil.refresh_measurements()

    mock_command.assert_awaited_once_with(0x00, expect_reply=False)


@pytest.mark.parametrize(
    (
        "upper_name",
        "lower_value",
        "upper_value",
        "new_upper_value",
        "measurement",
        "measurement_cluster",
        "status_id",
        "expected_status",
    ),
    [
        (
            "temperature_threshold_high",
            1000,
            3000,
            1500,
            2000,
            "temperature",
            0xF001,
            "hot",
        ),
        (
            "humidity_threshold_damp",
            1500,
            3000,
            1800,
            2000,
            "soil_moisture",
            0xF002,
            "wet",
        ),
    ],
)
async def test_snzb_ssz2n_successful_threshold_write_refreshes_status(
    zigpy_device_from_v2_quirk,
    *,
    upper_name,
    lower_value,
    upper_value,
    new_upper_value,
    measurement,
    measurement_cluster,
    status_id,
    expected_status,
):
    """A successful threshold write updates the cache and derived status."""
    device = _snzb_ssz2n_device(zigpy_device_from_v2_quirk)
    endpoint = device.endpoints[1]
    soil = endpoint.sonoff_soil_cluster

    upper = getattr(SonoffSoilCluster.AttributeDefs, upper_name)

    if measurement_cluster == "temperature":
        lower = SonoffSoilCluster.AttributeDefs.temperature_threshold_low
        soil.update_attribute(0x202A, 1)
    else:
        lower = SonoffSoilCluster.AttributeDefs.humidity_threshold_dry
        soil.update_attribute(0x202B, 1)

    soil.update_attribute(lower.id, lower_value)
    soil.update_attribute(upper.id, upper_value)
    getattr(endpoint, measurement_cluster).update_attribute(0x0000, measurement)

    assert soil.get(status_id) == "normal"

    write_response = [
        [
            foundation.WriteAttributesStatusRecord(
                status=foundation.Status.SUCCESS,
                attrid=upper.id,
            )
        ]
    ]

    with mock.patch.object(
        soil,
        "write_attributes_raw",
        mock.AsyncMock(return_value=write_response),
    ) as mock_write:
        result = await soil.write_attributes({upper.name: new_upper_value})

    assert result[0][0].status == foundation.Status.SUCCESS
    mock_write.assert_awaited_once()

    assert soil.get(upper.id) == new_upper_value
    assert soil.get(status_id) == expected_status
