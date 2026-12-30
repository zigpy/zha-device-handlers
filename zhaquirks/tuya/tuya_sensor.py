"""Tuya temp and humidity sensors."""

import datetime

import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import PowerConfiguration
from zigpy.zcl.clusters.measurement import RelativeHumidity, TemperatureMeasurement

from zhaquirks.builder import (
    LIGHT_LUX,
    PERCENTAGE,
    BinarySensorDeviceClass,
    EntityPlatform,
    EntityType,
    NumberDeviceClass,
    UnitOfTemperature,
    UnitOfTime,
)
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import BatterySize
from zhaquirks.tuya import (
    TUYA_SET_TIME,
    TuyaPowerConfigurationCluster2AAA,
    TuyaTimePayload,
)
from zhaquirks.tuya.builder import TuyaQuirkBuilder, TuyaTemperatureMeasurement
from zhaquirks.tuya.mcu import TuyaMCUCluster


class TuyaTempUnitConvert(t.enum8):
    """Tuya temperature unit convert enum."""

    Celsius = 0x00
    Fahrenheit = 0x01


class TuyaSoilWaterWarning(t.enum8):
    """Tuya soil sensor water shortage warning enum."""

    Normal = 0x00
    Alarm = 0x01


class TuyaSoilLightLevel(t.enum8):
    """Tuya soil sensor light level enum."""

    Lowest = 0x00
    Low = 0x01
    Normal = 0x02
    High = 0x03
    Highest = 0x04


class TuyaNousTempHumiAlarm(t.enum8):
    """Tuya temperature and humidity alarm enum."""

    LowerAlarm = 0x00
    UpperAlarm = 0x01
    Canceled = 0x02


class NoManufTimeTuyaMCUCluster(TuyaMCUCluster):
    """Tuya Manufacturer Cluster with set_time mod."""

    set_time_offset = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
    set_time_local_offset = datetime.datetime(1970, 1, 1)

    class ServerCommandDefs(TuyaMCUCluster.ServerCommandDefs):
        """Server command definitions."""

        set_time = foundation.ZCLCommandDef(
            id=TUYA_SET_TIME,
            schema={"time": TuyaTimePayload},
            is_manufacturer_specific=False,
        )


(
    TuyaQuirkBuilder("_TZE200_bjawzodf", "TS0601")
    .applies_to("_TZE200_zl1kmjqx", "TS0601")
    .applies_to("_TZE284_9ern5sfh", "TS0601")
    # Not using tuya_temperature because device reports negative values incorrectly
    .tuya_dp(
        dp_id=1,
        ep_attribute=TuyaTemperatureMeasurement.ep_attribute,
        attribute_name=TuyaTemperatureMeasurement.AttributeDefs.measured_value.name,
        converter=lambda x: (x - 0xFFFF if x > 0x2000 else x) * 10,
    )
    .adds(TuyaTemperatureMeasurement)
    .tuya_humidity(dp_id=2, scale=10)
    .tuya_battery(dp_id=4)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE200_bq5c8xfe", "TS0601")
    .applies_to("_TZE200_vs0skpuc", "TS0601")
    .applies_to("_TZE200_qyflbnbj", "TS0601")
    .applies_to("_TZE284_qyflbnbj", "TS0601")
    .applies_to("_TZE200_44af8vyi", "TS0601")
    # Not using tuya_temperature because device reports negative values incorrectly
    .tuya_dp(
        dp_id=1,
        ep_attribute=TuyaTemperatureMeasurement.ep_attribute,
        attribute_name=TuyaTemperatureMeasurement.AttributeDefs.measured_value.name,
        converter=lambda x: (x - 0xFFFF if x > 0x2000 else x) * 10,
    )
    .adds(TuyaTemperatureMeasurement)
    .tuya_humidity(dp_id=2)
    .tuya_battery(dp_id=4)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE200_a8sdabtg", "TS0601")  # Variant without screen, round
    .applies_to("_TZE200_qoy0ekbd", "TS0601")
    .applies_to("_TZE200_znbl8dj5", "TS0601")
    .applies_to("_TZE200_zppcgbdj", "TS0601")
    .applies_to("_TZE204_s139roas", "TS0601")
    .applies_to("_TZE200_s1xgth2u", "TS0601")  # Nedis ZBSC30WT
    .tuya_temperature(dp_id=1, scale=10)
    .adds(TuyaTemperatureMeasurement)
    .tuya_humidity(dp_id=2)
    .tuya_battery(dp_id=4)
    .skip_configuration()
    .add_to_registry()
)


# TH01Z - Temperature and humidity sensor with clock
(
    TuyaQuirkBuilder("_TZE200_lve3dvpy", "TS0601")
    .applies_to("_TZE200_c7emyjom", "TS0601")
    .applies_to("_TZE200_locansqn", "TS0601")
    .applies_to("_TZE200_qrztc3ev", "TS0601")
    .applies_to("_TZE200_snloy4rw", "TS0601")
    .applies_to("_TZE200_eanjj2pa", "TS0601")
    .applies_to("_TZE200_ydrdfkim", "TS0601")
    .applies_to("_TZE284_locansqn", "TS0601")
    .applies_to("_TZE200_w6n8jeuu", "TS0601")
    .applies_to("_TZE200_vvmbj46n", "TS0601")
    .applies_to("_TZE284_vvmbj46n", "TS0601")
    .applies_to("_TZE284_4dosadbh", "TS0601")
    .tuya_temperature(dp_id=1, scale=10)
    .tuya_humidity(dp_id=2)
    .tuya_battery(dp_id=4)
    .tuya_number(
        dp_id=17,
        attribute_name="temperature_report_interval",
        type=t.uint16_t,
        device_class=NumberDeviceClass.DURATION,
        unit=UnitOfTime.MINUTES,
        min_value=5,
        max_value=120,
        step=5,
        entity_type=EntityType.CONFIG,
        translation_key="temperature_report_interval",
        fallback_name="Temperature report interval",
    )
    .tuya_number(
        dp_id=18,
        attribute_name="humidity_report_interval",
        type=t.uint16_t,
        device_class=NumberDeviceClass.DURATION,
        unit=UnitOfTime.MINUTES,
        min_value=5,
        max_value=120,
        step=5,
        entity_type=EntityType.CONFIG,
        translation_key="humidity_report_interval",
        fallback_name="Humidity report interval",
    )
    .tuya_enum(
        dp_id=9,
        attribute_name="display_unit",
        enum_class=TuyaTempUnitConvert,
        entity_type=EntityType.CONFIG,
        translation_key="display_unit",
        fallback_name="Display unit",
    )
    .tuya_enum(
        dp_id=14,
        attribute_name="temperature_alarm",
        enum_class=TuyaNousTempHumiAlarm,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="temperature_alarm",
        fallback_name="Temperature alarm",
    )
    .tuya_number(
        dp_id=10,
        attribute_name="alarm_temperature_max",
        type=t.uint16_t,
        unit=UnitOfTemperature.CELSIUS,
        min_value=-20,
        max_value=60,
        step=1,
        multiplier=0.1,
        entity_type=EntityType.CONFIG,
        translation_key="alarm_temperature_max",
        fallback_name="Alarm temperature max",
    )
    .tuya_number(
        dp_id=11,
        attribute_name="alarm_temperature_min",
        type=t.uint16_t,
        unit=UnitOfTemperature.CELSIUS,
        min_value=-20,
        max_value=60,
        step=1,
        multiplier=0.1,
        entity_type=EntityType.CONFIG,
        translation_key="alarm_temperature_min",
        fallback_name="Alarm temperature min",
    )
    .tuya_number(
        dp_id=19,
        attribute_name="temperature_sensitivity",
        type=t.uint16_t,
        unit=UnitOfTemperature.CELSIUS,
        min_value=0.1,
        max_value=50,
        step=0.1,
        multiplier=0.1,
        entity_type=EntityType.CONFIG,
        translation_key="temperature_sensitivity",
        fallback_name="Temperature sensitivity",
    )
    .tuya_enum(
        dp_id=15,
        attribute_name="humidity_alarm",
        enum_class=TuyaNousTempHumiAlarm,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="humidity_alarm",
        fallback_name="Humidity alarm",
    )
    .tuya_number(
        dp_id=12,
        attribute_name="alarm_humidity_max",
        type=t.uint16_t,
        unit=PERCENTAGE,
        min_value=0,
        max_value=100,
        step=1,
        entity_type=EntityType.CONFIG,
        translation_key="alarm_humidity_max",
        fallback_name="Alarm humidity max",
    )
    .tuya_number(
        dp_id=13,
        attribute_name="alarm_humidity_min",
        type=t.uint16_t,
        unit=PERCENTAGE,
        min_value=0,
        max_value=100,
        step=1,
        entity_type=EntityType.CONFIG,
        translation_key="alarm_humidity_min",
        fallback_name="Alarm humidity min",
    )
    .tuya_number(
        dp_id=20,
        attribute_name="humidity_sensitivity",
        type=t.uint16_t,
        unit=PERCENTAGE,
        min_value=1,
        max_value=100,
        step=1,
        entity_type=EntityType.CONFIG,
        translation_key="humidity_sensitivity",
        fallback_name="Humidity sensitivity",
    )
    .tuya_enchantment(data_query_spell=True)
    .skip_configuration()
    .add_to_registry(replacement_cluster=NoManufTimeTuyaMCUCluster)
)


(
    TuyaQuirkBuilder("_TZE284_aao3yzhs", "TS0601")
    .applies_to("_TZE284_sgabhwa6", "TS0601")
    .applies_to("_TZE284_ap9owrsa", "TS0601")  # Novadigital SG-ZB
    .applies_to("_TZE284_awepdiwi", "TS0601")  # Solar powered
    .applies_to("_TZE284_33bwcga2", "TS0601")  # iHseno
    .applies_to("_TZE284_tgrzpqf4", "TS0601")
    .applies_to("_TZE284_2nhqasjh", "TS0601")  # Smart Soil Sensor
    .applies_to("_TZE2841000000_tgrzpqf4", "TS0601")
    .tuya_temperature(dp_id=5, scale=10)
    .tuya_battery(dp_id=15)
    .tuya_soil_moisture(dp_id=3)
    .skip_configuration()
    .add_to_registry()
)


(
    # Same datapoints as the aao3yzhs group above, but powered by 2x AAA.
    TuyaQuirkBuilder("_TZE284_nhgdf6qr", "TS0601")  # Giex GX04
    .applies_to(
        "_TZE2841000000_nhgdf6qr", "TS0601"
    )  # Giex GX04, corrupted manufacturer ID
    .tuya_temperature(dp_id=5, scale=10)
    .tuya_battery(dp_id=15, battery_type=BatterySize.AAA)
    .tuya_soil_moisture(dp_id=3)
    .skip_configuration()
    .add_to_registry()
)


(
    # Battery is a 3-tier enum on dp=14, not a percentage on dp=15 like the
    # aao3yzhs group above.
    TuyaQuirkBuilder("_TZE284_0ints6wl", "TS0601")
    .applies_to("_TZE2841000000_0ints6wl", "TS0601")
    .tuya_temperature(dp_id=5, scale=10)
    .tuya_soil_moisture(dp_id=3)
    .tuya_humidity(dp_id=101)
    .tuya_illuminance(dp_id=102)
    .tuya_dp(
        dp_id=14,
        ep_attribute=TuyaPowerConfigurationCluster2AAA.ep_attribute,
        attribute_name="battery_percentage_remaining",
        # Low/Middle/High (raw 0/1/2) -> 20/60/100%, in half-percent units.
        converter=lambda x: {0: 40, 1: 120, 2: 200}.get(x, 0),
    )
    .adds(TuyaPowerConfigurationCluster2AAA)
    .tuya_enum(
        dp_id=111,
        attribute_name="water_warning",
        enum_class=TuyaSoilWaterWarning,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="water_warning",
        fallback_name="Water warning",
    )
    .tuya_number(
        dp_id=103,
        attribute_name="soil_sampling_interval",
        type=t.uint32_t,
        unit=UnitOfTime.SECONDS,
        min_value=5,
        max_value=3600,
        step=1,
        device_class=NumberDeviceClass.DURATION,
        translation_key="soil_sampling_interval",
        fallback_name="Soil sampling interval",
    )
    .tuya_number(
        dp_id=104,
        attribute_name="soil_moisture_calibration",
        type=t.int32s,
        unit=PERCENTAGE,
        min_value=-30,
        max_value=30,
        step=1,
        translation_key="soil_moisture_calibration",
        fallback_name="Soil moisture calibration",
    )
    .tuya_number(
        dp_id=105,
        attribute_name="humidity_calibration",
        type=t.int32s,
        unit=PERCENTAGE,
        min_value=-30,
        max_value=30,
        step=1,
        translation_key="humidity_offset",
        fallback_name="Humidity offset",
    )
    .tuya_number(
        dp_id=106,
        attribute_name="illuminance_calibration",
        type=t.int32s,
        unit=LIGHT_LUX,
        min_value=-1000,
        max_value=1000,
        step=1,
        translation_key="illuminance_calibration",
        fallback_name="Illuminance calibration",
    )
    .tuya_number(
        dp_id=107,
        attribute_name="temperature_calibration",
        type=t.int32s,
        unit=UnitOfTemperature.CELSIUS,
        min_value=-2.0,
        max_value=2.0,
        step=0.1,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        multiplier=0.1,
        translation_key="temperature_offset",
        fallback_name="Temperature offset",
    )
    .tuya_number(
        dp_id=110,
        attribute_name="soil_warning_threshold",
        type=t.uint32_t,
        unit=PERCENTAGE,
        min_value=0,
        max_value=100,
        step=1,
        device_class=NumberDeviceClass.MOISTURE,
        translation_key="soil_warning_threshold",
        fallback_name="Soil warning threshold",
    )
    .tuya_enchantment(data_query_spell=True)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE284_nt4pquef", "TS0601")  # SG502Z
    .tuya_temperature(dp_id=5, scale=10)
    .tuya_enum(
        dp_id=2,
        attribute_name="light_level",
        enum_class=TuyaSoilLightLevel,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="light_level",
        fallback_name="Light level",
    )
    .tuya_soil_moisture(dp_id=3)
    .tuya_enum(
        dp_id=9,
        attribute_name="display_unit",
        enum_class=TuyaTempUnitConvert,
        entity_type=EntityType.CONFIG,
        translation_key="display_unit",
        fallback_name="Display unit",
    )
    .tuya_battery(dp_id=15)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE284_rqcuwlsa", "TS0601")  # NEO NAS-STH02B2
    .tuya_battery(dp_id=15)
    .tuya_electrical_conductivity(dp_id=1)
    .tuya_soil_moisture(dp_id=3)
    .tuya_temperature(dp_id=5, scale=10)
    .tuya_enchantment(data_query_spell=True)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE200_myd45weu", "TS0601")
    .applies_to("_TZE200_ga1maeof", "TS0601")
    .applies_to("_TZE200_9cqcpkgb", "TS0601")
    .applies_to("_TZE204_myd45weu", "TS0601")
    .applies_to("_TZE284_myd45weu", "TS0601")
    .applies_to("_TZE200_2se8efxh", "TS0601")  # Immax Neo
    .applies_to("_TZE284_oitavov2", "TS0601")
    .tuya_temperature(dp_id=5)
    .tuya_battery(dp_id=15)
    .tuya_soil_moisture(dp_id=3)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE200_upagmta9", "TS0601")
    .applies_to("_TZE204_upagmta9", "TS0601")
    .applies_to("_TZE200_cirvgep4", "TS0601")
    .applies_to("_TZE204_cirvgep4", "TS0601")
    .applies_to("_TZE204_jygvp6fk", "TS0601")
    .applies_to("_TZE200_yjjdcqsq", "TS0601")
    .applies_to("_TZE204_yjjdcqsq", "TS0601")
    .applies_to("_TZE284_yjjdcqsq", "TS0601")
    .applies_to("_TZE200_9yapgbuv", "TS0601")
    .applies_to("_TZE204_9yapgbuv", "TS0601")
    .applies_to("_TZE284_9yapgbuv", "TS0601")
    .applies_to("_TZE200_utkemkbs", "TS0601")
    .applies_to("_TZE204_utkemkbs", "TS0601")
    .applies_to("_TZE284_utkemkbs", "TS0601")
    .applies_to("_TZE204_ksz749x8", "TS0601")
    .applies_to("_TZE284_upagmta9", "TS0601")
    .applies_to("_TZE204_1wnh8bqp", "TS0601")
    .applies_to("_TZE284_1wnh8bqp", "TS0601")
    .applies_to("_TZE204_kwi6bbk4", "TS0601")
    .tuya_temperature(dp_id=1, scale=10)
    .tuya_humidity(dp_id=2)
    .tuya_dp(
        dp_id=3,
        ep_attribute=TuyaPowerConfigurationCluster2AAA.ep_attribute,
        attribute_name="battery_percentage_remaining",
        converter=lambda x: {0: 50, 1: 100, 2: 200}[x],
    )
    .tuya_enum(
        dp_id=9,
        attribute_name="display_unit",
        enum_class=TuyaTempUnitConvert,
        entity_type=EntityType.CONFIG,
        translation_key="display_unit",
        fallback_name="Display unit",
    )
    .adds(TuyaPowerConfigurationCluster2AAA)
    .tuya_enchantment(data_query_spell=True)
    .skip_configuration()
    .add_to_registry()
)


class AY303ZRelativeHumidity(CustomCluster, RelativeHumidity):
    """Ignore native humidity reports, which contain soil moisture."""

    def handle_cluster_general_request(
        self,
        hdr: foundation.ZCLHeader,
        args: list,
        *,
        dst_addressing: t.AddrMode | None = None,
    ) -> None:
        """Ignore misleading native humidity reports."""
        if hdr.command_id == foundation.GeneralCommand.Report_Attributes:
            if not hdr.frame_control.disable_default_response:
                self.send_default_rsp(hdr, foundation.Status.SUCCESS)
            return

        super().handle_cluster_general_request(hdr, args, dst_addressing=dst_addressing)


(
    TuyaQuirkBuilder("AOYAN  ", "AY-303Z")
    .replaces(AY303ZRelativeHumidity)
    .tuya_dp(
        dp_id=5,
        ep_attribute=TemperatureMeasurement.ep_attribute,
        attribute_name=TemperatureMeasurement.AttributeDefs.measured_value.name,
        converter=lambda x: x * 10,
    )
    .tuya_dp(
        dp_id=109,
        ep_attribute=RelativeHumidity.ep_attribute,
        attribute_name=RelativeHumidity.AttributeDefs.measured_value.name,
        converter=lambda x: x * 100,
    )
    .tuya_dp(
        dp_id=15,
        ep_attribute=PowerConfiguration.ep_attribute,
        attribute_name=(
            PowerConfiguration.AttributeDefs.battery_percentage_remaining.name
        ),
        converter=lambda x: x * 2,
    )
    .tuya_soil_moisture(dp_id=3)
    .tuya_binary_sensor(
        dp_id=106,
        attribute_name="dry",
        entity_type=EntityType.STANDARD,
        device_class=BinarySensorDeviceClass.PROBLEM,
        translation_key="dry",
        fallback_name="Dry",
    )
    .tuya_enum(
        dp_id=9,
        attribute_name="temperature_unit",
        enum_class=TuyaTempUnitConvert,
        entity_type=EntityType.CONFIG,
        translation_key="temperature_unit",
        fallback_name="Temperature unit",
    )
    .tuya_number(
        dp_id=104,
        attribute_name="temperature_calibration",
        type=t.int32s,
        min_value=-2,
        max_value=2,
        step=0.1,
        multiplier=0.1,
        unit=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE_DELTA,
        entity_type=EntityType.CONFIG,
        translation_key="temperature_offset",
        fallback_name="Temperature offset",
    )
    .tuya_number(
        dp_id=105,
        attribute_name="humidity_calibration",
        type=t.int32s,
        min_value=-30,
        max_value=30,
        step=1,
        unit=PERCENTAGE,
        entity_type=EntityType.CONFIG,
        translation_key="humidity_offset",
        fallback_name="Humidity offset",
    )
    .tuya_number(
        dp_id=102,
        attribute_name="soil_calibration",
        type=t.int32s,
        min_value=-30,
        max_value=30,
        step=1,
        unit=PERCENTAGE,
        entity_type=EntityType.CONFIG,
        translation_key="soil_moisture_calibration",
        fallback_name="Soil moisture calibration",
    )
    .tuya_number(
        dp_id=111,
        attribute_name="temperature_sampling",
        type=t.uint32_t,
        min_value=5,
        max_value=3600,
        step=1,
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        entity_type=EntityType.CONFIG,
        translation_key="temperature_sampling_interval",
        fallback_name="Temperature and humidity sampling interval",
    )
    .tuya_number(
        dp_id=112,
        attribute_name="soil_sampling",
        type=t.uint32_t,
        min_value=5,
        max_value=3600,
        step=1,
        unit=UnitOfTime.SECONDS,
        device_class=NumberDeviceClass.DURATION,
        entity_type=EntityType.CONFIG,
        translation_key="soil_sampling_interval",
        fallback_name="Soil sampling interval",
    )
    .tuya_number(
        dp_id=110,
        attribute_name="soil_warning",
        type=t.uint16_t,
        min_value=0,
        max_value=100,
        step=1,
        unit=PERCENTAGE,
        device_class=NumberDeviceClass.MOISTURE,
        entity_type=EntityType.CONFIG,
        translation_key="soil_warning_threshold",
        fallback_name="Soil warning threshold",
    )
    .skip_configuration()
    .add_to_registry()
)
