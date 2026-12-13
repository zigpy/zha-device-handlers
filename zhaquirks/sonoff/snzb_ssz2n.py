"""Sonoff SNZB-SSZ2N Zigbee soil temperature and moisture sensor."""

from __future__ import annotations

import logging
from typing import Any, Final

import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.measurement import (
    RelativeHumidity,
    SoilMoisture,
    TemperatureMeasurement,
)
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    DataTypeId,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks.builder import (
    PERCENTAGE,
    NumberDeviceClass,
    QuirkBuilder,
    SensorDeviceClass,
    UnitOfTemperature,
)
from zhaquirks.clusters import CustomCluster

LOGGER = logging.getLogger(__name__)


class TemperatureUnit(t.enum16):
    """Display temperature unit."""

    Celsius = 0
    Fahrenheit = 1


class MeasureInterval(t.enum16):
    """Soil measurement interval."""

    Two_minutes = 0
    Five_minutes = 1
    Fifteen_minutes = 2
    Thirty_minutes = 3
    One_hour = 4
    Two_hours = 5


class SonoffSoilCluster(CustomCluster):
    """SONOFF private cluster for SNZB-SSZ2N."""

    cluster_id = 0xFC11
    ep_attribute = "sonoff_soil_cluster"

    class ServerCommandDefs(BaseCommandDefs):
        """Commands accepted by the sensor."""

        refresh_measurements: Final = ZCLCommandDef(
            id=0x00, schema={}, manufacturer_code=None
        )

    async def refresh_measurements(self) -> Any:
        """Send the FC11 refresh command when the HA button is pressed."""
        return await self.command(
            self.ServerCommandDefs.refresh_measurements.id, expect_reply=False
        )

    class AttributeDefs(BaseAttributeDefs):
        """SONOFF private attributes."""

        temperature_unit: Final = ZCLAttributeDef(
            id=0x0007,
            type=TemperatureUnit,
            zcl_type=DataTypeId.uint16,
            manufacturer_code=None,
        )
        temperature_offset: Final = ZCLAttributeDef(
            id=0x2003,
            type=t.int16s,
            manufacturer_code=None,
        )
        humidity_offset: Final = ZCLAttributeDef(
            id=0x2004,
            type=t.int16s,
            manufacturer_code=None,
        )
        measure_interval: Final = ZCLAttributeDef(
            id=0x202D,
            type=MeasureInterval,
            zcl_type=DataTypeId.uint16,
            manufacturer_code=None,
        )
        temperature_threshold_enable: Final = ZCLAttributeDef(
            id=0x202A,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        temperature_threshold_high: Final = ZCLAttributeDef(
            id=0x0003,
            type=t.int16s,
            manufacturer_code=None,
        )
        temperature_threshold_low: Final = ZCLAttributeDef(
            id=0x0004,
            type=t.int16s,
            manufacturer_code=None,
        )
        humidity_threshold_enable: Final = ZCLAttributeDef(
            id=0x202B,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        humidity_threshold_dry: Final = ZCLAttributeDef(
            id=0x0005,
            type=t.uint16_t,
            manufacturer_code=None,
        )
        humidity_threshold_damp: Final = ZCLAttributeDef(
            id=0x0006,
            type=t.uint16_t,
            manufacturer_code=None,
        )
        frost_threshold_enable: Final = ZCLAttributeDef(
            id=0x202C,
            type=t.uint8_t,
            manufacturer_code=None,
        )
        frost_threshold_temperature: Final = ZCLAttributeDef(
            id=0x6002,
            type=t.int16s,
            manufacturer_code=None,
        )
        temperature_threshold_status: Final = ZCLAttributeDef(
            id=0xF001, type=t.CharacterString, access="r", manufacturer_code=None
        )
        humidity_threshold_status: Final = ZCLAttributeDef(
            id=0xF002, type=t.CharacterString, access="r", manufacturer_code=None
        )
        frost_warning_status: Final = ZCLAttributeDef(
            id=0xF003, type=t.CharacterString, access="r", manufacturer_code=None
        )

    _STATUS_ATTRIBUTE_IDS = frozenset(
        (
            AttributeDefs.temperature_threshold_status.id,
            AttributeDefs.humidity_threshold_status.id,
            AttributeDefs.frost_warning_status.id,
        )
    )

    def _set_status(self, attr_def: ZCLAttributeDef, value: str | None) -> None:
        """Update a locally-derived status and always expose an entity state."""
        value = value or "unknown"
        if self.get(attr_def.id) != value:
            super()._update_attribute(attr_def.id, value)

    @staticmethod
    def _is_invalid(value: Any, non_value: Any) -> bool:
        """Return whether a missing or ZCL-invalid value cannot be compared."""
        return value is None or value == non_value

    def _refresh_temperature_status(self) -> None:
        """Recalculate the temperature and frost states from local values."""
        temperature_cluster = getattr(
            self.endpoint, TemperatureMeasurement.ep_attribute, None
        )
        temperature = (
            temperature_cluster.get(
                TemperatureMeasurement.AttributeDefs.measured_value.id
            )
            if temperature_cluster is not None
            else None
        )
        low = self.get(self.AttributeDefs.temperature_threshold_low.id)
        high = self.get(self.AttributeDefs.temperature_threshold_high.id)
        frost = self.get(self.AttributeDefs.frost_threshold_temperature.id)
        enabled = self.get(self.AttributeDefs.temperature_threshold_enable.id)
        frost_enabled = self.get(self.AttributeDefs.frost_threshold_enable.id)

        temperature_status = "disabled" if enabled == 0 else None
        if (
            enabled == 1
            and not self._is_invalid(temperature, foundation.DataType.int16.non_value)
            and not self._is_invalid(low, foundation.DataType.int16.non_value)
            and not self._is_invalid(high, foundation.DataType.int16.non_value)
            and low <= high
        ):
            temperature_status = (
                "cold"
                if temperature < low
                else "hot"
                if temperature > high
                else "normal"
            )

        frost_status = "disabled" if frost_enabled == 0 else None
        if (
            frost_enabled == 1
            and not self._is_invalid(temperature, foundation.DataType.int16.non_value)
            and not self._is_invalid(frost, foundation.DataType.int16.non_value)
        ):
            frost_status = "warning" if temperature < frost else "normal"

        self._set_status(
            self.AttributeDefs.temperature_threshold_status, temperature_status
        )
        self._set_status(self.AttributeDefs.frost_warning_status, frost_status)

    def _refresh_humidity_status(self) -> None:
        """Recalculate the soil moisture state from local values."""
        moisture_cluster = getattr(self.endpoint, SoilMoisture.ep_attribute, None)
        humidity = (
            moisture_cluster.get(SoilMoisture.AttributeDefs.measured_value.id)
            if moisture_cluster is not None
            else None
        )
        dry = self.get(self.AttributeDefs.humidity_threshold_dry.id)
        damp = self.get(self.AttributeDefs.humidity_threshold_damp.id)
        enabled = self.get(self.AttributeDefs.humidity_threshold_enable.id)

        status = "disabled" if enabled == 0 else None
        if (
            enabled == 1
            and not self._is_invalid(humidity, foundation.DataType.uint16.non_value)
            and not self._is_invalid(dry, foundation.DataType.uint16.non_value)
            and not self._is_invalid(damp, foundation.DataType.uint16.non_value)
            and dry <= damp
        ):
            status = "dry" if humidity < dry else "wet" if humidity > damp else "normal"

        self._set_status(self.AttributeDefs.humidity_threshold_status, status)

    def _update_attribute(
        self, attrid: int | t.uint16_t | ZCLAttributeDef, value: Any
    ) -> None:
        """Recalculate statuses when their measurements or settings change."""
        super()._update_attribute(attrid, value)
        attr_id = attrid.id if isinstance(attrid, ZCLAttributeDef) else attrid
        if attr_id in (
            self.AttributeDefs.temperature_threshold_enable.id,
            self.AttributeDefs.temperature_threshold_low.id,
            self.AttributeDefs.temperature_threshold_high.id,
            self.AttributeDefs.frost_threshold_enable.id,
            self.AttributeDefs.frost_threshold_temperature.id,
        ):
            self._refresh_temperature_status()
        elif attr_id in (
            self.AttributeDefs.humidity_threshold_enable.id,
            self.AttributeDefs.humidity_threshold_dry.id,
            self.AttributeDefs.humidity_threshold_damp.id,
        ):
            self._refresh_humidity_status()

    async def read_attributes(
        self,
        attributes: list[int | str | ZCLAttributeDef],
        allow_cache: bool = False,
        only_cache: bool = False,
        manufacturer: int | None = None,
        **kwargs: Any,
    ) -> tuple[dict, dict]:
        """Serve locally-derived status attributes without waking the device."""
        local = {}
        remote = []
        for attr in attributes:
            attr_id = self.find_attribute(attr).id
            if attr_id in self._STATUS_ATTRIBUTE_IDS:
                local[attr] = attr_id
            else:
                remote.append(attr)

        success, failure = {}, {}
        if remote:
            success, failure = await super().read_attributes(
                remote,
                allow_cache=allow_cache,
                only_cache=only_cache,
                manufacturer=manufacturer,
                **kwargs,
            )
        if local:
            self._refresh_temperature_status()
            self._refresh_humidity_status()
            success.update({attr: self.get(attr_id) for attr, attr_id in local.items()})
        return success, failure

    @staticmethod
    def _status_record(status: foundation.Status, attr_id: int) -> list[list]:
        """Create a ZCL write result that identifies the rejected attribute."""
        return [[foundation.WriteAttributesStatusRecord(status=status, attrid=attr_id)]]

    async def _value_for_write(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        attr_def: ZCLAttributeDef,
    ) -> tuple[int | None, foundation.Status | None]:
        """Get a requested, cached, or freshly-read threshold value."""
        for attr, value in attributes.items():
            if self.find_attribute(attr).id == attr_def.id:
                return int(value), None
        non_value = foundation.DataType.from_python_type(attr_def.type).non_value
        value = self.get(attr_def.id)
        if not self._is_invalid(value, non_value):
            return int(value), None
        try:
            success, failure = await self.read_attributes([attr_def])
        except Exception:  # A sleeping device cannot safely validate the write.
            LOGGER.warning(
                "Unable to read %s before validating threshold write", attr_def.name
            )
            return None, foundation.Status.FAILURE
        if attr_def in success:
            value = success[attr_def]
            if not self._is_invalid(value, non_value):
                return int(value), None
            return None, foundation.Status.UNSUPPORTED_ATTRIBUTE
        return None, failure.get(attr_def, foundation.Status.FAILURE)

    async def write_attributes(
        self,
        attributes: dict[str | int | ZCLAttributeDef, Any],
        manufacturer: int | None = None,
        *,
        update_cache: bool = True,
        **kwargs: Any,
    ) -> list[list[foundation.WriteAttributesStatusRecord]]:
        """Reject threshold ranges where the lower limit exceeds the upper limit."""

        attributes = dict(attributes)
        for attr, value in attributes.items():
            attr_id = self.find_attribute(attr).id
            if attr_id == self.AttributeDefs.temperature_offset.id:
                # The device stores hundredths of a degree; align 0.1 C input
                # to a multiple of ten to avoid float conversion truncation.
                attributes[attr] = int(round(int(value) / 10.0) * 10)
            elif attr_id == self.AttributeDefs.humidity_offset.id:
                # The device stores hundredths of a percent; keep one decimal
                # place even if HA's float-to-int conversion truncates a unit.
                attributes[attr] = int(round(int(value) / 10.0) * 10)

        for lower, upper in (
            (
                self.AttributeDefs.temperature_threshold_low,
                self.AttributeDefs.temperature_threshold_high,
            ),
            (
                self.AttributeDefs.humidity_threshold_dry,
                self.AttributeDefs.humidity_threshold_damp,
            ),
        ):
            pending_ids = {self.find_attribute(attr).id for attr in attributes}
            if not pending_ids & {lower.id, upper.id}:
                continue
            lower_value, lower_status = await self._value_for_write(attributes, lower)
            upper_value, upper_status = await self._value_for_write(attributes, upper)
            for status in (lower_status, upper_status):
                if status not in (None, foundation.Status.UNSUPPORTED_ATTRIBUTE):
                    failed_attr = lower if lower.id in pending_ids else upper
                    return self._status_record(status, failed_attr.id)
            if (
                lower_value is not None
                and upper_value is not None
                and lower_value > upper_value
            ):
                failed_attr = lower if lower.id in pending_ids else upper
                return self._status_record(
                    foundation.Status.INVALID_VALUE, failed_attr.id
                )

        result = await super().write_attributes(
            attributes,
            manufacturer=manufacturer,
            update_cache=update_cache,
            **kwargs,
        )
        if not result or not result[0]:
            if attributes:
                return [
                    [
                        foundation.WriteAttributesStatusRecord(
                            status=foundation.Status.FAILURE,
                            attrid=self.find_attribute(attr).id,
                        )
                        for attr in attributes
                    ]
                ]
            return result

        if update_cache:
            successful_ids = {
                record.attrid
                for record in result[0]
                if record.status == foundation.Status.SUCCESS
            }
            if successful_ids & {
                self.AttributeDefs.temperature_threshold_enable.id,
                self.AttributeDefs.temperature_threshold_low.id,
                self.AttributeDefs.temperature_threshold_high.id,
                self.AttributeDefs.frost_threshold_enable.id,
                self.AttributeDefs.frost_threshold_temperature.id,
            }:
                self._refresh_temperature_status()
            if successful_ids & {
                self.AttributeDefs.humidity_threshold_enable.id,
                self.AttributeDefs.humidity_threshold_dry.id,
                self.AttributeDefs.humidity_threshold_damp.id,
            }:
                self._refresh_humidity_status()
        return result


class SonoffTemperatureMeasurement(CustomCluster, TemperatureMeasurement):
    """Recalculate derived temperature states when a report arrives."""

    def _update_attribute(
        self, attrid: int | t.uint16_t | ZCLAttributeDef, value: Any
    ) -> None:
        super()._update_attribute(attrid, value)
        attr_id = attrid.id if isinstance(attrid, ZCLAttributeDef) else attrid
        if attr_id == self.AttributeDefs.measured_value.id:
            custom = getattr(self.endpoint, SonoffSoilCluster.ep_attribute, None)
            if custom is not None:
                custom._refresh_temperature_status()


class SonoffSoilMoisture(CustomCluster, SoilMoisture):
    """Recalculate the derived soil moisture state when a report arrives."""

    def _update_attribute(
        self, attrid: int | t.uint16_t | ZCLAttributeDef, value: Any
    ) -> None:
        super()._update_attribute(attrid, value)
        attr_id = attrid.id if isinstance(attrid, ZCLAttributeDef) else attrid
        if attr_id == self.AttributeDefs.measured_value.id:
            custom = getattr(self.endpoint, SonoffSoilCluster.ep_attribute, None)
            if custom is not None:
                custom._refresh_humidity_status()


(
    QuirkBuilder("SONOFF", "SS-Z2N")
    .applies_to("SONOFF", "SNZB-SSZ2N")
    .replaces(SonoffSoilCluster)
    .replaces(SonoffTemperatureMeasurement)
    .replaces(SonoffSoilMoisture)
    .command_button(
        command_name=SonoffSoilCluster.ServerCommandDefs.refresh_measurements.name,
        cluster_id=SonoffSoilCluster.cluster_id,
        translation_key="snzbssz2n_refresh_measurements",
        fallback_name="Refresh soil temperature and moisture",
    )
    .change_entity_metadata(
        endpoint_id=1,
        cluster_id=SoilMoisture.cluster_id,
        new_device_class=SensorDeviceClass.MOISTURE,
    )
    .prevent_default_entity_creation(
        endpoint_id=1,
        cluster_id=RelativeHumidity.cluster_id,
    )
    .sensor(
        SonoffSoilCluster.AttributeDefs.temperature_threshold_status.name,
        SonoffSoilCluster.cluster_id,
        translation_key="snzbssz2n_temperature_threshold_status",
        fallback_name="Temperature threshold status",
    )
    .sensor(
        SonoffSoilCluster.AttributeDefs.humidity_threshold_status.name,
        SonoffSoilCluster.cluster_id,
        translation_key="snzbssz2n_humidity_threshold_status",
        fallback_name="Soil moisture threshold status",
    )
    .sensor(
        SonoffSoilCluster.AttributeDefs.frost_warning_status.name,
        SonoffSoilCluster.cluster_id,
        translation_key="snzbssz2n_frost_warning_status",
        fallback_name="Frost warning status",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.temperature_offset.name,
        SonoffSoilCluster.cluster_id,
        min_value=-10,
        max_value=10,
        step=0.1,
        mode="box",
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        unit=UnitOfTemperature.CELSIUS,
        multiplier=0.01,
        translation_key="snzbssz2n_temperature_offset",
        fallback_name="Temperature offset",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.humidity_offset.name,
        SonoffSoilCluster.cluster_id,
        min_value=-100,
        max_value=100,
        step=0.1,
        mode="box",
        device_class=NumberDeviceClass.HUMIDITY,
        unit=PERCENTAGE,
        multiplier=0.01,
        translation_key="snzbssz2n_humidity_offset",
        fallback_name="Soil moisture offset",
    )
    .enum(
        SonoffSoilCluster.AttributeDefs.measure_interval.name,
        MeasureInterval,
        SonoffSoilCluster.cluster_id,
        translation_key="snzbssz2n_measure_interval",
        fallback_name="Measure interval",
    )
    .switch(
        SonoffSoilCluster.AttributeDefs.temperature_threshold_enable.name,
        SonoffSoilCluster.cluster_id,
        off_value=0,
        on_value=1,
        translation_key="snzbssz2n_temperature_threshold_enable",
        fallback_name="Temperature threshold enable",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.temperature_threshold_high.name,
        SonoffSoilCluster.cluster_id,
        min_value=-10,
        max_value=60,
        step=1,
        mode="box",
        multiplier=0.01,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="snzbssz2n_temperature_threshold_high",
        fallback_name="Temperature threshold high",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.temperature_threshold_low.name,
        SonoffSoilCluster.cluster_id,
        min_value=-10,
        max_value=60,
        step=1,
        mode="box",
        multiplier=0.01,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="snzbssz2n_temperature_threshold_low",
        fallback_name="Temperature threshold low",
    )
    .switch(
        SonoffSoilCluster.AttributeDefs.humidity_threshold_enable.name,
        SonoffSoilCluster.cluster_id,
        off_value=0,
        on_value=1,
        translation_key="snzbssz2n_humidity_threshold_enable",
        fallback_name="Soil moisture threshold enable",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.humidity_threshold_dry.name,
        SonoffSoilCluster.cluster_id,
        min_value=1,
        max_value=99,
        step=1,
        mode="box",
        multiplier=0.01,
        device_class=NumberDeviceClass.HUMIDITY,
        unit=PERCENTAGE,
        translation_key="snzbssz2n_humidity_threshold_dry",
        fallback_name="Soil moisture threshold low",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.humidity_threshold_damp.name,
        SonoffSoilCluster.cluster_id,
        min_value=1,
        max_value=99,
        step=1,
        mode="box",
        multiplier=0.01,
        device_class=NumberDeviceClass.HUMIDITY,
        unit=PERCENTAGE,
        translation_key="snzbssz2n_humidity_threshold_damp",
        fallback_name="Soil moisture threshold high",
    )
    .switch(
        SonoffSoilCluster.AttributeDefs.frost_threshold_enable.name,
        SonoffSoilCluster.cluster_id,
        off_value=0,
        on_value=1,
        translation_key="snzbssz2n_frost_threshold_enable",
        fallback_name="Frost threshold enable",
    )
    .number(
        SonoffSoilCluster.AttributeDefs.frost_threshold_temperature.name,
        SonoffSoilCluster.cluster_id,
        min_value=-10,
        max_value=20,
        step=1,
        mode="box",
        multiplier=0.01,
        device_class=NumberDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
        translation_key="snzbssz2n_frost_threshold_temperature",
        fallback_name="Frost threshold temperature",
    )
    .add_to_registry()
)
