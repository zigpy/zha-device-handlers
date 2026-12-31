"""Smoke Sensor."""

from collections import deque
from time import monotonic

from zigpy.exceptions import ZigbeeException
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import OnOff, Time
from zigpy.zcl.clusters.lightlink import LightLink
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.foundation import BaseAttributeDefs, ZCLAttributeAccess, ZCLAttributeDef

from zhaquirks import LocalDataCluster
from zhaquirks.builder import (
    BinarySensorDeviceClass,
    EntityPlatform,
    EntityType,
    QuirkBuilder,
)
from zhaquirks.tuya import (
    TUYA_ACTIVE_STATUS_RPT,
    TUYA_CLUSTER_ID,
    TUYA_GET_DATA,
    TUYA_MCU_VERSION_RSP,
    TUYA_QUERY_DATA,
    TUYA_SET_DATA_RESPONSE,
    BatterySize,
    TuyaManufClusterAttributes,
    TuyaPowerConfigurationCluster2AAA,
)
from zhaquirks.tuya.builder import TuyaIasFire, TuyaQuirkBuilder
from zhaquirks.tuya.mcu import TuyaMCUCluster


class TuyaSensitivityMode(t.enum8):
    """Tuya sensitivity mode enum."""

    Low = 0x00
    Medium = 0x01
    High = 0x02


class TuyaSmokeState(t.enum8):
    """Tuya smoke state enum."""

    Alarm = 0x00
    Normal = 0x01
    Detecting = 0x02
    Unknown = 0x03


class TuyaIasZone(LocalDataCluster, IasZone):
    """IAS Zone."""

    _CONSTANT_ATTRIBUTES = {
        IasZone.AttributeDefs.zone_type.id: IasZone.ZoneType.Fire_Sensor
    }


class TuyaSmokeDetectorCluster(TuyaManufClusterAttributes):
    """Manufacturer Specific Cluster of the TS0205 smoke detector."""

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions."""

        smoke_detected = ZCLAttributeDef(
            id=0x0401,  # [0]/[1] [Detected]/[Clear]
            type=t.uint8_t,
            is_manufacturer_specific=True,
        )

    def _update_attribute(self, attrid, value):
        super()._update_attribute(attrid, value)
        if attrid == self.AttributeDefs.smoke_detected.id:
            self.endpoint.ias_zone.update_attribute(
                IasZone.AttributeDefs.zone_status.id,
                IasZone.ZoneStatus.Alarm_1 if value == 0 else 0,
            )


class MoesCOState(t.enum8):
    """MOES carbon monoxide detection state."""

    Alarm = 0x00
    Normal = 0x01
    Unknown = 0xFF  # Local initial value, not a documented wire value.


class MoesCheckingResult(t.enum8):
    """MOES detector self-test result."""

    Checking = 0x00
    Check_success = 0x01
    Check_failure = 0x02
    Others = 0x03


class MoesBatteryState(t.enum8):
    """MOES battery level category, not a percentage."""

    Low = 0x00
    High = 0x01
    Unknown = 0xFF  # Local initial value.


def _moes_alarm_state(value: int) -> bool | None:
    """Convert alarm and battery states, preserving unknown values."""
    return {0: True, 1: False}.get(int(value))


class MoesSmokeCOCluster(TuyaMCUCluster):
    """Query the MOES detector on wake-up until valid states are received."""

    _QUERY_MIN_INTERVAL = 30
    _QUERY_WINDOW = 300
    _QUERY_MAX_ATTEMPTS = 2

    def __init__(self, *args, **kwargs):
        """Track query attempts and reports received in the current session."""
        super().__init__(*args, **kwargs)
        self._query_attempts: deque[float] = deque()
        self._query_pending = False
        # Restored attribute values are not fresh reports from the device.
        self._confirmed: set[int] = set()

    def _needs_refresh(self):
        return (
            not {1, 18}.issubset(self._confirmed)
            or self.get("smoke_state") != TuyaSmokeState.Normal
            or self.get("co_state") != MoesCOState.Normal
        )

    def _battery_needs_refresh(self):
        return 14 not in self._confirmed or self.get("battery_state") not in (0, 1)

    def _reserve_query(self, reason):
        now = monotonic()
        while (
            self._query_attempts and now - self._query_attempts[0] >= self._QUERY_WINDOW
        ):
            self._query_attempts.popleft()
        if self._query_pending or len(self._query_attempts) >= self._QUERY_MAX_ATTEMPTS:
            return False
        if (
            self._query_attempts
            and now - self._query_attempts[-1] < self._QUERY_MIN_INTERVAL
        ):
            return False
        self._query_pending = True
        self._query_attempts.append(now)
        self.debug("Requesting Tuya status: %s", reason)
        return True

    async def apply_custom_configuration(self, *args, **kwargs):
        """Request initial status when custom configuration is applied."""
        await super().apply_custom_configuration(*args, **kwargs)
        if self._reserve_query("configuration"):
            await self._query_status()

    async def _query_status(self):
        try:
            await self.command(TUYA_QUERY_DATA, expect_reply=False)
        except (TimeoutError, ZigbeeException) as exc:
            self.debug("Tuya status query failed: %s", exc)
        finally:
            self._query_pending = False

    def handle_cluster_request(self, hdr, args, *, dst_addressing=None):
        """Process Tuya reports and query missing states on device wake-up."""
        super().handle_cluster_request(hdr, args, dst_addressing=dst_addressing)
        if hdr.direction != foundation.Direction.Server_to_Client:
            return
        cmd = hdr.command_id
        if cmd in (TUYA_GET_DATA, TUYA_SET_DATA_RESPONSE, TUYA_ACTIVE_STATUS_RPT):
            datapoints = getattr(args[0], "datapoints", ()) if args else ()
            for point in datapoints:
                dp = int(point.dp)
                if dp in (1, 18):
                    name = "smoke_state" if dp == 1 else "co_state"
                    if self.get(name) in (0, 1):
                        self._confirmed.add(dp)
                elif dp == 14:
                    raw = point.data.payload
                    if raw in (0, 1) and self.get("battery_state") == raw:
                        self._confirmed.add(14)
                    else:
                        self._confirmed.discard(14)
        elif cmd != TUYA_MCU_VERSION_RSP:
            return

        # Incoming frames provide an opportunity to query a sleepy device.
        # Do not poll periodically, write datapoints, or synthesize normal states.
        if (
            self._needs_refresh()
            and self._reserve_query(f"incoming 0x{int(cmd):02x}")
            or self._battery_needs_refresh()
            and self._reserve_query("battery state")
        ):
            self.create_catching_task(self._query_status())

    def get(self, key, default=None):
        """Keep unreported alarm and battery states unknown."""
        value = super().get(key, default)
        if value is not None:
            return value
        # Local sentinels avoid interpreting missing reports as normal readings.
        defaults = {"smoke_state": 3, "co_state": 255, "battery_state": 255}
        if isinstance(key, int) and key in self.attributes:
            key = self.attributes[key].name
        return defaults.get(key, value)


(
    QuirkBuilder("_TZ3210_up3pngle", "TS0205")
    .removes(LightLink.cluster_id)
    .removes(OnOff.cluster_id)
    .removes(Time.cluster_id)
    .replaces(TuyaIasZone)
    .replaces(TuyaSmokeDetectorCluster)
    .add_to_registry()
)

(
    TuyaQuirkBuilder("_TZE200_aycxwiau", "TS0601")
    .applies_to("_TZE200_dq1mfjug", "TS0601")
    .applies_to("_TZE200_m9skfctm", "TS0601")
    .applies_to("_TZE200_rccxox8p", "TS0601")
    .applies_to("_TZE284_rccxox8p", "TS0601")
    .applies_to("_TZE200_vzekyi4c", "TS0601")
    .applies_to("_TZE204_vawy74yh", "TS0601")
    .tuya_smoke(dp_id=1)
    .skip_configuration()
    .add_to_registry()
)

(
    TuyaQuirkBuilder("_TZE200_0zaf1cr8", "TS0601")
    .applies_to("_TZE284_0zaf1cr8", "TS0601")
    .tuya_smoke(dp_id=1)
    .tuya_binary_sensor(
        dp_id=14,
        attribute_name="battery_low",
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_type=EntityType.DIAGNOSTIC,
        fallback_name="Battery low",
    )
    .tuya_battery(dp_id=15, battery_type=BatterySize.CR123A, battery_qty=1)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE284_n4ttsck2", "TS0601")
    .tuya_smoke(dp_id=1)
    .tuya_battery(dp_id=15, battery_type=BatterySize.CR123A, battery_qty=1)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE204_ntcy3xu1", "TS0601")
    .applies_to("_TZE200_ntcy3xu1", "TS0601")
    .tuya_smoke(dp_id=1)
    .tuya_binary_sensor(
        dp_id=4,
        attribute_name="tamper",
        device_class=BinarySensorDeviceClass.TAMPER,
        entity_type=EntityType.DIAGNOSTIC,
        fallback_name="Tamper",
    )
    .tuya_dp(
        dp_id=14,
        ep_attribute=TuyaPowerConfigurationCluster2AAA.ep_attribute,
        attribute_name="battery_percentage_remaining",
        converter=lambda x: {0: 10, 1: 80, 2: 200}[x],
    )
    .adds(TuyaPowerConfigurationCluster2AAA)
    .skip_configuration()
    .add_to_registry()
)


(
    TuyaQuirkBuilder("_TZE204_kgaxpvxr", "TS0601")
    .tuya_ias(
        dp_id=1,
        ias_cfg=TuyaIasFire,
        converter=lambda x: (
            IasZone.ZoneStatus.Alarm_1 if x == TuyaSmokeState.Alarm else 0
        ),
    )
    .tuya_battery(dp_id=15, battery_type=BatterySize.CR123A, battery_qty=1)
    .tuya_switch(
        dp_id=16,
        attribute_name="silence_alarm",
        translation_key="silence_alarm",
        fallback_name="Silence alarm",
    )
    # The device reports True for a passed self test, so invert it for PROBLEM
    .tuya_dp_attribute(
        dp_id=101,
        attribute_name="self_test_result",
        type=t.Bool,
        access=ZCLAttributeAccess.Read | ZCLAttributeAccess.Report,
    )
    .binary_sensor(
        attribute_name="self_test_result",
        cluster_id=TUYA_CLUSTER_ID,
        attribute_converter=lambda x: not x,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_type=EntityType.DIAGNOSTIC,
        fallback_name="Self test result",
    )
    .tuya_enum(
        dp_id=102,
        attribute_name="motion_sensitivity",
        enum_class=TuyaSensitivityMode,
        translation_key="sensitivity",
        fallback_name="Sensitivity",
    )
    .skip_configuration()
    .add_to_registry()
)


# MOES JKD-513COM-Z, smoke and carbon monoxide detector.
(
    TuyaQuirkBuilder("_TZE284_lik4ifxp", "TS0601")
    .friendly_name(model="JKD-513COM-Z", manufacturer="MOES")
    .tuya_enum(
        dp_id=1,
        attribute_name="smoke_state",
        enum_class=TuyaSmokeState,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Report,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="smoke_state",
        fallback_name="Smoke state",
    )
    .tuya_enum(
        dp_id=9,
        attribute_name="checking_result",
        enum_class=MoesCheckingResult,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Report,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="checking_result",
        fallback_name="Self test result",
    )
    .tuya_enum(
        dp_id=14,
        attribute_name="battery_state",
        enum_class=MoesBatteryState,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Report,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="battery_state",
        fallback_name="Battery state",
    )
    .tuya_enum(
        dp_id=18,
        attribute_name="co_state",
        enum_class=MoesCOState,
        access=foundation.ZCLAttributeAccess.Read
        | foundation.ZCLAttributeAccess.Report,
        entity_platform=EntityPlatform.SENSOR,
        entity_type=EntityType.STANDARD,
        translation_key="co_state",
        fallback_name="CO state",
    )
    .binary_sensor(
        attribute_name="smoke_state",
        cluster_id=TUYA_CLUSTER_ID,
        attribute_converter=_moes_alarm_state,
        device_class=BinarySensorDeviceClass.SMOKE,
        entity_type=EntityType.STANDARD,
        unique_id_suffix="smoke_state_alarm",
        translation_key="smoke_state_alarm",
        fallback_name="Smoke alarm",
    )
    .binary_sensor(
        attribute_name="co_state",
        cluster_id=TUYA_CLUSTER_ID,
        attribute_converter=_moes_alarm_state,
        device_class=BinarySensorDeviceClass.CO,
        entity_type=EntityType.STANDARD,
        unique_id_suffix="co_state_alarm",
        translation_key="co_state_alarm",
        fallback_name="CO alarm",
    )
    .binary_sensor(
        attribute_name="battery_state",
        cluster_id=TUYA_CLUSTER_ID,
        attribute_converter=_moes_alarm_state,
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_type=EntityType.DIAGNOSTIC,
        unique_id_suffix="battery_state_alarm",
        translation_key="battery_state_alarm",
        fallback_name="Battery low",
    )
    # Preserve the complete bitmap, including simultaneous fault flags.
    .tuya_sensor(
        dp_id=11,
        attribute_name="fault_bitmap",
        type=t.bitmap32,
        entity_type=EntityType.DIAGNOSTIC,
        translation_key="fault_bitmap",
        fallback_name="Fault bitmap",
    )
    .tuya_switch(
        dp_id=16,
        attribute_name="muffling",
        translation_key="muffling",
        fallback_name="Silence alarm",
    )
    .tuya_sensor(
        dp_id=2,
        attribute_name="smoke_sensor_value",
        type=t.uint32_t,
        divisor=100,
        unit="dB/m",
        translation_key="smoke_sensor_value",
        fallback_name="Smoke concentration",
    )
    .tuya_sensor(
        dp_id=19,
        attribute_name="co_value",
        type=t.uint32_t,
        unit="ppm",
        translation_key="co_value",
        fallback_name="CO concentration",
    )
    .skip_configuration()
    .add_to_registry(replacement_cluster=MoesSmokeCOCluster)
)
