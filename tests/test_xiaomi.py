"""Tests for xiaomi."""

import asyncio
import itertools
import logging
import math
from typing import Any
from unittest import mock

import pytest
from zha.application import EntityPlatform, Platform
from zha.application.platforms.climate.const import HVACMode
from zha.quirks import DEVICE_REGISTRY
import zigpy.device
from zigpy.exceptions import DeliveryError
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import (
    AttributeReportedEvent,
    AttributeUpdatedEvent,
    Cluster,
    ClusterType,
    foundation,
)
from zigpy.zcl.clusters.closures import WindowCovering
from zigpy.zcl.clusters.general import (
    AnalogInput,
    AnalogOutput,
    DeviceTemperature,
    MultistateInput,
    MultistateOutput,
    OnOff,
    PowerConfiguration,
)
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.clusters.measurement import (
    CarbonDioxideConcentration,
    IlluminanceMeasurement,
    OccupancySensing,
    PressureMeasurement,
    RelativeHumidity,
    TemperatureMeasurement,
)
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.clusters.smartenergy import Metering
from zigpy.zcl.foundation import Attribute, DataTypeId, TypeValue

from tests.common import ZCL_OCC_ATTR_RPT_OCC, ClusterListener
from tests.zha_helpers import join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.const import (
    ATTR_ID,
    BUTTON,
    BUTTON_1,
    BUTTON_2,
    DEVICE_TYPE,
    ENDPOINT_ID,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MANUFACTURER,
    MODEL,
    NODE_DESCRIPTOR,
    OFF,
    ON,
    OUTPUT_CLUSTERS,
    PRESS_TYPE,
    PROFILE_ID,
    VALUE,
    ZONE_STATUS_CHANGE_COMMAND,
    BatterySize,
)
from zhaquirks.xiaomi import (
    AQARA,
    LUMI,
    XIAOMI_AQARA_ATTRIBUTE,
    XIAOMI_AQARA_ATTRIBUTE_E1,
    XIAOMI_NODE_DESC,
    BasicCluster,
    RelativeHumidityCluster,
    TemperatureMeasurementCluster,
    XiaomiAqaraE1Cluster,
    XiaomiCustomDevice,
    XiaomiPowerConfiguration,
    XiaomiQuickInitDevice,
    handle_quick_init,
)
import zhaquirks.xiaomi.aqara.cube
import zhaquirks.xiaomi.aqara.cube_aqgl01
import zhaquirks.xiaomi.aqara.driver_curtain_e1
from zhaquirks.xiaomi.aqara.feeder_acn001 import (
    FEEDER_ATTR,
    ZCL_CHILD_LOCK,
    ZCL_DISABLE_LED_INDICATOR,
    ZCL_ERROR_DETECTED,
    ZCL_FEEDING,
    ZCL_FEEDING_MODE,
    ZCL_LAST_FEEDING_SIZE,
    ZCL_LAST_FEEDING_SOURCE,
    ZCL_PORTION_WEIGHT,
    ZCL_PORTIONS_DISPENSED,
    ZCL_SERVING_SIZE,
    ZCL_WEIGHT_DISPENSED,
    FeedingMode,
    FeedingSource,
    OppleCluster,
)
import zhaquirks.xiaomi.aqara.illumination
from zhaquirks.xiaomi.aqara.light_acn import AqaraLightT1M, LumiPowerOnStateMode
import zhaquirks.xiaomi.aqara.magnet_ac01
import zhaquirks.xiaomi.aqara.magnet_acn001
import zhaquirks.xiaomi.aqara.magnet_agl02
import zhaquirks.xiaomi.aqara.magnet_aq2
import zhaquirks.xiaomi.aqara.motion_ac01
import zhaquirks.xiaomi.aqara.motion_ac02
import zhaquirks.xiaomi.aqara.motion_acn001
import zhaquirks.xiaomi.aqara.motion_agl02
import zhaquirks.xiaomi.aqara.motion_agl04
import zhaquirks.xiaomi.aqara.motion_aq2
import zhaquirks.xiaomi.aqara.motion_aq2b
from zhaquirks.xiaomi.aqara.opple_remote import STATUS_TYPE_ATTR, MultistateInputCluster
import zhaquirks.xiaomi.aqara.plug
import zhaquirks.xiaomi.aqara.plug_eu
import zhaquirks.xiaomi.aqara.roller_curtain_e1
import zhaquirks.xiaomi.aqara.sensor_ht_agl001
from zhaquirks.xiaomi.aqara.sensor_ht_agl001 import (
    ThermostatMode,
    W100AqaraCluster,
    build_frame,
)
import zhaquirks.xiaomi.aqara.sensor_ht_agl02
from zhaquirks.xiaomi.aqara.sensor_switch_aq3 import SwitchAQ3B2
import zhaquirks.xiaomi.aqara.smoke
import zhaquirks.xiaomi.aqara.switch_t1
from zhaquirks.xiaomi.aqara.thermostat_agl001 import ScheduleEvent, ScheduleSettings
import zhaquirks.xiaomi.aqara.weather
import zhaquirks.xiaomi.mija.motion
import zhaquirks.xiaomi.mija.sensor_switch
import zhaquirks.xiaomi.mija.smoke

zhaquirks.setup()


def create_aqara_attr_report(attributes):
    """Create a special Aqara attribute report with t.Single as a type for all values."""
    serialized_data = b""
    for key, value in attributes.items():
        tv = foundation.TypeValue(0x39, t.Single(value))  # mostly used
        serialized_data += bytes([key]) + tv.serialize()
    return serialized_data


def test_basic_cluster_deserialize_wrong_len():
    """Test attr report with model and xiaomi attr."""
    cluster = BasicCluster(mock.MagicMock())

    data = b"\x1c_\x11\x12\n"
    data += b'\x05\x00B\x15lumi.sensor_wleak.aq1\x01\xffB"\x01!\xb3\x0b\x03('
    data += b"\x17\x04!\xa8C\x05!\xa7\x00\x06$\x00\x00\x00\x00\x00\x08!\x04"
    data += b"\x02\n!\x00\x00d\x10\x01"

    deserialized = cluster.deserialize(data)
    assert deserialized[1]


def test_basic_cluster_deserialize_wrong_len_2():
    """Test attr report with xiaomi attr."""
    cluster = BasicCluster(mock.MagicMock())

    data = b"\x1c_\x11\x12\n"
    data += b'\x01\xffB"\x01!\xb3\x0b\x03(\x17\x04!\xa8C\x05!\xa7\x00\x06$\x15'
    data += b"\x00\x14\x00\x00\x08!\x04\x02\n!\x00\x00d\x10\x01"

    deserialized = cluster.deserialize(data)
    assert deserialized[1]


@pytest.mark.parametrize(
    "quirk",
    (
        zhaquirks.xiaomi.aqara.motion_aq2.MotionAQ2,
        zhaquirks.xiaomi.aqara.motion_aq2b.MotionAQ2,
        zhaquirks.xiaomi.mija.motion.Motion,
    ),
)
async def test_xiaomi_motion(zigpy_device_from_quirk, quirk):
    """Test Xiaomi motion sensor."""

    motion_dev = zigpy_device_from_quirk(quirk)

    motion_cluster = motion_dev.endpoints[1].ias_zone
    motion_listener = ClusterListener(motion_cluster)

    occupancy_cluster = motion_dev.endpoints[1].occupancy
    occupancy_listener = ClusterListener(occupancy_cluster)

    p1 = mock.patch.object(motion_cluster, "reset_s", 0)
    p2 = mock.patch.object(occupancy_cluster, "reset_s", 0)
    # send motion on IAS zone command
    hdr, args = occupancy_cluster.deserialize(ZCL_OCC_ATTR_RPT_OCC)
    with p1, p2:
        occupancy_cluster.handle_message(hdr, args)

    assert len(motion_listener.cluster_commands) == 1
    assert motion_listener.cluster_commands[0][1] == ZONE_STATUS_CHANGE_COMMAND
    assert motion_listener.cluster_commands[0][2][0] == ON

    assert len(occupancy_listener.cluster_commands) == 0
    assert len(occupancy_listener.attribute_updates) == 1
    assert occupancy_listener.attribute_updates[0][0] == 0x0000
    assert occupancy_listener.attribute_updates[0][1] == 1

    await asyncio.sleep(0.1)

    assert len(motion_listener.cluster_commands) == 2
    assert motion_listener.cluster_commands[1][1] == ZONE_STATUS_CHANGE_COMMAND
    assert motion_listener.cluster_commands[1][2][0] == OFF

    assert len(occupancy_listener.cluster_commands) == 0
    assert len(occupancy_listener.attribute_updates) == 2
    assert occupancy_listener.attribute_updates[1][0] == 0x0000
    assert occupancy_listener.attribute_updates[1][1] == 0


@pytest.mark.parametrize("presence", [0, 1, 0xFF, 2, None])
@pytest.mark.parametrize("initial", [0, 1])
async def test_aqara_fp1_heartbeat(zigpy_device_from_quirk, presence, initial):
    """Reconcile FP1 occupancy from heartbeat reports without replaying events."""
    device = zigpy_device_from_quirk(
        zhaquirks.xiaomi.aqara.motion_ac01.AqaraLumiMotionAc01
    )
    opple = device.endpoints[1].opple_cluster
    occupancy = device.endpoints[1].occupancy
    opple.update_attribute(zhaquirks.xiaomi.aqara.motion_ac01.PRESENCE, initial)

    # Heartbeat captured from an FP1 running firmware 0x36. Tag 102 is
    # sensitivity on this firmware and must not be emitted as a presence event.
    payload = bytes.fromhex(
        "0328190521cf00082136010a21348e0c2014102001122000"
        "6620026720006820006920016a20016b2003"
    )
    if presence is not None:
        payload += bytes([101, 0x20, presence])
    report = (
        b"\x1c\x34\x12\x01\x0a"
        + t.uint16_t(XIAOMI_AQARA_ATTRIBUTE_E1).serialize()
        + b"\x41"
        + t.LVBytes(payload).serialize()
    )
    expected = presence if presence in (0, 1) else initial
    listener = mock.Mock()
    opple.add_listener(listener)
    for tsn in (1, 2):
        device.packet_received(
            t.ZigbeePacket(
                profile_id=zha.PROFILE_ID,
                cluster_id=opple.cluster_id,
                src_ep=1,
                dst_ep=1,
                data=t.SerializableBytes(report[:3] + bytes([tsn]) + report[4:]),
            )
        )
        assert occupancy.get(zhaquirks.xiaomi.aqara.motion_ac01.OCCUPANCY) == expected
    listener.zha_send_event.assert_not_called()

    assert (
        device.endpoints[1].device_temperature.get(
            DeviceTemperature.AttributeDefs.current_temperature.id
        )
        == 2500
    )


async def test_aqara_fp1_presence_reports(zigpy_device_from_quirk):
    """Keep independent presence reports and Leave events working as before."""
    device = zigpy_device_from_quirk(
        zhaquirks.xiaomi.aqara.motion_ac01.AqaraLumiMotionAc01
    )
    opple = device.endpoints[1].opple_cluster
    occupancy = device.endpoints[1].occupancy

    opple.update_attribute(zhaquirks.xiaomi.aqara.motion_ac01.PRESENCE, 1)
    assert occupancy.get(zhaquirks.xiaomi.aqara.motion_ac01.OCCUPANCY) == 1
    listener = mock.Mock()
    opple.add_listener(listener)
    opple.update_attribute(zhaquirks.xiaomi.aqara.motion_ac01.PRESENCE_EVENT, 1)
    listener.zha_send_event.assert_called_once_with("Leave", {})
    assert occupancy.get(zhaquirks.xiaomi.aqara.motion_ac01.OCCUPANCY) == 1
    opple.update_attribute(zhaquirks.xiaomi.aqara.motion_ac01.PRESENCE, 0xFF)
    assert occupancy.get(zhaquirks.xiaomi.aqara.motion_ac01.OCCUPANCY) == 1
    opple.update_attribute(zhaquirks.xiaomi.aqara.motion_ac01.PRESENCE, 0)
    assert occupancy.get(zhaquirks.xiaomi.aqara.motion_ac01.OCCUPANCY) == 0


@pytest.fixture
def raw_device():
    """Raw device fixture."""

    ieee = t.EUI64.convert("11:22:33:44:55:66:77:88")
    device = zigpy.device.Device(mock.MagicMock(), ieee, 0x1234)
    with mock.patch.object(device, "cancel_initialization"):
        yield device


@pytest.mark.parametrize(
    "ep_id, cluster, message",
    (
        (0, 0, b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01"),
        (0, 1, b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01"),
    ),
)
def test_xiaomi_quick_init_wrong_ep(raw_device, ep_id, cluster, message):
    """Test quick init when message is received on wrong endpoint."""

    with mock.patch("zigpy.zcl.foundation.ZCLHeader.deserialize") as hdr_deserialize:
        assert (
            handle_quick_init(raw_device, 0x0260, cluster, ep_id, ep_id, message)
            is None
        )
        assert hdr_deserialize.call_count == 0
        assert raw_device.cancel_initialization.call_count == 0
        assert raw_device.application.device_initialized.call_count == 0


@pytest.mark.parametrize(
    "cluster, message",
    (
        (
            0,
            b"\x19\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01",
        ),  # cluster command
        (1, b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01"),  # wrong cluster
        (
            0,
            b"\x18\x00\x01\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01",
        ),  # wrong command
        (
            0,
            b"\x18\x00\xff\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01",
        ),  # unknown command
        (0, b"\x18\x00\n\x04\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01"),  # wrong attr id
        (0, b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 "),  # data under run
        (0, b"\x18\x00\n\x05\x00B\x00\x01\x00 \x01"),  # no model
        (0, b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01"),  # no quirk
    ),
)
def test_xiaomi_quick_init_wrong_cluster_or_message(raw_device, cluster, message):
    """Test quick init when message is received on wrong cluster or wrong endpoint."""

    assert handle_quick_init(raw_device, 0x0260, cluster, 1, 1, message) is None
    assert raw_device.cancel_initialization.call_count == 0
    assert raw_device.application.device_initialized.call_count == 0


def test_xiaomi_quick_init_wrong_quirk_type(raw_device):
    """Test quick init for existing quirk which is not enabled for quick joining."""

    class WrongDevice(XiaomiCustomDevice):
        signature = {
            MANUFACTURER: LUMI,
            MODEL: "lumi.sensor_smoke_2",
        }

    assert (
        handle_quick_init(
            raw_device,
            0x0260,
            0,
            1,
            1,
            b"\x18\x00\n\x05\x00B\x13lumi.sensor_smoke_2\x01\x00 \x01",
        )
        is None
    )
    assert raw_device.cancel_initialization.call_count == 0
    assert raw_device.application.device_initialized.call_count == 0


def test_xiaomi_quick_init_wrong_signature(raw_device):
    """Test quick init for existing quirk with wrong signature for quick joining."""

    class WrongSignature(XiaomiQuickInitDevice):
        signature = {
            MODEL: "lumi.sensor_sm0ke",
        }

    assert (
        handle_quick_init(
            raw_device,
            0x0260,
            0,
            1,
            1,
            b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01",
        )
        is None
    )
    assert raw_device.cancel_initialization.call_count == 0
    assert raw_device.application.device_initialized.call_count == 0


def test_xiaomi_quick_init(raw_device):
    """Test quick init."""

    class XiaomiQuirk(XiaomiQuickInitDevice):
        signature = {
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
            ENDPOINTS: {
                1: {
                    PROFILE_ID: 0x0260,
                    DEVICE_TYPE: 0x0000,
                    INPUT_CLUSTERS: [],
                    OUTPUT_CLUSTERS: [],
                }
            },
            MANUFACTURER: LUMI,
            MODEL: "lumi.sensor_sm0ke",
        }

    assert (
        handle_quick_init(
            raw_device,
            0x0260,
            0,
            1,
            1,
            b"\x18\x00\n\x05\x00B\x11lumi.sensor_sm0ke\x01\x00 \x01",
        )
        is True
    )
    assert raw_device.cancel_initialization.call_count == 1
    assert raw_device.application.device_initialized.call_count == 1


@pytest.mark.parametrize(
    "voltage, bpr",
    (
        (3240, 200),
        (3200, 200),
        (3000, 129),
        (2985, 118),
        (2860, 29),
        (2845, 18),
        (2830, 7),
        (2600, 0),
    ),
)
async def test_xiaomi_battery(zigpy_device_from_quirk, voltage, bpr):
    """Test xiaomi batter voltage to % battery left."""
    data_1 = b'\x1c_\x11I\n\x01\xffB"\x01!'
    data_2 = (
        b"\x03(\r\x04!\xa8\x13\x05!\xcb\x00\x06$\x01\x00\x00\x00\x00\x08!\x04\x02\n!"
        b"\x00\x00d\x10\x00"
    )

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.vibration_aq1.VibrationAQ1)
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=0x0000,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(data_1 + t.uint16_t(voltage).serialize() + data_2),
        )
    )
    power_cluster = device.endpoints[1].power
    assert power_cluster["battery_percentage_remaining"] == bpr


@pytest.mark.parametrize(
    "voltage, bpr",
    (
        (3240, 200),
        (3200, 200),
        (3000, 129),
        (2985, 118),
        (2860, 29),
        (2845, 18),
        (2830, 7),
        (2600, 0),
    ),
)
async def test_mija_battery(zigpy_device_from_quirk, voltage, bpr):
    """Test xiaomi batter voltage to % battery left."""
    data_1 = b"\x1c4\x12\x02\n\x02\xffL\x06\x00\x10\x01!"
    data_2 = b"!\xa8\x01$\x00\x00\x00\x00\x00!n\x00 P"

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.mija.motion.Motion)
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=0x0000,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(data_1 + t.uint16_t(voltage).serialize() + data_2),
        )
    )
    power_cluster = device.endpoints[1].power
    assert power_cluster["battery_percentage_remaining"] == bpr


@pytest.mark.parametrize(
    "quirk, batt_size",
    (
        (zhaquirks.xiaomi.aqara.vibration_aq1.VibrationAQ1, BatterySize.CR2032),
        (zhaquirks.xiaomi.aqara.cube.Cube, BatterySize.CR2450),
        (zhaquirks.xiaomi.aqara.cube_aqgl01.CubeAQGL01, BatterySize.CR2450),
        (zhaquirks.xiaomi.aqara.cube_aqgl01.CubeCAGL02, BatterySize.CR2450),
        (zhaquirks.xiaomi.aqara.illumination.Illumination, BatterySize.CR2450),
        (zhaquirks.xiaomi.aqara.magnet_ac01.LumiMagnetAC01, BatterySize.CR123A),
        (zhaquirks.xiaomi.aqara.magnet_acn001.MagnetE1, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.magnet_agl02.MagnetT1, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.magnet_aq2.MagnetAQ2, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.motion_ac02.LumiMotionAC02, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.motion_acn001.MotionE1, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.motion_agl02.MotionT1, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.motion_agl04.LumiLumiMotionAgl04, BatterySize.CR1632),
        (zhaquirks.xiaomi.aqara.motion_aq2.MotionAQ2, BatterySize.CR2450),
        (zhaquirks.xiaomi.aqara.motion_aq2b.MotionAQ2, BatterySize.CR2450),
        (zhaquirks.xiaomi.mija.motion.Motion, BatterySize.CR2450),
        (zhaquirks.xiaomi.mija.sensor_switch.MijaButton, BatterySize.CR2032),
        (zhaquirks.xiaomi.mija.sensor_magnet.Magnet, BatterySize.CR1632),
        (
            zhaquirks.xiaomi.mija.smoke.MijiaHoneywellSmokeDetectorSensor,
            BatterySize.CR123A,
        ),
    ),
)
async def test_xiaomi_batt_size(zigpy_device_from_quirk, quirk, batt_size):
    """Test xiaomi battery size overrides."""

    device = zigpy_device_from_quirk(quirk)
    cluster = device.endpoints[1].power
    succ, fail = await cluster.read_attributes(("battery_size", "battery_quantity"))
    assert succ["battery_quantity"] == 1
    assert succ["battery_size"] == batt_size


@pytest.mark.parametrize(
    ("raw_report_hex", "attributes"),
    (
        # https://community.hubitat.com/t/xiaomi-aqara-devices-pairing-keeping-them-connected/623?page=34
        (
            "02FF4C0600100121BA0B21A813240100000000215D062058",
            [
                Attribute(
                    attrid=0xFF02,
                    value=TypeValue(
                        type=DataTypeId.struct,
                        value=foundation.ZCLStructure([
                            TypeValue(type=DataTypeId.bool_, value=t.Bool.true),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(3002)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(5032)),
                            TypeValue(type=DataTypeId.uint40, value=t.uint40_t(1)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(1629)),
                            TypeValue(type=DataTypeId.uint8, value=t.uint8_t(88)),
                        ]),
                    ),
                ),
            ],
        ),
        (
            "02FF4C0600100021EC0B21A8012400000000002182002063",
            [
                Attribute(
                    attrid=0xFF02,
                    value=TypeValue(
                        type=DataTypeId.struct,
                        value=foundation.ZCLStructure([
                            TypeValue(type=DataTypeId.bool_, value=t.Bool.false),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(3052)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(424)),
                            TypeValue(type=DataTypeId.uint40, value=t.uint40_t(0)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(130)),
                            TypeValue(type=DataTypeId.uint8, value=t.uint8_t(99)),
                        ]),
                    ),
                ),
            ],
        ),
        (
            "01FF421F0121110D0328130421A8430521F60006240600030000082108140A21E51F",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121110D0328130421A8430521F60006240600030000082108140A21E51F")),
                    ),
                ),
            ],
        ),
        (
            "01FF421A0121C70B03281C0421A84305212B01062403000300000A2120CB",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121C70B03281C0421A84305212B01062403000300000A2120CB")),
                    ),
                ),
            ],
        ),
        (
            "01FF421F0121C70B0328190421A8430521100106240400040000082109140A2120CB",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121C70B0328190421A8430521100106240400040000082109140A2120CB")),
                    ),
                ),
            ],
        ),
        (
            "01FF421F0121C70B0328180421A8430521100106240600050000082109140A213C50",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121C70B0328180421A8430521100106240600050000082109140A213C50")),
                    ),
                ),
            ],
        ),
        (
            "01FF421A0121BD0B03281D0421A84305212F01062407000300000A2120CB",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121BD0B03281D0421A84305212F01062407000300000A2120CB")),
                    ),
                ),
            ],
        ),
        # https://community.hubitat.com/t/xiaomi-aqara-zigbee-device-drivers-possibly-may-no-longer-be-maintained/631/print
        (
            "01FF42090421A8130A212759",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0421A8130A212759")),
                    ),
                ),
            ],
        ),
        (
            "01FF42296410006510016E20006F20010121E40C03281E05210500082116260A2100009923000000009B210000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("6410006510016E20006F20010121E40C03281E05210500082116260A2100009923000000009B210000")),
                    ),
                ),
            ],
        ),
        (
            "01FF42220121D10B0328190421A81305212D0006240200000000082104020A21A4B4641000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121D10B0328190421A81305212D0006240200000000082104020A21A4B4641000")),
                    ),
                ),
            ],
        ),
        (
            "01FF42220121D10B03281C0421A81305213A0006240000000000082104020A210367641001",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121D10B03281C0421A81305213A0006240000000000082104020A210367641001")),
                    ),
                ),
            ],
        ),
        (
            "01FF42280121B70C0328200421A81305211E00062402000000000A21E18C08210410642000962300000000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121B70C0328200421A81305211E00062402000000000A21E18C08210410642000962300000000")),
                    ),
                ),
            ],
        ),
        (
            "01FF42270328240521170007270000000000000000082117010921000A0A2130C06420006520336621FA00",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0328240521170007270000000000000000082117010921000A0A2130C06420006520336621FA00")),
                    ),
                ),
            ],
        ),
        (
            "02FF4C0600100121B30B21A8012400000000002195002056",
            [
                Attribute(
                    attrid=0xFF02,
                    value=TypeValue(
                        type=DataTypeId.struct,
                        value=foundation.ZCLStructure([
                            TypeValue(type=DataTypeId.bool_, value=t.Bool.true),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(2995)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(424)),
                            TypeValue(type=DataTypeId.uint40, value=t.uint40_t(0)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(149)),
                            TypeValue(type=DataTypeId.uint8, value=t.uint8_t(86)),
                        ]),
                    ),
                ),
            ],
        ),
        (
            "02FF4C0600100121B30B21A8012400000000002195002057",
            [
                Attribute(
                    attrid=0xFF02,
                    value=TypeValue(
                        type=DataTypeId.struct,
                        value=foundation.ZCLStructure([
                            TypeValue(type=DataTypeId.bool_, value=t.Bool.true),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(2995)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(424)),
                            TypeValue(type=DataTypeId.uint40, value=t.uint40_t(0)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(149)),
                            TypeValue(type=DataTypeId.uint8, value=t.uint8_t(87)),
                        ]),
                    ),
                ),
            ],
        ),
        # puddly's logs
        (
            "01FF421A0121DB0B03280C0421A84305215401062401000000000A2178E0",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121DB0B03280C0421A84305215401062401000000000A2178E0")),
                    ),
                ),
            ],
        ),
        (
            "01FF421D0121BD0B03280A0421A8330521E801062401000000000A214444641000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121BD0B03280A0421A8330521E801062401000000000A214444641000")),
                    ),
                ),
            ],
        ),
        (
            "01FF421F0121E50B0328170421A8130521500006240100000000082105140A214761",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121E50B0328170421A8130521500006240100000000082105140A214761")),
                    ),
                ),
            ],
        ),
        (
            "01FF42210121950B0328130421A81305214400062401000000000A217CBE6410000B210400",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121950B0328130421A81305214400062401000000000A217CBE6410000B210400")),
                    ),
                ),
            ],
        ),
        (
            "01FF42250121630B0421A81305217D2F06240100000000642905006521631D662B4D7F01000A2157DE",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121630B0421A81305217D2F06240100000000642905006521631D662B4D7F01000A2157DE")),
                    ),
                ),
            ],
        ),
        (
            "02FF4C06001001213C0C21A81324010000000021D1052061",
            [
                Attribute(
                    attrid=0xFF02,
                    value=TypeValue(
                        type=DataTypeId.struct,
                        value=foundation.ZCLStructure([
                            TypeValue(type=DataTypeId.bool_, value=t.Bool.true),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(3132)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(5032)),
                            TypeValue(type=DataTypeId.uint40, value=t.uint40_t(1)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(1489)),
                            TypeValue(type=DataTypeId.uint8, value=t.uint8_t(97)),
                        ]),
                    ),
                ),
            ],
        ),
        (
            "050042166C756D692E73656E736F725F6D6F74696F6E2E61713201FF42210121950B0328160421A83105214400062401000000000A217CBE6410000B210900",
            [
                Attribute(
                    attrid=0x0005,
                    value=TypeValue(
                        type=DataTypeId.string,
                        value=t.CharacterString('lumi.sensor_motion.aq2'),
                    ),
                ),
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121950B0328160421A83105214400062401000000000A217CBE6410000B210900")),
                    ),
                ),
            ],
        ),
        # GH Issue #811
        (
            "01FF424403282305212E0008212E12092100106410006510006E20006F200094200295390A078C41963999EB0C4597390030683B983980BB873C9B2100009C20010A2100000C280000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("03282305212E0008212E12092100106410006510006E20006F200094200295390A078C41963999EB0C4597390030683B983980BB873C9B2100009C20010A2100000C280000")),
                    ),
                ),
            ],
        ),
        # https://github.com/dresden-elektronik/deconz-rest-plugin/issues/1491#issuecomment-489032272
        (
            "01FF422E0121BD0B03281A0421A8430521470106240100010000082108030A21653598212800992125009A252900FFFFDC04",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121BD0B03281A0421A8430521470106240100010000082108030A21653598212800992125009A252900FFFFDC04")),
                    ),
                ),
            ],
        ),
        # https://github.com/dresden-elektronik/deconz-rest-plugin/issues/1411#issuecomment-485724957
        (
            "01FF424403280005210F000727000000000000000008212312092100086410006510006E20006F20009420089539000000009639B22E1645973988E5C83B9839C013063E9B210000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("03280005210F000727000000000000000008212312092100086410006510006E20006F20009420089539000000009639B22E1645973988E5C83B9839C013063E9B210000")),
                    ),
                ),
            ],
        ),
        # https://github.com/dresden-elektronik/deconz-rest-plugin/issues/1588
        (
            "01FF422E0121770B0328230421A8010521250006240100000000082108030A2161F398212800992100009A25AFFE5B016904",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121770B0328230421A8010521250006240100000000082108030A2161F398212800992100009A25AFFE5B016904")),
                    ),
                ),
            ],
        ),
        # https://github.com/dresden-elektronik/deconz-rest-plugin/issues/1069
        (
            "02FF4C0600100121D10B21A801240000000000216E002050",
            [
                Attribute(
                    attrid=0xFF02,
                    value=TypeValue(
                        type=DataTypeId.struct,
                        value=foundation.ZCLStructure([
                            TypeValue(type=DataTypeId.bool_, value=t.Bool.true),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(3025)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(424)),
                            TypeValue(type=DataTypeId.uint40, value=t.uint40_t(0)),
                            TypeValue(type=DataTypeId.uint16, value=t.uint16_t(110)),
                            TypeValue(type=DataTypeId.uint8, value=t.uint8_t(80)),
                        ]),
                    ),
                ),
            ],
        ),
        (
            "01FF421D0121D10B0328150421A8130521A200062403000000000A210000641000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121D10B0328150421A8130521A200062403000000000A210000641000")),
                    ),
                ),
            ],
        ),
        (
            "01FF421D0121DB0B0328140421A84305219A00062401000000000A21C841641000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121DB0B0328140421A84305219A00062401000000000A21C841641000")),
                    ),
                ),
            ],
        ),
        (
            "01FF421D0121BD0B0328150421A83305213B00062401000000000A219FF8641000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121BD0B0328150421A83305213B00062401000000000A219FF8641000")),
                    ),
                ),
            ],
        ),
        (
            "01FF421D0121C70B0328130421A81305219200062401000000000A21C96B641000",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121C70B0328130421A81305219200062401000000000A21C96B641000")),
                    ),
                ),
            ],
        ),
        # https://github.com/home-assistant/core/issues/163692
        (
            "f700413703283b05210900092100010a219f580b20000c20010d23200e00001123010000006520416620806720236920026a21451e6b2000",
            [
                Attribute(
                    attrid=0x00F7,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("03283B05210900092100010A219F580B20000C20010D23200E00001123010000006520416620806720236920026A21451E6B2000")),
                    ),
                ),
            ],
        ),
        # https://github.com/home-assistant/core/issues/164251
        (
            "01ff42210121e50b0328180421a81305212000062401000000000a215b946410000b211c00",
            [
                Attribute(
                    attrid=0xFF01,
                    value=TypeValue(
                        type=DataTypeId.octstr,
                        value=t.LVBytes(bytes.fromhex("0121E50B0328180421A81305212000062401000000000A215B946410000B211C00")),
                    ),
                ),
            ],
        ),
    ),
)  # fmt: off
def test_attribute_parsing(raw_report_hex, attributes):
    """Test the parsing of various Xiaomi 0xFF01 attribute reports."""
    orig_raw_report = raw_report = bytes.fromhex(raw_report_hex)

    hdr = foundation.ZCLHeader.general(
        manufacturer=4447,
        tsn=127,
        command_id=foundation.GeneralCommand.Report_Attributes,
    )
    cluster = BasicCluster(mock.MagicMock())

    hdr, reports = cluster.deserialize(hdr.serialize() + raw_report)

    # Keep track of all the data encoded in the attribute report
    parsed_chunks = []

    for report in reports.attribute_reports:
        # This shouldn't throw an error
        cluster._update_attribute(report.attrid, report.value.value)

        parsed_chunks.append(report.attrid.serialize())
        parsed_chunks.append(report.value.value.serialize()[1:])

    # Remove every parsed chunk from the original report bytes
    for chunk in parsed_chunks:
        raw_report = raw_report.replace(chunk, b"", 1)

    # The only remaining data should be the data type and the length.
    # Everything else is passed through unmodified.
    assert len(raw_report) == 2 * len(reports.attribute_reports)

    assert reports.attribute_reports == attributes

    # Ensure the reports parse uniquely
    assert list(cluster._interpret_attr_reports(orig_raw_report)) == [
        tuple(reports.attribute_reports)
    ]


@mock.patch("zigpy.zcl.Cluster.bind", mock.AsyncMock())
@pytest.mark.parametrize("quirk", (zhaquirks.xiaomi.aqara.plug_eu.PlugMAEU01,))
async def test_xiaomi_eu_plug_binding(zigpy_device_from_quirk, quirk):
    """Test binding Xiaomi EU plug sets OppleMode to True and removes the plug from group 0."""

    device = zigpy_device_from_quirk(quirk)
    opple_cluster = device.endpoints[1].opple_cluster

    p1 = mock.patch.object(opple_cluster, "create_catching_task")
    p2 = mock.patch.object(opple_cluster.endpoint, "request", mock.AsyncMock())

    with p1 as mock_task, p2 as request_mock:
        request_mock.return_value = (foundation.Status.SUCCESS, "done")

        await opple_cluster.bind()

        # Only removed the plug from group 0 so far
        assert len(request_mock.mock_calls) == 1
        assert mock_task.call_count == 1

        assert request_mock.mock_calls[0]
        assert request_mock.mock_calls[0].kwargs["cluster"] == 4
        assert request_mock.mock_calls[0].kwargs["sequence"] == 1
        assert request_mock.mock_calls[0].kwargs["data"] == b"\x01\x01\x03\x00\x00"

        # Await call writing OppleMode attribute
        await mock_task.call_args[0][0]

        assert len(request_mock.mock_calls) == 2
        assert request_mock.mock_calls[1].kwargs["cluster"] == 64704
        assert request_mock.mock_calls[1].kwargs["sequence"] == 2
        assert (
            request_mock.mock_calls[1].kwargs["data"] == b"\x04_\x11\x02\x02\t\x00 \x01"
        )


@pytest.mark.parametrize(
    "quirk",
    (
        zhaquirks.xiaomi.aqara.plug_eu.PlugMAEU01,
        zhaquirks.xiaomi.aqara.switch_t1.SwitchT1,
    ),
)
async def test_xiaomi_plug_power(zigpy_device_from_quirk, quirk):
    """Test current power consumption, total power consumption, and current voltage on Xiaomi EU plug and T1 relay."""

    device = zigpy_device_from_quirk(quirk)
    basic_cluster = device.endpoints[1].basic

    em_cluster = device.endpoints[1].electrical_measurement
    em_listener = ClusterListener(em_cluster)

    # Test voltage on ElectricalMeasurement cluster
    zcl_em_voltage = ElectricalMeasurement.AttributeDefs.rms_voltage.id
    basic_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE, create_aqara_attr_report({150: 2300})
    )
    assert len(em_listener.attribute_updates) == 1
    assert em_listener.attribute_updates[0][0] == zcl_em_voltage
    assert em_listener.attribute_updates[0][1] == 230

    # Test current power consumption on ElectricalMeasurement cluster
    zcl_em_current_power = ElectricalMeasurement.AttributeDefs.active_power.id
    basic_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE, create_aqara_attr_report({152: 15})
    )
    assert len(em_listener.attribute_updates) == 2
    assert em_listener.attribute_updates[1][0] == zcl_em_current_power
    assert em_listener.attribute_updates[1][1] == 150  # multiplied by 10

    # Test total power consumption on SmartEnergy cluster
    zcl_se_total_power = Metering.AttributeDefs.current_summ_delivered.id
    se_cluster = device.endpoints[1].smartenergy_metering
    se_listener = ClusterListener(se_cluster)

    basic_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE, create_aqara_attr_report({149: 0.001})
    )

    # smart energy cluster
    assert len(se_listener.attribute_updates) == 1
    assert se_listener.attribute_updates[0][0] == zcl_se_total_power
    assert se_listener.attribute_updates[0][1] == 1  # multiplied by 1000

    # test current power consumption attribute report on AnalogInput is forwarded to ElectricalMeasurement
    analog_input_cluster = device.endpoints[21].analog_input
    analog_input_listener = ClusterListener(analog_input_cluster)
    zcl_analog_input_value = AnalogInput.AttributeDefs.present_value.id

    analog_input_cluster.update_attribute(zcl_analog_input_value, 40)
    assert len(analog_input_listener.attribute_updates) == 1
    assert analog_input_listener.attribute_updates[0][0] == zcl_analog_input_value
    assert analog_input_listener.attribute_updates[0][1] == 40

    assert em_listener.attribute_updates[2][0] == zcl_em_current_power
    assert em_listener.attribute_updates[2][1] == 400  # multiplied by 10


async def test_xiaomi_total_active_power_clear(zigpy_device_from_quirk):
    """Tests that the total_active_power attribute is cleared during init."""

    with mock.patch(
        "zhaquirks.xiaomi.ElectricalMeasurementCluster._update_attribute"
    ) as update_attribute_mock:
        zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.plug_eu.PlugMAEU01)
        update_attribute_mock.assert_called_with(
            ElectricalMeasurement.AttributeDefs.total_active_power.id, None
        )


@pytest.mark.parametrize(
    "attribute, value, expected_bytes",
    [
        ("disable_led_indicator", 1, b"\x00\x02\x01\x04\x17\x00U\x01\x01"),
        ("disable_led_indicator", 0, b"\x00\x02\x01\x04\x17\x00U\x01\x00"),
        ("child_lock", 1, b"\x00\x02\x01\x04\x16\x00U\x01\x01"),
        ("child_lock", 0, b"\x00\x02\x01\x04\x16\x00U\x01\x00"),
        (
            "feeding_mode",
            FeedingMode.Manual,
            b"\x00\x02\x01\x04\x18\x00U\x01\x00",
        ),
        (
            "feeding_mode",
            FeedingMode.Schedule,
            b"\x00\x02\x01\x04\x18\x00U\x01\x01",
        ),
        ("serving_size", 3, b"\x00\x02\x01\x0e\\\x00U\x04\x00\x00\x00\x03"),
        ("portion_weight", 8, b"\x00\x02\x01\x0e_\x00U\x04\x00\x00\x00\x08"),
    ],
)
async def test_aqara_feeder_write_attrs(
    zigpy_device_from_v2_quirk, attribute, value, expected_bytes
):
    """Test Aqara C1 pet feeder attr writing."""

    device = zigpy_device_from_v2_quirk(
        None,
        "aqara.feeder.acn001",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                OppleCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    opple_cluster = device.endpoints[1].opple_cluster
    opple_cluster._write_attributes = mock.AsyncMock(
        return_value=[
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
        ]
    )

    expected_attr_def = opple_cluster.find_attribute(0xFFF1)
    expected = foundation.Attribute(0xFFF1, foundation.TypeValue())
    expected.value.type = foundation.DataType.from_python_type(
        expected_attr_def.type
    ).type_id
    expected.value.value = expected_attr_def.type(expected_bytes)

    await opple_cluster.write_attributes({attribute: value})

    assert len(opple_cluster._write_attributes.mock_calls) == 1
    call_args = opple_cluster._write_attributes.mock_calls[0]
    assert call_args.args[0] == [expected]
    assert call_args.kwargs["manufacturer"] == 0x115F


@pytest.mark.parametrize(
    "bytes_received, call_count, calls",
    [
        (
            b"\x1c_\x11f\n\xf1\xffA\t\x00\x05\x01\x04\x15\x00U\x01\x01",
            2,
            [
                mock.call(ZCL_FEEDING, True, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\x01\x04\x15\x00U\x01\x01", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11l\n\xf1\xffA\x0c\x00\x05\xd0\x04\x15\x02\xbc\x040203",
            3,
            [
                mock.call(ZCL_LAST_FEEDING_SIZE, 3, mock.ANY),
                mock.call(
                    ZCL_LAST_FEEDING_SOURCE, FeedingSource.HomeAssistant, mock.ANY
                ),
                mock.call(
                    FEEDER_ATTR, b"\x00\x05\xd0\x04\x15\x02\xbc\x040203", mock.ANY
                ),
            ],
        ),
        (
            b"\x1c_\x11m\n\xf1\xffA\n\x00\x05\xd1\rh\x00U\x02\x00!",
            2,
            [
                mock.call(ZCL_PORTIONS_DISPENSED, 33, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\xd1\rh\x00U\x02\x00!", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11n\n\xf1\xffA\x0c\x00\x05\xd2\ri\x00U\x04\x00\x00\x01\x08",
            2,
            [
                mock.call(ZCL_WEIGHT_DISPENSED, 264, mock.ANY),
                mock.call(
                    FEEDER_ATTR, b"\x00\x05\xd2\ri\x00U\x04\x00\x00\x01\x08", mock.ANY
                ),
            ],
        ),
        (
            b"\x1c_\x11o\n\xf1\xffA\t\x00\x05\xd3\r\x0b\x00U\x01\x00",
            2,
            [
                mock.call(ZCL_ERROR_DETECTED, False, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\xd3\r\x0b\x00U\x01\x00", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11p\n\xf1\xffA\t\x00\x05\x05\x04\x16\x00U\x01\x01",
            2,
            [
                mock.call(ZCL_CHILD_LOCK, True, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\x05\x04\x16\x00U\x01\x01", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11r\n\xf1\xffA\t\x00\x05\t\x04\x17\x00U\x01\x01",
            2,
            [
                mock.call(ZCL_DISABLE_LED_INDICATOR, True, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\t\x04\x17\x00U\x01\x01", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11s\n\xf1\xffA\t\x00\x05\x0b\x04\x18\x00U\x01\x01",
            2,
            [
                mock.call(ZCL_FEEDING_MODE, FeedingMode.Schedule, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\x0b\x04\x18\x00U\x01\x01", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11u\n\xf1\xffA\t\x00\x05\x0f\x0e_\x00U\x01\x06",
            2,
            [
                mock.call(ZCL_PORTION_WEIGHT, 6, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\x0f\x0e_\x00U\x01\x06", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11v\n\xf1\xffA\t\x00\x05\x11\x0e\\\x00U\x01\x02",
            2,
            [
                mock.call(ZCL_SERVING_SIZE, 2, mock.ANY),
                mock.call(FEEDER_ATTR, b"\x00\x05\x11\x0e\\\x00U\x01\x02", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11{\n\xf7\x00A\x0e\x05!\x0e\x00\r#!%\x00\x00\t!\x02\x03",
            1,
            [
                mock.call(0x00F7, b"\x05!\x0e\x00\r#!%\x00\x00\t!\x02\x03", mock.ANY),
            ],
        ),
        (
            b"\x1c_\x11}\n\xf1\xffA(\x00\x05\x15\x08\x00\x08\xc8 7F09000100,7F0D000100,7F13000100",
            1,
            [
                mock.call(
                    FEEDER_ATTR,
                    b"\x00\x05\x15\x08\x00\x08\xc8 7F09000100,7F0D000100,7F13000100",
                    mock.ANY,
                ),
            ],
        ),
    ],
)
async def test_aqara_feeder_attr_reports(
    zigpy_device_from_v2_quirk, bytes_received, call_count, calls
):
    """Test Aqara C1 pet feeder attr reports and parsing."""
    device = zigpy_device_from_v2_quirk(
        None,
        "aqara.feeder.acn001",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                OppleCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    opple_cluster = device.endpoints[1].opple_cluster

    attribute_updates: list[tuple[int, Any]] = []

    def on_attribute_event(event: AttributeReportedEvent | AttributeUpdatedEvent):
        attribute_updates.append((event.attribute_id, event.value))

    opple_cluster.on_event(AttributeReportedEvent.event_type, on_attribute_event)
    opple_cluster.on_event(AttributeUpdatedEvent.event_type, on_attribute_event)

    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=opple_cluster.cluster_id,
            src_ep=opple_cluster.endpoint.endpoint_id,
            dst_ep=opple_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(bytes_received),
        )
    )

    # Check the expected attribute updates occurred
    expected_updates = [(c.args[0], c.args[1]) for c in calls]
    assert len(attribute_updates) == call_count
    for attr_id, value in expected_updates:
        assert any(u[0] == attr_id and u[1] == value for u in attribute_updates), (
            f"Expected ({attr_id}, {value}) in {attribute_updates}"
        )


async def test_aqara_feeder_xiaomi_struct_report(zigpy_device_from_v2_quirk):
    """Test Aqara C1 pet feeder passes the 0x00F7 struct to the Xiaomi parser."""
    device = zigpy_device_from_v2_quirk(
        None,
        "aqara.feeder.acn001",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                OppleCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    opple_cluster = device.endpoints[1].opple_cluster

    with mock.patch.object(
        opple_cluster, "_parse_aqara_attributes", return_value={}
    ) as parse_mock:
        device.packet_received(
            t.ZigbeePacket(
                profile_id=zha.PROFILE_ID,
                cluster_id=opple_cluster.cluster_id,
                src_ep=opple_cluster.endpoint.endpoint_id,
                dst_ep=opple_cluster.endpoint.endpoint_id,
                data=t.SerializableBytes(
                    b"\x1c_\x11{\n\xf7\x00A\x0e\x05!\x0e\x00\r#!%\x00\x00\t!\x02\x03"
                ),
            )
        )

    parse_mock.assert_called_once_with(b"\x05!\x0e\x00\r#!%\x00\x00\t!\x02\x03")


def test_aqara_feeder_default_values(zigpy_device_from_v2_quirk):
    """Test feeder defaults are available after the v2 cluster replacement."""
    device = zigpy_device_from_v2_quirk(
        None,
        "aqara.feeder.acn001",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                OppleCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    cluster = device.endpoints[1].opple_cluster

    assert cluster.get(ZCL_DISABLE_LED_INDICATOR) is False
    assert cluster.get(ZCL_CHILD_LOCK) is False
    assert cluster.get(ZCL_FEEDING_MODE) == FeedingMode.Manual
    assert cluster.get(ZCL_SERVING_SIZE) == 1
    assert cluster.get(ZCL_PORTION_WEIGHT) == 8
    assert cluster.get(ZCL_ERROR_DETECTED) is False
    assert cluster.get(ZCL_PORTIONS_DISPENSED) == 0
    assert cluster.get(ZCL_WEIGHT_DISPENSED) == 0

    cluster.update_attribute(ZCL_SERVING_SIZE, 3)
    assert cluster.get(ZCL_SERVING_SIZE) == 3

    missing_attribute_default = object()
    assert (
        cluster.get(ZCL_LAST_FEEDING_SIZE, missing_attribute_default)
        is missing_attribute_default
    )

    with pytest.raises(KeyError, match="not_a_real_attribute"):
        cluster.get("not_a_real_attribute", missing_attribute_default)


async def test_aqara_feeder_read_attributes(zigpy_device_from_v2_quirk):
    """Test the fake feeder attributes are never sent and never marked unsupported."""
    device = zigpy_device_from_v2_quirk(
        None,
        "aqara.feeder.acn001",
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                OppleCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    cluster = device.endpoints[1].opple_cluster
    fake_attrs = [
        OppleCluster.AttributeDefs.feeding,
        OppleCluster.AttributeDefs.last_feeding_source,
        OppleCluster.AttributeDefs.last_feeding_size,
        OppleCluster.AttributeDefs.portions_dispensed,
        OppleCluster.AttributeDefs.weight_dispensed,
        OppleCluster.AttributeDefs.error_detected,
        OppleCluster.AttributeDefs.disable_led_indicator,
        OppleCluster.AttributeDefs.child_lock,
        OppleCluster.AttributeDefs.feeding_mode,
        OppleCluster.AttributeDefs.serving_size,
        OppleCluster.AttributeDefs.portion_weight,
    ]

    # The device would answer UNSUPPORTED_ATTRIBUTE, so nothing may be sent
    async def unsupported_read(*args, **kwargs):
        raise AssertionError("fake attributes must not be sent")

    cluster.request = mock.AsyncMock(side_effect=unsupported_read)

    success, failure = await cluster.read_attributes(
        fake_attrs, allow_cache=True, manufacturer=0x115F
    )
    assert not failure
    assert success[OppleCluster.AttributeDefs.serving_size] == 1
    assert success[OppleCluster.AttributeDefs.feeding_mode] == FeedingMode.Manual
    # No default: left out instead of failing
    assert OppleCluster.AttributeDefs.feeding not in success
    assert OppleCluster.AttributeDefs.last_feeding_source not in success
    cluster.request.assert_not_called()

    # Reported values win over defaults
    cluster.update_attribute(ZCL_SERVING_SIZE, 3)
    success, _ = await cluster.read_attributes(["serving_size"], only_cache=True)
    assert success["serving_size"] == 3

    # Marks from earlier quirk versions are ignored
    cluster.add_unsupported_attribute(ZCL_CHILD_LOCK, manufacturer_code=0x115F)
    for attr in fake_attrs:
        assert not cluster.is_attribute_unsupported(attr)
    assert not cluster.is_attribute_unsupported(ZCL_CHILD_LOCK)

    with pytest.raises(ValueError, match="same attribute twice"):
        await cluster.read_attributes(["serving_size", ZCL_SERVING_SIZE])

    # Unknown attributes are left to zigpy
    with pytest.raises(KeyError):
        await cluster.read_attributes(["not_a_real_attribute"])
    assert not cluster.is_attribute_unsupported(OppleCluster.AttributeDefs.feeder_attr)
    with pytest.raises(KeyError):
        cluster.is_attribute_unsupported("not_a_real_attribute")

    # The real attribute still goes to the device
    cluster.request.reset_mock()
    cluster.request.side_effect = None
    cluster.request.return_value = [
        [
            foundation.ReadAttributeRecord(
                FEEDER_ATTR, foundation.Status.UNSUPPORTED_ATTRIBUTE, None
            )
        ]
    ]
    _, failure = await cluster.read_attributes([FEEDER_ATTR], allow_cache=True)
    cluster.request.assert_called_once()
    assert FEEDER_ATTR in failure


@pytest.mark.parametrize("quirk", (zhaquirks.xiaomi.aqara.smoke.LumiSensorSmokeAcn03,))
async def test_aqara_smoke_sensor_attribute_update(zigpy_device_from_quirk, quirk):
    """Test update_attribute on Aqara smoke sensor."""

    device = zigpy_device_from_quirk(quirk)

    opple_cluster = device.endpoints[1].opple_cluster
    opple_listener = ClusterListener(opple_cluster)

    ias_cluster = device.endpoints[1].ias_zone
    ias_listener = ClusterListener(ias_cluster)

    zone_status_id = IasZone.AttributeDefs.zone_status.id

    # check that updating Xiaomi smoke attribute also updates zone status on the Ias Zone cluster

    # turn on smoke alarm
    opple_cluster.update_attribute(0x013A, 1)
    assert len(opple_listener.attribute_updates) == 1
    assert len(ias_listener.attribute_updates) == 1
    assert ias_listener.attribute_updates[0][0] == zone_status_id
    assert ias_listener.attribute_updates[0][1] == IasZone.ZoneStatus.Alarm_1

    # turn off smoke alarm
    opple_cluster.update_attribute(0x013A, 0)
    assert len(opple_listener.attribute_updates) == 2
    assert len(ias_listener.attribute_updates) == 2
    assert ias_listener.attribute_updates[1][0] == zone_status_id
    assert ias_listener.attribute_updates[1][1] == 0

    # check if fake dB/m smoke density attribute is also updated
    opple_cluster.update_attribute(0x013B, 10)
    assert len(opple_listener.attribute_updates) == 4
    assert opple_listener.attribute_updates[2][0] == 0x013B
    assert opple_listener.attribute_updates[2][1] == 10
    assert opple_listener.attribute_updates[3][0] == 0x1403  # fake attribute
    assert opple_listener.attribute_updates[3][1] == 0.125


@pytest.mark.parametrize(
    "raw_report, expected_zone_status",
    (
        (
            "1C5F11E10AF700413E0121360C0328190421A81305211E0006240200000000082111010A21"
            "00000C20016620036720016821A800A0210000A12000A22000A32000A42000A52000",
            0,
        ),
    ),
)
async def test_aqara_smoke_sensor_xiaomi_attribute_report(
    zigpy_device_from_quirk, raw_report, expected_zone_status
):
    """Test that a Xiaomi attribute report changes the IAS zone status on Aqara smoke sensor."""
    raw_report = bytes.fromhex(raw_report)

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.smoke.LumiSensorSmokeAcn03)

    opple_cluster = device.endpoints[1].opple_cluster
    opple_listener = ClusterListener(opple_cluster)

    ias_cluster = device.endpoints[1].ias_zone
    ias_listener = ClusterListener(ias_cluster)

    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=opple_cluster.cluster_id,
            src_ep=opple_cluster.endpoint.endpoint_id,
            dst_ep=opple_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(raw_report),
        )
    )

    # check that Xiaomi attribute report also updates attribute cache
    assert len(opple_listener.attribute_updates) == 1
    assert opple_listener.attribute_updates[0][0] == 0x00F7

    # check that Xiaomi attribute report resets smoke zone status
    assert len(ias_listener.attribute_updates) == 1
    assert ias_listener.attribute_updates[0][0] == IasZone.AttributeDefs.zone_status.id
    assert ias_listener.attribute_updates[0][1] == expected_zone_status


@pytest.mark.parametrize(
    "attr_redirect, attr_no_redirect",
    [
        ("system_mode", "unoccupied_heating_setpoint"),
        (
            Thermostat.AttributeDefs.system_mode.id,
            Thermostat.AttributeDefs.unoccupied_heating_setpoint.id,
        ),
    ],
)
async def test_xiaomi_e1_thermostat_rw_redirection(
    zigpy_device_from_quirk,
    attr_redirect,
    attr_no_redirect,
):
    """Test system_mode rw redirection to OppleCluster on Xiaomi E1 thermostat with id and named reads/writes."""

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.thermostat_agl001.AGL001)

    opple_cluster = device.endpoints[1].opple_cluster
    thermostat_cluster = device.endpoints[1].thermostat
    thermostat_listener = ClusterListener(thermostat_cluster)

    # fake read response for attributes: return 1 for all attributes
    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr, foundation.Status.SUCCESS, foundation.TypeValue(None, 1)
            )
            for attr in attributes
        ]
        return (records,)

    # patch read commands
    patch_opple_read = mock.patch.object(
        opple_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    )
    patch_thermostat_read = mock.patch.object(
        thermostat_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    )

    # patch write commands
    patch_opple_write = mock.patch.object(
        opple_cluster,
        "_write_attributes",
        mock.AsyncMock(
            return_value=(
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
            )
        ),
    )
    patch_thermostat_write = mock.patch.object(
        thermostat_cluster,
        "_write_attributes",
        mock.AsyncMock(
            return_value=(
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
            )
        ),
    )

    with (
        patch_opple_read,
        patch_thermostat_read,
        patch_opple_write,
        patch_thermostat_write,
    ):
        # test reads:

        # read system_mode attribute from thermostat cluster
        await thermostat_cluster.read_attributes([attr_redirect])

        # check that system_mode reads were directed to the Opple cluster
        assert len(thermostat_cluster._read_attributes.mock_calls) == 0
        assert len(opple_cluster._read_attributes.mock_calls) == 1
        assert opple_cluster._read_attributes.mock_calls[0][1][0] == [
            0x0271
        ]  # Opple system_mode attribute
        # check that attributes are correctly mapped and updated on ZCL thermostat cluster
        assert (
            Thermostat.AttributeDefs.system_mode.id,
            Thermostat.SystemMode.Heat,
        ) in thermostat_listener.attribute_updates

        thermostat_cluster._read_attributes.reset_mock()
        opple_cluster._read_attributes.reset_mock()
        thermostat_listener.attribute_updates.clear()

        # check that other attribute reads are not redirected
        await thermostat_cluster.read_attributes([attr_no_redirect])

        assert len(thermostat_cluster._read_attributes.mock_calls) == 1
        assert len(opple_cluster._read_attributes.mock_calls) == 0

        thermostat_cluster._read_attributes.reset_mock()
        opple_cluster._read_attributes.reset_mock()
        thermostat_listener.attribute_updates.clear()

        # test writes:

        # write system_mode attribute to thermostat cluster
        await thermostat_cluster.write_attributes(
            {attr_redirect: Thermostat.SystemMode.Heat}
        )

        # check that system_mode writes were directed to the Opple cluster
        assert len(thermostat_cluster._write_attributes.mock_calls) == 0
        assert len(opple_cluster._write_attributes.mock_calls) == 1
        # check ZCL attribute is updated on thermostat cluster
        assert (
            Thermostat.AttributeDefs.system_mode.id,
            Thermostat.SystemMode.Heat,
        ) in thermostat_listener.attribute_updates

        thermostat_cluster._write_attributes.reset_mock()
        opple_cluster._write_attributes.reset_mock()

        # check that other attribute writes are not redirected
        await thermostat_cluster.write_attributes({attr_no_redirect: 2000})

        assert len(thermostat_cluster._write_attributes.mock_calls) == 1
        assert len(opple_cluster._write_attributes.mock_calls) == 0


@pytest.mark.parametrize("quirk", (zhaquirks.xiaomi.aqara.thermostat_agl001.AGL001,))
async def test_xiaomi_e1_thermostat_attribute_update(zigpy_device_from_quirk, quirk):
    """Test update_attribute on Xiaomi E1 thermostat."""

    device = zigpy_device_from_quirk(quirk)

    opple_cluster = device.endpoints[1].opple_cluster
    opple_listener = ClusterListener(opple_cluster)

    thermostat_cluster = device.endpoints[1].thermostat
    thermostat_listener = ClusterListener(thermostat_cluster)

    power_config_cluster = device.endpoints[1].power
    power_config_listener = ClusterListener(power_config_cluster)

    zcl_system_mode_id = Thermostat.AttributeDefs.system_mode.id
    zcl_battery_percentage_id = (
        PowerConfiguration.AttributeDefs.battery_percentage_remaining.id
    )

    # check that updating Xiaomi system_mode also updates an attribute on the Thermostat cluster

    # turn off heating
    opple_cluster.update_attribute(0x0271, 0)
    assert len(opple_listener.attribute_updates) == 1
    assert len(thermostat_listener.attribute_updates) == 1
    assert thermostat_listener.attribute_updates[0][0] == zcl_system_mode_id
    assert thermostat_listener.attribute_updates[0][1] == Thermostat.SystemMode.Off

    # turn on heating
    opple_cluster.update_attribute(0x0271, 1)
    assert len(opple_listener.attribute_updates) == 2
    assert len(thermostat_listener.attribute_updates) == 2
    assert thermostat_listener.attribute_updates[1][0] == zcl_system_mode_id
    assert thermostat_listener.attribute_updates[1][1] == Thermostat.SystemMode.Heat

    # check that updating battery_percentage on the OppleCluster also updates the PowerConfiguration cluster
    opple_cluster.update_attribute(0x040A, 50)  # 50% battery
    assert len(opple_listener.attribute_updates) == 3
    assert len(power_config_listener.attribute_updates) == 1
    assert power_config_listener.attribute_updates[0][0] == zcl_battery_percentage_id
    assert power_config_listener.attribute_updates[0][1] == 100  # ZCL is doubled


@pytest.mark.parametrize(
    "schedule_settings",
    [
        "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
        "mon,tue,wed,thu,fri,sat,sun|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
        "mon|8:00,21.5|18:30,17.5|23:00,22.0|8:00,22.5",
        "sat,sun|0:00,21.5|8:00,17.5|18:00,22.0|23:00,22.5",
    ],
)
async def test_xiaomi_e1_thermostat_schedule_settings_string_representation(
    schedule_settings,
):
    """Test creation of ScheduleSettings from str and converting back to same str."""

    s = ScheduleSettings(schedule_settings)
    assert str(s) == schedule_settings


@pytest.mark.parametrize(
    "schedule_settings",
    [
        "invalid|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
        "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0",
        "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0|9:00,25.0",
        "mon,tue,wed,thu,fri,sat,sun,some_day|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
        "mon|some_time,21.5|18:30,17.5|23:00,22.0|8:00,22.5",
        "mon|8:00,some_temp|18:30,17.5|23:00,22.0|8:00,22.5",
        "mon,tue,wed,thu,fri|8:00,24.0|8:30,17.0|23:00,22.0|8:00,22.0",
        "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|9:00,22.0",
        "mon,tue,wed,thu,fri|8:00.24.0|18:00,17.0|23:00,22.0|9:00,22.0",
        "mon,tue,wed,thu,fri|-8:00,24.0|18:00,17.0|23:00,22.0|9:00,22.0",
        "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|25:00,22.0",
        "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|24:00,22.0",
        "mon,tue,wed,thu,fri|8:00,03.0|18:00,17.0|23:00,22.0|9:00,22.0",
        "mon,tue,wed,thu,fri|8:00,31.0|18:00,17.0|23:00,22.0|9:00,22.0",
        "mon,mon|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
        "mon,tue,wed,thu,fri|8:00,24.1|18:00,17.0|23:00,22.0|9:00,22.0",
        b"\x04>\x01\xe0\x00\x00\t`\x048\x00\x00\x06\xa4\x05d\x00\x00\x08\x98\x81\xe0\x00\x00\x08\x98\x00",
        b"\x00>\x01\xe0\x00\x00\t`\x048\x00\x00\x06\xa4\x05d\x00\x00\x08\x98\x81\xe0\x00\x00\x08\x98",
        b"\x04\x01\x01\xe0\x00\x00\t`\x048\x00\x00\x06\xa4\x05d\x00\x00\x08\x98\x81\xe0\x00\x00\x08\x98",
        None,
    ],
)
async def test_xiaomi_e1_thermostat_schedule_settings_data_validation(
    schedule_settings,
):
    """Test data validation of ScheduleSettings class."""

    with pytest.raises(Exception):
        ScheduleSettings(schedule_settings)


@pytest.mark.parametrize(
    "schedule_event",
    [
        b"\x01\xe0\x00\x00",
        None,
    ],
)
async def test_xiaomi_e1_thermostat_schedule_event_data_validation(schedule_event):
    """Test data validation of ScheduleEvent class."""

    with pytest.raises(Exception):
        ScheduleEvent(schedule_event)


@pytest.mark.parametrize(
    "schedule_settings, expected_bytes",
    [
        (
            "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
            b"\x1a\x04>\x01\xe0\x00\x00\t`\x048\x00\x00\x06\xa4\x05d\x00\x00\x08\x98\x81\xe0\x00\x00\x08\x98",
        )
    ],
)
async def test_xiaomi_e1_thermostat_schedule_settings_serialization(
    schedule_settings, expected_bytes
):
    """Test that serialization works correctly."""

    s = ScheduleSettings(schedule_settings)
    assert s.serialize() == expected_bytes


@pytest.mark.parametrize(
    "schedule_settings, expected_string",
    [
        (
            b"\x04>\x01\xe0\x00\x00\t`\x048\x00\x00\x06\xa4\x05d\x00\x00\x08\x98\x81\xe0\x00\x00\x08\x98",
            "mon,tue,wed,thu,fri|8:00,24.0|18:00,17.0|23:00,22.0|8:00,22.0",
        )
    ],
)
async def test_xiaomi_e1_thermostat_schedule_settings_deserialization(
    schedule_settings, expected_string
):
    """Test that deserialization works correctly."""

    s = ScheduleSettings(schedule_settings)
    assert str(s) == expected_string


@pytest.mark.parametrize(
    "quirk, invalid_iilluminance_report",
    (
        (zhaquirks.xiaomi.aqara.motion_ac02.LumiMotionAC02, 0),
        (zhaquirks.xiaomi.aqara.motion_agl02.MotionT1, -1),
        (zhaquirks.xiaomi.aqara.motion_acn001.MotionE1, -1),
    ),
)
async def test_xiaomi_p1_t1_motion_sensor(
    zigpy_device_from_quirk, quirk, invalid_iilluminance_report
):
    """Test Aqara P1, T1, and E1 motion sensors."""

    device = zigpy_device_from_quirk(quirk)

    opple_cluster = device.endpoints[1].opple_cluster
    opple_listener = ClusterListener(opple_cluster)

    ias_cluster = device.endpoints[1].ias_zone
    ias_listener = ClusterListener(ias_cluster)

    occupancy_cluster = device.endpoints[1].occupancy
    occupancy_listener = ClusterListener(occupancy_cluster)

    illuminance_cluster = device.endpoints[1].illuminance
    illuminance_listener = ClusterListener(illuminance_cluster)

    zcl_zone_status_change_cmd_id = (
        IasZone.ClientCommandDefs.status_change_notification.id
    )
    zcl_occupancy_id = OccupancySensing.AttributeDefs.occupancy.id
    zcl_iilluminance_id = IlluminanceMeasurement.AttributeDefs.measured_value.id

    # send motion and illuminance report 10
    opple_cluster.update_attribute(274, 10 + 65536)

    # confirm manufacturer specific attribute report
    assert len(opple_listener.attribute_updates) == 1
    assert opple_listener.attribute_updates[0][0] == 274
    assert opple_listener.attribute_updates[0][1] == 10 + 65536

    # confirm zone status change notification command
    assert len(ias_listener.cluster_commands) == 1
    assert ias_listener.cluster_commands[0][1] == zcl_zone_status_change_cmd_id
    assert ias_listener.cluster_commands[0][2][0] == IasZone.ZoneStatus.Alarm_1

    # confirm occupancy report
    assert len(occupancy_listener.attribute_updates) == 1
    assert occupancy_listener.attribute_updates[0][0] == zcl_occupancy_id
    assert (
        occupancy_listener.attribute_updates[0][1]
        == OccupancySensing.Occupancy.Occupied
    )

    # confirm illuminance report (with conversion)
    assert len(illuminance_listener.attribute_updates) == 1
    assert illuminance_listener.attribute_updates[0][0] == zcl_iilluminance_id
    assert illuminance_listener.attribute_updates[0][1] == 10000 * math.log10(10) + 1

    # send invalid illuminance report 0xFFFF (and motion)
    opple_cluster.update_attribute(274, 0xFFFF)

    # confirm invalid illuminance report is interpreted as 0 for P1 sensor,
    # and -1 for the T1/E1 sensors, as they don't seem to send invalid illuminance reports
    assert len(illuminance_listener.attribute_updates) == 2
    assert illuminance_listener.attribute_updates[1][0] == zcl_iilluminance_id
    assert illuminance_listener.attribute_updates[1][1] == invalid_iilluminance_report

    # send illuminance report only, parsed via Xiaomi cluster implementation
    opple_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE_E1, create_aqara_attr_report({101: 20})
    )
    assert len(illuminance_listener.attribute_updates) == 3
    assert illuminance_listener.attribute_updates[2][0] == zcl_iilluminance_id
    assert illuminance_listener.attribute_updates[2][1] == 10000 * math.log10(20) + 1


async def test_xiaomi_cluster_parses_attribute_read_response(
    zigpy_device_from_v2_quirk,
):
    """Test that a read response of the Aqara struct is parsed like a report."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")
    opple_cluster = device.endpoints[1].opple_cluster
    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    # battery voltage 3000 mV, battery percentage 50%
    struct = create_aqara_attr_report({1: 3000, 101: 50})

    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr,
                foundation.Status.SUCCESS,
                foundation.TypeValue(DataTypeId.octstr, t.LVBytes(struct)),
            )
            for attr in attributes
        ]
        return (records,)

    with mock.patch.object(
        opple_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    ):
        for read in range(1, 3):
            success, failure = await opple_cluster.read_attributes(
                [opple_cluster.AttributeDefs.aqara_attributes.name]
            )
            assert not failure

            # each read is parsed exactly once, a repeated value included
            assert len(power_listener.attribute_updates) == 2 * read

    assert power_cluster.get("battery_voltage") == 30
    assert power_cluster.get("battery_percentage_remaining") == 100


async def test_xiaomi_cluster_model_read_no_event(zigpy_device_from_v2_quirk):
    """Test that reading the model doesn't fire the reset button event."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")
    basic_cluster = device.endpoints[1].basic
    zha_listener = mock.MagicMock()
    basic_cluster.add_listener(zha_listener)

    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr,
                foundation.Status.SUCCESS,
                foundation.TypeValue(
                    DataTypeId.string, t.CharacterString("lumi.curtain.acn002")
                ),
            )
            for attr in attributes
        ]
        return (records,)

    with mock.patch.object(
        basic_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    ):
        success, failure = await basic_cluster.read_attributes(
            [basic_cluster.AttributeDefs.model.name]
        )

    assert success == {basic_cluster.AttributeDefs.model.name: "lumi.curtain.acn002"}
    assert zha_listener.zha_send_event.mock_calls == []

    # a model report from a reset button press still fires it
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=basic_cluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(
                b"\x18\x01\x0a\x05\x00\x42\x13lumi.curtain.acn002"
            ),
        )
    )
    assert len(zha_listener.zha_send_event.mock_calls) == 1


@pytest.mark.parametrize(
    "quirk, default_reset_s",
    (
        (zhaquirks.xiaomi.aqara.motion_ac02.LumiMotionAC02, 30),
        (zhaquirks.xiaomi.aqara.motion_agl04.LumiLumiMotionAgl04, 60),
    ),
)
async def test_aqara_motion_reset_after_detection_interval(
    zigpy_device_from_quirk, quirk, default_reset_s
):
    """Test that the motion reset interval follows `detection_interval`."""
    detection_interval = zhaquirks.xiaomi.aqara.motion_ac02.DETECTION_INTERVAL
    device = zigpy_device_from_quirk(quirk)

    motion_cluster = device.endpoints[1].ias_zone
    opple_cluster = device.endpoints[1].opple_cluster

    # without a cached detection_interval, fall back to the static reset_s
    assert opple_cluster.get(detection_interval) is None
    assert motion_cluster.reset_after == default_reset_s

    # once detection_interval is known, reset_after follows it
    opple_cluster.update_attribute(detection_interval, 90)
    assert motion_cluster.reset_after == 90


@pytest.mark.parametrize(
    "quirk",
    (
        zhaquirks.xiaomi.aqara.motion_ac02.LumiMotionAC02,
        zhaquirks.xiaomi.aqara.motion_agl04.LumiLumiMotionAgl04,
    ),
)
async def test_aqara_motion_timer_uses_reset_after(zigpy_device_from_quirk, quirk):
    """Test that the motion timer is scheduled with the current `reset_after`."""
    detection_interval = zhaquirks.xiaomi.aqara.motion_ac02.DETECTION_INTERVAL
    device = zigpy_device_from_quirk(quirk)

    motion_cluster = device.endpoints[1].ias_zone
    opple_cluster = device.endpoints[1].opple_cluster
    opple_cluster.update_attribute(detection_interval, 90)

    with mock.patch.object(motion_cluster._loop, "call_later") as call_later:
        motion_cluster.motion_event()
        assert call_later.mock_calls == [
            mock.call(90, motion_cluster._turn_off),
        ]

        # a changed interval is picked up by the next event, no restart needed
        opple_cluster.update_attribute(detection_interval, 15)
        motion_cluster.motion_event()
        assert call_later.mock_calls[-1] == mock.call(15, motion_cluster._turn_off)


@pytest.mark.parametrize(
    "quirk, cluster_name, raw_report, expected_results",
    (
        (
            zhaquirks.xiaomi.aqara.weather.Weather2,
            "basic",
            "18200A01FF412501214F0B0421A84305214E020624010000000064299B096521BE1B662B138D01000A21900D",
            [
                2459,  # temperature
                7102,  # humidity
                1016.51,  # pressure
                28.9,  # battery voltage
                54,  # battery percent * 2
            ],
        ),
        (
            zhaquirks.xiaomi.aqara.sensor_ht_agl02.LumiSensorHtAgl02,
            "opple_cluster",
            "1C5F11860AF700412D0121B60B0328170421A81305210B000624060000000008211D010A210"
            "0000C200164292D09652904186629E903",
            [
                2349,  # temperature
                6148,  # humidity
                1001,  # pressure
                30.0,  # battery voltage
                127,  # battery percent * 2
            ],
        ),
    ),
)
async def test_xiaomi_weather(
    zigpy_device_from_quirk, quirk, cluster_name, raw_report, expected_results
):
    """Test Aqara weather sensors."""
    raw_report = bytes.fromhex(raw_report)
    device = zigpy_device_from_quirk(quirk)
    xiaomi_attr_cluster = getattr(device.endpoints[1], cluster_name)

    temperature_cluster = device.endpoints[1].temperature
    temperature_listener = ClusterListener(temperature_cluster)

    humidity_cluster = device.endpoints[1].humidity
    humidity_listener = ClusterListener(humidity_cluster)

    pressure_cluster = device.endpoints[1].pressure
    pressure_listener = ClusterListener(pressure_cluster)

    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    zcl_temperature_id = TemperatureMeasurement.AttributeDefs.measured_value.id
    zcl_humidity_id = RelativeHumidity.AttributeDefs.measured_value.id
    zcl_pressure_id = PressureMeasurement.AttributeDefs.measured_value.id
    zcl_power_voltage_id = PowerConfiguration.AttributeDefs.battery_voltage.id
    zcl_power_percent_id = (
        PowerConfiguration.AttributeDefs.battery_percentage_remaining.id
    )

    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=xiaomi_attr_cluster.cluster_id,
            src_ep=xiaomi_attr_cluster.endpoint.endpoint_id,
            dst_ep=xiaomi_attr_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(raw_report),
        )
    )

    assert len(temperature_listener.attribute_updates) == 1
    assert temperature_listener.attribute_updates[0][0] == zcl_temperature_id
    assert temperature_listener.attribute_updates[0][1] == expected_results[0]

    assert len(humidity_listener.attribute_updates) == 1
    assert humidity_listener.attribute_updates[0][0] == zcl_humidity_id
    assert humidity_listener.attribute_updates[0][1] == expected_results[1]

    assert len(pressure_listener.attribute_updates) == 1
    assert pressure_listener.attribute_updates[0][0] == zcl_pressure_id
    assert pressure_listener.attribute_updates[0][1] == expected_results[2]

    assert len(power_listener.attribute_updates) == 2
    assert power_listener.attribute_updates[0][0] == zcl_power_voltage_id
    assert power_listener.attribute_updates[0][1] == expected_results[3]
    assert power_listener.attribute_updates[1][0] == zcl_power_percent_id
    assert power_listener.attribute_updates[1][1] == expected_results[4]


@pytest.mark.parametrize(
    "raw_report, expected_results",
    (
        [
            "1C5F11C10A01FF41210121DB0B03281F0421A8430521B60006240B000000000A21CA356410000B210800",
            [
                3100,  # temperature
                9031.899869919436,  # illuminance
                30.4,  # battery voltage
                154,  # battery percent * 2
            ],
        ],
    ),
)
async def test_xiaomi_motion_sensor_misc(
    zigpy_device_from_quirk, raw_report, expected_results
):
    """Test device temperature, illuminance, and power from old Aqara motion sensor models."""
    raw_report = bytes.fromhex(raw_report)

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.motion_aq2.MotionAQ2)

    basic_cluster = device.endpoints[1].basic

    device_temperature_cluster = device.endpoints[1].device_temperature
    device_temperature_listener = ClusterListener(device_temperature_cluster)

    illuminance_cluster = device.endpoints[1].illuminance
    illuminance_listener = ClusterListener(illuminance_cluster)

    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    zcl_device_temperature_id = DeviceTemperature.AttributeDefs.current_temperature.id
    zcl_illuminance_id = IlluminanceMeasurement.AttributeDefs.measured_value.id
    zcl_power_voltage_id = PowerConfiguration.AttributeDefs.battery_voltage.id
    zcl_power_percent_id = (
        PowerConfiguration.AttributeDefs.battery_percentage_remaining.id
    )

    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=basic_cluster.cluster_id,
            src_ep=basic_cluster.endpoint.endpoint_id,
            dst_ep=basic_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(raw_report),
        )
    )

    assert len(device_temperature_listener.attribute_updates) == 1
    assert (
        device_temperature_listener.attribute_updates[0][0] == zcl_device_temperature_id
    )
    assert device_temperature_listener.attribute_updates[0][1] == expected_results[0]

    assert len(illuminance_listener.attribute_updates) == 1
    assert illuminance_listener.attribute_updates[0][0] == zcl_illuminance_id
    assert illuminance_listener.attribute_updates[0][1] == expected_results[1]

    assert len(power_listener.attribute_updates) == 2
    assert power_listener.attribute_updates[0][0] == zcl_power_voltage_id
    assert power_listener.attribute_updates[0][1] == expected_results[2]
    assert power_listener.attribute_updates[1][0] == zcl_power_percent_id
    assert power_listener.attribute_updates[1][1] == expected_results[3]


@pytest.mark.parametrize("quirk", (zhaquirks.xiaomi.aqara.plug.Plug,))
async def test_xiaomi_power_cluster_not_used(zigpy_device_from_quirk, caplog, quirk):
    """Test log is printed which warns when a device reports battery mV readout.

    ... even though XiaomiPowerConfigurationCluster is not used. This explicitly uses the Plug quirk
    which will always report this message, as this shouldn't have a battery readout.
    Other battery-powered devices might implement the XiaomiPowerConfigurationCluster in the future,
    so they would no longer report this message.
    """
    caplog.set_level(logging.DEBUG)  # relevant message is currently DEBUG level

    device = zigpy_device_from_quirk(quirk)
    basic_cluster = device.endpoints[1].basic

    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    # fake a battery voltage attribute report
    basic_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE, create_aqara_attr_report({1: 2300})
    )

    # confirm that no battery voltage attribute was updated
    assert len(power_listener.attribute_updates) == 0

    # confirm that a debug message was logged
    assert (
        "Xiaomi battery voltage attribute received but XiaomiPowerConfiguration not used"
        in caplog.text
    )


@pytest.mark.parametrize("quirk", (zhaquirks.xiaomi.aqara.plug_eu.PlugMMEU01,))
async def test_xiaomi_battery_voltage_without_power_cluster(
    zigpy_device_from_quirk, caplog, quirk
):
    """Test a battery voltage is ignored on an endpoint without a power cluster.

    The rest of the Aqara struct must still be applied.
    """
    caplog.set_level(logging.DEBUG)  # relevant message is currently DEBUG level

    device = zigpy_device_from_quirk(quirk)
    assert not hasattr(device.endpoints[1], "power")
    basic_cluster = device.endpoints[1].basic

    electrical_listener = ClusterListener(device.endpoints[1].electrical_measurement)

    # battery voltage (key 1) followed by power (key 152)
    basic_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE, create_aqara_attr_report({1: 2300, 152: 12.5})
    )

    # confirm that the power after the battery voltage was still applied
    assert electrical_listener.attribute_updates == [
        (ElectricalMeasurement.AttributeDefs.active_power.id, 125)
    ]

    # confirm that a debug message was logged
    assert (
        "Xiaomi battery voltage attribute received but XiaomiPowerConfiguration not used"
        in caplog.text
    )


def test_xiaomi_e1_roller_curtain_battery(zigpy_device_from_v2_quirk):
    """Test Aqara E1 roller curtain battery reporting."""
    # Ideally, get a real Xiaomi "heartbeat" message to test.
    # For now, fake the heartbeat message and check if battery parsing works.

    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")

    basic_cluster = device.endpoints[1].basic
    ClusterListener(basic_cluster)

    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    zcl_power_voltage_id = PowerConfiguration.AttributeDefs.battery_voltage.id
    zcl_power_percent_id = (
        PowerConfiguration.AttributeDefs.battery_percentage_remaining.id
    )

    # battery voltage: 2895 mV
    # battery percentage: 80%
    basic_cluster.update_attribute(
        XIAOMI_AQARA_ATTRIBUTE, create_aqara_attr_report({1: 2895, 101: 60})
    )

    # confirm that battery voltage attribute and percentage were each updated just once,
    # so we verify the percent value sent was used,
    # and the voltage value sent was only used for the voltage and not also for the percentage
    assert len(power_listener.attribute_updates) == 2

    # verify voltage and percentage values match the values sent
    assert power_listener.attribute_updates[0][0] == zcl_power_voltage_id
    assert power_listener.attribute_updates[0][1] == 28.9
    assert power_listener.attribute_updates[1][0] == zcl_power_percent_id
    assert power_listener.attribute_updates[1][1] == 120


@pytest.mark.parametrize(
    ("value", "expected_percentage"),
    [
        (76, 152),
        (0, 0),
        (100, 200),
        (0xFF, None),  # uint8 non-value
        (101, None),
    ],
)
async def test_xiaomi_e1_roller_battery_percentage_report(
    zigpy_device_from_v2_quirk, value, expected_percentage
):
    """Test Aqara E1 roller forwards Aqara battery percentage reports."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")
    opple_cluster = device.endpoints[1].opple_cluster
    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    # manufacturer-specific report of 0x040A (uint8) with Lumi's manufacturer code
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=opple_cluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(
                b"\x1c\x5f\x11\x01\x0a\x0a\x04\x20" + bytes([value])
            ),
        )
    )

    assert opple_cluster.get("battery_percentage") == value

    if expected_percentage is None:
        assert power_listener.attribute_updates == []
        return

    assert power_listener.attribute_updates == [
        (
            PowerConfiguration.AttributeDefs.battery_percentage_remaining.id,
            expected_percentage,
        )
    ]


async def test_xiaomi_e1_roller_battery_percentage_read_redirection(
    zigpy_device_from_v2_quirk,
):
    """Test Aqara E1 roller reads the battery percentage from the Aqara cluster."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")
    opple_cluster = device.endpoints[1].opple_cluster
    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)
    battery_attr = PowerConfiguration.AttributeDefs.battery_percentage_remaining

    opple_read = mock.AsyncMock(
        return_value=(
            [
                foundation.ReadAttributeRecord(
                    0x040A,
                    foundation.Status.SUCCESS,
                    foundation.TypeValue(DataTypeId.uint8, t.uint8_t(76)),
                )
            ],
        )
    )

    with mock.patch.object(opple_cluster, "_read_attributes", opple_read):
        # same calls as ZHA's startup reads, by name and by id
        success, failure = await power_cluster.read_attributes(
            [battery_attr.name, PowerConfiguration.AttributeDefs.battery_voltage.name],
            allow_cache=False,
            only_cache=False,
        )
        assert success == {battery_attr.name: 152}
        assert failure == {
            PowerConfiguration.AttributeDefs.battery_voltage.name: (
                foundation.Status.UNSUPPORTED_ATTRIBUTE
            )
        }

        success, failure = await power_cluster.read_attributes([battery_attr.id])
        assert success == {battery_attr.id: 152}
        assert failure == {}

    # the device was asked for the Aqara attribute, with Lumi's manufacturer code
    assert opple_read.call_count == 2
    assert opple_read.mock_calls[0].args[0] == [0x040A]
    assert opple_read.mock_calls[0].kwargs["manufacturer"] == 0x115F

    # the read responses updated the power cluster through the Aqara cluster
    assert power_listener.attribute_updates == [
        (battery_attr.id, 152),
        (battery_attr.id, 152),
    ]
    assert power_cluster.get(battery_attr.id) == 152

    # with an empty Aqara cache, a cache-only read uses the power cluster's cache
    opple_cluster._attr_cache.clear()
    with mock.patch.object(opple_cluster, "_read_attributes", opple_read):
        success, failure = await power_cluster.read_attributes(
            [battery_attr.name], allow_cache=True, only_cache=True
        )
    assert opple_read.call_count == 2
    assert success == {battery_attr.name: 152}
    assert failure == {}

    # also when the Aqara attribute is cached as unsupported
    opple_cluster.add_unsupported_attribute(0x040A)
    success, failure = await power_cluster.read_attributes(
        [battery_attr.name], allow_cache=True, only_cache=True
    )
    assert success == {battery_attr.name: 152}
    assert failure == {}

    # an invalid battery percentage is read as the ZCL invalid value
    opple_read.return_value = (
        [
            foundation.ReadAttributeRecord(
                0x040A,
                foundation.Status.SUCCESS,
                foundation.TypeValue(DataTypeId.uint8, t.uint8_t(0xFF)),
            )
        ],
    )
    power_listener.attribute_updates.clear()
    with mock.patch.object(opple_cluster, "_read_attributes", opple_read):
        success, failure = await power_cluster.read_attributes([battery_attr.name])
    assert success == {battery_attr.name: 0xFF}
    assert power_listener.attribute_updates == []
    assert power_cluster.get(battery_attr.id) == 152


@pytest.mark.parametrize(
    "raw_report, expected_results",
    (
        [
            "1C5F11670AF700412E0121B00C0328190421A8130521090006240D0000000008211E010A2100000C20016410016620036720016821A800",
            [
                32.5,  # battery voltage
                200,  # battery percent * 2
            ],
        ],
    ),
)
async def test_xiaomi_t1_door_sensor(
    zigpy_device_from_quirk, raw_report, expected_results
):
    """Test Aqara T1 door sensor."""
    raw_report = bytes.fromhex(raw_report)

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.magnet_agl02.MagnetT1)

    on_off_cluster = device.endpoints[1].out_clusters[OnOff.cluster_id]
    on_off_listener = ClusterListener(on_off_cluster)

    # check open state
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=on_off_cluster.cluster_id,
            src_ep=on_off_cluster.endpoint.endpoint_id,
            dst_ep=on_off_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(bytes.fromhex("185D0A00001001")),
        )
    )

    assert len(on_off_listener.attribute_updates) == 1
    assert on_off_listener.attribute_updates[0][0] == OnOff.AttributeDefs.on_off.id
    assert on_off_listener.attribute_updates[0][1] == t.Bool.true

    # check closed state
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=on_off_cluster.cluster_id,
            src_ep=on_off_cluster.endpoint.endpoint_id,
            dst_ep=on_off_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(bytes.fromhex("185D0A00001000")),
        )
    )

    assert len(on_off_listener.attribute_updates) == 2
    assert on_off_listener.attribute_updates[1][0] == OnOff.AttributeDefs.on_off.id
    assert on_off_listener.attribute_updates[1][1] == t.Bool.false

    opple_cluster = device.endpoints[1].opple_cluster
    ClusterListener(opple_cluster)

    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    zcl_power_voltage_id = PowerConfiguration.AttributeDefs.battery_voltage.id
    zcl_power_percent_id = (
        PowerConfiguration.AttributeDefs.battery_percentage_remaining.id
    )

    # check Xiaomi attribute report
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=opple_cluster.cluster_id,
            src_ep=opple_cluster.endpoint.endpoint_id,
            dst_ep=opple_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(raw_report),
        )
    )

    assert len(power_listener.attribute_updates) == 2
    assert power_listener.attribute_updates[0][0] == zcl_power_voltage_id
    assert power_listener.attribute_updates[0][1] == expected_results[0]
    assert power_listener.attribute_updates[1][0] == zcl_power_percent_id
    assert power_listener.attribute_updates[1][1] == expected_results[1]


@pytest.mark.parametrize(
    "command, command_id, value",
    [
        (
            WindowCovering.ServerCommandDefs.up_open.id,
            WindowCovering.ServerCommandDefs.go_to_lift_percentage.id,
            0,
        ),
        (
            WindowCovering.ServerCommandDefs.down_close.id,
            WindowCovering.ServerCommandDefs.go_to_lift_percentage.id,
            100,
        ),
        (
            WindowCovering.ServerCommandDefs.stop.id,
            WindowCovering.ServerCommandDefs.stop.id,
            None,
        ),
    ],
)
async def test_xiaomi_e1_driver_commands(
    zigpy_device_from_quirk, command, command_id, value
):
    """Test Aqara E1 driver commands for basic movement functions using WindowCovering cluster."""
    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.driver_curtain_e1.DriverE1)

    window_covering_cluster = device.endpoints[1].window_covering
    p = mock.patch.object(window_covering_cluster, "request", mock.AsyncMock())

    with p as request_mock:
        request_mock.return_value = (foundation.Status.SUCCESS, "done")

        # test command
        await window_covering_cluster.command(command)
        assert request_mock.call_count == 1
        assert request_mock.call_args[0][1] == command_id
        if value is not None:
            assert request_mock.call_args[0][3] == value


@pytest.mark.parametrize(
    "device_level, converted_level",
    [
        (0, 0),
        (1, 50),
        (2, 100),
    ],
)
async def test_xiaomi_e1_driver_light_level(
    zigpy_device_from_quirk, device_level, converted_level
):
    """Test Aqara E1 driver light level cluster conversion."""
    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.driver_curtain_e1.DriverE1)

    opple_cluster = device.endpoints[1].opple_cluster
    opple_listener = ClusterListener(opple_cluster)
    opple_zcl_iilluminance_id = 0x0429

    illuminance_cluster = device.endpoints[1].illuminance
    illuminance_listener = ClusterListener(illuminance_cluster)
    zcl_iilluminance_id = IlluminanceMeasurement.AttributeDefs.measured_value.id

    # send motion and illuminance report 10
    opple_cluster.update_attribute(opple_zcl_iilluminance_id, device_level)

    # confirm manufacturer specific attribute report
    assert len(opple_listener.attribute_updates) == 1
    assert opple_listener.attribute_updates[0][0] == opple_zcl_iilluminance_id
    assert opple_listener.attribute_updates[0][1] == device_level

    # confirm illuminance report (with conversion)
    assert len(illuminance_listener.attribute_updates) == 1
    assert illuminance_listener.attribute_updates[0][0] == zcl_iilluminance_id

    assert (
        device_level == 0
        and converted_level == 0
        or (
            illuminance_listener.attribute_updates[0][1]
            == 10000 * math.log10(converted_level) + 1
        )
    )


@pytest.mark.parametrize(
    "command, value, read_current_position",
    [
        (WindowCovering.ServerCommandDefs.up_open.id, 1, True),
        (WindowCovering.ServerCommandDefs.down_close.id, 0, True),
        (WindowCovering.ServerCommandDefs.stop.id, 2, True),
    ],
)
async def test_xiaomi_e1_roller_commands_1(
    zigpy_device_from_v2_quirk, command, value, read_current_position
):
    """Test Aqara E1 roller commands for basic movement functions using MultistateOutput Cluster."""
    device = zigpy_device_from_v2_quirk(
        LUMI,
        "lumi.curtain.acn002",
        cluster_ids={1: {MultistateOutput.cluster_id: ClusterType.Server}},
    )

    window_covering_cluster = device.endpoints[1].window_covering
    window_covering_listener = ClusterListener(window_covering_cluster)
    window_covering_attr_id = (
        WindowCovering.AttributeDefs.current_position_lift_percentage.id
    )

    analog_cluster = device.endpoints[1].analog_output
    analog_attr_id = AnalogOutput.AttributeDefs.present_value.id

    multistate_cluster = device.endpoints[1].multistate_output
    multistate_attr_id = MultistateOutput.AttributeDefs.present_value.id

    # fake read response for attributes: return 1 for all attributes
    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr, foundation.Status.SUCCESS, foundation.TypeValue(None, 1)
            )
            for attr in attributes
        ]
        return (records,)

    # patch read commands
    patch_window_covering_read = mock.patch.object(
        window_covering_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=mock_read),
    )
    patch_analog_read = mock.patch.object(
        analog_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    )

    # patch write commands
    patch_multistate_write = mock.patch.object(
        multistate_cluster,
        "_write_attributes",
        mock.AsyncMock(
            return_value=(
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
            )
        ),
    )

    with (
        patch_window_covering_read,
        patch_analog_read,
        patch_multistate_write as mock_writes,
    ):
        # test command
        await window_covering_cluster.command(command)
        assert multistate_cluster._write_attributes.call_count == 1
        assert (
            multistate_cluster._write_attributes.call_args[0][0][0].attrid
            == multistate_attr_id
        )
        assert (
            multistate_cluster._write_attributes.call_args[0][0][0].value.value == value
        )
        if read_current_position:
            # confirm the window covering cluster read was redirected
            assert len(window_covering_cluster._read_attributes.mock_calls) == 0

            # confirm the analog output read occurs
            assert len(analog_cluster._read_attributes.mock_calls) == 1
            assert analog_cluster._read_attributes.mock_calls[0][1][0] == [
                analog_attr_id
            ]

            # confirm the position was updated on the ZCL WindowCovering cluster
            assert len(window_covering_listener.attribute_updates) == 1
            assert window_covering_listener.attribute_updates[0] == (
                window_covering_attr_id,
                100 - 1,
            )
        else:
            # confirm the command did not read the current position
            assert len(analog_cluster._read_attributes.mock_calls) == 0

        assert len(mock_writes.mock_calls) == 1
        assert mock_writes.mock_calls[0].args[0] == [
            foundation.Attribute(
                attrid=MultistateOutput.AttributeDefs.present_value.id,
                value=foundation.TypeValue(
                    type=foundation.DataTypeId.uint16, value=value
                ),
            )
        ]


@pytest.mark.parametrize(
    "command, value, read_current_position",
    [
        (WindowCovering.ServerCommandDefs.go_to_lift_percentage.id, 60, True),
    ],
)
async def test_xiaomi_e1_roller_commands_2(
    zigpy_device_from_v2_quirk, command, value, read_current_position
):
    """Test Aqara E1 roller commands for go to lift percentage using AnalogOutput cluster."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")

    window_covering_cluster = device.endpoints[1].window_covering
    window_covering_listener = ClusterListener(window_covering_cluster)
    window_covering_attr_id = (
        WindowCovering.AttributeDefs.current_position_lift_percentage.id
    )

    analog_cluster = device.endpoints[1].analog_output
    analog_listener = ClusterListener(analog_cluster)
    analog_attr_id = AnalogOutput.AttributeDefs.present_value.id

    # fake read response for attributes: return 1 for all attributes
    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr, foundation.Status.SUCCESS, foundation.TypeValue(None, 1)
            )
            for attr in attributes
        ]
        return (records,)

    # patch read commands
    patch_window_covering_read = mock.patch.object(
        window_covering_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=mock_read),
    )
    patch_analog_read = mock.patch.object(
        analog_cluster, "_read_attributes", mock.AsyncMock(side_effect=mock_read)
    )

    # patch write commands
    patch_analog_write = mock.patch.object(
        analog_cluster,
        "_write_attributes",
        mock.AsyncMock(
            return_value=(
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
            )
        ),
    )

    with (
        patch_window_covering_read,
        patch_analog_read,
        patch_analog_write,
    ):
        # test go to lift percentage command
        await window_covering_cluster.go_to_lift_percentage(value)
        assert analog_cluster._write_attributes.call_count == 1
        assert (
            analog_cluster._write_attributes.call_args[0][0][0].attrid == analog_attr_id
        )
        assert (
            analog_cluster._write_attributes.call_args[0][0][0].value.value
            == 100 - value
        )

        # confirm the AnalogOutput present_value was updated
        assert analog_listener.attribute_updates[0] == (
            analog_attr_id,
            100 - value,
        )
        if read_current_position:
            # confirm the window covering cluster read was redirected
            assert len(window_covering_cluster._read_attributes.mock_calls) == 0

            # confirm the analog output read occurs
            assert len(analog_cluster._read_attributes.mock_calls) == 1
            assert analog_cluster._read_attributes.mock_calls[0][1][0] == [
                analog_attr_id
            ]

            # confirm the position was updated on the ZCL WindowCovering cluster with the read value
            assert len(window_covering_listener.attribute_updates) == 1
            assert window_covering_listener.attribute_updates[0] == (
                window_covering_attr_id,
                100 - 1,
            )
        else:
            # confirm the command did not read the current position
            assert len(analog_cluster._read_attributes.mock_calls) == 0

            # confirm the AnalogOutput write did not update the current WindowCovering position
            assert len(window_covering_listener.attribute_updates) == 0

        # with keyword arguments, as ZHA sends a command with parameters
        analog_cluster._write_attributes.reset_mock()
        await window_covering_cluster.go_to_lift_percentage(percentage_lift_value=value)
        assert analog_cluster._write_attributes.call_count == 1
        assert (
            analog_cluster._write_attributes.call_args[0][0][0].value.value
            == 100 - value
        )

    # confirm non-mapped commands return status UNSUP_CLUSTER_COMMAND
    _, status = await window_covering_cluster.go_to_tilt_percentage(value)
    assert status == foundation.Status.UNSUP_CLUSTER_COMMAND


@pytest.mark.parametrize(
    "attr, expected_value, target_attr, target_cluster",
    [
        (
            WindowCovering.AttributeDefs.current_position_lift_percentage,
            99,
            AnalogOutput.AttributeDefs.present_value,
            AnalogOutput,
        ),  # Redirect with read success
        (
            WindowCovering.AttributeDefs.current_position_lift_percentage,
            None,
            AnalogOutput.AttributeDefs.present_value,
            AnalogOutput,
        ),  # Redirect with read failure
        (
            WindowCovering.AttributeDefs.config_status,
            1,
            None,
            None,
        ),  # Regular read success
        (
            WindowCovering.AttributeDefs.config_status,
            None,
            None,
            None,
        ),  # Regular read failure
    ],
)
async def test_xiaomi_e1_roller_window_covering_read_redirection(
    zigpy_device_from_v2_quirk,
    attr: foundation.ZCLAttributeDef,
    expected_value: int | None,
    target_attr: foundation.ZCLAttributeDef | None,
    target_cluster: Cluster | None,
):
    """Test Aqara E1 roller WindowCovering attribute read redirection."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")

    window_covering_cluster = device.endpoints[1].window_covering
    window_covering_listener = ClusterListener(window_covering_cluster)

    redirect = False
    if target_attr and target_cluster:
        target_cluster = getattr(device.endpoints[1], target_cluster.ep_attribute)
        redirect = True

    # fake read response for attributes, a value of 1 is returned if expected_value is not None
    def mock_read(attributes, manufacturer=None):
        records = [
            foundation.ReadAttributeRecord(
                attr,
                foundation.Status.SUCCESS
                if expected_value
                else foundation.Status.FAILURE,
                foundation.TypeValue(None, 1),
            )
            for attr in attributes
        ]
        return (records,)

    # patch window covering read command
    patch_window_covering_read = mock.patch.object(
        window_covering_cluster,
        "_read_attributes",
        mock.AsyncMock(side_effect=(mock_read)),
    )

    if redirect:
        # patch target cluster read command
        patch_target_read = mock.patch.object(
            target_cluster,
            "_read_attributes",
            mock.AsyncMock(side_effect=(mock_read)),
        )
        with (
            patch_window_covering_read,
            patch_target_read,
        ):
            # read attribute from WindowCovering cluster using id and name
            await window_covering_cluster.read_attributes([attr.id])
            await window_covering_cluster.read_attributes([attr.name])

            # confirm the reads were redirected to the target cluster
            assert len(window_covering_cluster._read_attributes.mock_calls) == 0
            assert len(target_cluster._read_attributes.mock_calls) == 2
            assert target_cluster._read_attributes.mock_calls[0][1][0] == [
                target_attr.id
            ]
            assert target_cluster._read_attributes.mock_calls[1][1][0] == [
                target_attr.id
            ]
    else:
        with (
            patch_window_covering_read,
        ):
            # read attribute from WindowCovering cluster using id and name
            await window_covering_cluster.read_attributes([attr.id])
            await window_covering_cluster.read_attributes([attr.name])

            # confirm the reads occurred normally
            assert len(window_covering_cluster._read_attributes.mock_calls) == 2
            assert window_covering_cluster._read_attributes.mock_calls[0][1][0] == [
                attr.id
            ]
            assert window_covering_cluster._read_attributes.mock_calls[1][1][0] == [
                attr.id
            ]

    if not expected_value:
        # check read fails do not trigger an attribute update
        assert len(window_covering_listener.attribute_updates) == 0
        return

    # check the WindowCovering attribute was updated by the reads
    assert len(window_covering_listener.attribute_updates) == 2
    assert window_covering_listener.attribute_updates[0] == (
        attr.id,
        expected_value,
    )
    assert window_covering_listener.attribute_updates[1] == (
        attr.id,
        expected_value,
    )


async def test_xiaomi_e1_roller_position_updates(
    zigpy_device_from_v2_quirk,
):
    """Test Aqara E1 roller lift position updates on read/report only."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")

    window_covering_cluster = device.endpoints[1].window_covering
    window_covering_listener = ClusterListener(window_covering_cluster)

    analog_cluster = device.endpoints[1].analog_output
    analog_listener = ClusterListener(analog_cluster)
    analog_attr = AnalogOutput.AttributeDefs.present_value

    # patch read command for a success response
    patch_analog_read = mock.patch.object(
        analog_cluster,
        "_read_attributes",
        mock.AsyncMock(
            return_value=(
                [
                    foundation.ReadAttributeRecord(
                        analog_attr.id,
                        foundation.Status.SUCCESS,
                        foundation.TypeValue(None, 40),
                    )
                ],
            )
        ),
    )

    with patch_analog_read:
        analog_listener.attribute_updates.clear()
        window_covering_listener.attribute_updates.clear()

        await analog_cluster.read_attributes([analog_attr.id])

        # read events should update the WindowCovering position
        assert len(window_covering_listener.attribute_updates) == 1
        assert window_covering_listener.attribute_updates[0] == (
            WindowCovering.AttributeDefs.current_position_lift_percentage.id,
            60,
        )

    # report events should update the WindowCovering position
    attr = foundation.Attribute(
        attrid=analog_attr.id,
        value=foundation.TypeValue(0x39, t.Single(25.0)),
    )
    hdr = foundation.ZCLHeader.general(
        1,
        foundation.GeneralCommand.Report_Attributes,
        direction=foundation.Direction.Server_to_Client,
    ).serialize()
    cmd = (
        foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Report_Attributes]
        .schema([attr])
        .serialize()
    )

    window_covering_listener.attribute_updates.clear()
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=analog_cluster.cluster_id,
            src_ep=analog_cluster.endpoint.endpoint_id,
            dst_ep=analog_cluster.endpoint.endpoint_id,
            data=t.SerializableBytes(hdr + cmd),
        )
    )

    assert len(window_covering_listener.attribute_updates) == 1
    assert window_covering_listener.attribute_updates[0] == (
        WindowCovering.AttributeDefs.current_position_lift_percentage.id,
        75,
    )


async def test_xiaomi_e1_roller_device_lift_position_reports_ignored(
    zigpy_device_from_v2_quirk,
):
    """Test Aqara E1 roller ignores lift position reports sent by the device itself."""
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.curtain.acn002")

    analog_cluster = device.endpoints[1].analog_output
    window_covering_cluster = device.endpoints[1].window_covering
    window_covering_listener = ClusterListener(window_covering_cluster)
    lift_attr = WindowCovering.AttributeDefs.current_position_lift_percentage

    tsn = itertools.count(1)

    def report(cluster, attr_id: int, data_type: DataTypeId, value) -> None:
        """Send an attribute report from the device to the given cluster."""
        hdr = foundation.ZCLHeader.general(
            next(tsn),
            foundation.GeneralCommand.Report_Attributes,
            direction=foundation.Direction.Server_to_Client,
        ).serialize()
        cmd = (
            foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Report_Attributes]
            .schema([Attribute(attrid=attr_id, value=TypeValue(data_type, value))])
            .serialize()
        )
        device.packet_received(
            t.ZigbeePacket(
                profile_id=zha.PROFILE_ID,
                cluster_id=cluster.cluster_id,
                src_ep=1,
                dst_ep=1,
                data=t.SerializableBytes(hdr + cmd),
            )
        )

    # the position is derived from the AnalogOutput `present_value`: 40% open
    report(
        analog_cluster,
        AnalogOutput.AttributeDefs.present_value.id,
        DataTypeId.single,
        t.Single(40.0),
    )
    assert window_covering_cluster.get(lift_attr.name) == 60
    assert window_covering_listener.attribute_updates == [(lift_attr.id, 60)]

    # the device also reports the lift percentage itself, with a value that does not
    # track the actual position: it must not overwrite the AnalogOutput based position,
    # and it must not reach the cover entity as an attribute update either
    report(window_covering_cluster, lift_attr.id, DataTypeId.uint8, t.uint8_t(0))
    assert window_covering_cluster.get(lift_attr.name) == 60
    assert window_covering_listener.attribute_updates == [(lift_attr.id, 60)]

    # other attributes reported by the device are still handled normally
    config_status_attr = WindowCovering.AttributeDefs.config_status
    report(
        window_covering_cluster,
        config_status_attr.id,
        DataTypeId.map8,
        t.bitmap8(0b0000_1011),
    )
    assert window_covering_cluster.get(config_status_attr.name) == 0b0000_1011


@pytest.mark.parametrize("endpoint", [(1), (2)])
async def test_aqara_t2_relay(zigpy_device_from_quirk, endpoint):
    """Test Aqara T2 relay."""

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.switch_acn047.AqaraT2Relay)
    mi_cluster = device.endpoints[endpoint].multistate_input
    mi_listener = ClusterListener(mi_cluster)
    zha_listener = mock.MagicMock()
    mi_cluster.add_listener(zha_listener)

    buttons = {1: BUTTON_1, 2: BUTTON_2}

    # Button press triggers zha_send_event
    mi_cluster.update_attribute(MultistateInput.AttributeDefs.present_value.id, 1)
    assert zha_listener.zha_send_event.mock_calls == [
        mock.call(
            buttons[endpoint],
            {
                PRESS_TYPE: buttons[endpoint],
                ATTR_ID: MultistateInput.AttributeDefs.present_value.id,
                VALUE: 1,
                ENDPOINT_ID: endpoint,
            },
        )
    ]

    # Regular attribute updates still work
    mi_cluster.update_attribute(MultistateInput.AttributeDefs.state_text.id, "foo")
    assert len(mi_listener.attribute_updates) == 2
    # First update is the legacy cache update for fake attribute 0 (button state)
    assert mi_listener.attribute_updates[0] == (0, buttons[endpoint])
    # Second update is the state_text attribute
    assert (
        mi_listener.attribute_updates[1][0]
        == MultistateInput.AttributeDefs.state_text.id
    )
    assert mi_listener.attribute_updates[1][1] == "foo"


def test_aqara_acn003_signature_match(assert_signature_matches_quirk):
    """Test signature."""
    signature = {
        "node_descriptor": "NodeDescriptor(logical_type=<LogicalType.Router: 1>, complex_descriptor_available=0, user_descriptor_available=0, reserved=0, aps_flags=0, frequency_band=<FrequencyBand.Freq2400MHz: 8>, mac_capability_flags=<MACCapabilityFlags.FullFunctionDevice|MainsPowered|RxOnWhenIdle|AllocateAddress: 142>, manufacturer_code=4447, maximum_buffer_size=82, maximum_incoming_transfer_size=82, server_mask=11264, maximum_outgoing_transfer_size=82, descriptor_capability_field=<DescriptorCapability.NONE: 0>, *allocate_address=True, *is_alternate_pan_coordinator=False, *is_coordinator=False, *is_end_device=False, *is_full_function_device=True, *is_mains_powered=True, *is_receiver_on_when_idle=True, *is_router=True, *is_security_capable=False)",
        "endpoints": {
            "1": {
                "profile_id": 0x0104,
                "device_type": "0x0102",
                "in_clusters": [
                    "0x0000",
                    "0x0003",
                    "0x0004",
                    "0x0005",
                    "0x0006",
                    "0x0008",
                    "0x0300",
                    "0xfcc0",
                ],
                "out_clusters": ["0x000a", "0x0019"],
            }
        },
        "manufacturer": "Aqara",
        "model": "lumi.light.acn003",
        "class": "aqara_light.LumiLightAcn003",
    }

    assert_signature_matches_quirk(
        zhaquirks.xiaomi.aqara.light_acn.LumiLightAcn003, signature
    )


def test_aqara_acn014_signature_match(assert_signature_matches_quirk):
    """Test signature."""
    signature = {
        "node_descriptor": "NodeDescriptor(logical_type=<LogicalType.Router: 1>, complex_descriptor_available=0, user_descriptor_available=0, reserved=0, aps_flags=0, frequency_band=<FrequencyBand.Freq2400MHz: 8>, mac_capability_flags=<MACCapabilityFlags.FullFunctionDevice|MainsPowered|RxOnWhenIdle|AllocateAddress: 142>, manufacturer_code=4447, maximum_buffer_size=82, maximum_incoming_transfer_size=82, server_mask=11264, maximum_outgoing_transfer_size=82, descriptor_capability_field=<DescriptorCapability.NONE: 0>, *allocate_address=True, *is_alternate_pan_coordinator=False, *is_coordinator=False, *is_end_device=False, *is_full_function_device=True, *is_mains_powered=True, *is_receiver_on_when_idle=True, *is_router=True, *is_security_capable=False)",
        "endpoints": {
            "1": {
                "profile_id": 0x0104,
                "device_type": "0x010c",
                "in_clusters": [
                    "0x0000",
                    "0x0002",
                    "0x0003",
                    "0x0004",
                    "0x0005",
                    "0x0006",
                    "0x0008",
                    "0x0009",
                    "0x000c",
                    "0x000f",
                    "0x0012",
                    "0x0300",
                    "0x0702",
                    "0x0b04",
                    "0xfcc0",
                ],
                "out_clusters": ["0x000a", "0x0019"],
            },
            "21": {
                "profile_id": 0x0104,
                "device_type": "0x010c",
                "in_clusters": ["0x000c"],
                "out_clusters": [],
            },
            "31": {
                "profile_id": 0x0104,
                "device_type": "0x010c",
                "in_clusters": ["0x000c"],
                "out_clusters": [],
            },
            "242": {
                "profile_id": 0xA1E0,
                "device_type": "0x0061",
                "in_clusters": [],
                "out_clusters": ["0x0021"],
            },
        },
        "manufacturer": "LUMI",
        "model": "lumi.light.acn014",
        "class": "zigpy.device.Device",
    }

    assert_signature_matches_quirk(
        zhaquirks.xiaomi.aqara.light_acn.LumiLightAcn014, signature
    )


@pytest.mark.parametrize(
    "occupancy_value, expected_occ_status, motion_value, expected_motion_status",
    [
        (0, OccupancySensing.Occupancy.Unoccupied, 2, 0),
        (1, OccupancySensing.Occupancy.Occupied, 3, IasZone.ZoneStatus.Alarm_1),
        (1, OccupancySensing.Occupancy.Occupied, 4, 0),
    ],
)
async def test_aqara_fp1e_sensor(
    zigpy_device_from_v2_quirk,
    occupancy_value,
    expected_occ_status,
    motion_value,
    expected_motion_status,
):
    """Test Aqara FP1E sensor."""
    device = zigpy_device_from_v2_quirk("aqara", "lumi.sensor_occupy.agl1")

    opple_cluster = device.endpoints[1].opple_cluster
    ias_cluster = device.endpoints[1].ias_zone
    occupancy_cluster = device.endpoints[1].occupancy

    opple_listener = ClusterListener(opple_cluster)
    ias_listener = ClusterListener(ias_cluster)
    occupancy_listener = ClusterListener(occupancy_cluster)

    # update custom occupancy attribute id
    opple_cluster.update_attribute(0x0142, occupancy_value)
    assert len(opple_listener.attribute_updates) == 1

    # confirm occupancy cluster is updated
    assert len(occupancy_listener.attribute_updates) == 1
    assert (
        occupancy_listener.attribute_updates[0][0]
        == OccupancySensing.AttributeDefs.occupancy.id
    )
    assert occupancy_listener.attribute_updates[0][1] == expected_occ_status

    # update custom motion attribute id
    opple_cluster.update_attribute(0x0160, motion_value)
    assert len(opple_listener.attribute_updates) == 2

    # confirm ias cluster is updated
    assert len(ias_listener.attribute_updates) == 1
    assert ias_listener.attribute_updates[0][0] == IasZone.AttributeDefs.zone_status.id
    assert ias_listener.attribute_updates[0][1] == expected_motion_status


def test_h1_wireless_remotes(zigpy_device_from_v2_quirk):
    """Test Aqara H1 wireless remote quirk adds missing endpoints."""
    # create device with endpoint 1 only and verify we don't get a KeyError
    device = zigpy_device_from_v2_quirk(LUMI, "lumi.remote.b28ac1")

    # verify the quirk adds endpoints 2 and 3
    assert 2 in device.endpoints
    assert 3 in device.endpoints

    # verify the quirk adds the correct clusters to the new endpoints
    assert OnOff.cluster_id in device.endpoints[2].out_clusters
    assert OnOff.cluster_id in device.endpoints[3].out_clusters

    assert MultistateInput.cluster_id in device.endpoints[2].in_clusters
    assert MultistateInput.cluster_id in device.endpoints[3].in_clusters


@pytest.mark.parametrize("endpoint", [(1), (2)])
def test_t1m_ceiling_light(zigpy_device_from_v2_quirk, endpoint):
    """Test Aqara T1M ceiling light quirk adds missing endpoints."""

    # create the device with 2 endpoints (one for each light on the T1M)
    device = zigpy_device_from_v2_quirk(AQARA, "lumi.light.acn032", endpoint_ids=[1, 2])
    assert AqaraLightT1M.cluster_id in device.endpoints[endpoint].in_clusters

    aqara_cluster = device.endpoints[endpoint].opple_cluster
    cluster_listener = ClusterListener(aqara_cluster)

    aqara_cluster.update_attribute(AqaraLightT1M.AttributeDefs.power_on_state.id, 0x01)
    assert len(cluster_listener.attribute_updates) == 1
    assert (
        cluster_listener.attribute_updates[0][0]
        == AqaraLightT1M.AttributeDefs.power_on_state.id
    )
    assert cluster_listener.attribute_updates[0][1] == LumiPowerOnStateMode.LastState

    aqara_cluster.update_attribute(AqaraLightT1M.AttributeDefs.power_on_state.id, 0x02)
    assert len(cluster_listener.attribute_updates) == 2
    assert (
        cluster_listener.attribute_updates[1][0]
        == AqaraLightT1M.AttributeDefs.power_on_state.id
    )
    assert cluster_listener.attribute_updates[1][1] == LumiPowerOnStateMode.Off


async def test_lumi_magnet_sensor_aq2_bad_direction(zigpy_device_from_quirk, caplog):
    """Test Aqara Magnet Sensor AQ2 quirk dealing with bad ZCL command direction."""

    device = zigpy_device_from_quirk(zhaquirks.xiaomi.aqara.magnet_aq2.MagnetAQ2)
    listener = ClusterListener(device.endpoints[1].out_clusters[OnOff.cluster_id])

    # The device has a bad ZCL header and reports the incorrect direction for commands
    with caplog.at_level(logging.WARNING):
        device.packet_received(
            t.ZigbeePacket(
                profile_id=260,
                cluster_id=6,
                src_ep=1,
                dst_ep=1,
                data=t.SerializableBytes(bytes.fromhex("18930A00001001")),
            )
        )

    # No warning gets logged
    assert not caplog.text

    # Our matching logic should be forgiving
    assert listener.attribute_updates == [(0, t.Bool.true)]


def test_air_monitor_attribute_scaling(zigpy_device_from_v2_quirk):
    """Test Aqara air monitor CO2 and temperature attribute scaling."""
    device = zigpy_device_from_v2_quirk("LUMI", "lumi.airm.fhac01")

    co2 = device.endpoints[1].carbon_dioxide_concentration
    co2._update_attribute(
        CarbonDioxideConcentration.AttributeDefs.measured_value.id, 400_000_000
    )
    assert co2.get("measured_value") == 400.0

    temp = device.endpoints[1].device_temperature
    temp._update_attribute(DeviceTemperature.AttributeDefs.current_temperature.id, 25)
    assert temp.get("current_temperature") == 2500


async def test_mija_button_up_event(zigpy_device_from_quirk):
    """Test the Mija wireless switch sends a button_up event for every release."""
    device = zigpy_device_from_quirk(zhaquirks.xiaomi.mija.sensor_switch.MijaButton)
    on_off_cluster = device.endpoints[1].out_clusters[OnOff.cluster_id]
    zha_listener = mock.MagicMock()
    on_off_cluster.add_listener(zha_listener)

    on_off = OnOff.AttributeDefs.on_off.id

    # A short press, a double press, and a hold
    on_off_cluster.update_attribute(on_off, t.Bool.false)
    on_off_cluster.update_attribute(on_off, t.Bool.true)
    on_off_cluster.update_attribute(0x8000, t.uint8_t(2))
    on_off_cluster.update_attribute(on_off, t.Bool.false)
    # The hold timer runs out
    on_off_cluster._timer_handle.cancel()
    on_off_cluster._hold_timeout()
    on_off_cluster.update_attribute(on_off, t.Bool.true)

    # The derived click and hold events are unchanged
    assert zha_listener.zha_send_event.mock_calls == [
        mock.call("button_up", []),
        mock.call("click", {"click_type": "single"}),
        mock.call("click", {"click_type": "double"}),
        mock.call("hold", []),
        mock.call("button_up", []),
        mock.call("release", []),
    ]


def test_w100_signature_and_clusters(zigpy_device_from_v2_quirk):
    """W100 quirk matches and swaps in its custom clusters on all endpoints."""
    device = zigpy_device_from_v2_quirk(
        "Aqara", "lumi.sensor_ht.agl001", endpoint_ids=[1, 2, 3]
    )

    ep1 = device.endpoints[1]
    assert isinstance(ep1.temperature, TemperatureMeasurementCluster)
    assert isinstance(ep1.humidity, RelativeHumidityCluster)
    assert isinstance(ep1.power, XiaomiPowerConfiguration)
    assert isinstance(ep1.opple_cluster, XiaomiAqaraE1Cluster)

    # the three buttons live on endpoints 1/2/3
    for ep_id in (1, 2, 3):
        assert isinstance(
            device.endpoints[ep_id].multistate_input, MultistateInputCluster
        )


@pytest.mark.parametrize(
    "endpoint, value, expected_action, expected_press",
    [
        (1, 1, "1_single", "single"),
        (2, 2, "2_double", "double"),
        (3, 0, "3_hold", "hold"),
        (1, 255, "1_release", "release"),
    ],
)
def test_w100_button_events(
    zigpy_device_from_v2_quirk, endpoint, value, expected_action, expected_press
):
    """A button press on any endpoint fires the expected zha_send_event."""
    device = zigpy_device_from_v2_quirk(
        "Aqara", "lumi.sensor_ht.agl001", endpoint_ids=[1, 2, 3]
    )
    mi_cluster = device.endpoints[endpoint].multistate_input
    zha_listener = mock.MagicMock()
    mi_cluster.add_listener(zha_listener)

    mi_cluster.update_attribute(STATUS_TYPE_ATTR, value)

    assert zha_listener.zha_send_event.mock_calls == [
        mock.call(
            expected_action,
            {
                BUTTON: endpoint,
                PRESS_TYPE: expected_press,
                ATTR_ID: STATUS_TYPE_ATTR,
                VALUE: value,
            },
        )
    ]


def test_w100_battery_from_heartbeat(zigpy_device_from_v2_quirk):
    """The 0xFCC0 heartbeat tag 102 feeds battery percent into the power cluster."""
    device = zigpy_device_from_v2_quirk(
        "Aqara", "lumi.sensor_ht.agl001", endpoint_ids=[1, 2, 3]
    )
    opple_cluster = device.endpoints[1].opple_cluster
    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    percent_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id

    # heartbeat carrying 87 % battery percent in tag 102 (uint8, as on the device —
    # the W100 sends no tag-1 voltage)
    report = bytes([102]) + foundation.TypeValue(0x20, t.uint8_t(87)).serialize()
    opple_cluster.update_attribute(XIAOMI_AQARA_ATTRIBUTE_E1, report)

    assert (percent_id, 87 * 2) in power_listener.attribute_updates


async def test_w100_ignores_zcl_battery_reports(zigpy_device_from_v2_quirk):
    """ZCL battery reports (always 0 on the W100) don't overwrite the heartbeat value."""
    device = zigpy_device_from_v2_quirk(
        "Aqara", "lumi.sensor_ht.agl001", endpoint_ids=[1, 2, 3]
    )
    power_cluster = device.endpoints[1].power
    power_listener = ClusterListener(power_cluster)

    percent_id = PowerConfiguration.AttributeDefs.battery_percentage_remaining.id
    attr = foundation.Attribute(
        attrid=percent_id, value=foundation.TypeValue(0x20, t.uint8_t(0))
    )
    hdr = foundation.ZCLHeader.general(
        1,
        foundation.GeneralCommand.Report_Attributes,
        direction=foundation.Direction.Server_to_Client,
    ).serialize()
    cmd = (
        foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Report_Attributes]
        .schema([attr])
        .serialize()
    )

    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=power_cluster.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(hdr + cmd),
        )
    )

    assert power_listener.attribute_updates == []

    # other general commands still reach the base handler: a device-initiated
    # read gets a Read_Attributes_rsp task
    hdr = foundation.ZCLHeader.general(
        2,
        foundation.GeneralCommand.Read_Attributes,
        direction=foundation.Direction.Server_to_Client,
    ).serialize()
    cmd = (
        foundation.GENERAL_COMMANDS[foundation.GeneralCommand.Read_Attributes]
        .schema([percent_id])
        .serialize()
    )

    with mock.patch.object(power_cluster, "create_catching_task") as task_mock:
        device.packet_received(
            t.ZigbeePacket(
                profile_id=260,
                cluster_id=power_cluster.cluster_id,
                src_ep=1,
                dst_ep=1,
                data=t.SerializableBytes(hdr + cmd),
            )
        )

    assert len(task_mock.mock_calls) == 1
    task_mock.call_args.args[0].close()  # discard the un-awaited response coroutine


async def test_aqara_t1_mini_switch_sets_event_mode(zigpy_device_from_quirk):
    """Test configuring the Aqara T1 mini switch puts it in event mode."""
    device = zigpy_device_from_quirk(SwitchAQ3B2)
    cluster = device.endpoints[1].in_clusters[XiaomiAqaraE1Cluster.cluster_id]

    with mock.patch.object(
        cluster.endpoint, "request", mock.AsyncMock()
    ) as request_mock:
        request_mock.return_value = (foundation.Status.SUCCESS, "done")
        await device.apply_custom_configuration()

    assert len(request_mock.mock_calls) == 1
    call = request_mock.mock_calls[0]
    assert call.kwargs["cluster"] == XiaomiAqaraE1Cluster.cluster_id
    hdr, data = foundation.ZCLHeader.deserialize(call.kwargs["data"])
    assert hdr.manufacturer == 0x115F
    assert hdr.command_id == foundation.GeneralCommand.Write_Attributes
    assert hdr.direction == foundation.Direction.Client_to_Server
    # attribute 0x0009, type uint8, value 1 (event mode)
    assert data == b"\x09\x00\x20\x01"


async def test_aqara_t1_mini_switch_event_mode_write_failure(zigpy_device_from_quirk):
    """Test a failing operation mode write doesn't fail the configuration."""
    device = zigpy_device_from_quirk(SwitchAQ3B2)
    cluster = device.endpoints[1].in_clusters[XiaomiAqaraE1Cluster.cluster_id]

    with mock.patch.object(
        cluster.endpoint, "request", mock.AsyncMock(side_effect=TimeoutError)
    ):
        await device.apply_custom_configuration()


@pytest.mark.parametrize(
    "present_value, command",
    [(0, "hold"), (1, "single"), (2, "double"), (255, "release")],
)
async def test_aqara_t1_mini_switch_press_events(
    zigpy_device_from_quirk, present_value, command
):
    """Test the event mode reports of the T1 mini switch fire the press events."""
    device = zigpy_device_from_quirk(SwitchAQ3B2)
    multistate_cluster = device.endpoints[1].multistate_input
    listener = mock.MagicMock()
    multistate_cluster.add_listener(listener)

    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=MultistateInput.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(
                foundation.ZCLHeader.general(
                    tsn=1,
                    command_id=foundation.GeneralCommand.Report_Attributes,
                    direction=foundation.Direction.Server_to_Client,
                ).serialize()
                + b"\x55\x00\x21"
                + present_value.to_bytes(2, "little")
            ),
        )
    )

    assert listener.zha_send_event.mock_calls == [
        mock.call(command, {VALUE: present_value})
    ]


W100_THERMOSTAT_IEEE = t.EUI64.convert("54:ef:44:10:01:3a:fe:d0")
W100_HUB_IEEE = bytes.fromhex("54ef4480711a")
W100_PMTSD_MARKER = bytes.fromhex("08000844")
W100_SUBSCRIBE_TAIL = bytes.fromhex(
    "08000844150a0109e7a9bae8b083e58a9f000000000001012a40"
)
W100_FRAME_ATTR = W100AqaraCluster.AttributeDefs.sensor_link.id
W100_HA_STATE_ATTR = W100AqaraCluster.AttributeDefs.ha_thermostat_state.id
W100_HA_STEP_ATTR = W100AqaraCluster.AttributeDefs.ha_setpoint_step.id
W100_SENSOR_MODE_ATTR = W100AqaraCluster.AttributeDefs.sensor_mode.id


@pytest.fixture
def w100_thermostat(zigpy_device_from_v2_quirk):
    """W100 virtual thermostat and Aqara cluster, with device writes and reads mocked."""
    device = zigpy_device_from_v2_quirk(
        "Aqara",
        "lumi.sensor_ht.agl001",
        endpoint_ids=[1, 2, 3],
        ieee=W100_THERMOSTAT_IEEE,
    )
    opple = device.endpoints[1].opple_cluster
    opple._write_attributes = mock.AsyncMock(
        return_value=[
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
        ]
    )
    opple._read_attributes = mock.AsyncMock(return_value=[[]])
    opple.bind = mock.AsyncMock()
    opple._frame_counter = 0x10  # the first frame uses 0x11
    return device.endpoints[1].thermostat, opple


def w100_written(opple, attrid: int) -> list[Any]:
    """Return the values written to the device for an attribute."""
    return [
        record.value.value
        for call in opple._write_attributes.mock_calls
        for record in call.args[0]
        if record.attrid == attrid
    ]


def w100_split_frame(frame: bytes) -> tuple[int, int, int, bytes]:
    """Check the header of a 0xFFF2 frame, return (type, counter, action, payload)."""
    frame = bytes(frame)
    assert frame[:2] == b"\xaa\x71"
    assert sum(frame[:6]) % 256 == 0  # header checksum
    assert frame[7] == 0x41
    payload = frame[9:]
    assert frame[2] == len(payload) + 3
    assert frame[8] == len(payload)
    return frame[3], frame[4], frame[6], payload


def w100_pmtsd(text: str) -> bytes:
    """Return the payload of a PMTSD state frame."""
    ascii_text = text.encode()
    return (
        b"\x00\x00"
        + W100_HUB_IEEE
        + W100_PMTSD_MARKER
        + bytes([len(ascii_text)])
        + ascii_text
    )


async def w100_receive_frame(opple, frame: bytes) -> None:
    """Deliver a 0xFFF2 report from the device and wait for the quirk to answer."""
    opple._update_attribute(W100_FRAME_ATTR, t.LVBytes(frame))
    await asyncio.gather(*opple._background_tasks)


def test_w100_thermostat_defaults(w100_thermostat):
    """The virtual thermostat starts as a heating thermostat with sane defaults."""
    thermostat, _ = w100_thermostat

    assert thermostat.get("system_mode") == Thermostat.SystemMode.Heat
    assert thermostat.get("occupied_heating_setpoint") == 2000
    assert thermostat.get("min_heat_setpoint_limit") == 500
    assert thermostat.get("max_heat_setpoint_limit") == 3000
    assert (
        thermostat.get("ctrl_sequence_of_oper")
        == Thermostat.ControlSequenceOfOperation.Heating_Only
    )


async def test_w100_thermostat_stays_off_the_air(w100_thermostat):
    """The W100 has no Thermostat cluster: bind, reporting and reads stay local."""
    thermostat, _ = w100_thermostat
    device = thermostat.endpoint.device

    with (
        mock.patch.object(device, "request", mock.AsyncMock()) as zcl_request,
        mock.patch.object(device.zdo, "request", mock.AsyncMock()) as zdo_request,
    ):
        await thermostat.bind()
        await thermostat.configure_reporting("local_temperature", 30, 900, 25)
        success, _ = await thermostat.read_attributes(
            ["system_mode", "occupied_heating_setpoint"]
        )

    zcl_request.assert_not_called()
    zdo_request.assert_not_called()
    assert success == {
        "system_mode": Thermostat.SystemMode.Heat,
        "occupied_heating_setpoint": 2000,
    }


@pytest.mark.parametrize(
    ("setpoint", "expected", "cached"),
    [
        (2000, "P0_M1_T20_S0_D0", 2000),
        (2149, "P0_M1_T21_S0_D0", 2100),
        # half a degree rounds up, like zigbee2mqtt (not Python's banker's rounding)
        (2150, "P0_M1_T22_S0_D0", 2200),
        (2250, "P0_M1_T23_S0_D0", 2300),
    ],
)
async def test_w100_setpoint_is_sent_as_pmtsd(
    w100_thermostat, setpoint, expected, cached
):
    """A setpoint write is sent as a whole-degree PMTSD frame, and cached as sent."""
    thermostat, opple = w100_thermostat

    await thermostat.write_attributes({"occupied_heating_setpoint": setpoint})

    [frame] = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(frame) == (0x44, 0x11, 0x05, w100_pmtsd(expected))
    # the panel shows the whole degree, so that is what the thermostat reports
    assert thermostat.get("occupied_heating_setpoint") == cached


async def test_w100_turning_off_sends_p1(w100_thermostat):
    """Off is sent as P1, keeping the heat mode and the setpoint."""
    thermostat, opple = w100_thermostat

    await thermostat.write_attributes({"system_mode": Thermostat.SystemMode.Off})

    [frame] = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(frame)[3] == w100_pmtsd("P1_M1_T20_S0_D0")
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Off


async def test_w100_frame_counter_increments(w100_thermostat):
    """The W100 expects an incrementing counter in every frame."""
    thermostat, opple = w100_thermostat

    await thermostat.write_attributes({"occupied_heating_setpoint": 2100})
    await thermostat.write_attributes({"occupied_heating_setpoint": 2200})

    counters = [
        w100_split_frame(frame)[1] for frame in w100_written(opple, W100_FRAME_ATTR)
    ]
    assert counters == [0x11, 0x12]


@pytest.mark.parametrize(
    "mode",
    [
        Thermostat.SystemMode.Cool,
        Thermostat.SystemMode.Auto,
        Thermostat.SystemMode.Fan_only,
    ],
)
async def test_w100_rejects_unsupported_modes(w100_thermostat, mode):
    """Only Off and Heat are supported: nothing is sent or cached otherwise."""
    thermostat, opple = w100_thermostat

    with pytest.raises(ValueError, match="supports"):
        await thermostat.write_attributes({"system_mode": mode})

    assert not w100_written(opple, W100_FRAME_ATTR)
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Heat


@pytest.mark.parametrize("setpoint", [499, 3001])
async def test_w100_rejects_out_of_range_setpoints(w100_thermostat, setpoint):
    """The setpoint must stay within 5-30 °C."""
    thermostat, opple = w100_thermostat

    with pytest.raises(ValueError, match="between"):
        await thermostat.write_attributes({"occupied_heating_setpoint": setpoint})

    assert not w100_written(opple, W100_FRAME_ATTR)
    assert thermostat.get("occupied_heating_setpoint") == 2000


async def test_w100_rejected_write_is_not_cached(w100_thermostat):
    """A write the device rejects must not leave the requested value cached."""
    thermostat, opple = w100_thermostat
    # a device names the attribute it rejected (a record without one is ignored)
    opple._write_attributes.return_value = [
        [
            foundation.WriteAttributesStatusRecord(
                foundation.Status.FAILURE, W100_FRAME_ATTR
            )
        ]
    ]

    with pytest.raises(DeliveryError):
        await thermostat.write_attributes({"occupied_heating_setpoint": 2300})

    assert thermostat.get("occupied_heating_setpoint") == 2000


async def test_w100_thermostat_mode_subscribes_and_unsubscribes(w100_thermostat):
    """Turning the thermostat mode on links the panel to the thermostat, off unlinks."""
    _, opple = w100_thermostat
    device_ieee = bytes(W100_THERMOSTAT_IEEE.serialize()[::-1])  # big-endian

    await opple.write_attributes({"thermostat_mode": ThermostatMode.On})

    [frame] = w100_written(opple, W100_FRAME_ATTR)
    frame_type, _, action, payload = w100_split_frame(frame)
    assert (frame_type, action) == (0x44, 0x02)
    assert payload[:2] == b"\x68\x91"
    assert payload[4:13] == b"\x18" + device_ieee
    assert payload[13:] == b"\x00\x00" + W100_HUB_IEEE + W100_SUBSCRIBE_TAIL
    assert opple.get("thermostat_mode") == ThermostatMode.On

    opple._write_attributes.reset_mock()
    await opple.write_attributes({"thermostat_mode": ThermostatMode.Off})

    [frame] = w100_written(opple, W100_FRAME_ATTR)
    frame_type, _, action, payload = w100_split_frame(frame)
    assert (frame_type, action) == (0x44, 0x04)
    assert payload[4:13] == b"\x18" + device_ieee
    assert payload[13:] == bytes(12)
    assert opple.get("thermostat_mode") == ThermostatMode.Off


@pytest.mark.parametrize(
    ("sensor_mode", "expected"),
    [
        (0, ThermostatMode.Off),
        (1, ThermostatMode.On),
        (2, ThermostatMode.Off),  # bit 1 is the external display sensor
        (3, ThermostatMode.On),
    ],
)
def test_w100_thermostat_mode_follows_sensor_mode(
    w100_thermostat, sensor_mode, expected
):
    """Bit 0 of 0xFCC0/0x0172 is the thermostat mode."""
    _, opple = w100_thermostat

    opple._update_attribute(W100_SENSOR_MODE_ATTR, sensor_mode)

    assert opple.get("thermostat_mode") == expected


async def test_w100_acknowledges_and_answers_a_pmtsd_request(w100_thermostat):
    """A PMTSD request is acknowledged, then answered with the current state."""
    thermostat, opple = w100_thermostat
    await thermostat.write_attributes({"occupied_heating_setpoint": 2300})
    opple._write_attributes.reset_mock()

    request = build_frame(
        0x31, 0x05, b"\x00\x00" + W100_HUB_IEEE + W100_PMTSD_MARKER, frame_type=0x84
    )
    await w100_receive_frame(opple, request)

    ack, state = w100_written(opple, W100_FRAME_ATTR)
    # the acknowledgement reuses the counter of the frame it answers
    assert w100_split_frame(ack) == (
        0x24,
        0x31,
        0x05,
        b"\x00\x00\x00" + W100_HUB_IEEE + b"\x00",
    )
    assert w100_split_frame(state)[0] == 0x44
    assert w100_split_frame(state)[3] == w100_pmtsd("P0_M1_T23_S0_D0")


@pytest.mark.parametrize(
    ("update", "mode", "setpoint", "echo"),
    [
        ("T19", Thermostat.SystemMode.Heat, 1900, "P0_M1_T19_S0_D0"),
        ("P1", Thermostat.SystemMode.Off, 2000, "P1_M1_T20_S0_D0"),
        ("P0_T24", Thermostat.SystemMode.Heat, 2400, "P0_M1_T24_S0_D0"),
        # out of range: clamped, and the clamped value is echoed back to the panel
        ("T35", Thermostat.SystemMode.Heat, 3000, "P0_M1_T30_S0_D0"),
        # cool/auto are not supported: the mode is reverted on the panel
        ("M0", Thermostat.SystemMode.Heat, 2000, "P0_M1_T20_S0_D0"),
        ("M2_T22", Thermostat.SystemMode.Heat, 2200, "P0_M1_T22_S0_D0"),
        # malformed: ignored, but still answered so the panel does not block
        ("Tx", Thermostat.SystemMode.Heat, 2000, "P0_M1_T20_S0_D0"),
    ],
)
async def test_w100_device_changes_are_merged_and_echoed(
    w100_thermostat, update, mode, setpoint, echo
):
    """The panel sends only what changed: merge it, then echo the whole state."""
    thermostat, opple = w100_thermostat
    ascii_update = update.encode()
    frame = build_frame(
        0x40,
        0x05,
        b"\x00\x00"
        + W100_HUB_IEEE
        + W100_PMTSD_MARKER
        + bytes([len(ascii_update)])
        + ascii_update,
        frame_type=0x84,
    )

    await w100_receive_frame(opple, frame)

    ack, state = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(ack)[:2] == (0x24, 0x40)
    assert w100_split_frame(state)[3] == w100_pmtsd(echo)
    assert thermostat.get("system_mode") == mode
    assert thermostat.get("occupied_heating_setpoint") == setpoint


async def test_w100_failed_acknowledgement_is_not_fatal(w100_thermostat):
    """A failing write must not raise out of the report handler."""
    _, opple = w100_thermostat
    opple._write_attributes.side_effect = TimeoutError

    request = build_frame(
        0x31, 0x05, b"\x00\x00" + W100_HUB_IEEE + W100_PMTSD_MARKER, frame_type=0x84
    )
    await w100_receive_frame(opple, request)


async def test_w100_ha_protocol_writes_only_the_changed_field(w100_thermostat):
    """Firmware answering 0x0175 uses the TLV protocol, one tag per change."""
    thermostat, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)

    await thermostat.write_attributes({"occupied_heating_setpoint": 2150})
    await thermostat.write_attributes({"system_mode": Thermostat.SystemMode.Off})

    assert not w100_written(opple, W100_FRAME_ATTR)
    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "02296608",  # setpoint tag only, 21.50 °C
        "013000",  # mode tag only, Off
    ]
    assert thermostat.get("occupied_heating_setpoint") == 2150
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Off


async def test_w100_ha_protocol_subscribes_with_state_limits_and_allowed_modes(
    w100_thermostat,
):
    """Turning the thermostat mode on writes the step, state, limits and allowed modes."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)

    await opple.write_attributes({"thermostat_mode": ThermostatMode.On})

    assert w100_written(opple, W100_HA_STEP_ATTR) == [50]
    [state] = w100_written(opple, W100_HA_STATE_ATTR)
    assert bytes(state).hex() == (
        "013004"  # mode: heat
        "0229d007"  # setpoint: 20.00 °C
        "033005"  # fan: auto
        "0429f401"  # min heat: 5 °C
        "0529b80b"  # max heat: 30 °C
        "0629f401"  # min cool
        "0729b80b"  # max cool
        "081811"  # allowed modes: off + heat
        "091800"  # allowed fan modes: none, so the panel hides the fan
    )

    opple._write_attributes.reset_mock()
    await opple.write_attributes({"thermostat_mode": ThermostatMode.Off})

    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "001000"
    ]


@pytest.mark.parametrize(
    ("report", "mode", "setpoint"),
    [
        ("0130040229d007", Thermostat.SystemMode.Heat, 2000),
        ("0130000229f401", Thermostat.SystemMode.Off, 500),
    ],
)
def test_w100_ha_protocol_reports_update_the_thermostat(
    w100_thermostat, report, mode, setpoint
):
    """A 0x0174 report from the panel is mirrored into the virtual thermostat."""
    thermostat, opple = w100_thermostat

    opple._update_attribute(W100_HA_STATE_ATTR, t.LVBytes(bytes.fromhex(report)))

    assert thermostat.get("system_mode") == mode
    assert thermostat.get("occupied_heating_setpoint") == setpoint


def test_w100_local_temperature_follows_the_sensor(zigpy_device_from_v2_quirk):
    """The panel's own measurement is the thermostat's local temperature."""
    device = zigpy_device_from_v2_quirk(
        "Aqara", "lumi.sensor_ht.agl001", endpoint_ids=[1, 2, 3]
    )

    device.endpoints[1].temperature._update_attribute(
        TemperatureMeasurement.AttributeDefs.measured_value.id, 2150
    )

    assert device.endpoints[1].thermostat.get("local_temperature") == 2150


def test_w100_keeps_only_the_climate_entity():
    """ZHA's other Thermostat entities mean nothing for a virtual thermostat."""
    entry = next(
        entry
        for entry in DEVICE_REGISTRY
        if entry.source.module == "zhaquirks.xiaomi.aqara.sensor_ht_agl001"
    )
    quirk_definition = entry.zha_device_factory.quirk_definition

    # every sensor and number of the Thermostat cluster goes, the climate entity stays
    assert {
        (f.endpoint_id, f.cluster_id, f.platform)
        for f in quirk_definition.disabled_default_entities
    } == {
        (1, Thermostat.cluster_id, EntityPlatform.SENSOR),
        (1, Thermostat.cluster_id, EntityPlatform.NUMBER),
    }
    # the button event entities have no attribute: only the select has one
    assert [
        entity.attribute_name
        for entity in quirk_definition.entity_metadata
        if hasattr(entity, "attribute_name")
    ] == ["thermostat_mode"]


# Frames captured from a W100 on firmware 0.0.0_1641
W100_CAPTURED_ACK = bytes.fromhex("aa710d24ab0905410a00000054ef4480711a00")
W100_CAPTURED_REQUEST = bytes.fromhex("aa710f84015106410f000054ef4480711a08000844")
W100_CAPTURED_EVENT = bytes.fromhex("aa721184034c014111000054ef4480711a080008440000")


async def test_w100_acknowledges_frames_by_type_not_by_header(w100_thermostat):
    """The panel also sends 0x72 frames: they need an acknowledgement too."""
    thermostat, opple = w100_thermostat

    await w100_receive_frame(opple, W100_CAPTURED_EVENT)

    [ack] = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(ack) == (
        0x24,
        0x03,
        0x05,
        b"\x00\x00\x00" + W100_HUB_IEEE + b"\x00",
    )
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Heat
    assert thermostat.get("occupied_heating_setpoint") == 2000


async def test_w100_answers_the_request_a_real_panel_sent(w100_thermostat):
    """The request the W100 sent after subscribing is acknowledged, then answered."""
    _, opple = w100_thermostat

    await w100_receive_frame(opple, W100_CAPTURED_REQUEST)

    ack, state = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(ack)[:2] == (0x24, 0x01)
    assert w100_split_frame(state)[3] == w100_pmtsd("P0_M1_T20_S0_D0")


async def test_w100_does_not_acknowledge_acknowledgements(w100_thermostat):
    """The panel's acknowledgement of our frames is not answered."""
    _, opple = w100_thermostat

    await w100_receive_frame(opple, W100_CAPTURED_ACK)

    assert not w100_written(opple, W100_FRAME_ATTR)


# A setpoint change the panel sent when "+" was pressed (20 -> 21 °C): "M1_T21"
W100_CAPTURED_SETPOINT = bytes.fromhex(
    "aa7217840d3c014117000054ef4480711a08000844064d315f54323100"
)


async def test_w100_follows_a_real_setpoint_change(w100_thermostat):
    """The frame a real panel sent for a "+" press updates the setpoint and is echoed."""
    thermostat, opple = w100_thermostat

    await w100_receive_frame(opple, W100_CAPTURED_SETPOINT)

    ack, state = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(ack)[:2] == (0x24, 0x0D)
    assert w100_split_frame(state)[3] == w100_pmtsd("P0_M1_T21_S0_D0")
    assert thermostat.get("occupied_heating_setpoint") == 2100


async def test_w100_request_from_an_off_panel_turns_it_on(w100_thermostat):
    """An off panel ignores an unsolicited power-on, so its request is answered "on"."""
    thermostat, opple = w100_thermostat
    await thermostat.write_attributes({"system_mode": Thermostat.SystemMode.Off})
    opple._write_attributes.reset_mock()

    await w100_receive_frame(opple, W100_CAPTURED_REQUEST)

    _, state = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(state)[3] == w100_pmtsd("P0_M1_T20_S0_D0")
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Heat


def test_w100_thermostat_mode_starts_from_the_cache():
    """The panel reports every mode change, so the persisted value is trusted."""
    entry = next(
        entry
        for entry in DEVICE_REGISTRY
        if entry.source.module == "zhaquirks.xiaomi.aqara.sensor_ht_agl001"
    )
    [select] = [
        entity
        for entity in entry.zha_device_factory.quirk_definition.entity_metadata
        if hasattr(entity, "attribute_name")
    ]

    assert select.attribute_name == "thermostat_mode"
    assert select.attribute_initialized_from_cache is True


@pytest.mark.parametrize(
    ("sensor_mode", "expected"),
    [(1, ThermostatMode.On), (0, ThermostatMode.Off), (None, None)],
)
def test_w100_thermostat_mode_is_derived_from_the_restored_sensor_mode(
    w100_thermostat, sensor_mode, expected
):
    """After a restart only sensor_mode is restored: the select is derived from it."""
    _, opple = w100_thermostat
    if sensor_mode is not None:
        # restored from the database, not reported through _update_attribute
        opple._attr_cache[W100_SENSOR_MODE_ATTR] = sensor_mode

    assert opple.get("thermostat_mode") == expected


W100_DIAGNOSTICS = "aqara-lumi-sensor-ht-agl001-0x00001029.json"
W100_DIAGNOSTICS_IEEE = "54:ef:44:10:00:00:00:01"


async def test_w100_entities_from_diagnostics():
    """A real W100 gets a heating thermostat and a thermostat mode select, and no more."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, W100_DIAGNOSTICS, DEVICE_REGISTRY
        )

        climate = device.get_platform_entity(
            Platform.CLIMATE, unique_id=f"{W100_DIAGNOSTICS_IEEE}-1-513"
        )
        assert [str(mode) for mode in climate.hvac_modes] == ["off", "heat"]
        assert str(climate.hvac_mode) == "heat"
        assert climate.target_temperature == 24
        assert climate.current_temperature == 20.71
        assert (climate.min_temp, climate.max_temp) == (5, 30)

        select = device.get_platform_entity(
            Platform.SELECT,
            unique_id=f"{W100_DIAGNOSTICS_IEEE}-1-thermostat_mode",
        )
        assert select.options == ["Off", "On"]
        assert select.current_option == "On"

        # ZHA's other Thermostat entities (HVAC action, PI demand, setpoint source and
        # limits) mean nothing for a virtual thermostat, and the existing ones stay,
        # the button event entities among them
        assert {
            (entity.PLATFORM, type(entity).__name__)
            for entity in device.platform_entities.values()
            if entity.PLATFORM != Platform.VIRTUAL
        } == {
            (Platform.BUTTON, "IdentifyButton"),
            (Platform.CLIMATE, "Thermostat"),
            (Platform.EVENT, "ZhaEventButton"),
            (Platform.SELECT, "ZCLEnumSelectEntity"),
            (Platform.SENSOR, "LQISensor"),
            (Platform.SENSOR, "RSSISensor"),
            (Platform.SENSOR, "Battery"),
            (Platform.SENSOR, "Temperature"),
            (Platform.SENSOR, "Humidity"),
            (Platform.UPDATE, "FirmwareUpdateEntity"),
        }


async def test_w100_climate_entity_drives_the_panel():
    """ZHA's climate entity reaches the panel as PMTSD frames through the quirk."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, W100_DIAGNOSTICS, DEVICE_REGISTRY
        )
        climate = device.get_platform_entity(
            Platform.CLIMATE, unique_id=f"{W100_DIAGNOSTICS_IEEE}-1-513"
        )
        endpoint = device.device.endpoints[1]

        endpoint.request.reset_mock()
        await climate.async_set_temperature(temperature=22)

        assert climate.target_temperature == 22
        [call] = endpoint.request.mock_calls
        assert call.kwargs["cluster"] == W100AqaraCluster.cluster_id
        assert call.kwargs["command_id"] == foundation.GeneralCommand.Write_Attributes
        assert b"P0_M1_T22_S0_D0" in call.kwargs["data"]

        endpoint.request.reset_mock()
        await climate.async_set_hvac_mode(HVACMode.OFF)

        assert str(climate.hvac_mode) == "off"
        [call] = endpoint.request.mock_calls
        assert b"P1_M1_T22_S0_D0" in call.kwargs["data"]


def w100_read_answers(answers: dict[int, Any]) -> mock.AsyncMock:
    """Return a device read mock that answers each attribute from `answers`.

    An answer is a TypeValue for a successful read, or a Status for a failed one.
    """

    async def read(attributes, manufacturer=None, **kwargs):
        records = []
        for attr in attributes:
            answer = answers[attr]
            if isinstance(answer, foundation.Status):
                records.append(foundation.ReadAttributeRecord(attr, answer))
            else:
                records.append(
                    foundation.ReadAttributeRecord(
                        attr, foundation.Status.SUCCESS, answer
                    )
                )
        return [records]

    return mock.AsyncMock(side_effect=read)


W100_SENSOR_MODE_ON = foundation.TypeValue(0x20, t.uint8_t(1))
W100_SENSOR_MODE_OFF = foundation.TypeValue(0x20, t.uint8_t(0))
W100_STEP_50 = foundation.TypeValue(0x21, t.uint16_t(50))


async def test_w100_thermostat_keeps_other_attributes_local(w100_thermostat):
    """Attributes other than mode and setpoint stay in the virtual cluster."""
    thermostat, opple = w100_thermostat

    await thermostat.write_attributes({"occupied_cooling_setpoint": 2600})

    assert thermostat.get("occupied_cooling_setpoint") == 2600
    assert not w100_written(opple, W100_FRAME_ATTR)
    assert not w100_written(opple, W100_HA_STATE_ATTR)


async def test_w100_thermostat_ignores_unknown_attributes(w100_thermostat):
    """An attribute the Thermostat cluster does not define is passed on and ignored."""
    thermostat, opple = w100_thermostat

    results = await thermostat.write_attributes({0x7FFF: 1})

    assert results == [
        [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
    ]
    assert not w100_written(opple, W100_FRAME_ATTR)


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        ("0130040229d007033005", {"mode": 4, "setpoint": 2000, "fan": 5}),
        # the example frame in Aqara's notes: cool, 26.5 °C, fan 5
        ("01300302295a0a033005", {"mode": 3, "setpoint": 2650, "fan": 5}),
        # an unknown data type stops the decoding: the length of the rest is unknown
        ("013003024205033005", {"mode": 3}),
        # a truncated value is not decoded
        ("013003022136", {"mode": 3}),
        ("", {}),
    ],
)
def test_w100_decodes_ha_state_reports(report, expected):
    """Aqara's TLV reports decode up to the first unknown or truncated entry."""
    assert W100AqaraCluster._decode_ha_state(bytes.fromhex(report)) == expected


@pytest.mark.parametrize(
    "frame",
    [
        # frames zigbee2mqtt builds, the vectors in #5508's tests
        "aa713244125d02412f670000001554ef44100000000100158d00019d1b98"
        "00020055150a0100000106e6b9bfe5baa6000000000001020865",
        "aa713244135c02412f670000001454ef44100000000100158d00019d1b98"
        "00010055150a0100000106e6b8a9e5baa6000000000001020763",
        W100_CAPTURED_ACK.hex(),  # an acknowledgement captured from a real panel
    ],
    ids=["z2m-humidity-link", "z2m-temperature-link", "captured-ack"],
)
def test_w100_frame_builder_reproduces_known_frames(frame):
    """The frame builder is byte for byte what other implementations send."""
    raw = bytes.fromhex(frame)

    assert build_frame(raw[4], raw[6], raw[9:], frame_type=raw[3]) == raw


def test_w100_applies_what_a_truncated_ha_report_still_holds(w100_thermostat):
    """The part of a damaged 0x0174 report that decoded is still applied."""
    thermostat, opple = w100_thermostat
    thermostat.update_attribute(
        Thermostat.AttributeDefs.system_mode.id, Thermostat.SystemMode.Off
    )

    opple._update_attribute(
        W100_HA_STATE_ATTR, t.LVBytes(bytes.fromhex("013004022137"))
    )

    assert thermostat.get("system_mode") == Thermostat.SystemMode.Heat
    assert thermostat.get("occupied_heating_setpoint") == 2000


async def test_w100_ignores_a_marker_frame_that_is_not_pmtsd_text(w100_thermostat):
    """The marker also appears in frames with UTF-8 text after it, like the subscribe tail."""
    thermostat, opple = w100_thermostat
    frame = build_frame(
        0x31,
        0x05,
        b"\x00\x00" + W100_HUB_IEEE + W100_PMTSD_MARKER + b"\x03\xe7\xa9\xba",
        frame_type=0x84,
    )

    await w100_receive_frame(opple, frame)

    [ack] = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(ack)[:2] == (0x24, 0x31)
    assert thermostat.get("occupied_heating_setpoint") == 2000


async def test_w100_ha_protocol_never_answers_with_pmtsd(w100_thermostat):
    """Firmware speaking the attributes protocol is only acknowledged, not sent PMTSD."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)

    await w100_receive_frame(opple, W100_CAPTURED_REQUEST)

    [ack] = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(ack)[:2] == (0x24, 0x01)


async def test_w100_aqara_cluster_passes_other_writes_to_the_device(w100_thermostat):
    """Only the thermostat mode is translated: other attributes are written as is."""
    _, opple = w100_thermostat

    await opple.write_attributes({"ha_setpoint_step": 50})

    assert w100_written(opple, W100_HA_STEP_ATTR) == [50]
    assert not w100_written(opple, W100_FRAME_ATTR)


async def test_w100_thermostat_mode_read_falls_back_on_the_cache(w100_thermostat):
    """A sleeping panel does not answer the refresh: the known value is returned."""
    _, opple = w100_thermostat
    opple._attr_cache[W100_SENSOR_MODE_ATTR] = 1
    opple._read_attributes.side_effect = TimeoutError

    success, failure = await opple.read_attributes(["thermostat_mode"])

    assert success == {"thermostat_mode": ThermostatMode.On}
    assert failure == {}


async def test_w100_thermostat_mode_read_without_a_value_is_unsupported(
    w100_thermostat,
):
    """Nothing is known about the thermostat mode before the panel has reported."""
    _, opple = w100_thermostat

    success, failure = await opple.read_attributes(["thermostat_mode"], only_cache=True)

    assert success == {}
    assert failure == {"thermostat_mode": foundation.Status.UNSUPPORTED_ATTRIBUTE}


async def test_w100_read_mixes_the_local_mode_and_device_attributes(w100_thermostat):
    """The mode is refreshed from the device, and other attributes are read from it."""
    _, opple = w100_thermostat
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_ON, W100_HA_STEP_ATTR: W100_STEP_50}
    )

    success, failure = await opple.read_attributes(
        ["thermostat_mode", "ha_setpoint_step"]
    )

    assert success == {"thermostat_mode": ThermostatMode.On, "ha_setpoint_step": 50}
    assert failure == {}


async def test_w100_probe_detects_the_ha_protocol(w100_thermostat):
    """Firmware that answers 0x0175 is driven with the attributes, not PMTSD frames."""
    thermostat, opple = w100_thermostat
    opple._read_attributes = w100_read_answers(
        {W100_HA_STEP_ATTR: W100_STEP_50, W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF}
    )

    await opple.apply_custom_configuration()
    await thermostat.write_attributes({"occupied_heating_setpoint": 2150})

    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "02296608"
    ]
    assert not w100_written(opple, W100_FRAME_ATTR)


async def test_w100_probe_keeps_pmtsd_when_0x0175_is_unsupported(w100_thermostat):
    """Firmware without 0x0175 is the PMTSD one: setpoints go out as frames."""
    thermostat, opple = w100_thermostat
    opple._read_attributes = w100_read_answers(
        {
            W100_HA_STEP_ATTR: foundation.Status.UNSUPPORTED_ATTRIBUTE,
            W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF,
        }
    )

    await opple.apply_custom_configuration()
    await thermostat.write_attributes({"occupied_heating_setpoint": 2150})

    [frame] = w100_written(opple, W100_FRAME_ATTR)
    assert w100_split_frame(frame)[3] == w100_pmtsd("P0_M1_T22_S0_D0")
    assert not w100_written(opple, W100_HA_STATE_ATTR)


async def test_w100_probe_survives_a_sleeping_panel(w100_thermostat):
    """A panel that does not answer the probe is treated as PMTSD until the next one."""
    thermostat, opple = w100_thermostat
    opple._read_attributes.side_effect = TimeoutError

    await opple.apply_custom_configuration()
    await thermostat.write_attributes({"occupied_heating_setpoint": 2150})

    assert len(w100_written(opple, W100_FRAME_ATTR)) == 1
    assert not w100_written(opple, W100_HA_STATE_ATTR)


def test_w100_local_temperature_ignores_rejected_readings(zigpy_device_from_v2_quirk):
    """A reading the temperature cluster drops must not reach the thermostat either."""
    device = zigpy_device_from_v2_quirk(
        "Aqara", "lumi.sensor_ht.agl001", endpoint_ids=[1, 2, 3]
    )
    temperature = device.endpoints[1].temperature
    measured = TemperatureMeasurement.AttributeDefs.measured_value.id

    temperature._update_attribute(measured, 2150)
    temperature._update_attribute(measured, 7000)  # outside the -60..60 °C it accepts

    assert temperature.get(measured) == 2150
    assert device.endpoints[1].thermostat.get("local_temperature") == 2150


def w100_slow_first_write(opple):
    """Make the first device write wait for the returned (started, release) events."""
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def write(records, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    opple._write_attributes.side_effect = write
    return started, release


async def test_w100_overlapping_writes_build_on_the_accepted_state(w100_thermostat):
    """A mode write that overlaps a setpoint write must carry that setpoint."""
    thermostat, opple = w100_thermostat
    started, release = w100_slow_first_write(opple)

    setpoint = asyncio.create_task(
        thermostat.write_attributes({"occupied_heating_setpoint": 2200})
    )
    await started.wait()
    mode = asyncio.create_task(
        thermostat.write_attributes({"system_mode": Thermostat.SystemMode.Off})
    )
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(setpoint, mode)

    assert [w100_split_frame(f)[3] for f in w100_written(opple, W100_FRAME_ATTR)] == [
        w100_pmtsd("P0_M1_T22_S0_D0"),
        w100_pmtsd("P1_M1_T22_S0_D0"),
    ]
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Off
    assert thermostat.get("occupied_heating_setpoint") == 2200


async def test_w100_acknowledges_a_panel_frame_while_a_write_is_in_flight(
    w100_thermostat,
):
    """The acknowledgement must not wait for the lock: only the merge does."""
    thermostat, opple = w100_thermostat
    started, release = w100_slow_first_write(opple)
    write = asyncio.create_task(
        thermostat.write_attributes({"occupied_heating_setpoint": 2200})
    )
    await started.wait()

    opple._update_attribute(
        W100_FRAME_ATTR, t.LVBytes(W100_CAPTURED_SETPOINT)
    )  # "+": T21
    for _ in range(3):
        await asyncio.sleep(0)

    assert [w100_split_frame(f)[0] for f in w100_written(opple, W100_FRAME_ATTR)] == [
        0x44,  # our write, still in flight
        0x24,  # the acknowledgement, already sent
    ]
    assert thermostat.get("occupied_heating_setpoint") == 2000

    release.set()
    await asyncio.gather(write, *opple._background_tasks)

    assert (
        thermostat.get("occupied_heating_setpoint") == 2100
    )  # the panel's change came last
    last = w100_written(opple, W100_FRAME_ATTR)[-1]
    assert w100_split_frame(last)[3] == w100_pmtsd("P0_M1_T21_S0_D0")


@pytest.mark.parametrize(
    ("report", "cached_mode", "written"),
    [
        ("01300302295a0a033005", Thermostat.SystemMode.Heat, "013004"),  # cool 26.5
        ("013001033001", Thermostat.SystemMode.Heat, "013004"),  # auto, no setpoint
        ("01300302295a0a", Thermostat.SystemMode.Off, "013000"),
    ],
)
async def test_w100_ha_protocol_reverts_an_unsupported_mode(
    w100_thermostat, report, cached_mode, written
):
    """Cool and Auto are put back, and their setpoint is not a heating target."""
    thermostat, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    thermostat.update_attribute(Thermostat.AttributeDefs.system_mode.id, cached_mode)

    opple._update_attribute(W100_HA_STATE_ATTR, t.LVBytes(bytes.fromhex(report)))
    await asyncio.gather(*opple._background_tasks)

    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        written
    ]
    assert thermostat.get("system_mode") == cached_mode
    assert thermostat.get("occupied_heating_setpoint") == 2000


async def test_w100_ha_protocol_keeps_a_setpoint_only_report(w100_thermostat):
    """A report without a mode tag changes the setpoint of the current mode."""
    thermostat, opple = w100_thermostat

    opple._update_attribute(W100_HA_STATE_ATTR, t.LVBytes(bytes.fromhex("02295a0a")))
    await asyncio.gather(*opple._background_tasks)

    assert thermostat.get("occupied_heating_setpoint") == 2650
    assert not w100_written(opple, W100_HA_STATE_ATTR)


async def test_w100_failed_mode_revert_is_not_fatal(w100_thermostat):
    """A sleeping panel may not take the revert: nothing may raise out of the handler."""
    _, opple = w100_thermostat
    opple._write_attributes.side_effect = TimeoutError

    opple._update_attribute(W100_HA_STATE_ATTR, t.LVBytes(bytes.fromhex("013003")))
    await asyncio.gather(*opple._background_tasks)


async def test_w100_ha_protocol_off_also_clears_a_pmtsd_subscription(w100_thermostat):
    """A subscription made with the old protocol survives a firmware update."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)

    await opple.write_attributes({"thermostat_mode": ThermostatMode.Off})

    [frame] = w100_written(opple, W100_FRAME_ATTR)
    frame_type, _, action, payload = w100_split_frame(frame)
    assert (frame_type, action) == (0x44, 0x04)
    assert payload[13:] == bytes(12)
    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "001000"
    ]
    assert [  # the old protocol first, then the new one
        record.attrid
        for call in opple._write_attributes.mock_calls
        for record in call.args[0]
    ] == [W100_FRAME_ATTR, W100_HA_STATE_ATTR]


async def test_w100_ha_protocol_off_survives_a_failing_pmtsd_unsubscribe(
    w100_thermostat,
):
    """The legacy unlink is best effort: the HA unsubscribe still goes out."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    refused = []

    async def fail_on_frames(records, **kwargs):
        if any(record.attrid == W100_FRAME_ATTR for record in records):
            refused.append(records)
            raise TimeoutError
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    opple._write_attributes.side_effect = fail_on_frames

    await opple.write_attributes({"thermostat_mode": ThermostatMode.Off})

    assert len(refused) == 1  # the unlink was tried
    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "001000"
    ]
    assert opple.get("thermostat_mode") == ThermostatMode.Off


async def test_w100_configuration_binds_the_aqara_cluster(w100_thermostat):
    """0x0174 reports only arrive once 0xFCC0 is bound to the coordinator."""
    _, opple = w100_thermostat
    opple._read_attributes = w100_read_answers(
        {W100_HA_STEP_ATTR: W100_STEP_50, W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF}
    )

    await opple.apply_custom_configuration()

    opple.bind.assert_awaited_once()


async def test_w100_configuration_survives_a_failing_bind(w100_thermostat):
    """A bind that fails must not stop the protocol probe."""
    thermostat, opple = w100_thermostat
    opple.bind = mock.AsyncMock(side_effect=TimeoutError)
    opple._read_attributes = w100_read_answers(
        {W100_HA_STEP_ATTR: W100_STEP_50, W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF}
    )

    await opple.apply_custom_configuration()
    await thermostat.write_attributes({"occupied_heating_setpoint": 2150})

    opple.bind.assert_awaited_once()  # the bind was tried
    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "02296608"
    ]


W100_POWER_ON_ATTR = 0x00EE  # firmware version, reported when the panel powers on


async def w100_power_on(opple) -> None:
    """Deliver the report a panel sends when it powers on and wait for the restore."""
    opple._update_attribute(W100_POWER_ON_ATTR, t.uint32_t(4138))
    await asyncio.gather(*opple._background_tasks)


async def test_w100_power_on_subscribes_again_on_ha_firmware(w100_thermostat):
    """A panel that powers on has forgotten its subscription, step and limits."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_ON}
    )
    await opple.write_attributes({"thermostat_mode": ThermostatMode.On})
    opple._write_attributes.reset_mock()
    opple.bind.reset_mock()

    await w100_power_on(opple)

    opple.bind.assert_awaited_once()
    assert w100_written(opple, W100_HA_STEP_ATTR) == [50]
    [state] = w100_written(opple, W100_HA_STATE_ATTR)
    assert bytes(state).hex().endswith("0429f4010529b80b0629f4010729b80b081811091800")
    opple._read_attributes.assert_awaited_once()
    assert opple.get("thermostat_mode") == ThermostatMode.On


async def test_w100_power_on_leaves_an_unsubscribed_panel_alone(w100_thermostat):
    """A panel the user turned off stays off: only the binding is restored."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF}
    )
    await opple.write_attributes({"thermostat_mode": ThermostatMode.Off})
    opple._write_attributes.reset_mock()
    opple.bind.reset_mock()

    await w100_power_on(opple)

    opple.bind.assert_awaited_once()
    assert not w100_written(opple, W100_HA_STATE_ATTR)
    assert not w100_written(opple, W100_FRAME_ATTR)


async def test_w100_power_on_does_not_subscribe_pmtsd_firmware_again(w100_thermostat):
    """PMTSD firmware: only the binding is restored and the mode is read again."""
    _, opple = w100_thermostat
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_ON}
    )
    await opple.write_attributes({"thermostat_mode": ThermostatMode.On})
    opple._write_attributes.reset_mock()
    opple.bind.reset_mock()

    await w100_power_on(opple)

    opple.bind.assert_awaited_once()
    assert not w100_written(opple, W100_FRAME_ATTR)
    assert not w100_written(opple, W100_HA_STATE_ATTR)
    opple._read_attributes.assert_awaited_once()


async def test_w100_power_on_reports_in_a_burst_restore_once(w100_thermostat):
    """A reconnection can report more than once: the panel is restored once."""
    _, opple = w100_thermostat
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF}
    )

    await w100_power_on(opple)
    await w100_power_on(opple)
    assert opple.bind.await_count == 1

    opple._last_restore = float("-inf")  # the debounce has passed
    await w100_power_on(opple)
    assert opple.bind.await_count == 2


async def test_w100_power_on_restores_what_it_can(w100_thermostat):
    """A failing bind and a failing read do not stop the subscription."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    await opple.write_attributes({"thermostat_mode": ThermostatMode.On})
    opple._write_attributes.reset_mock()
    opple.bind = mock.AsyncMock(side_effect=TimeoutError)
    opple._read_attributes = mock.AsyncMock(side_effect=TimeoutError)

    await w100_power_on(opple)

    assert w100_written(opple, W100_HA_STEP_ATTR) == [50]
    assert len(w100_written(opple, W100_HA_STATE_ATTR)) == 1


async def test_w100_power_on_reads_the_mode_even_when_the_subscription_fails(
    w100_thermostat,
):
    """A subscription the panel does not take must not stop the mode read."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: W100_SENSOR_MODE_OFF}
    )
    await opple.write_attributes({"thermostat_mode": ThermostatMode.On})
    opple._write_attributes.reset_mock()
    opple._write_attributes.side_effect = TimeoutError

    await w100_power_on(opple)

    opple._read_attributes.assert_awaited_once()


@pytest.mark.parametrize(("sensor_mode", "subscribes"), [(1, True), (0, False)])
async def test_w100_power_on_after_a_restart_falls_back_on_the_cached_mode(
    w100_thermostat, sensor_mode, subscribes
):
    """Nobody chose the mode in this run: the last mode the panel reported is used."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    opple._attr_cache[W100_SENSOR_MODE_ATTR] = sensor_mode  # restored at startup
    opple._read_attributes = w100_read_answers(
        {W100_SENSOR_MODE_ATTR: foundation.TypeValue(0x20, t.uint8_t(sensor_mode))}
    )

    await w100_power_on(opple)

    opple.bind.assert_awaited_once()
    assert bool(w100_written(opple, W100_HA_STATE_ATTR)) is subscribes


async def test_w100_subscribe_builds_on_the_state_of_a_write_in_flight(w100_thermostat):
    """The subscribe frame carries the setpoint a write in flight is setting."""
    thermostat, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    started, release = w100_slow_first_write(opple)

    write = asyncio.create_task(
        thermostat.write_attributes({"occupied_heating_setpoint": 2200})
    )
    await started.wait()
    subscribe = asyncio.create_task(
        opple.write_attributes({"thermostat_mode": ThermostatMode.On})
    )
    for _ in range(3):
        await asyncio.sleep(0)
    release.set()
    await asyncio.gather(write, subscribe)

    _, subscription = w100_written(opple, W100_HA_STATE_ATTR)
    assert bytes(subscription).hex().startswith("01300402299808033005")  # heat, 22 °C


async def test_w100_revert_waits_for_a_write_in_flight(w100_thermostat):
    """The mode put back is the one a write in flight sets, not the one before it."""
    thermostat, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    started, release = w100_slow_first_write(opple)

    write = asyncio.create_task(
        thermostat.write_attributes({"system_mode": Thermostat.SystemMode.Off})
    )
    await started.wait()
    opple._update_attribute(
        W100_HA_STATE_ATTR, t.LVBytes(bytes.fromhex("013003"))
    )  # the panel selects cool
    for _ in range(3):
        await asyncio.sleep(0)
    release.set()
    await asyncio.gather(write, *opple._background_tasks)

    assert [bytes(v).hex() for v in w100_written(opple, W100_HA_STATE_ATTR)] == [
        "013000",  # the write in flight: off
        "013000",  # the revert puts back off, not the mode from before that write
    ]
    assert thermostat.get("system_mode") == Thermostat.SystemMode.Off


@pytest.mark.parametrize(
    ("before", "failing", "restored"),
    [
        (None, ThermostatMode.On, False),  # never subscribed: a power-on leaves it
        (ThermostatMode.On, ThermostatMode.Off, True),  # still wanted: subscribe again
    ],
)
async def test_w100_failed_thermostat_mode_write_keeps_the_previous_intent(
    w100_thermostat, before, failing, restored
):
    """The intent a power-on restores follows the last write the panel accepted."""
    _, opple = w100_thermostat
    opple._update_attribute(W100_HA_STEP_ATTR, 50)
    if before is not None:
        await opple.write_attributes({"thermostat_mode": before})

    opple._write_attributes.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        await opple.write_attributes({"thermostat_mode": failing})
    opple._write_attributes.side_effect = None
    opple._write_attributes.reset_mock()

    await w100_power_on(opple)

    assert bool(w100_written(opple, W100_HA_STATE_ATTR)) is restored
