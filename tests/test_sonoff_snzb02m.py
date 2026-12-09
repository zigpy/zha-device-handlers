"""Tests for the SONOFF SNZB-02M quirk."""

from types import SimpleNamespace

import pytest

from zhaquirks.sonoff.snzb02m import (
    INVALID_HUMIDITY_VALUE,
    INVALID_TEMPERATURE_VALUES,
    MAX_INT16,
    MEASURED_VALUE_ATTR,
    MIN_INT16,
    SCALE,
    CustomSonoffCluster,
    SonoffCalculatedClimateCluster,
)


@pytest.mark.parametrize(
    ("temperature", "humidity", "expected"),
    [
        (20.0, 50.0, 9.26),
        (25.0, 100.0, 25.0),
        (0.0, 100.0, 0.0),
        (20.0, 0.0, None),
        (20.0, 101.0, None),
        (20.0, -1.0, None),
        (None, 50.0, None),
        (20.0, None, None),
        (20.0, float("nan"), None),
        (float("inf"), 50.0, None),
    ],
)
def test_calculate_dew_point(temperature, humidity, expected):
    """Test dew point calculation and invalid inputs."""
    result = SonoffCalculatedClimateCluster.calculate_dew_point(
        temperature,
        humidity,
    )

    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected, abs=0.02)


@pytest.mark.parametrize(
    ("temperature", "expected"),
    [
        (0.0, 6.112),
        (20.0, 23.369),
        (25.0, 31.674),
        (-10.0, 2.861),
    ],
)
def test_calculate_saturation_vapor_pressure(temperature, expected):
    """Test saturation vapor pressure in hPa."""
    result = SonoffCalculatedClimateCluster.calculate_saturation_vapor_pressure(
        temperature
    )

    assert result == pytest.approx(expected, abs=0.02)


@pytest.mark.parametrize(
    "temperature",
    [
        None,
        float("nan"),
        float("inf"),
        float("-inf"),
        -243.5,
    ],
)
def test_calculate_saturation_vapor_pressure_invalid(temperature):
    """Test invalid temperatures for saturation vapor pressure."""
    assert (
        SonoffCalculatedClimateCluster.calculate_saturation_vapor_pressure(temperature)
        is None
    )


@pytest.mark.parametrize(
    ("svp", "humidity", "expected"),
    [
        (23.369, 50.0, 11.6845),
        (31.674, 0.0, 31.674),
        (31.674, 100.0, 0.0),
        (10.0, 25.0, 7.5),
        (10.0, 75.0, 2.5),
    ],
)
def test_calculate_vapor_pressure_deficit(svp, humidity, expected):
    """Test VPD calculation in hPa."""
    result = SonoffCalculatedClimateCluster.calculate_vapor_pressure_deficit(
        svp,
        humidity,
    )

    assert result == pytest.approx(expected)


@pytest.mark.parametrize(
    ("svp", "humidity"),
    [
        (None, 50.0),
        (10.0, None),
        (float("nan"), 50.0),
        (float("inf"), 50.0),
        (10.0, -1.0),
        (10.0, 101.0),
    ],
)
def test_calculate_vapor_pressure_deficit_invalid(svp, humidity):
    """Test invalid inputs for VPD."""
    assert (
        SonoffCalculatedClimateCluster.calculate_vapor_pressure_deficit(
            svp,
            humidity,
        )
        is None
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        (0, True),
        (200, True),
        (-200, True),
        (MIN_INT16, False),
        (MAX_INT16, True),
        (0x8000, False),
        (INVALID_TEMPERATURE_VALUES[0], False),
    ],
)
def test_temperature_value_is_valid(value, expected):
    """Test validation of raw temperature values."""
    assert SonoffCalculatedClimateCluster._temperature_value_is_valid(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        (0, True),
        (1, True),
        (5000, True),
        (10000, True),
        (10001, True),
        (INVALID_HUMIDITY_VALUE, False),
        (-1, False),
    ],
)
def test_humidity_value_is_valid(value, expected):
    """Test validation of raw humidity values."""
    assert SonoffCalculatedClimateCluster._humidity_value_is_valid(value) is expected


def test_temperature_celsius():
    """Test conversion of cached temperature to Celsius."""
    endpoint = SimpleNamespace(
        temperature=SimpleNamespace(_attr_cache={MEASURED_VALUE_ATTR: 2150})
    )
    instance = SimpleNamespace(
        endpoint=endpoint,
        _temperature_value_is_valid=(
            SonoffCalculatedClimateCluster._temperature_value_is_valid
        ),
    )

    result = SonoffCalculatedClimateCluster._temperature_celsius(instance)

    assert result == pytest.approx(21.5)


@pytest.mark.parametrize(
    "raw_value",
    [
        None,
        -32768,
        0x8000,
    ],
)
def test_temperature_celsius_invalid(raw_value):
    """Test invalid cached temperature values."""
    endpoint = SimpleNamespace(
        temperature=SimpleNamespace(_attr_cache={MEASURED_VALUE_ATTR: raw_value})
    )
    instance = SimpleNamespace(
        endpoint=endpoint,
        _temperature_value_is_valid=(
            SonoffCalculatedClimateCluster._temperature_value_is_valid
        ),
    )

    assert SonoffCalculatedClimateCluster._temperature_celsius(instance) is None


def test_temperature_celsius_missing_cluster():
    """Test missing temperature cluster."""
    instance = SimpleNamespace(endpoint=SimpleNamespace())

    assert SonoffCalculatedClimateCluster._temperature_celsius(instance) is None


def test_relative_humidity_percent():
    """Test conversion of cached humidity to percent."""
    endpoint = SimpleNamespace(
        humidity=SimpleNamespace(_attr_cache={MEASURED_VALUE_ATTR: 6575})
    )
    instance = SimpleNamespace(
        endpoint=endpoint,
        _humidity_value_is_valid=(
            SonoffCalculatedClimateCluster._humidity_value_is_valid
        ),
    )

    result = SonoffCalculatedClimateCluster._relative_humidity_percent(instance)

    assert result == pytest.approx(65.75)


@pytest.mark.parametrize(
    "raw_value",
    [
        None,
        INVALID_HUMIDITY_VALUE,
        10001,
    ],
)
def test_relative_humidity_percent_invalid(raw_value):
    """Test invalid cached humidity values."""
    endpoint = SimpleNamespace(
        humidity=SimpleNamespace(_attr_cache={MEASURED_VALUE_ATTR: raw_value})
    )
    instance = SimpleNamespace(
        endpoint=endpoint,
        _humidity_value_is_valid=(
            SonoffCalculatedClimateCluster._humidity_value_is_valid
        ),
    )

    assert SonoffCalculatedClimateCluster._relative_humidity_percent(instance) is None


def test_relative_humidity_percent_missing_cluster():
    """Test missing humidity cluster."""
    instance = SimpleNamespace(endpoint=SimpleNamespace())

    assert SonoffCalculatedClimateCluster._relative_humidity_percent(instance) is None


class AttributeWriter:
    """Small test double for calculated attribute updates."""

    def __init__(self):
        """Initialize the test double."""
        self._attr_cache = {}
        self.updated = []

    def _update_attribute(self, attrid, value):
        """Store an updated attribute."""
        self._attr_cache[attrid] = value
        self.updated.append((attrid, value))


@pytest.mark.parametrize(
    ("value", "signed", "expected"),
    [
        (1.25, False, 125),
        (6.66, False, 666),
        (0.0, False, 0),
        (1.25, True, 125),
        (-1.25, True, -125),
        (327.67, True, 32767),
        (-327.67, True, -32767),
        (655.35, False, 65535),
    ],
)
def test_update_scaled_attribute(value, signed, expected):
    """Test scaling and storing calculated attributes."""
    writer = AttributeWriter()
    attrid = 0x0001

    SonoffCalculatedClimateCluster._update_scaled_attribute(
        writer,
        attrid,
        value,
        signed=signed,
    )

    assert writer._attr_cache[attrid] == expected
    assert writer.updated == [(attrid, expected)]


@pytest.mark.parametrize(
    ("value", "signed"),
    [
        (None, False),
        (float("nan"), False),
        (float("inf"), False),
        (float("-inf"), False),
        (-0.01, False),
        (655.36, False),
        (-327.68, True),
        (327.68, True),
    ],
)
def test_update_scaled_attribute_out_of_range(value, signed):
    """Test that invalid scaled values are rejected and cache is cleared."""
    writer = AttributeWriter()
    attrid = 0x0001
    writer._attr_cache[attrid] = 123

    SonoffCalculatedClimateCluster._update_scaled_attribute(
        writer,
        attrid,
        value,
        signed=signed,
    )

    assert attrid not in writer._attr_cache
    assert writer.updated == []


def test_compensation_attribute_ids():
    """Verify all three SONOFF compensation attributes remain available."""
    attributes = CustomSonoffCluster.AttributeDefs

    assert attributes.temperature_compensation.id == 0x2003
    assert attributes.relative_humidity_compensation.id == 0x2004
    assert attributes.pressure_compensation.id == 0x2007


def test_compensation_cluster_id():
    """Verify SONOFF configuration cluster ID."""
    assert CustomSonoffCluster.cluster_id == 0xFC11


def test_calculated_cluster_id():
    """Verify calculated climate cluster ID."""
    assert SonoffCalculatedClimateCluster.cluster_id == 0xFC12


def test_calculated_attribute_ids():
    """Verify calculated climate attribute IDs."""
    attributes = SonoffCalculatedClimateCluster.AttributeDefs

    assert attributes.dew_point.id == 0x0000
    assert attributes.saturation_vapor_pressure.id == 0x0001
    assert attributes.vapor_pressure_deficit.id == 0x0002


def test_temperature_scale():
    """Verify raw measurements use centi-units."""
    assert SCALE == 100


class CalculatedClimateWriter:
    """Test double for calculated climate attribute updates."""

    AttributeDefs = SonoffCalculatedClimateCluster.AttributeDefs

    calculate_saturation_vapor_pressure = staticmethod(
        SonoffCalculatedClimateCluster.calculate_saturation_vapor_pressure
    )
    calculate_vapor_pressure_deficit = staticmethod(
        SonoffCalculatedClimateCluster.calculate_vapor_pressure_deficit
    )
    calculate_dew_point = staticmethod(
        SonoffCalculatedClimateCluster.calculate_dew_point
    )
    _update_scaled_attribute = SonoffCalculatedClimateCluster._update_scaled_attribute

    def __init__(self):
        """Initialize the test double."""
        self._attr_cache = {}
        self.updated = []

    def _temperature_celsius(self):
        """Return test temperature in Celsius."""
        return 20.0

    def _relative_humidity_percent(self):
        """Return test relative humidity in percent."""
        return 50.0

    def _update_attribute(self, attrid, value):
        """Store an updated attribute."""
        self._attr_cache[attrid] = value
        self.updated.append((attrid, value))


def test_update_calculated_values():
    """Test updating all calculated climate attributes."""
    writer = CalculatedClimateWriter()

    SonoffCalculatedClimateCluster.update_calculated_values(writer)

    attributes = SonoffCalculatedClimateCluster.AttributeDefs

    assert writer._attr_cache[attributes.saturation_vapor_pressure.id] == 2337
    assert writer._attr_cache[attributes.vapor_pressure_deficit.id] == 1168
    assert writer._attr_cache[attributes.dew_point.id] == 926

    assert len(writer.updated) == 3


def test_update_calculated_values_invalid_measurements():
    """Test clearing calculated values when measurements are invalid."""

    class InvalidMeasurementsWriter(CalculatedClimateWriter):
        """Test double with invalid measurements."""

        def _temperature_celsius(self):
            """Return invalid temperature."""
            return None

        def _relative_humidity_percent(self):
            """Return invalid humidity."""
            return None

    writer = InvalidMeasurementsWriter()
    attributes = SonoffCalculatedClimateCluster.AttributeDefs

    writer._attr_cache = {
        attributes.saturation_vapor_pressure.id: 2337,
        attributes.vapor_pressure_deficit.id: 1168,
        attributes.dew_point.id: 926,
    }

    SonoffCalculatedClimateCluster.update_calculated_values(writer)

    assert attributes.saturation_vapor_pressure.id not in writer._attr_cache
    assert attributes.vapor_pressure_deficit.id not in writer._attr_cache
    assert attributes.dew_point.id not in writer._attr_cache

    assert writer.updated == []

import zhaquirks.sonoff.snzb02m as snzb02m
from zhaquirks.clusters import CustomCluster


def test_manufacturer_specific_property():
    """Test SONOFF attributes are not manufacturer-specific."""
    cluster = object.__new__(CustomSonoffCluster)

    assert cluster._is_manuf_specific is False


@pytest.mark.parametrize(
    ("cluster_class", "cluster_name"),
    [
        (snzb02m.SonoffTemperatureCluster, "temperature"),
        (snzb02m.SonoffRelativeHumidityCluster, "humidity"),
    ],
)
def test_measurement_cluster_refreshes_calculated_values(
    monkeypatch,
    cluster_class,
    cluster_name,
):
    """Test measurement updates refresh calculated climate values."""
    updates = []
    refreshes = []

    def fake_update_attribute(self, attrid, value):
        updates.append((attrid, value))

    monkeypatch.setattr(CustomCluster, "_update_attribute", fake_update_attribute)

    cluster = object.__new__(cluster_class)
    cluster.endpoint = SimpleNamespace(
        sonoff_calculated_climate=SimpleNamespace(
            update_calculated_values=lambda: refreshes.append(True)
        )
    )

    cluster._update_attribute(cluster.AttributeDefs.measured_value.id, 2000)

    assert updates == [(cluster.AttributeDefs.measured_value.id, 2000)]
    assert refreshes == [True]


@pytest.mark.parametrize(
    ("cluster_class", "cluster_name"),
    [
        (snzb02m.SonoffTemperatureCluster, "temperature"),
        (snzb02m.SonoffRelativeHumidityCluster, "humidity"),
    ],
)
def test_measurement_cluster_without_calculated_cluster(
    monkeypatch,
    cluster_class,
    cluster_name,
):
    """Test measurement updates when calculated cluster is absent."""
    updates = []

    def fake_update_attribute(self, attrid, value):
        updates.append((attrid, value))

    monkeypatch.setattr(CustomCluster, "_update_attribute", fake_update_attribute)

    cluster = object.__new__(cluster_class)
    cluster.endpoint = SimpleNamespace()

    cluster._update_attribute(cluster.AttributeDefs.measured_value.id, 2000)

    assert updates == [(cluster.AttributeDefs.measured_value.id, 2000)]


@pytest.mark.parametrize(
    ("cluster_class", "cluster_name"),
    [
        (snzb02m.SonoffTemperatureCluster, "temperature"),
        (snzb02m.SonoffRelativeHumidityCluster, "humidity"),
    ],
)
def test_measurement_cluster_ignores_other_attributes(
    monkeypatch,
    cluster_class,
    cluster_name,
):
    """Test unrelated attributes do not refresh calculated values."""
    updates = []
    refreshes = []

    def fake_update_attribute(self, attrid, value):
        updates.append((attrid, value))

    monkeypatch.setattr(CustomCluster, "_update_attribute", fake_update_attribute)

    cluster = object.__new__(cluster_class)
    cluster.endpoint = SimpleNamespace(
        sonoff_calculated_climate=SimpleNamespace(
            update_calculated_values=lambda: refreshes.append(True)
        )
    )

    cluster._update_attribute(0x1234, 2000)

    assert updates == [(0x1234, 2000)]
    assert refreshes == []


def test_calculate_dew_point_zero_denominator():
    """Test dew point calculation with zero denominator."""
    assert (
        SonoffCalculatedClimateCluster.calculate_dew_point(-243.12, 50.0)
        is None
    )


def test_calculate_dew_point_value_error(monkeypatch):
    """Test dew point calculation handles math errors."""

    def raise_value_error(_value):
        raise ValueError("Invalid logarithm")

    monkeypatch.setattr(snzb02m.math, "log", raise_value_error)

    assert (
        SonoffCalculatedClimateCluster.calculate_dew_point(20.0, 50.0)
        is None
    )


def test_calculate_vapor_pressure_deficit_negative_svp():
    """Test negative saturation vapor pressure is rejected."""
    assert (
        SonoffCalculatedClimateCluster.calculate_vapor_pressure_deficit(
            -10.0,
            50.0,
        )
        is None
    )
