"""SONOFF SNZB-02M - Zigbee Temperature, Humidity and Pressure Sensor."""

import math

import zigpy.types as t
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.measurement import (
    RelativeHumidity,
    TemperatureMeasurement,
)
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeDef

from zha.application.platforms.number.device_class import NumberDeviceClass
from zha.application.platforms.sensor.device_class import (
    SensorDeviceClass,
    SensorStateClass,
)
from zha.units import PERCENTAGE, UnitOfPressure, UnitOfTemperature

from zhaquirks import LocalDataCluster
from zhaquirks.builder import QuirkBuilder
from zhaquirks.clusters import CustomCluster


MEASURED_VALUE_ATTR = 0x0000

INVALID_TEMPERATURE_VALUES = (0x8000, -32768)
INVALID_HUMIDITY_VALUE = 0xFFFF

SCALE = 100

MIN_INT16 = -32768
MAX_INT16 = 32767
MAX_UINT16 = 0xFFFF


class CustomSonoffCluster(CustomCluster):
    """SONOFF manufacturer configuration cluster."""

    cluster_id = 0xFC11

    class AttributeDefs(BaseAttributeDefs):
        """SONOFF configuration attributes."""

        temperature_compensation = ZCLAttributeDef(
            id=0x2003,
            type=t.int16s,
            manufacturer_code=None,
        )

        relative_humidity_compensation = ZCLAttributeDef(
            id=0x2004,
            type=t.int16s,
            manufacturer_code=None,
        )

        pressure_compensation = ZCLAttributeDef(
            id=0x2007,
            type=t.int16s,
            manufacturer_code=None,
        )

    @property
    def _is_manuf_specific(self):
        """SONOFF attributes are not manufacturer-specific ZCL attributes."""
        return False


class SonoffTemperatureCluster(CustomCluster, TemperatureMeasurement):
    """Temperature cluster that refreshes calculated climate values."""

    def _update_attribute(self, attrid, value):
        """Update temperature and refresh calculated values."""
        super()._update_attribute(attrid, value)

        if attrid == self.AttributeDefs.measured_value.id and hasattr(
            self.endpoint,
            SonoffCalculatedClimateCluster.ep_attribute,
        ):
            self.endpoint.sonoff_calculated_climate.update_calculated_values()


class SonoffRelativeHumidityCluster(CustomCluster, RelativeHumidity):
    """Relative humidity cluster that refreshes calculated climate values."""

    def _update_attribute(self, attrid, value):
        """Update humidity and refresh calculated values."""
        super()._update_attribute(attrid, value)

        if attrid == self.AttributeDefs.measured_value.id and hasattr(
            self.endpoint,
            SonoffCalculatedClimateCluster.ep_attribute,
        ):
            self.endpoint.sonoff_calculated_climate.update_calculated_values()


class SonoffCalculatedClimateCluster(LocalDataCluster):
    """Local cluster exposing calculated climate measurements."""

    cluster_id = 0xFC12
    ep_attribute = "sonoff_calculated_climate"

    class AttributeDefs(BaseAttributeDefs):
        """Calculated attribute definitions."""

        dew_point = ZCLAttributeDef(
            id=0x0000,
            type=t.int16s,
        )

        saturation_vapor_pressure = ZCLAttributeDef(
            id=0x0001,
            type=t.uint16_t,
        )

        vapor_pressure_deficit = ZCLAttributeDef(
            id=0x0002,
            type=t.uint16_t,
        )

    @staticmethod
    def _temperature_value_is_valid(value):
        """Validate measured temperature."""
        return (
            value is not None
            and value not in INVALID_TEMPERATURE_VALUES
            and MIN_INT16 <= value <= MAX_INT16
        )

    @staticmethod
    def _humidity_value_is_valid(value):
        """Validate measured humidity."""
        return (
            value is not None
            and value != INVALID_HUMIDITY_VALUE
            and 0 <= value < INVALID_HUMIDITY_VALUE
        )

    def _temperature_celsius(self):
        """Return cached temperature in Celsius."""
        if not hasattr(self.endpoint, "temperature"):
            return None

        value = self.endpoint.temperature._attr_cache.get(
            MEASURED_VALUE_ATTR
        )

        if not self._temperature_value_is_valid(value):
            return None

        return value / SCALE

    def _relative_humidity_percent(self):
        """Return cached relative humidity in percent."""
        if not hasattr(self.endpoint, "humidity"):
            return None

        value = self.endpoint.humidity._attr_cache.get(
            MEASURED_VALUE_ATTR
        )

        if not self._humidity_value_is_valid(value):
            return None

        humidity = value / SCALE

        if not 0 <= humidity <= 100:
            return None

        return humidity

    @classmethod
    def calculate_dew_point(cls, temperature, humidity):
        """Calculate dew point using the Magnus formula.

        Args:
            temperature: Temperature in Celsius.
            humidity: Relative humidity in percent (0-100).

        Returns:
            Dew point in Celsius, or None if input is invalid.
        """
        if temperature is None or humidity is None:
            return None

        if not math.isfinite(temperature) or not math.isfinite(humidity):
            return None

        # Dew point requires humidity > 0 because log(0) is undefined.
        if not 0 < humidity <= 100:
            return None

        a = 17.62
        b = 243.12

        try:
            denominator = b + temperature
            if denominator == 0:
                return None

            alpha = math.log(humidity / 100.0)
            alpha += (a * temperature) / denominator

            result = (b * alpha) / (a - alpha)

            return result if math.isfinite(result) else None

        except (ValueError, ZeroDivisionError, OverflowError):
            return None

    @classmethod
    def calculate_saturation_vapor_pressure(cls, temperature):
        """Calculate saturation vapor pressure in hPa.

        Args:
            temperature: Temperature in Celsius.

        Returns:
            Saturation vapor pressure in hPa, or None if input is invalid.
        """
        if temperature is None or not math.isfinite(temperature):
            return None

        try:
            denominator = temperature + 243.12

            if denominator == 0:
                return None

            result = 6.112 * math.exp(
                (17.62 * temperature) / denominator
            )

            if not math.isfinite(result) or result < 0:
                return None

            return result

        except (ValueError, ZeroDivisionError, OverflowError):
            return None

    @classmethod
    def calculate_vapor_pressure_deficit(
        cls,
        saturation_vapor_pressure,
        humidity,
    ):
        """Calculate vapor pressure deficit in hPa.

        Args:
            saturation_vapor_pressure: Saturation vapor pressure in hPa.
            humidity: Relative humidity in percent (0-100).

        Returns:
            Vapor pressure deficit in hPa, or None if input is invalid.
        """
        if saturation_vapor_pressure is None or humidity is None:
            return None

        if not math.isfinite(saturation_vapor_pressure):
            return None

        if not math.isfinite(humidity) or not 0 <= humidity <= 100:
            return None

        result = saturation_vapor_pressure * (1 - humidity / 100.0)

        if not math.isfinite(result) or result < 0:
            return None

        return result

    def _update_scaled_attribute(self, attrid, value, signed=False):
        """Store a calculated value scaled by 100."""
        if value is None or not math.isfinite(value):
            self._attr_cache.pop(attrid, None)
            return

        scaled_value = round(value * SCALE)

        if signed:
            # Avoid the signed int16 invalid value (-32768).
            if not MIN_INT16 < scaled_value <= MAX_INT16:
                self._attr_cache.pop(attrid, None)
                return
        elif not 0 <= scaled_value <= MAX_UINT16:
            self._attr_cache.pop(attrid, None)
            return

        self._update_attribute(attrid, scaled_value)

    def update_calculated_values(self):
        """Update calculated attributes from measured temperature and humidity."""
        temperature = self._temperature_celsius()
        humidity = self._relative_humidity_percent()

        saturation_vapor_pressure = (
            self.calculate_saturation_vapor_pressure(temperature)
        )

        self._update_scaled_attribute(
            self.AttributeDefs.saturation_vapor_pressure.id,
            saturation_vapor_pressure,
        )

        vapor_pressure_deficit = self.calculate_vapor_pressure_deficit(
            saturation_vapor_pressure,
            humidity,
        )

        self._update_scaled_attribute(
            self.AttributeDefs.vapor_pressure_deficit.id,
            vapor_pressure_deficit,
        )

        dew_point = self.calculate_dew_point(temperature, humidity)

        self._update_scaled_attribute(
            self.AttributeDefs.dew_point.id,
            dew_point,
            signed=True,
        )


(
    QuirkBuilder("SONOFF", "SNZB-02M")
    .replaces(CustomSonoffCluster)
    .replaces(SonoffTemperatureCluster)
    .replaces(SonoffRelativeHumidityCluster)
    .adds(SonoffCalculatedClimateCluster)
    .number(
        CustomSonoffCluster.AttributeDefs.temperature_compensation.name,
        CustomSonoffCluster.cluster_id,
        ClusterType.Server,
        1,
        -50.0,
        50.0,
        0.1,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="temperature_compensation",
        device_class=NumberDeviceClass.TEMPERATURE,
        fallback_name="Temperature compensation",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.relative_humidity_compensation.name,
        CustomSonoffCluster.cluster_id,
        ClusterType.Server,
        1,
        -50.0,
        50.0,
        0.1,
        unit=PERCENTAGE,
        multiplier=0.01,
        translation_key="relative_humidity_compensation",
        device_class=NumberDeviceClass.HUMIDITY,
        fallback_name="Relative humidity compensation",
    )
    .number(
        CustomSonoffCluster.AttributeDefs.pressure_compensation.name,
        CustomSonoffCluster.cluster_id,
        ClusterType.Server,
        1,
        -50.0,
        50.0,
        1,
        unit=UnitOfPressure.HPA,
        multiplier=0.01,
        translation_key="pressure_compensation",
        device_class=NumberDeviceClass.ATMOSPHERIC_PRESSURE,
        fallback_name="Pressure compensation",
    )
    .sensor(
        attribute_name=SonoffCalculatedClimateCluster.AttributeDefs.dew_point.name,
        cluster_id=SonoffCalculatedClimateCluster.cluster_id,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="dew_point",
        fallback_name="Dew Point",
    )
    .sensor(
        attribute_name=(
            SonoffCalculatedClimateCluster.AttributeDefs
            .saturation_vapor_pressure.name
        ),
        cluster_id=SonoffCalculatedClimateCluster.cluster_id,
        device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfPressure.HPA,
        multiplier=0.01,
        translation_key="saturation_vapor_pressure",
        fallback_name="SVP",
    )
    .sensor(
        attribute_name=(
            SonoffCalculatedClimateCluster.AttributeDefs
            .vapor_pressure_deficit.name
        ),
        cluster_id=SonoffCalculatedClimateCluster.cluster_id,
        state_class=SensorStateClass.MEASUREMENT,
        unit=UnitOfPressure.HPA,
        multiplier=0.01,
        translation_key="vapor_pressure_deficit",
        fallback_name="VPD",
    )
    .add_to_registry()
)
