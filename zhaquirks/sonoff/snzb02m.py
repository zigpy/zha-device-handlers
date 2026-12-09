
"""SONOFF SNZB-02M - Zigbee Temperature, Humidity and Pressure Sensor."""

import math

import zigpy.types as t
from zigpy.quirks import CustomCluster
from zigpy.quirks.v2 import (
    NumberDeviceClass,
    QuirkBuilder,
    SensorDeviceClass,
    SensorStateClass,
)
from zigpy.quirks.v2.homeassistant import (
    PERCENTAGE,
    UnitOfPressure,
    UnitOfTemperature,
)
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.measurement import (
    RelativeHumidity,
    TemperatureMeasurement,
)
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    ZCLAttributeDef,
)

from zhaquirks import LocalDataCluster


MEASURED_VALUE_ATTR = 0x0000

INVALID_TEMPERATURE = -32768
INVALID_HUMIDITY = 0xFFFF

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
    """Temperature cluster updating derived climate values."""

    def _update_attribute(self, attrid, value):
        super()._update_attribute(attrid, value)

        if (
            attrid == self.AttributeDefs.measured_value.id
            and hasattr(
                self.endpoint,
                SonoffCalculatedClimateCluster.ep_attribute,
            )
        ):
            self.endpoint.sonoff_calculated_climate.update_calculated_values()


class SonoffRelativeHumidityCluster(CustomCluster, RelativeHumidity):
    """Humidity cluster updating derived climate values."""

    def _update_attribute(self, attrid, value):
        super()._update_attribute(attrid, value)

        if (
            attrid == self.AttributeDefs.measured_value.id
            and hasattr(
                self.endpoint,
                SonoffCalculatedClimateCluster.ep_attribute,
            )
        ):
            self.endpoint.sonoff_calculated_climate.update_calculated_values()


class SonoffCalculatedClimateCluster(LocalDataCluster):
    """Local cluster exposing calculated climate values."""

    cluster_id = 0xFC12
    ep_attribute = "sonoff_calculated_climate"

    class AttributeDefs(BaseAttributeDefs):
        """Calculated climate attributes."""

        dew_point = ZCLAttributeDef(
            id=0x0000,
            type=t.int16s,
        )

        saturation_vapor_pressure = ZCLAttributeDef(
            id=0x0001,
            type=t.uint16_t,
        )

        vpd = ZCLAttributeDef(
            id=0x0002,
            type=t.uint16_t,
        )

    @staticmethod
    def _temperature_value_is_valid(value):
        """Validate measured temperature."""

        return (
            value is not None
            and value != INVALID_TEMPERATURE
            and MIN_INT16 <= value <= MAX_INT16
        )

    @staticmethod
    def _humidity_value_is_valid(value):
        """Validate measured humidity."""

        return (
            value is not None
            and value != INVALID_HUMIDITY
            and 0 <= value < INVALID_HUMIDITY
        )

    def _temperature_celsius(self):
        """Return temperature in Celsius."""

        if not hasattr(self.endpoint, "temperature"):
            return None

        value = self.endpoint.temperature._attr_cache.get(
            MEASURED_VALUE_ATTR
        )

        if not self._temperature_value_is_valid(value):
            return None

        return value / SCALE

    def _relative_humidity_percent(self):
        """Return relative humidity in percent."""

        if not hasattr(self.endpoint, "humidity"):
            return None

        value = self.endpoint.humidity._attr_cache.get(
            MEASURED_VALUE_ATTR
        )

        if not self._humidity_value_is_valid(value):
            return None

        humidity = value / SCALE

        if humidity > 100:
            return None

        return humidity

    @classmethod
    def calculate_dew_point(cls, temperature, humidity):
        """Calculate dew point using Magnus formula."""

        if temperature is None or humidity is None:
            return None

        # Dew point requires humidity > 0 because log(0) is undefined.
        if not 0 < humidity <= 100:
            return None

        a = 17.62
        b = 243.12

        try:
            alpha = math.log(humidity / 100.0)
            alpha += (a * temperature) / (b + temperature)

            result = (b * alpha) / (a - alpha)

            return result if math.isfinite(result) else None

        except (
            ValueError,
            ZeroDivisionError,
            OverflowError,
        ):
            return None

    @classmethod
    def calculate_saturation_vapor_pressure(cls, temperature):
        """Calculate saturation vapor pressure in hPa."""

        if temperature is None:
            return None

        try:
            denominator = temperature + 243.12

            if denominator == 0:
                return None

            result = 6.112 * math.exp(
                (17.62 * temperature) / denominator
            )

            return result if math.isfinite(result) else None

        except (
            ValueError,
            ZeroDivisionError,
            OverflowError,
        ):
            return None

    @classmethod
    def calculate_vpd(cls, temperature, humidity):
        """Calculate vapor pressure deficit in hPa before scaling."""

        if temperature is None or humidity is None:
            return None

        if not 0 <= humidity <= 100:
            return None

        saturation_pressure = cls.calculate_saturation_vapor_pressure(
            temperature
        )

        if saturation_pressure is None:
            return None

        actual_pressure = saturation_pressure * humidity / 100.0
        result = saturation_pressure - actual_pressure

        return result if math.isfinite(result) else None

    def _update_scaled_attribute(
        self,
        attribute_id,
        value,
        *,
        signed=False,
    ):
        """Store scaled attribute after range validation."""

        if value is None or not math.isfinite(value):
            return

        scaled = round(value * SCALE)

        if signed:
            # Avoid using the invalid temperature sentinel.
            if not MIN_INT16 < scaled <= MAX_INT16:
                return
        elif not 0 <= scaled <= MAX_UINT16:
            return

        self._update_attribute(attribute_id, scaled)

    def update_calculated_values(self):
        """Refresh calculated climate attributes."""

        temperature = self._temperature_celsius()
        humidity = self._relative_humidity_percent()

        self._update_scaled_attribute(
            self.AttributeDefs.saturation_vapor_pressure.id,
            self.calculate_saturation_vapor_pressure(temperature),
        )

        self._update_scaled_attribute(
            self.AttributeDefs.dew_point.id,
            self.calculate_dew_point(
                temperature,
                humidity,
            ),
            signed=True,
        )

        # VPD is calculated in hPa, stored as centi-hPa,
        # and exposed to Home Assistant as kPa.
        self._update_scaled_attribute(
            self.AttributeDefs.vpd.id,
            self.calculate_vpd(
                temperature,
                humidity,
            ),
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
        fallback_name="Saturation Vapor Pressure",
    )
    .sensor(
        attribute_name=SonoffCalculatedClimateCluster.AttributeDefs.vpd.name,
        cluster_id=SonoffCalculatedClimateCluster.cluster_id,
        device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        unit="kPa",
        multiplier=0.001,
        translation_key="vapor_pressure_deficit",
        fallback_name="Vapor Pressure Deficit (VPD)",
    )
    .add_to_registry()
)
