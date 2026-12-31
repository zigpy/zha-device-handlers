"""Tests for Tuya quirks."""

import datetime
from typing import Final
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
import time_machine
from zha.quirks import DEVICE_REGISTRY, QUIRK_REGISTRY_ENTRY_ATTR
from zigpy.device import Device
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import (
    GreenPowerProxy,
    Groups,
    LevelControl,
    OnOff,
    PowerConfiguration,
)
from zigpy.zcl.clusters.hvac import Thermostat
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.clusters.security import IasZone, ZoneStatus
from zigpy.zcl.foundation import ZCLAttributeDef

from tests.common import ClusterListener, wait_for_zigpy_tasks
import zhaquirks
from zhaquirks import LevelControlWithMoveDirection
from zhaquirks.builder.metadata import EntityFilter
from zhaquirks.const import (
    COMMAND,
    COMMAND_MOVE_DOWN_RELEASE,
    COMMAND_MOVE_UP_RELEASE,
    DEVICE_TYPE,
    DIM_DOWN,
    DIM_UP,
    DOUBLE_PRESS,
    ENDPOINT_ID,
    ENDPOINTS,
    INPUT_CLUSTERS,
    LONG_PRESS,
    LONG_RELEASE,
    MODELS_INFO,
    OFF,
    ON,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
    SHORT_PRESS,
)
from zhaquirks.legacy import CustomDevice, get_device
from zhaquirks.tuya import (
    Data,
    PowerOnState,
    TuyaManufClusterAttributes,
    TuyaNewManufCluster,
    TuyaZBE000Cluster,
    TuyaZBElectricalMeasurement,
    TuyaZBExternalSwitchTypeCluster,
    TuyaZBMeteringCluster,
    TuyaZBOnOffAttributeCluster,
)
from zhaquirks.tuya.mcu import TuyaOnOffManufCluster
import zhaquirks.tuya.sm0202_motion
import zhaquirks.tuya.ts000f
import zhaquirks.tuya.ts0021
import zhaquirks.tuya.ts004f
import zhaquirks.tuya.ts0041
import zhaquirks.tuya.ts0042
import zhaquirks.tuya.ts0043
import zhaquirks.tuya.ts011f_plug
import zhaquirks.tuya.ts0501_fan_switch
import zhaquirks.tuya.ts0601_electric_heating
import zhaquirks.tuya.ts0601_haozee
import zhaquirks.tuya.ts0601_trv
import zhaquirks.tuya.tuya_motion
import zhaquirks.tuya.tuya_smoke
import zhaquirks.tuya.tuya_valve

zhaquirks.setup()

ZCL_TUYA_SET_TIME_REQUEST = b"\tp\x24\x00\00"

ZCL_TUYA_BUTTON_1_SINGLE_PRESS = b"\tT\x06\x01$\x01\x04\x00\x01\x00"
ZCL_TUYA_BUTTON_1_DOUBLE_PRESS = b"\tU\x06\x01%\x01\x04\x00\x01\x01"
ZCL_TUYA_BUTTON_1_LONG_PRESS = b"\tk\x06\x03\x11\x01\x04\x00\x01\x02"
ZCL_TUYA_BUTTON_2_SINGLE_PRESS = b"\tN\x06\x01\x1f\x02\x04\x00\x01\x00"
ZCL_TUYA_BUTTON_2_DOUBLE_PRESS = b"\tj\x06\x03\x10\x02\x04\x00\x01\x01"
ZCL_TUYA_BUTTON_2_LONG_PRESS = b"\tl\x06\x03\x12\x02\x04\x00\x01\x02"
ZCL_TUYA_SWITCH_ON = b"\tQ\x02\x006\x01\x01\x00\x01\x01"
ZCL_TUYA_SWITCH_OFF = b"\tQ\x02\x006\x01\x01\x00\x01\x00"
ZCL_TUYA_ATTRIBUTE_617_TO_179 = b"\tp\x02\x00\x02i\x02\x00\x04\x00\x00\x00\xb3"
ZCL_TUYA_VALVE_TEMPERATURE = b"\tp\x02\x00\x02\x03\x02\x00\x04\x00\x00\x00\xb3"
ZCL_TUYA_VALVE_TARGET_TEMP = b"\t3\x01\x03\x05\x02\x02\x00\x04\x00\x00\x002"
ZCL_TUYA_VALVE_OFF = b"\t2\x01\x03\x04\x04\x04\x00\x01\x00"
ZCL_TUYA_VALVE_SCHEDULE = b"\t2\x01\x03\x04\x04\x04\x00\x01\x01"
ZCL_TUYA_VALVE_MANUAL = b"\t2\x01\x03\x04\x04\x04\x00\x01\x02"
ZCL_TUYA_VALVE_COMFORT = b"\t2\x01\x03\x04\x04\x04\x00\x01\x03"
ZCL_TUYA_VALVE_ECO = b"\t2\x01\x03\x04\x04\x04\x00\x01\x04"
ZCL_TUYA_VALVE_BOOST = b"\t2\x01\x03\x04\x04\x04\x00\x01\x05"
ZCL_TUYA_VALVE_COMPLEX = b"\t2\x01\x03\x04\x04\x04\x00\x01\x06"
ZCL_TUYA_VALVE_WINDOW_DETECTION = b"\tp\x02\x00\x02\x68\x00\x00\x03\x01\x10\x05"
ZCL_TUYA_VALVE_WORKDAY_SCHEDULE = b"\tp\x02\x00\x02\x70\x00\x00\x12\x06\x00\x14\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f"
ZCL_TUYA_VALVE_WEEKEND_SCHEDULE = b"\tp\x02\x00\x02\x71\x00\x00\x12\x06\x00\x14\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f"
ZCL_TUYA_VALVE_STATE_50 = b"\t2\x01\x03\x04\x6d\x02\x00\x04\x00\x00\x00\x32"
ZCL_TUYA_VALVE_CHILD_LOCK_ON = b"\t2\x01\x03\x04\x07\x01\x00\x01\x01"
ZCL_TUYA_VALVE_AUTO_LOCK_ON = b"\t2\x01\x03\x04\x74\x01\x00\x01\x01"
ZCL_TUYA_VALVE_BATTERY_LOW = b"\t2\x01\x03\x04\x6e\x01\x00\x01\x01"


ZCL_TUYA_VALVE_ZONNSMART_TEMPERATURE = (
    b"\tp\x01\x00\x02\x18\x02\x00\x04\x00\x00\x00\xd3"
)
ZCL_TUYA_VALVE_ZONNSMART_TARGET_TEMP = (
    b"\t3\x01\x03\x05\x10\x02\x00\x04\x00\x00\x00\xcd"
)
ZCL_TUYA_VALVE_ZONNSMART_HOLIDAY_TEMP = (
    b"\t3\x01\x03\x05\x20\x02\x00\x04\x00\x00\x00\xaa"
)
ZCL_TUYA_VALVE_ZONNSMART_TEMP_OFFSET = (
    b"\t3\x01\x03\x05\x1b\x02\x00\x04\x00\x00\x00\x0b"
)
ZCL_TUYA_VALVE_ZONNSMART_MODE_MANUAL = b"\t2\x01\x03\x04\x02\x04\x00\x01\x01"
ZCL_TUYA_VALVE_ZONNSMART_MODE_SCHEDULE = b"\t2\x01\x03\x04\x02\x04\x00\x01\x00"
ZCL_TUYA_VALVE_ZONNSMART_HEAT_STOP = b"\t2\x01\x03\x04\x6b\x01\x00\x01\x00"

ZCL_TUYA_VALVE_HAOZEE_TEMPERATURE = b"\tp\x02\x00\x02\x7f\x02\x00\x04\x00\x00\x00\xd2"

ZCL_TUYA_EHEAT_TEMPERATURE = b"\tp\x02\x00\x02\x18\x02\x00\x04\x00\x00\x00\xb3"
ZCL_TUYA_EHEAT_TARGET_TEMP = b"\t3\x01\x03\x05\x10\x02\x00\x04\x00\x00\x00\x15"


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_switch.TuyaSingleSwitchTI,))
async def test_singleswitch_state_report(zigpy_device_from_quirk, quirk):
    """Test tuya single switch."""

    switch_dev = zigpy_device_from_quirk(quirk)

    switch_cluster = switch_dev.endpoints[1].on_off
    switch_listener = ClusterListener(switch_cluster)

    tuya_cluster = switch_dev.endpoints[1].tuya_manufacturer

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_ON)
    tuya_cluster.handle_message(hdr, args)
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_OFF)
    tuya_cluster.handle_message(hdr, args)

    assert len(switch_listener.cluster_commands) == 0
    assert len(switch_listener.attribute_updates) == 2
    assert switch_listener.attribute_updates[0][0] == 0x0000
    assert switch_listener.attribute_updates[0][1] == ON
    assert switch_listener.attribute_updates[1][0] == 0x0000
    assert switch_listener.attribute_updates[1][1] == OFF


@pytest.mark.parametrize(
    "raw_event,expected_attr_name,expected_attr_value",
    (
        (ZCL_TUYA_BUTTON_1_SINGLE_PRESS, "btn_1_pressed", 0x00),
        (ZCL_TUYA_BUTTON_1_DOUBLE_PRESS, "btn_1_pressed", 0x01),
        (ZCL_TUYA_BUTTON_1_LONG_PRESS, "btn_1_pressed", 0x02),
        (ZCL_TUYA_BUTTON_2_SINGLE_PRESS, "btn_2_pressed", 0x00),
        (ZCL_TUYA_BUTTON_2_DOUBLE_PRESS, "btn_2_pressed", 0x01),
        (ZCL_TUYA_BUTTON_2_LONG_PRESS, "btn_2_pressed", 0x02),
    ),
)
async def test_ts0021_remote(
    zigpy_device_from_quirk, raw_event, expected_attr_name, expected_attr_value
):
    """Test tuya TS0021 2-button remote attributes and ZHA events."""

    device = zigpy_device_from_quirk(zhaquirks.tuya.ts0021.TS0021)

    tuya_cluster = device.endpoints[1].tuya_manufacturer
    switch_listener = ClusterListener(tuya_cluster)
    zha_listener = mock.MagicMock()
    tuya_cluster.add_listener(zha_listener)

    hdr, args = tuya_cluster.deserialize(raw_event)
    tuya_cluster.handle_message(hdr, args)

    assert len(switch_listener.cluster_commands) == 1
    assert len(switch_listener.attribute_updates) == 1
    assert switch_listener.attribute_updates[0][0] == expected_attr_name
    assert switch_listener.attribute_updates[0][1] == expected_attr_value

    zha_listener.zha_send_event.assert_called_once_with(
        "attribute_updated",
        {
            "attribute_id": expected_attr_name,
            "attribute_name": "Unknown",  # no ZCLAttributeDef for Tuya DP-mapped attr
            "value": expected_attr_value,
        },
    )


async def test_doubleswitch_state_report(zigpy_device_from_v2_quirk):
    """Test tuya double switch."""

    ZCL_TUYA_SWITCH_COMMAND_03 = b"\tQ\x03\x006\x01\x01\x00\x01\x01"
    ZCL_TUYA_SWITCH_EP2_ON = b"\tQ\x02\x006\x02\x01\x00\x01\x01"
    ZCL_TUYA_SWITCH_EP2_OFF = b"\tQ\x02\x006\x02\x01\x00\x01\x00"

    switch_dev = zigpy_device_from_v2_quirk(
        "_TZE200_nkjintbl", "TS0601", cluster_ids=_ts0601_switch_clusters()
    )

    switch1_cluster = switch_dev.endpoints[1].on_off
    switch1_listener = ClusterListener(switch1_cluster)

    switch2_cluster = switch_dev.endpoints[2].on_off
    switch2_listener = ClusterListener(switch2_cluster)

    tuya_cluster = switch_dev.endpoints[1].tuya_manufacturer

    assert len(switch1_listener.cluster_commands) == 0
    assert len(switch1_listener.attribute_updates) == 0
    assert len(switch2_listener.cluster_commands) == 0
    assert len(switch2_listener.attribute_updates) == 0

    # events from channel 1 updates only EP 1
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_ON)
    tuya_cluster.handle_message(hdr, args)
    assert len(switch1_listener.attribute_updates) == 1
    assert len(switch2_listener.attribute_updates) == 0
    assert switch1_listener.attribute_updates[0][0] == 0x0000
    assert switch1_listener.attribute_updates[0][1] == ON

    # events from channel 2 updates only EP 2
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_EP2_ON)
    tuya_cluster.handle_message(hdr, args)
    assert len(switch1_listener.attribute_updates) == 1
    assert len(switch2_listener.attribute_updates) == 1
    assert switch2_listener.attribute_updates[0][0] == 0x0000
    assert switch2_listener.attribute_updates[0][1] == ON

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_OFF)
    tuya_cluster.handle_message(hdr, args)
    assert len(switch1_listener.attribute_updates) == 2
    assert len(switch2_listener.attribute_updates) == 1
    assert switch1_listener.attribute_updates[1][0] == 0x0000
    assert switch1_listener.attribute_updates[1][1] == OFF

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_EP2_OFF)
    tuya_cluster.handle_message(hdr, args)
    assert len(switch1_listener.attribute_updates) == 2
    assert len(switch2_listener.attribute_updates) == 2
    assert switch2_listener.attribute_updates[1][0] == 0x0000
    assert switch2_listener.attribute_updates[1][1] == OFF

    assert len(switch1_listener.cluster_commands) == 0
    assert len(switch2_listener.cluster_commands) == 0

    # command_id = 0x0003
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SWITCH_COMMAND_03)
    tuya_cluster.handle_message(hdr, args)
    assert len(switch1_listener.cluster_commands) == 0
    assert len(switch2_listener.cluster_commands) == 0
    # no switch attribute updated (Unsupported command)
    assert len(switch1_listener.attribute_updates) == 2
    assert len(switch2_listener.attribute_updates) == 2

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SET_TIME_REQUEST)
    tuya_cluster.handle_message(hdr, args)
    assert len(switch1_listener.cluster_commands) == 0
    assert len(switch2_listener.cluster_commands) == 0
    # no switch attribute updated (TUYA_SET_TIME command)
    assert len(switch1_listener.attribute_updates) == 2
    assert len(switch2_listener.attribute_updates) == 2


def _ts0601_switch_clusters(
    green_power_endpoint: bool = False,
) -> dict[int, dict[int, ClusterType]]:
    """Return the server clusters of a TS0601 multi-gang switch as it reports them."""
    clusters = {1: {TuyaOnOffManufCluster.cluster_id: ClusterType.Server}}
    if green_power_endpoint:
        clusters[242] = {GreenPowerProxy.cluster_id: ClusterType.Client}
    return clusters


@pytest.mark.parametrize(
    "manufacturer, gangs",
    (
        ("_TZE200_g1ib5ldv", 2),
        ("_TZE200_wunufsil", 2),
        ("_TZE200_nkjintbl", 2),
        ("_TZE204_wvovwe9h", 2),
        ("_TZE200_7deq70b8", 2),
        ("_TZE200_nh9m9emk", 2),
        ("_TZE204_nh9m9emk", 2),
        ("_TZE200_wvovwe9h", 2),
        ("_TZE200_tz32mtza", 3),
        ("_TZE200_vhy3iakz", 3),
        ("_TZE200_2hf7x9n3", 3),
        ("_TZE200_go3tvswy", 3),
        ("_TZE204_go3tvswy", 3),
        ("_TZE204_2imwyigp", 3),
        ("_TZE200_kyfqmmyl", 3),
        ("_TZE200_aqnazj70", 4),
        ("_TZE200_1ozguk6x", 4),
        ("_TZE200_k6jhsr0q", 4),
        ("_TZE200_1n2kyphz", 4),
        ("_TZE200_mexisfik", 4),
        ("_TZE204_mexisfik", 4),
        ("_TZE204_58of2pfn", 4),
        ("_TZE200_leaqthqq", 5),
        ("_TZE200_jwsjbxjs", 5),
        ("_TZE200_9mahtqtg", 6),
        ("_TZE200_wnp4d4va", 6),
        ("_TZE200_emxxanvi", 6),
        ("_TZE204_w1wwxoja", 6),
        ("_TZE200_wktrysab", 8),
        ("_TZE204_wktrysab", 8),
        ("_TZE204_dqolcpcp", 12),
        ("_TZE204_vmcgja59", 16),
    ),
)
@pytest.mark.parametrize("green_power_endpoint", (False, True))
async def test_ts0601_multi_gang_switch(
    zigpy_device_from_v2_quirk, manufacturer, gangs, green_power_endpoint
):
    """Test that the on/off DP of the last gang updates only its own endpoint."""

    switch = zigpy_device_from_v2_quirk(
        manufacturer,
        "TS0601",
        cluster_ids=_ts0601_switch_clusters(green_power_endpoint),
    )
    tuya_cluster = switch.endpoints[1].tuya_manufacturer

    onoff_dp = gangs if gangs <= 6 else 0x64 + gangs - 6
    listeners = {
        ep_id: ClusterListener(switch.endpoints[ep_id].on_off)
        for ep_id in range(1, gangs + 1)
    }

    hdr, data = tuya_cluster.deserialize(
        b"\x09\x01\x02\x00\x01" + bytes([onoff_dp]) + b"\x01\x00\x01\x01"
    )
    assert tuya_cluster.handle_get_data(data.data) == foundation.Status.SUCCESS

    for ep_id, listener in listeners.items():
        if ep_id == gangs:
            assert listener.attribute_updates == [(OnOff.AttributeDefs.on_off.id, True)]
        else:
            assert listener.attribute_updates == []


@pytest.mark.parametrize(
    "cluster_ids",
    (
        # an endpoint with an OnOff cluster per gang (zha snapshot: wktrysab)
        {
            ep_id: {
                OnOff.cluster_id: ClusterType.Server,
                **(
                    {TuyaOnOffManufCluster.cluster_id: ClusterType.Server}
                    if ep_id == 1
                    else {}
                ),
            }
            for ep_id in range(1, 9)
        },
        # the Tuya MCU cluster on endpoint 1 and an endpoint per gang
        {
            1: {TuyaOnOffManufCluster.cluster_id: ClusterType.Server},
            **{ep_id: {OnOff.cluster_id: ClusterType.Server} for ep_id in range(2, 9)},
        },
        # one endpoint with an OnOff cluster of its own
        {
            1: {
                OnOff.cluster_id: ClusterType.Server,
                TuyaOnOffManufCluster.cluster_id: ClusterType.Server,
            }
        },
        # one endpoint without the Tuya MCU cluster
        {1: {Groups.cluster_id: ClusterType.Server}},
    ),
)
async def test_ts0601_multi_gang_switch_other_layouts(
    zigpy_device_from_v2_quirk, cluster_ids
):
    """Test that a unit not reporting its gangs on one Tuya MCU endpoint is unquirked."""

    switch = zigpy_device_from_v2_quirk(
        "_TZE200_wktrysab", "TS0601", cluster_ids=cluster_ids
    )
    assert not hasattr(switch, QUIRK_REGISTRY_ENTRY_ATTR)
    for ep_id, clusters in cluster_ids.items():
        if OnOff.cluster_id in clusters:
            assert type(switch.endpoints[ep_id].on_off) is OnOff


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_switch.TuyaSingleSwitchTI,))
async def test_singleswitch_requests(zigpy_device_from_quirk, quirk):
    """Test tuya single switch."""

    switch_dev = zigpy_device_from_quirk(quirk)

    switch_cluster = switch_dev.endpoints[1].on_off
    tuya_cluster = switch_dev.endpoints[1].tuya_manufacturer

    with mock.patch.object(
        tuya_cluster.endpoint, "request", return_value=foundation.Status.SUCCESS
    ) as m1:
        rsp = await switch_cluster.command(0x0000)
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x01\x01\x00\x01\x00",
            command_id=0x00,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == 0

        rsp = await switch_cluster.command(0x0001)
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02\x01\x01\x00\x01\x01",
            command_id=0x00,
            timeout=5,
            expect_reply=True,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert rsp.status == 0

    rsp = await switch_cluster.command(0x0002)
    await wait_for_zigpy_tasks()
    assert rsp.status == foundation.Status.UNSUP_CLUSTER_COMMAND


def test_ts0121_signature(assert_signature_matches_quirk):
    """Test TS0121 remote signature is matched to its quirk."""
    signature = {
        "node_descriptor": "NodeDescriptor(logical_type=<LogicalType.Router: 1>, complex_descriptor_available=0, user_descriptor_available=0, reserved=0, aps_flags=0, frequency_band=<FrequencyBand.Freq2400MHz: 8>, mac_capability_flags=<MACCapabilityFlags.AllocateAddress|RxOnWhenIdle|MainsPowered|FullFunctionDevice: 142>, manufacturer_code=4098, maximum_buffer_size=82, maximum_incoming_transfer_size=82, server_mask=11264, maximum_outgoing_transfer_size=82, descriptor_capability_field=<DescriptorCapability.NONE: 0>, *allocate_address=True, *is_alternate_pan_coordinator=False, *is_coordinator=False, *is_end_device=False, *is_full_function_device=True, *is_mains_powered=True, *is_receiver_on_when_idle=True, *is_router=True, *is_security_capable=False)",
        "endpoints": {
            "1": {
                "profile_id": 260,
                "device_type": "0x0051",
                "in_clusters": [
                    "0x0000",
                    "0x0004",
                    "0x0005",
                    "0x0006",
                    "0x0702",
                    "0x0b04",
                ],
                "out_clusters": ["0x000a", "0x0019"],
            }
        },
        "manufacturer": "_TZ3000_g5xawfcq",
        "model": "TS0121",
        "class": "zhaquirks.tuya.ts0121_plug.Plug",
    }
    assert_signature_matches_quirk(zhaquirks.tuya.ts0121_plug.Plug, signature)


async def test_tuya_data_conversion():
    """Test tuya conversion from Data to ztype and reverse."""
    assert t.uint32_t(Data([4, 0, 0, 1, 39])) == 295
    assert t.uint32_t(Data([4, 0, 0, 0, 220])) == 220
    assert t.int32s(Data([4, 255, 255, 255, 236])) == -20
    assert Data(t.uint32_t(295)) == [4, 0, 0, 1, 39]
    assert Data(t.uint32_t(220)) == [4, 0, 0, 0, 220]
    assert Data(t.int32s(-20)) == [4, 255, 255, 255, 236]


class TuyaTestManufCluster(TuyaManufClusterAttributes):
    """Cluster for synthetic tests."""

    class AttributeDefs(TuyaManufClusterAttributes.AttributeDefs):
        """Attribute definitions."""

        test_attribute: Final = ZCLAttributeDef(
            id=617, type=t.uint32_t, is_manufacturer_specific=True
        )


class TuyaTestDevice(CustomDevice):
    """Device for synthetic tests."""

    signature = {
        MODELS_INFO: [("_test_manuf", "_test_device")],
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                INPUT_CLUSTERS: [TuyaTestManufCluster.cluster_id],
                OUTPUT_CLUSTERS: [],
            }
        },
    }

    replacement = {
        ENDPOINTS: {
            1: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.ON_OFF_SWITCH,
                INPUT_CLUSTERS: [TuyaTestManufCluster],
                OUTPUT_CLUSTERS: [],
            }
        },
    }


@pytest.mark.parametrize("quirk", (TuyaTestDevice,))
async def test_tuya_receive_attribute(zigpy_device_from_quirk, quirk):
    """Test conversion of tuya commands to attributes."""

    test_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = test_dev.endpoints[1].tuya_manufacturer
    listener = ClusterListener(tuya_cluster)

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_ATTRIBUTE_617_TO_179)
    tuya_cluster.handle_message(hdr, args)

    assert len(listener.attribute_updates) == 1
    assert listener.attribute_updates[0][0] == 617
    assert listener.attribute_updates[0][1] == 179


@pytest.mark.parametrize("quirk", (TuyaTestDevice,))
async def test_tuya_read_attributes(zigpy_device_from_quirk, quirk):
    """Test read of tuya cluster attributes."""

    test_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = test_dev.endpoints[1].tuya_manufacturer

    tuya_cluster._update_attribute(
        TuyaTestManufCluster.AttributeDefs.test_attribute.id, 5
    )

    with mock.patch.object(tuya_cluster, "_read_attributes") as read_mock:
        for kwargs in (
            {},
            {"allow_cache": True},
            {"only_cache": True},
            {"allow_cache": False, "only_cache": False},
        ):
            success, failure = await tuya_cluster.read_attributes(
                ["test_attribute"], **kwargs
            )
            assert success == {"test_attribute": 5}
            assert failure == {}

        read_mock.assert_not_called()


@pytest.mark.parametrize("quirk", (TuyaTestDevice,))
async def test_tuya_send_attribute(zigpy_device_from_quirk, quirk):
    """Test conversion of attributes to tuya commands."""

    test_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = test_dev.endpoints[1].tuya_manufacturer

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        (status,) = await tuya_cluster.write_attributes({617: 179})
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01i\x02\x00\x04\x00\x00\x00\xb3",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.ZonnsmartTV01_ZG,))
async def test_zonnsmart_state_report(zigpy_device_from_quirk, quirk):
    """Test thermostatic valves standard reporting from incoming commands."""

    valve_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = valve_dev.endpoints[1].tuya_manufacturer

    thermostat_listener = ClusterListener(valve_dev.endpoints[1].thermostat)

    frames = (
        ZCL_TUYA_VALVE_ZONNSMART_TEMPERATURE,
        ZCL_TUYA_VALVE_ZONNSMART_TARGET_TEMP,
        ZCL_TUYA_VALVE_ZONNSMART_HOLIDAY_TEMP,
        ZCL_TUYA_VALVE_ZONNSMART_TEMP_OFFSET,
        ZCL_TUYA_VALVE_ZONNSMART_MODE_MANUAL,
        ZCL_TUYA_VALVE_ZONNSMART_MODE_SCHEDULE,
        ZCL_TUYA_VALVE_ZONNSMART_HEAT_STOP,
    )
    for frame in frames:
        hdr, args = tuya_cluster.deserialize(frame)
        tuya_cluster.handle_message(hdr, args)

    assert len(thermostat_listener.cluster_commands) == 0
    assert len(thermostat_listener.attribute_updates) == 11
    assert thermostat_listener.attribute_updates[0][0] == 0x0000  # TEMP
    assert thermostat_listener.attribute_updates[0][1] == 2110
    assert thermostat_listener.attribute_updates[1][0] == 0x0012  # TARGET
    assert thermostat_listener.attribute_updates[1][1] == 2050
    assert thermostat_listener.attribute_updates[4][0] == 0x0014  # HOLIDAY
    assert thermostat_listener.attribute_updates[4][1] == 1700
    assert thermostat_listener.attribute_updates[5][0] == 0x0010  # OFFSET
    assert thermostat_listener.attribute_updates[5][1] == 11
    assert thermostat_listener.attribute_updates[6][0] == 0x0025  # MANUAL
    assert thermostat_listener.attribute_updates[6][1] == 0
    assert thermostat_listener.attribute_updates[7][0] == 0x4002
    assert thermostat_listener.attribute_updates[7][1] == 1
    assert thermostat_listener.attribute_updates[8][0] == 0x0025  # SCHEDULE
    assert thermostat_listener.attribute_updates[8][1] == 1
    assert thermostat_listener.attribute_updates[9][0] == 0x4002
    assert thermostat_listener.attribute_updates[9][1] == 0
    assert thermostat_listener.attribute_updates[10][0] == 0x001C  # HEAT ON
    assert thermostat_listener.attribute_updates[10][1] == 4


@pytest.mark.parametrize(
    ("dp_value", "calibration"),
    (
        (b"\x00\x00\x00\x5f", 95),  # 9.5 °C
        (b"\xff\xff\xff\xf1", -15),  # -1.5 °C
    ),
)
@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_haozee.HY08WE,))
async def test_haozee_temperature_calibration_report(
    zigpy_device_from_quirk, quirk, dp_value, calibration
):
    """Test Haozee calibration reports map 1:1, both being in 0.1 °C."""

    thermostat_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = thermostat_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = thermostat_dev.endpoints[1].thermostat

    thermostat_listener = ClusterListener(thermostat_cluster)

    hdr, args = tuya_cluster.deserialize(
        b"\x09\x71\x02\x00\x03\x6d\x02\x00\x04" + dp_value
    )
    tuya_cluster.handle_message(hdr, args)

    assert thermostat_listener.attribute_updates == [
        (Thermostat.AttributeDefs.local_temperature_calibration.id, calibration)
    ]


@pytest.mark.parametrize(
    ("calibration", "dp_value"),
    (
        (10, b"\x00\x00\x00\x0a"),  # 1.0 °C
        (-15, b"\xff\xff\xff\xf1"),  # -1.5 °C
    ),
)
@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_haozee.HY08WE,))
async def test_haozee_temperature_calibration_write(
    zigpy_device_from_quirk, quirk, calibration, dp_value
):
    """Test Haozee calibration writes map 1:1, both being in 0.1 °C."""

    thermostat_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = thermostat_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = thermostat_dev.endpoints[1].thermostat

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        (status,) = await thermostat_cluster.write_attributes(
            {
                Thermostat.AttributeDefs.local_temperature_calibration.name: calibration,
            }
        )
        m1.assert_called_once()
        assert m1.call_args.kwargs["data"] == (
            b"\x01\x01\x00\x00\x01\x6d\x02\x00\x04" + dp_value
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.ZonnsmartTV01_ZG,))
async def test_zonnsmart_quirk_values_survive_cache_clear(
    zigpy_device_from_quirk, quirk
):
    """Test quirk-defined values are kept when zigpy clears the cache on startup."""

    valve_dev = zigpy_device_from_quirk(quirk)

    # zigpy's appdb clears the attribute cache of every cluster after applying quirks
    for ep in valve_dev.non_zdo_endpoints:
        for cluster in (*ep.in_clusters.values(), *ep.out_clusters.values()):
            cluster._attr_cache.clear()

    thermostat = valve_dev.endpoints[1].thermostat
    for attr, value in (
        (Thermostat.AttributeDefs.min_heat_setpoint_limit, 500),
        (Thermostat.AttributeDefs.max_heat_setpoint_limit, 3000),
        (
            Thermostat.AttributeDefs.ctrl_sequence_of_oper,
            Thermostat.ControlSequenceOfOperation.Heating_Only,
        ),
    ):
        assert thermostat.get(attr.name) == value
        assert not thermostat.is_attribute_unsupported(attr)

    temperature_offset = valve_dev.endpoints[1].analog_output
    assert temperature_offset.get("description") == "Temperature Offset"
    assert temperature_offset.get("min_present_value") == -5
    assert temperature_offset.get("max_present_value") == 5


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.ZonnsmartTV01_ZG,))
async def test_zonnsmart_local_temperature_calibration(zigpy_device_from_quirk, quirk):
    """Test the calibration uses the 0.1 °C steps of DP 27 and of the ZCL attribute."""

    valve_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = valve_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = valve_dev.endpoints[1].thermostat

    # the device reports a calibration of 1.1 °C
    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VALVE_ZONNSMART_TEMP_OFFSET)
    tuya_cluster.handle_message(hdr, args)

    assert valve_dev.endpoints[1].analog_output.get("present_value") == 1.1
    assert thermostat_cluster.get("local_temperature_calibration") == 11

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        # -1.5 °C
        (status,) = await thermostat_cluster.write_attributes(
            {"local_temperature_calibration": -15}
        )
        m1.assert_called_once()
        assert (
            m1.call_args.kwargs["data"]
            == b"\x01\x01\x00\x00\x01\x1b\x02\x00\x04\xff\xff\xff\xf1"
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_haozee.HY08WE,))
async def test_haozee_local_temperature(zigpy_device_from_quirk, quirk):
    """Test Haozee thermostat reports the current room temperature."""

    thermostat_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = thermostat_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = thermostat_dev.endpoints[1].thermostat

    thermostat_listener = ClusterListener(thermostat_cluster)

    hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VALVE_HAOZEE_TEMPERATURE)
    tuya_cluster.handle_message(hdr, args)

    assert thermostat_listener.attribute_updates == [
        (Thermostat.AttributeDefs.local_temperature.id, 2100)
    ]


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.ZonnsmartTV01_ZG,))
async def test_zonnsmart_send_attribute(zigpy_device_from_quirk, quirk):
    """Test thermostatic valve outgoing commands."""

    valve_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = valve_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = valve_dev.endpoints[1].thermostat

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        (status,) = await thermostat_cluster.write_attributes(
            {
                "occupied_heating_setpoint": 2500,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x10\x02\x00\x04\x00\x00\x00\xfa",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "operation_preset": 1,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02\x02\x04\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "operation_preset": 4,  # frost protection wrapped as operation_preset
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=3,
            data=b"\x01\x03\x00\x00\x03\x0a\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "system_mode": 0,  # SystemMode.Off
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=4,
            data=b"\x01\x04\x00\x00\x04\x6b\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.SiterwellGS361_Type1,))
async def test_valve_state_report(zigpy_device_from_quirk, quirk):
    """Test thermostatic valves standard reporting from incoming commands."""

    valve_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = valve_dev.endpoints[1].tuya_manufacturer

    thermostat_listener = ClusterListener(valve_dev.endpoints[1].thermostat)

    frames = (
        ZCL_TUYA_VALVE_TEMPERATURE,
        ZCL_TUYA_VALVE_TARGET_TEMP,
        ZCL_TUYA_VALVE_OFF,
        ZCL_TUYA_VALVE_SCHEDULE,
        ZCL_TUYA_VALVE_MANUAL,
    )
    for frame in frames:
        hdr, args = tuya_cluster.deserialize(frame)
        tuya_cluster.handle_message(hdr, args)

    assert len(thermostat_listener.cluster_commands) == 0
    assert len(thermostat_listener.attribute_updates) == 13
    assert thermostat_listener.attribute_updates[0][0] == 0x0000  # TEMP
    assert thermostat_listener.attribute_updates[0][1] == 1790
    assert thermostat_listener.attribute_updates[1][0] == 0x0012  # TARGET
    assert thermostat_listener.attribute_updates[1][1] == 500
    assert thermostat_listener.attribute_updates[2][0] == 0x001C  # OFF
    assert thermostat_listener.attribute_updates[2][1] == 0x00
    assert thermostat_listener.attribute_updates[3][0] == 0x001E
    assert thermostat_listener.attribute_updates[3][1] == 0x00
    assert thermostat_listener.attribute_updates[4][0] == 0x0029
    assert thermostat_listener.attribute_updates[4][1] == 0x00
    assert thermostat_listener.attribute_updates[5][0] == 0x001C  # SCHEDULE
    assert thermostat_listener.attribute_updates[5][1] == 0x04
    assert thermostat_listener.attribute_updates[6][0] == 0x0025
    assert thermostat_listener.attribute_updates[6][1] == 0x01
    assert thermostat_listener.attribute_updates[7][0] == 0x001E
    assert thermostat_listener.attribute_updates[7][1] == 0x04
    assert thermostat_listener.attribute_updates[8][0] == 0x0029
    assert thermostat_listener.attribute_updates[8][1] == 0x01
    assert thermostat_listener.attribute_updates[9][0] == 0x001C  # MANUAL
    assert thermostat_listener.attribute_updates[9][1] == 0x04
    assert thermostat_listener.attribute_updates[10][0] == 0x0025
    assert thermostat_listener.attribute_updates[10][1] == 0x00
    assert thermostat_listener.attribute_updates[11][0] == 0x001E
    assert thermostat_listener.attribute_updates[11][1] == 0x04
    assert thermostat_listener.attribute_updates[12][0] == 0x0029
    assert thermostat_listener.attribute_updates[12][1] == 0x01


@pytest.mark.parametrize(
    "quirk",
    (
        zhaquirks.tuya.ts0601_trv.SiterwellGS361_Type1,
        zhaquirks.tuya.ts0601_trv.SiterwellGS361_Type2,
    ),
)
async def test_siterwell_setpoint_limits(zigpy_device_from_quirk, quirk):
    """Test the Siterwell TRV serves 5-30 °C setpoint limits, also after a restart."""

    valve_dev = zigpy_device_from_quirk(quirk)

    # zigpy's appdb clears the attribute cache of every cluster after applying quirks
    for ep in valve_dev.non_zdo_endpoints:
        for cluster in (*ep.in_clusters.values(), *ep.out_clusters.values()):
            cluster._attr_cache.clear()

    thermostat = valve_dev.endpoints[1].thermostat
    for attr, value in (
        (Thermostat.AttributeDefs.abs_min_heat_setpoint_limit, 500),
        (Thermostat.AttributeDefs.abs_max_heat_setpoint_limit, 3000),
        (
            Thermostat.AttributeDefs.ctrl_sequence_of_oper,
            Thermostat.ControlSequenceOfOperation.Heating_Only,
        ),
    ):
        assert thermostat.get(attr.name) == value
        assert not thermostat.is_attribute_unsupported(attr)

    # the writable limits stay unset, so ZHA falls back to the absolute ones
    assert thermostat.get(Thermostat.AttributeDefs.min_heat_setpoint_limit.name) is None
    assert thermostat.get(Thermostat.AttributeDefs.max_heat_setpoint_limit.name) is None


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.SiterwellGS361_Type1,))
async def test_valve_send_attribute(zigpy_device_from_quirk, quirk):
    """Test thermostatic valve outgoing commands."""

    valve_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = valve_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = valve_dev.endpoints[1].thermostat

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        (status,) = await thermostat_cluster.write_attributes(
            {
                "occupied_heating_setpoint": 2500,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x02\x02\x00\x04\x00\x00\x00\xfa",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "system_mode": 0x00,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02\x04\x04\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "system_mode": 0x04,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=3,
            data=b"\x01\x03\x00\x00\x03\x04\x04\x00\x01\x02",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "programing_oper_mode": 0x01,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=4,
            data=b"\x01\x04\x00\x00\x04\x04\x04\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        # simulate a target temp update so that relative changes can work
        hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VALVE_TARGET_TEMP)
        tuya_cluster.handle_message(hdr, args)
        _, status = await thermostat_cluster.command(0x0000, 0x00, 20)
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=5,
            data=b"\x01\x05\x00\x00\x05\x02\x02\x00\x04\x00\x00\x00F",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        # the same with keyword arguments, as ZHA sends a command with parameters
        tuya_cluster.handle_message(hdr, args)
        _, status = await thermostat_cluster.setpoint_raise_lower(mode=0x00, amount=20)
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=6,
            data=b"\x01\x06\x00\x00\x06\x02\x02\x00\x04\x00\x00\x00F",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        _, status = await thermostat_cluster.command(0x0002)
        assert status == foundation.Status.UNSUP_CLUSTER_COMMAND


@time_machine.travel(datetime.datetime(1970, 1, 1, 1, 0, tzinfo=ZoneInfo("Etc/GMT+1")))
@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.MoesHY368_Type1,))
async def test_moes(zigpy_device_from_quirk, quirk):
    """Test thermostatic valve outgoing commands."""

    valve_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = valve_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = valve_dev.endpoints[1].thermostat
    onoff_cluster = valve_dev.endpoints[1].on_off
    thermostat_ui_cluster = valve_dev.endpoints[1].thermostat_ui

    thermostat_listener = ClusterListener(valve_dev.endpoints[1].thermostat)
    onoff_listener = ClusterListener(valve_dev.endpoints[1].on_off)

    frames = (
        ZCL_TUYA_VALVE_TEMPERATURE,
        ZCL_TUYA_VALVE_WINDOW_DETECTION,
        ZCL_TUYA_VALVE_WORKDAY_SCHEDULE,
        ZCL_TUYA_VALVE_WEEKEND_SCHEDULE,
        ZCL_TUYA_VALVE_OFF,
        ZCL_TUYA_VALVE_SCHEDULE,
        ZCL_TUYA_VALVE_MANUAL,
        ZCL_TUYA_VALVE_COMFORT,
        ZCL_TUYA_VALVE_ECO,
        ZCL_TUYA_VALVE_BOOST,
        ZCL_TUYA_VALVE_COMPLEX,
        ZCL_TUYA_VALVE_STATE_50,
    )
    for frame in frames:
        hdr, args = tuya_cluster.deserialize(frame)
        tuya_cluster.handle_message(hdr, args)

    assert len(thermostat_listener.cluster_commands) == 0
    assert len(thermostat_listener.attribute_updates) == 61
    assert thermostat_listener.attribute_updates[0][0] == 0x0000
    assert thermostat_listener.attribute_updates[0][1] == 1790
    assert thermostat_listener.attribute_updates[1][0] == 0x4110
    assert thermostat_listener.attribute_updates[1][1] == 6
    assert thermostat_listener.attribute_updates[2][0] == 0x4111
    assert thermostat_listener.attribute_updates[2][1] == 0
    assert thermostat_listener.attribute_updates[3][0] == 0x4112
    assert thermostat_listener.attribute_updates[3][1] == 2000
    assert thermostat_listener.attribute_updates[4][0] == 0x4120
    assert thermostat_listener.attribute_updates[4][1] == 8
    assert thermostat_listener.attribute_updates[5][0] == 0x4121
    assert thermostat_listener.attribute_updates[5][1] == 0
    assert thermostat_listener.attribute_updates[6][0] == 0x4122
    assert thermostat_listener.attribute_updates[6][1] == 1500
    assert thermostat_listener.attribute_updates[7][0] == 0x4130
    assert thermostat_listener.attribute_updates[7][1] == 11
    assert thermostat_listener.attribute_updates[8][0] == 0x4131
    assert thermostat_listener.attribute_updates[8][1] == 30
    assert thermostat_listener.attribute_updates[9][0] == 0x4132
    assert thermostat_listener.attribute_updates[9][1] == 1500
    assert thermostat_listener.attribute_updates[10][0] == 0x4140
    assert thermostat_listener.attribute_updates[10][1] == 12
    assert thermostat_listener.attribute_updates[11][0] == 0x4141
    assert thermostat_listener.attribute_updates[11][1] == 30
    assert thermostat_listener.attribute_updates[12][0] == 0x4142
    assert thermostat_listener.attribute_updates[12][1] == 1500
    assert thermostat_listener.attribute_updates[13][0] == 0x4150
    assert thermostat_listener.attribute_updates[13][1] == 17
    assert thermostat_listener.attribute_updates[14][0] == 0x4151
    assert thermostat_listener.attribute_updates[14][1] == 30
    assert thermostat_listener.attribute_updates[15][0] == 0x4152
    assert thermostat_listener.attribute_updates[15][1] == 2000
    assert thermostat_listener.attribute_updates[16][0] == 0x4160
    assert thermostat_listener.attribute_updates[16][1] == 22
    assert thermostat_listener.attribute_updates[17][0] == 0x4161
    assert thermostat_listener.attribute_updates[17][1] == 0
    assert thermostat_listener.attribute_updates[18][0] == 0x4162
    assert thermostat_listener.attribute_updates[18][1] == 1500
    assert thermostat_listener.attribute_updates[19][0] == 0x4210
    assert thermostat_listener.attribute_updates[19][1] == 6
    assert thermostat_listener.attribute_updates[20][0] == 0x4211
    assert thermostat_listener.attribute_updates[20][1] == 0
    assert thermostat_listener.attribute_updates[21][0] == 0x4212
    assert thermostat_listener.attribute_updates[21][1] == 2000
    assert thermostat_listener.attribute_updates[22][0] == 0x4220
    assert thermostat_listener.attribute_updates[22][1] == 8
    assert thermostat_listener.attribute_updates[23][0] == 0x4221
    assert thermostat_listener.attribute_updates[23][1] == 0
    assert thermostat_listener.attribute_updates[24][0] == 0x4222
    assert thermostat_listener.attribute_updates[24][1] == 1500
    assert thermostat_listener.attribute_updates[25][0] == 0x4230
    assert thermostat_listener.attribute_updates[25][1] == 11
    assert thermostat_listener.attribute_updates[26][0] == 0x4231
    assert thermostat_listener.attribute_updates[26][1] == 30
    assert thermostat_listener.attribute_updates[27][0] == 0x4232
    assert thermostat_listener.attribute_updates[27][1] == 1500
    assert thermostat_listener.attribute_updates[28][0] == 0x4240
    assert thermostat_listener.attribute_updates[28][1] == 12
    assert thermostat_listener.attribute_updates[29][0] == 0x4241
    assert thermostat_listener.attribute_updates[29][1] == 30
    assert thermostat_listener.attribute_updates[30][0] == 0x4242
    assert thermostat_listener.attribute_updates[30][1] == 1500
    assert thermostat_listener.attribute_updates[31][0] == 0x4250
    assert thermostat_listener.attribute_updates[31][1] == 17
    assert thermostat_listener.attribute_updates[32][0] == 0x4251
    assert thermostat_listener.attribute_updates[32][1] == 30
    assert thermostat_listener.attribute_updates[33][0] == 0x4252
    assert thermostat_listener.attribute_updates[33][1] == 2000
    assert thermostat_listener.attribute_updates[34][0] == 0x4260
    assert thermostat_listener.attribute_updates[34][1] == 22
    assert thermostat_listener.attribute_updates[35][0] == 0x4261
    assert thermostat_listener.attribute_updates[35][1] == 0
    assert thermostat_listener.attribute_updates[36][0] == 0x4262
    assert thermostat_listener.attribute_updates[36][1] == 1500
    assert thermostat_listener.attribute_updates[37][0] == 0x4002
    assert thermostat_listener.attribute_updates[37][1] == 0
    assert thermostat_listener.attribute_updates[38][0] == 0x0025
    assert thermostat_listener.attribute_updates[38][1] == 0
    assert thermostat_listener.attribute_updates[39][0] == 0x0002
    assert thermostat_listener.attribute_updates[39][1] == 0
    assert thermostat_listener.attribute_updates[40][0] == 0x4002
    assert thermostat_listener.attribute_updates[40][1] == 1
    assert thermostat_listener.attribute_updates[41][0] == 0x0025
    assert thermostat_listener.attribute_updates[41][1] == 1
    assert thermostat_listener.attribute_updates[42][0] == 0x0002
    assert thermostat_listener.attribute_updates[42][1] == 1
    assert thermostat_listener.attribute_updates[43][0] == 0x4002
    assert thermostat_listener.attribute_updates[43][1] == 2
    assert thermostat_listener.attribute_updates[44][0] == 0x0025
    assert thermostat_listener.attribute_updates[44][1] == 0
    assert thermostat_listener.attribute_updates[45][0] == 0x0002
    assert thermostat_listener.attribute_updates[45][1] == 1
    assert thermostat_listener.attribute_updates[46][0] == 0x4002
    assert thermostat_listener.attribute_updates[46][1] == 3
    assert thermostat_listener.attribute_updates[47][0] == 0x0025
    assert thermostat_listener.attribute_updates[47][1] == 0
    assert thermostat_listener.attribute_updates[48][0] == 0x0002
    assert thermostat_listener.attribute_updates[48][1] == 1
    assert thermostat_listener.attribute_updates[49][0] == 0x4002
    assert thermostat_listener.attribute_updates[49][1] == 4
    assert thermostat_listener.attribute_updates[50][0] == 0x0025
    assert thermostat_listener.attribute_updates[50][1] == 4
    assert thermostat_listener.attribute_updates[51][0] == 0x0002
    assert thermostat_listener.attribute_updates[51][1] == 1
    assert thermostat_listener.attribute_updates[52][0] == 0x4002
    assert thermostat_listener.attribute_updates[52][1] == 5
    assert thermostat_listener.attribute_updates[53][0] == 0x0025
    assert thermostat_listener.attribute_updates[53][1] == 0
    assert thermostat_listener.attribute_updates[54][0] == 0x0002
    assert thermostat_listener.attribute_updates[54][1] == 1
    assert thermostat_listener.attribute_updates[55][0] == 0x4002
    assert thermostat_listener.attribute_updates[55][1] == 6
    assert thermostat_listener.attribute_updates[56][0] == 0x0025
    assert thermostat_listener.attribute_updates[56][1] == 0
    assert thermostat_listener.attribute_updates[57][0] == 0x0002
    assert thermostat_listener.attribute_updates[57][1] == 1
    assert thermostat_listener.attribute_updates[58][0] == 0x4004
    assert thermostat_listener.attribute_updates[58][1] == 50
    assert thermostat_listener.attribute_updates[59][0] == 0x001E
    assert thermostat_listener.attribute_updates[59][1] == 4
    assert thermostat_listener.attribute_updates[60][0] == 0x0029
    assert thermostat_listener.attribute_updates[60][1] == 1

    assert len(onoff_listener.cluster_commands) == 0
    assert len(onoff_listener.attribute_updates) == 3
    assert onoff_listener.attribute_updates[0][0] == 0x6001
    assert onoff_listener.attribute_updates[0][1] == 5
    assert onoff_listener.attribute_updates[1][0] == 0x6000
    assert onoff_listener.attribute_updates[1][1] == 1600
    assert onoff_listener.attribute_updates[2][0] == 0x0000  # TARGET
    assert onoff_listener.attribute_updates[2][1] == 1

    thermostat_ui_listener = ClusterListener(valve_dev.endpoints[1].thermostat_ui)
    power_listener = ClusterListener(valve_dev.endpoints[1].power)

    frames = (
        ZCL_TUYA_VALVE_CHILD_LOCK_ON,
        ZCL_TUYA_VALVE_AUTO_LOCK_ON,
        ZCL_TUYA_VALVE_BATTERY_LOW,
    )
    for frame in frames:
        hdr, args = tuya_cluster.deserialize(frame)
        tuya_cluster.handle_message(hdr, args)

    assert len(thermostat_ui_listener.cluster_commands) == 0
    assert len(thermostat_ui_listener.attribute_updates) == 2
    assert thermostat_ui_listener.attribute_updates[0][0] == 0x0001
    assert thermostat_ui_listener.attribute_updates[0][1] == 1
    assert thermostat_ui_listener.attribute_updates[1][0] == 0x5000
    assert thermostat_ui_listener.attribute_updates[1][1] == 1

    assert len(power_listener.cluster_commands) == 0
    assert len(power_listener.attribute_updates) == 1
    assert power_listener.attribute_updates[0][0] == 0x0021
    assert power_listener.attribute_updates[0][1] == 10

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        (status,) = await thermostat_cluster.write_attributes(
            {
                "occupied_heating_setpoint": 2500,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x02\x02\x00\x04\x00\x00\x00\xfa",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "operation_preset": 0x00,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02\x04\x04\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "operation_preset": 0x02,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=3,
            data=b"\x01\x03\x00\x00\x03\x04\x04\x00\x01\x02",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        # simulate a target temp update so that relative changes can work
        hdr, args = tuya_cluster.deserialize(ZCL_TUYA_VALVE_TARGET_TEMP)
        tuya_cluster.handle_message(hdr, args)
        _, status = await thermostat_cluster.command(0x0000, 0x00, 20)
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=4,
            data=b"\x01\x04\x00\x00\x04\x02\x02\x00\x04\x00\x00\x00F",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        (status,) = await onoff_cluster.write_attributes(
            {
                "on_off": 0x00,
                "window_detection_timeout_minutes": 0x02,
                "window_detection_temperature": 2000,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=5,
            data=b"\x01\x05\x00\x00\x05\x68\x00\x00\x03\x00\x14\x02",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "occupancy": 0x00,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=6,
            data=b"\x01\x06\x00\x00\x06\x04\x04\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "occupancy": 0x01,
                "programing_oper_mode": 0x00,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=7,
            data=b"\x01\x07\x00\x00\x07\x04\x04\x00\x01\x02",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "programing_oper_mode": 0x01,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=8,
            data=b"\x01\x08\x00\x00\x08\x04\x04\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "programing_oper_mode": 0x04,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=9,
            data=b"\x01\x09\x00\x00\x09\x04\x04\x00\x01\x04",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "workday_schedule_1_temperature": 1700,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=10,
            data=b"\x01\x0a\x00\x00\x0a\x70\x00\x00\x12\x06\x00\x11\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "workday_schedule_1_minute": 45,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=11,
            data=b"\x01\x0b\x00\x00\x0b\x70\x00\x00\x12\x06\x2d\x14\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "workday_schedule_1_hour": 5,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=12,
            data=b"\x01\x0c\x00\x00\x0c\x70\x00\x00\x12\x05\x00\x14\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "weekend_schedule_1_temperature": 1700,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=13,
            data=b"\x01\x0d\x00\x00\x0d\x71\x00\x00\x12\x06\x00\x11\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "weekend_schedule_1_minute": 45,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=14,
            data=b"\x01\x0e\x00\x00\x0e\x71\x00\x00\x12\x06\x2d\x14\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "weekend_schedule_1_hour": 5,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=15,
            data=b"\x01\x0f\x00\x00\x0f\x71\x00\x00\x12\x05\x00\x14\x08\x00\x0f\x0b\x1e\x0f\x0c\x1e\x0f\x11\x1e\x14\x16\x00\x0f",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "system_mode": 0x01,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=16,
            data=b"\x01\x10\x00\x00\x10\x04\x04\x00\x01\x06",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_ui_cluster.write_attributes(
            {
                "auto_lock": 0x00,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=17,
            data=b"\x01\x11\x00\x00\x11\x74\x01\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        _, status = await onoff_cluster.command(0x0000)
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=18,
            data=b"\x01\x12\x00\x00\x12\x68\x00\x00\x03\x00\x10\x05",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        _, status = await onoff_cluster.command(0x0001)

        m1.assert_called_with(
            cluster=0xEF00,
            sequence=19,
            data=b"\x01\x13\x00\x00\x13\x68\x00\x00\x03\x01\x10\x05",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        _, status = await onoff_cluster.command(0x0002)
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=20,
            data=b"\x01\x14\x00\x00\x14\x68\x00\x00\x03\x00\x10\x05",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        (status,) = await onoff_cluster.write_attributes({})
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        _, status = await thermostat_cluster.command(0x0002)
        assert status == foundation.Status.UNSUP_CLUSTER_COMMAND

        _, status = await onoff_cluster.command(0x0009)
        assert status == foundation.Status.UNSUP_CLUSTER_COMMAND

        hdr, args = tuya_cluster.deserialize(ZCL_TUYA_SET_TIME_REQUEST)
        tuya_cluster.handle_message(hdr, args)
        await wait_for_zigpy_tasks()
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x24\x00\x08\x00\x00\x1c\x20\x00\x00\x0e\x10",
            command_id=0x24,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_electric_heating.MoesBHT,))
async def test_eheating_state_report(zigpy_device_from_quirk, quirk):
    """Test thermostatic valves standard reporting from incoming commands."""

    electric_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = electric_dev.endpoints[1].tuya_manufacturer

    thermostat_listener = ClusterListener(electric_dev.endpoints[1].thermostat)

    frames = (ZCL_TUYA_EHEAT_TEMPERATURE, ZCL_TUYA_EHEAT_TARGET_TEMP)
    for frame in frames:
        hdr, args = tuya_cluster.deserialize(frame)
        tuya_cluster.handle_message(hdr, args)

    assert len(thermostat_listener.cluster_commands) == 0
    assert len(thermostat_listener.attribute_updates) == 2
    assert thermostat_listener.attribute_updates[0][0] == 0x0000  # TEMP
    assert thermostat_listener.attribute_updates[0][1] == 1790
    assert thermostat_listener.attribute_updates[1][0] == 0x0012  # TARGET
    assert thermostat_listener.attribute_updates[1][1] == 2100


async def test_eheating_negative_temperature(zigpy_device_from_quirk):
    """Test that a temperature below 0 °C is not shown as about 6550 °C."""

    ep = zigpy_device_from_quirk(
        zhaquirks.tuya.ts0601_electric_heating.MoesBHT
    ).endpoints[1]

    # The device sends -1.5 °C as 65521
    hdr, args = ep.tuya_manufacturer.deserialize(
        b"\tp\x02\x00\x02\x18\x02\x00\x04\x00\x00\xff\xf1"
    )
    ep.tuya_manufacturer.handle_message(hdr, args)

    assert ep.thermostat.get("local_temperature") == -150


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_electric_heating.MoesBHT,))
async def test_eheat_send_attribute(zigpy_device_from_quirk, quirk):
    """Test electric thermostat outgoing commands."""

    eheat_dev = zigpy_device_from_quirk(quirk)
    tuya_cluster = eheat_dev.endpoints[1].tuya_manufacturer
    thermostat_cluster = eheat_dev.endpoints[1].thermostat

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    with mock.patch.object(
        tuya_cluster.endpoint, "request", side_effect=async_success
    ) as m1:
        (status,) = await thermostat_cluster.write_attributes(
            {
                "occupied_heating_setpoint": 2500,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=1,
            data=b"\x01\x01\x00\x00\x01\x10\x02\x00\x04\x00\x00\x00\x19",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "system_mode": 0x00,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=2,
            data=b"\x01\x02\x00\x00\x02\x01\x01\x00\x01\x00",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        (status,) = await thermostat_cluster.write_attributes(
            {
                "system_mode": 0x04,
            }
        )
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=3,
            data=b"\x01\x03\x00\x00\x03\x01\x01\x00\x01\x01",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]

        # simulate a target temp update so that relative changes can work
        hdr, args = tuya_cluster.deserialize(ZCL_TUYA_EHEAT_TARGET_TEMP)
        tuya_cluster.handle_message(hdr, args)
        _, status = await thermostat_cluster.command(0x0000, 0x00, 20)
        m1.assert_called_with(
            cluster=0xEF00,
            sequence=4,
            data=b"\x01\x04\x00\x00\x04\x10\x02\x00\x04\x00\x00\x00\x17",
            command_id=0,
            timeout=5,
            expect_reply=False,
            use_ieee=False,
            ask_for_ack=None,
            priority=None,
            retries=None,
            retry_delay=None,
            aps_encryption=False,
        )
        assert status == foundation.Status.SUCCESS

        _, status = await thermostat_cluster.command(0x0002)
        assert status == foundation.Status.UNSUP_CLUSTER_COMMAND


@pytest.mark.parametrize(
    "quirk, manufacturer",
    (
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TI, "_TZ3000_awgcnkrh"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TI, "_TZ3400_deyjhapk"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TI, "_some_random_manuf"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TIIAS, "_TZ3000_ajsypttg"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TO, "_TZ3000_pwgcnkrh"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TO, "_TZ3400_leyjhapk"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TO, "_some_random_manuf"),
        (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TOPlusB, "_TZ3000_fa9mlvja"),
        (
            zhaquirks.tuya.ts0041.TuyaSmartRemote0041TOPlusB,
            "another random manufacturer",
        ),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042TI, "_TZ3000_owgcnkrh"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042TI, "_TZ3400_keyjhapk"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042TI, "_some_random_manuf"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042TO, "_TZ3000_adkvzooy"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042TO, "_TZ3400_keyjhapk"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042TO, "another random manufacturer"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042NO, "_TZ3000_adkvzooy"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042NO, "_TYZB02_keyjhapk"),
        (zhaquirks.tuya.ts0042.TuyaSmartRemote0042NO, "another random manufacturer"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TI, "_TZ3000_bi6lpsew"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TI, "_TZ3000_a7ouggvs"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TI, "another random manufacturer"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TO, "_TZ3000_qzjcsmar"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TO, "_TZ3000_qzjcsmhd"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TO, "another random manufacturer"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043NO, "_TZ3000_qzjcsmar"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043NO, "_TYZB02_key8kk7r"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043NO, "another random manufacturer"),
        (zhaquirks.tuya.ts0043.TuyaSmartRemote0043TOPlusC, "_TZ3000_famkxci2"),
        (
            zhaquirks.tuya.ts0043.TuyaSmartRemote0043TOPlusC,
            "another random manufacturer",
        ),
        (zhaquirks.tuya.ts0044.TuyaSmartRemote0044TI, "_TZ3000_hjgcnkgs"),
        (zhaquirks.tuya.ts0044.TuyaSmartRemote0044TI, "_TZ3000_ojgcnkkl"),
        (zhaquirks.tuya.ts0044.TuyaSmartRemote0044TI, "_some_random_manuf"),
        (zhaquirks.tuya.ts0044.TuyaSmartRemote0044TO, "_TZ3400_cdyjhasw"),
        (zhaquirks.tuya.ts0044.TuyaSmartRemote0044TO, "_TZ3400_pdyjhapl"),
        (zhaquirks.tuya.ts0044.TuyaSmartRemote0044TO, "_some_random_manuf"),
    ),
)
async def test_tuya_wildcard_manufacturer(zigpy_device_from_quirk, quirk, manufacturer):
    """Test thermostatic valve outgoing commands."""

    zigpy_dev = zigpy_device_from_quirk(quirk, apply_quirk=False)
    zigpy_dev.manufacturer = manufacturer

    quirked_dev = get_device(zigpy_dev)
    assert isinstance(quirked_dev, quirk)


async def test_ts0043_six_endpoint_button_events(zigpy_device_from_quirk):
    """Test button presses on the six endpoint TS0043 match its automation triggers."""

    quirk = zhaquirks.tuya.ts0043.TuyaSmartRemote0043TOPlusC
    device = zigpy_device_from_quirk(quirk)

    # each frame gets its own sequence number, as the cluster drops repeated ones
    for tsn, ((press, _button), trigger) in enumerate(
        quirk.device_automation_triggers.items(), start=1
    ):
        on_off_cluster = device.endpoints[trigger[ENDPOINT_ID]].out_clusters[
            OnOff.cluster_id
        ]
        zha_listener = mock.MagicMock()
        on_off_cluster.add_listener(zha_listener)

        press_type = {SHORT_PRESS: 0x00, DOUBLE_PRESS: 0x01, LONG_PRESS: 0x02}[press]
        hdr, args = on_off_cluster.deserialize(
            # cluster specific, client to server, default response disabled
            bytes([0x11, tsn, 0xFD, press_type])
        )
        on_off_cluster.handle_message(hdr, args)

        zha_listener.zha_send_event.assert_called_once_with(trigger[COMMAND], [])
        on_off_cluster.remove_listener(zha_listener)


def test_multiple_attributes_report():
    """Test a multi attribute report from Tuya device."""

    ep = mock.Mock()  # fake endpoint object

    message = (
        b"\x09\x7b\x02\x01\x0f\x01\x01\x00\x01\x01\x05\x02\x00\x04\x00\x00\x00\x07"
    )
    hdr, data = TuyaNewManufCluster(ep).deserialize(message)

    assert data
    assert data.data
    assert data.data.datapoints
    assert len(data.data.datapoints) == 2
    assert data.data.datapoints[0].dp == 1
    assert data.data.datapoints[1].dp == 5

    message = b"\x09\xe0\x02\x0b\x33\x01\x02\x00\x04\x00\x00\x00\xfd\x02\x02\x00\x04\x00\x00\x00\x47\x04\x02\x00\x04\x00\x00\x00\x64\x0a\x02\x00\x04\x00\x00\x01\x68\x0b\x02\x00\x04\x00\x00\x00\xc8"
    hdr, data = TuyaNewManufCluster(ep).deserialize(message)

    assert data
    assert data.data
    assert data.data.datapoints
    assert len(data.data.datapoints) == 5
    assert data.data.datapoints[0].dp == 1
    assert data.data.datapoints[1].dp == 2
    assert data.data.datapoints[2].dp == 4
    assert data.data.datapoints[3].dp == 10
    assert data.data.datapoints[4].dp == 11

    message = b"\x09\xe1\x02\x0b\x34\x0c\x02\x00\x04\x00\x00\x00\x46\x0d\x02\x00\x04\x00\x00\x00\x14\x11\x02\x00\x04\x00\x00\x00\x1e\x09\x04\x00\x01\x01"
    hdr, data = TuyaNewManufCluster(ep).deserialize(message)

    assert data
    assert data.data
    assert data.data.datapoints
    assert len(data.data.datapoints) == 4
    assert data.data.datapoints[0].dp == 12
    assert data.data.datapoints[1].dp == 13
    assert data.data.datapoints[2].dp == 17
    assert data.data.datapoints[3].dp == 9


@mock.patch("zigpy.zcl.Cluster.bind", mock.AsyncMock())
@pytest.mark.parametrize(
    "quirk",
    (zhaquirks.tuya.ts0501_fan_switch.TS0501FanSwitch,),
)
async def test_fan_switch_writes_attributes(zigpy_device_from_quirk, quirk):
    """Test that fan mode sequence attribute is written to the device when binding."""

    device = zigpy_device_from_quirk(quirk)
    fan_cluster = device.endpoints[1].fan

    with mock.patch.object(fan_cluster.endpoint, "request", mock.AsyncMock()) as m1:
        m1.return_value = (foundation.Status.SUCCESS, "done")

        await fan_cluster.bind()

        assert len(m1.mock_calls) == 1
        assert m1.mock_calls[0].kwargs["cluster"] == 514
        assert m1.mock_calls[0].kwargs["sequence"] == 1
        assert m1.mock_calls[0].kwargs["data"] == b"\x00\x01\x02\x01\x000\x00"


async def test_sm0202_motion_sensor_signature(assert_signature_matches_quirk):
    """Test LH992ZB motion sensor remote signature is matched to its quirk."""
    signature = {
        "node_descriptor": "NodeDescriptor(logical_type=<LogicalType.EndDevice: 2>, complex_descriptor_available=0, user_descriptor_available=0, reserved=0, aps_flags=0, frequency_band=<FrequencyBand.Freq2400MHz: 8>, mac_capability_flags=<MACCapabilityFlags.AllocateAddress: 128>, manufacturer_code=4098, maximum_buffer_size=82, maximum_incoming_transfer_size=82, server_mask=11264, maximum_outgoing_transfer_size=82, descriptor_capability_field=<DescriptorCapability.NONE: 0>, *allocate_address=True, *is_alternate_pan_coordinator=False, *is_coordinator=False, *is_end_device=True, *is_full_function_device=False, *is_mains_powered=False, *is_receiver_on_when_idle=False, *is_router=False, *is_security_capable=False)",
        "endpoints": {
            "1": {
                "profile_id": 260,
                "device_type": "0x0402",
                "in_clusters": ["0x0000", "0x0001", "0x0003", "0x0500", "0xeeff"],
                "out_clusters": ["0x0019"],
            }
        },
        "manufacturer": "_TYZB01_z2umiwvq",
        "model": "SM0202",
        "class": "zhaquirks.tuya.lh992zb.TuyaMotionSM0202",
    }
    assert_signature_matches_quirk(zhaquirks.tuya.sm0202_motion.SM0202Motion, signature)


@pytest.mark.parametrize(
    "quirk",
    (zhaquirks.tuya.ts0041.TuyaSmartRemote0041TOPlusA,),
)
async def test_power_config_no_bind(zigpy_device_from_quirk, quirk):
    """Test that the power configuration cluster is not bound and no attribute reporting is set up."""

    device = zigpy_device_from_quirk(quirk)
    power_cluster = device.endpoints[1].power

    request_patch = mock.patch("zigpy.zcl.Cluster.request", mock.AsyncMock())
    bind_patch = mock.patch("zigpy.zcl.Cluster.bind", mock.AsyncMock())

    with request_patch as request_mock, bind_patch as bind_mock:
        request_mock.return_value = (foundation.Status.SUCCESS, "done")

        await power_cluster.bind()
        await power_cluster.configure_reporting(
            PowerConfiguration.attributes_by_name["battery_percentage_remaining"].id,
            3600,
            10800,
            1,
        )

        assert len(request_mock.mock_calls) == 0
        assert len(bind_mock.mock_calls) == 0


@pytest.mark.parametrize(
    ("data", "ep_attr", "attribute", "expected_value"),
    [
        (
            b"\t\xfc\x02\x007\x01\x01\x00\x01\x01",
            IasZone.ep_attribute,
            IasZone.AttributeDefs.zone_status.id,
            ZoneStatus.Alarm_1,
        ),
        (
            b"\t\xfc\x02\x007\x01\x01\x00\x01\x00",
            IasZone.ep_attribute,
            IasZone.AttributeDefs.zone_status.id,
            0x0000,
        ),
        (
            b"\t\xfc\x02\x007\n\x04\x00\x01\x01",
            IasZone.ep_attribute,
            IasZone.AttributeDefs.zone_status.id,
            ZoneStatus.Alarm_1,
        ),
        (
            b"\t\xfc\x02\x007\n\x04\x00\x01\x00",
            IasZone.ep_attribute,
            IasZone.AttributeDefs.zone_status.id,
            0x0000,
        ),
        (
            b"\to\x02\x00P\x03\x02\x00\x04\x00\x00\x00T",
            PowerConfiguration.ep_attribute,
            PowerConfiguration.AttributeDefs.battery_percentage_remaining.id,
            84 * 2,
        ),
    ],
)
async def test_ts601_door_sensor(
    zigpy_device_from_v2_quirk, data, ep_attr, attribute, expected_value
):
    """Test TS601 Vibration Door Sensor quirk.

    The quirk is tested for:
        - Open/Closed door
        - Vibration On/Off
        - Remaining battery percentage
    """
    device: Device = zigpy_device_from_v2_quirk("_TZE200_kzm5w4iz", "TS0601")
    device._packet_debouncer.filter = mock.MagicMock(return_value=False)

    cluster = device.endpoints[1].in_clusters[TuyaNewManufCluster.cluster_id]

    with mock.patch.object(cluster, "send_default_rsp"):
        device.packet_received(
            t.ZigbeePacket(
                profile_id=zha.PROFILE_ID,
                src_ep=1,
                cluster_id=TuyaNewManufCluster.cluster_id,
                data=t.SerializableBytes(data),
            )
        )

    cluster = getattr(device.endpoints[1], ep_attr)
    attrs = await cluster.read_attributes(attributes=[attribute])

    assert attrs[0].get(attribute) == expected_value


@pytest.mark.parametrize(
    "quirk",
    [
        zhaquirks.tuya.ts004f.TuyaSmartRemote004FDMS,
        zhaquirks.tuya.ts004f.TuyaSmartRemote004F,
    ],
)
@pytest.mark.parametrize(
    "move_mode,expected_event",
    [
        (LevelControl.MoveMode.Up, COMMAND_MOVE_UP_RELEASE),
        (LevelControl.MoveMode.Down, COMMAND_MOVE_DOWN_RELEASE),
    ],
)
async def test_ts004f_dim_release_direction(
    zigpy_device_from_quirk, quirk, move_mode, expected_event
):
    """Test that the TS004F dimmer switches report which dim button ended the hold.

    Both dim buttons send the same bare stop when released (the logs in #969), so the
    direction of the move that started the hold is what tells them apart.
    """
    device = zigpy_device_from_quirk(quirk)
    level_cluster = device.endpoints[1].out_clusters[LevelControl.cluster_id]
    assert isinstance(level_cluster, LevelControlWithMoveDirection)

    listener = mock.MagicMock()
    level_cluster.add_listener(listener)

    hdr_move = foundation.ZCLHeader.cluster(
        tsn=1, command_id=LevelControl.ServerCommandDefs.move.id
    )
    level_cluster.handle_cluster_request(hdr_move, [move_mode, 51])
    hdr_stop = foundation.ZCLHeader.cluster(
        tsn=2, command_id=LevelControl.ServerCommandDefs.stop.id
    )
    level_cluster.handle_cluster_request(hdr_stop, [])

    other_event = (
        COMMAND_MOVE_DOWN_RELEASE
        if expected_event == COMMAND_MOVE_UP_RELEASE
        else COMMAND_MOVE_UP_RELEASE
    )
    events = listener.zha_send_event.call_args_list
    assert events.count(mock.call(expected_event, [])) == 1
    assert mock.call(other_event, []) not in events

    # both dim buttons now have a long release trigger, matching their own event
    triggers = quirk.device_automation_triggers
    assert triggers[(LONG_RELEASE, DIM_UP)][COMMAND] == COMMAND_MOVE_UP_RELEASE
    assert triggers[(LONG_RELEASE, DIM_DOWN)][COMMAND] == COMMAND_MOVE_DOWN_RELEASE


async def test_ts004f_stop_without_move(zigpy_device_from_quirk):
    """Test that a stop with no hold in progress synthesizes no release event."""
    device = zigpy_device_from_quirk(zhaquirks.tuya.ts004f.TuyaSmartRemote004FDMS)
    level_cluster = device.endpoints[1].out_clusters[LevelControl.cluster_id]

    listener = mock.MagicMock()
    level_cluster.add_listener(listener)

    hdr_stop = foundation.ZCLHeader.cluster(
        tsn=1, command_id=LevelControl.ServerCommandDefs.stop.id
    )
    level_cluster.handle_cluster_request(hdr_stop, [])

    assert listener.zha_send_event.call_args_list == []


# Attribute report from the Tongou breaker as seen on the air: frame control 0x08
# (server to client, default response not disabled), TSN 0x3B, measured_value.
TONGOU_TEMPERATURE_REPORT = b"\x08\x3b\x0a\x00\x00\x29\x85\x14"


def _tongou_device(zigpy_device_from_quirk, manufacturer, ieee=None):
    """Build a raw device with the full Tongou TO-Q-SY1-JZT signature."""
    device = zigpy_device_from_quirk(
        zhaquirks.tuya.ts011f_plug.Plug_CB_Metering, ieee=ieee, apply_quirk=False
    )
    device.manufacturer = manufacturer
    return device


def test_ts011f_qeuvnohg_quirk_selection(zigpy_device_from_quirk):
    """Test the Tongou breaker gets its own quirk, other TS011F keep the legacy one."""
    device = DEVICE_REGISTRY.resolve(
        _tongou_device(zigpy_device_from_quirk, "_TZ3000_qeuvnohg")
    )

    assert not isinstance(device, zhaquirks.tuya.ts011f_plug.Plug_CB_Metering)
    ep = device.endpoints[1]
    assert isinstance(ep.on_off, TuyaZBOnOffAttributeCluster)
    assert isinstance(ep.smartenergy_metering, TuyaZBMeteringCluster)
    assert isinstance(ep.electrical_measurement, TuyaZBElectricalMeasurement)
    assert isinstance(ep.in_clusters[TuyaZBE000Cluster.cluster_id], TuyaZBE000Cluster)
    assert isinstance(
        ep.in_clusters[TuyaZBExternalSwitchTypeCluster.cluster_id],
        TuyaZBExternalSwitchTypeCluster,
    )
    assert TemperatureMeasurement.cluster_id in ep.in_clusters
    assert GreenPowerProxy.cluster_id in device.endpoints[242].out_clusters

    # The cluster stays, but ZHA must not create an entity for it
    entry = DEVICE_REGISTRY.match_entry(device)
    assert (
        EntityFilter(endpoint_id=1, cluster_id=TemperatureMeasurement.cluster_id)
        in entry.zha_device_factory.quirk_definition.disabled_default_entities
    )

    other = DEVICE_REGISTRY.resolve(
        _tongou_device(
            zigpy_device_from_quirk,
            "_TZ3000_other",
            ieee=t.EUI64.convert("01:02:03:04:05:06:07:09"),
        )
    )
    assert isinstance(other, zhaquirks.tuya.ts011f_plug.Plug_CB_Metering)

    # Same manufacturer with another endpoint layout: neither quirk applies
    raw = _tongou_device(
        zigpy_device_from_quirk,
        "_TZ3000_qeuvnohg",
        ieee=t.EUI64.convert("01:02:03:04:05:06:07:0a"),
    )
    del raw.endpoints[242]
    unmatched = DEVICE_REGISTRY.resolve(raw)
    assert not isinstance(unmatched.endpoints[1].on_off, TuyaZBOnOffAttributeCluster)


@pytest.mark.parametrize(
    ("manufacturer", "report", "expected_response"),
    [
        # Dedicated quirk: the report is acknowledged with a Default Response
        (
            "_TZ3000_qeuvnohg",
            TONGOU_TEMPERATURE_REPORT,
            b"\x10\x3b\x0b\x0a\x00",
        ),
        # Default response disabled by the device: nothing to send
        ("_TZ3000_qeuvnohg", b"\x18" + TONGOU_TEMPERATURE_REPORT[1:], None),
        # Legacy quirk drops the cluster: the report is ignored, never acknowledged
        ("_TZ3000_other", TONGOU_TEMPERATURE_REPORT, None),
    ],
)
async def test_ts011f_qeuvnohg_acknowledges_temperature_reports(
    zigpy_device_from_quirk, manufacturer, report, expected_response
):
    """Test temperature reports from the Tongou breaker get acknowledged."""
    device = DEVICE_REGISTRY.resolve(
        _tongou_device(zigpy_device_from_quirk, manufacturer)
    )
    device._packet_debouncer.filter = mock.MagicMock(return_value=False)

    with mock.patch.object(device, "reply", new_callable=mock.AsyncMock) as reply:
        device.packet_received(
            t.ZigbeePacket(
                profile_id=zha.PROFILE_ID,
                src_ep=1,
                dst_ep=1,
                cluster_id=TemperatureMeasurement.cluster_id,
                data=t.SerializableBytes(report),
            )
        )
        await wait_for_zigpy_tasks()

    if expected_response is None:
        reply.assert_not_called()
    else:
        reply.assert_called_once()
        assert reply.call_args.kwargs["cluster"] == TemperatureMeasurement.cluster_id
        assert bytes(reply.call_args.kwargs["data"]) == expected_response


@pytest.mark.parametrize(
    "attribute,value,expected_data",
    [
        (
            "switch_type",
            zhaquirks.tuya.ts000f.Ts000fExternalSwitchType.Toggle,
            b"\x00\x01\x02" + b"\x01\x80\x30\x01",
        ),
        (
            "power_on_state",
            PowerOnState.LastState,
            b"\x00\x01\x02" + b"\x02\x80\x30\x02",
        ),
    ],
)
async def test_ts000f_write_attribute(
    zigpy_device_from_v2_quirk, attribute, value, expected_data
):
    """Test TS000F attributes are written without a manufacturer code.

    Frame control 0x00, sequence 1, write attributes. The device accepts both
    attributes with and without the Tuya manufacturer code.
    """
    device: Device = zigpy_device_from_v2_quirk("_TZ3218_hdc8bbha", "TS000F")
    onoff_cluster = device.endpoints[1].on_off

    async def async_success(*args, **kwargs):
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    with mock.patch.object(
        onoff_cluster.endpoint, "request", side_effect=async_success
    ) as request_mock:
        (status,) = await onoff_cluster.write_attributes({attribute: value})

    assert status[0].status == foundation.Status.SUCCESS

    assert request_mock.mock_calls[0].kwargs["cluster"] == OnOff.cluster_id
    assert request_mock.mock_calls[0].kwargs["data"] == expected_data


@pytest.mark.parametrize(
    "data,attribute,expected_value",
    [
        (
            b"\x18\x01\x0a\x01\x80\x30\x00",
            "switch_type",
            zhaquirks.tuya.ts000f.Ts000fExternalSwitchType.Momentary,
        ),
        (
            b"\x18\x01\x0a\x02\x80\x30\x02",
            "power_on_state",
            PowerOnState.LastState,
        ),
    ],
)
async def test_ts000f_attribute_report(
    zigpy_device_from_v2_quirk, data, attribute, expected_value
):
    """Test TS000F attribute reports are deserialized into their enums."""
    device: Device = zigpy_device_from_v2_quirk("_TZ3218_hdc8bbha", "TS000F")
    onoff_cluster = device.endpoints[1].on_off
    listener = ClusterListener(onoff_cluster)

    onoff_cluster.handle_message(*onoff_cluster.deserialize(data))

    attr_id = onoff_cluster.attributes_by_name[attribute].id
    assert listener.attribute_updates == [(attr_id, expected_value)]
    assert isinstance(listener.attribute_updates[0][1], type(expected_value))


@pytest.fixture
def moes_smoke_co_cluster(zigpy_device_from_v2_quirk):
    """Resolve the Tuya cluster of the MOES smoke and CO detector."""
    device = zigpy_device_from_v2_quirk(
        "_TZE284_lik4ifxp",
        "TS0601",
        cluster_ids={
            1: {
                0x0004: ClusterType.Server,
                0x0005: ClusterType.Server,
                0xED00: ClusterType.Server,
                0xEF00: ClusterType.Server,
                0x000A: ClusterType.Client,
                0x0019: ClusterType.Client,
            }
        },
    )
    cluster = device.endpoints[1].in_clusters[0xEF00]
    assert isinstance(cluster, zhaquirks.tuya.tuya_smoke.MoesSmokeCOCluster)
    return cluster


def _moes_smoke_co_report(cluster, command_id, dp, dp_type, payload):
    """Deliver a Tuya datapoint through the ZCL deserializer and handler."""
    frame = bytes((0x19, 1, command_id, 0, 1, dp, dp_type, 0, len(payload)))
    cluster.handle_message(*cluster.deserialize(frame + payload))


def _moes_smoke_co_wake(cluster):
    """Deliver the MCU version response observed on the physical detector."""
    cluster.handle_message(*cluster.deserialize(bytes.fromhex("19 31 11 00 07 b6")))


@pytest.mark.parametrize(
    "manufacturer,model,expected",
    [
        ("_TZE284_lik4ifxp", "TS0601", True),
        ("_TZE284_aoah6bv8", "TS0601", False),
        ("_TZE284_lik4ifxp", "TS0602", False),
    ],
)
def test_moes_smoke_co_fingerprint(
    zigpy_device_from_v2_quirk, manufacturer, model, expected
):
    """Restrict the new detector quirk to its exact fingerprint."""
    device = zigpy_device_from_v2_quirk(
        manufacturer, model, cluster_ids={1: {0xEF00: ClusterType.Server}}
    )
    cluster = device.endpoints[1].in_clusters[0xEF00]
    assert isinstance(cluster, zhaquirks.tuya.tuya_smoke.MoesSmokeCOCluster) is expected


@pytest.mark.parametrize("command_id", [0x01, 0x02, 0x06])
async def test_moes_smoke_co_alarm_and_battery(moes_smoke_co_cluster, command_id):
    """Verify independent alarm, recovery and battery states from Tuya reports."""
    cluster = moes_smoke_co_cluster
    convert = zhaquirks.tuya.tuya_smoke._moes_alarm_state
    for name, unknown in (
        ("smoke_state", 3),
        ("co_state", 255),
        ("battery_state", 255),
    ):
        assert cluster.get(name) == unknown
        assert cluster.get(cluster.attributes_by_name[name].id) == unknown
        assert convert(cluster.get(name)) is None

    with mock.patch.object(cluster, "_reserve_query", return_value=False):
        # Each alarm is independent, and muting does not clear either one.
        _moes_smoke_co_report(cluster, command_id, 1, 4, b"\x00")
        assert convert(cluster.get("smoke_state")) is True
        assert convert(cluster.get("co_state")) is None
        _moes_smoke_co_report(cluster, command_id, 18, 4, b"\x00")
        _moes_smoke_co_report(cluster, command_id, 16, 1, b"\x01")
        assert convert(cluster.get("smoke_state")) is True
        assert convert(cluster.get("co_state")) is True
        _moes_smoke_co_report(cluster, command_id, 1, 4, b"\x01")
        assert convert(cluster.get("smoke_state")) is False
        assert convert(cluster.get("co_state")) is True
        _moes_smoke_co_report(cluster, command_id, 18, 4, b"\x01")
        assert convert(cluster.get("co_state")) is False

        for state in (2, 3, 254):
            _moes_smoke_co_report(cluster, command_id, 1, 4, bytes((state,)))
            assert convert(cluster.get("smoke_state")) is None

        for state, low in ((1, False), (0, True), (1, False), (255, None)):
            _moes_smoke_co_report(cluster, command_id, 14, 4, bytes((state,)))
            assert cluster.get("battery_state") == state
            assert convert(cluster.get("battery_state")) is low
            assert (14 in cluster._confirmed) is (state in (0, 1))


async def test_moes_smoke_co_measurements_and_diagnostics(moes_smoke_co_cluster):
    """Verify concentration, self-test, fault bitmap and silence mappings."""
    cluster = moes_smoke_co_cluster
    with mock.patch.object(cluster, "_reserve_query", return_value=False):
        _moes_smoke_co_report(cluster, 2, 2, 2, (1234).to_bytes(4, "big"))
        _moes_smoke_co_report(cluster, 2, 19, 2, (100).to_bytes(4, "big"))
        assert cluster.get("smoke_sensor_value") == 1234
        assert cluster.get("co_value") == 100
        # Concentrations must not fabricate alarm states.
        assert cluster.get("smoke_state") == 3
        assert cluster.get("co_state") == 255
        for state in range(4):
            _moes_smoke_co_report(cluster, 2, 9, 4, bytes((state,)))
            assert cluster.get("checking_result") == state
        for flags in (0, 1, 2, 4, 8, 16, 31):
            _moes_smoke_co_report(cluster, 2, 11, 5, bytes((flags,)))
            assert cluster.get("fault_bitmap") == flags
        for state in (0, 1):
            _moes_smoke_co_report(cluster, 2, 16, 1, bytes((state,)))
            assert bool(cluster.get("muffling")) is bool(state)

    # Exercise the real attribute-to-DP encoder without transmitting on a radio.
    for state in (False, True):
        commands = cluster.from_cluster_data(
            zhaquirks.tuya.mcu.TuyaClusterData(
                endpoint_id=1,
                cluster_name=cluster.ep_attribute,
                cluster_attr="muffling",
                attr_value=t.Bool(state),
                expect_reply=False,
                manufacturer=None,
            )
        )
        assert len(commands) == 1
        assert len(commands[0].datapoints) == 1
        point = commands[0].datapoints[0]
        assert point.dp == 16
        assert point.data.dp_type == zhaquirks.tuya.TuyaDPType.BOOL
        assert bool(point.data.payload) is state


def test_moes_smoke_co_entity_metadata(moes_smoke_co_cluster):
    """Verify entity identity, concentration scaling and read-only alarms."""
    cluster = moes_smoke_co_cluster
    entry = DEVICE_REGISTRY.match_entry(cluster.endpoint.device)
    metadata = entry.zha_device_factory.quirk_definition.entity_metadata
    assert len(metadata) == 11
    identities = [
        (item.endpoint_id, item.unique_id_suffix or item.attribute_name)
        for item in metadata
    ]
    assert len(set(identities)) == len(metadata)
    for name, divisor, unit in (
        ("smoke_sensor_value", 100, "dB/m"),
        ("co_value", 1, "ppm"),
    ):
        (item,) = (item for item in metadata if item.attribute_name == name)
        assert item.divisor == divisor
        assert item.unit == unit
    for name in ("smoke_state", "co_state", "battery_state"):
        (item,) = (
            item for item in metadata if item.unique_id_suffix == f"{name}_alarm"
        )
        assert item.attribute_converter(0) is True
        assert item.attribute_converter(1) is False
        assert item.attribute_converter(255) is None
        assert not (
            cluster.attributes_by_name[name].access
            & foundation.ZCLAttributeAccess.Write
        )


async def test_moes_smoke_co_query_limits(moes_smoke_co_cluster, monkeypatch):
    """Query only on device activity, with a 30-second and rolling window limit."""
    cluster = moes_smoke_co_cluster
    clock = mock.Mock(return_value=100.0)
    request = mock.AsyncMock(return_value=None)
    monkeypatch.setattr(zhaquirks.tuya.tuya_smoke, "monotonic", clock)
    monkeypatch.setattr(cluster.endpoint, "request", request)

    for seconds, count in ((0, 1), (29, 1), (30, 2), (299, 2), (300, 3)):
        clock.return_value = 100.0 + seconds
        _moes_smoke_co_wake(cluster)
        await wait_for_zigpy_tasks()
        assert request.await_count == count
        assert not cluster._query_pending

    # Each reserved query is a read-only, empty Tuya query-data command.
    for call in request.await_args_list:
        header, payload = foundation.ZCLHeader.deserialize(call.kwargs["data"])
        assert call.kwargs["cluster"] == 0xEF00
        assert header.command_id == 0x03
        assert header.direction == foundation.Direction.Client_to_Server
        assert not payload
        assert call.kwargs["expect_reply"] is False

    clock.return_value = 401.0
    for dp in (1, 14, 18):
        _moes_smoke_co_report(cluster, 2, dp, 4, b"\x01")
    await wait_for_zigpy_tasks()
    assert not cluster._needs_refresh()
    assert not cluster._battery_needs_refresh()
    clock.return_value = 800.0
    _moes_smoke_co_wake(cluster)
    await wait_for_zigpy_tasks()
    assert request.await_count == 3


async def test_moes_smoke_co_query_failure(moes_smoke_co_cluster, monkeypatch):
    """A timeout releases the pending flag without inventing device status."""
    cluster = moes_smoke_co_cluster
    clock = mock.Mock(return_value=100.0)
    command = mock.AsyncMock(side_effect=TimeoutError("Status query timed out"))
    monkeypatch.setattr(zhaquirks.tuya.tuya_smoke, "monotonic", clock)
    monkeypatch.setattr(cluster, "command", command)
    _moes_smoke_co_wake(cluster)
    await wait_for_zigpy_tasks()
    command.assert_awaited_once_with(0x03, expect_reply=False)
    assert not cluster._query_pending
    assert cluster.get("battery_state") == 255
    assert cluster.get("smoke_state") == 3
    assert cluster.get("co_state") == 255
    clock.return_value += 30
    _moes_smoke_co_wake(cluster)
    await wait_for_zigpy_tasks()
    assert command.await_count == 2
    assert not cluster._query_pending


@pytest.mark.parametrize("quirk", (zhaquirks.tuya.ts0601_trv.ZonnsmartTV01_ZG,))
async def test_zonnsmart_writes_go_to_own_device(zigpy_device_from_quirk, quirk):
    """Writes on helper clusters are sent to the device they belong to.

    Regression test for https://github.com/zigpy/zha-device-handlers/issues/5639:
    a module-level reference to the last instantiated manufacturer cluster
    routed writes to whichever device was added last.
    """

    valve_dev_1 = zigpy_device_from_quirk(quirk, nwk=t.NWK(0x1234))
    valve_dev_2 = zigpy_device_from_quirk(quirk, nwk=t.NWK(0x5678))

    async def async_success(*args, **kwargs):
        return foundation.Status.SUCCESS

    request_1 = mock.patch.object(
        valve_dev_1.endpoints[1].tuya_manufacturer.endpoint,
        "request",
        side_effect=async_success,
    )
    request_2 = mock.patch.object(
        valve_dev_2.endpoints[1].tuya_manufacturer.endpoint,
        "request",
        side_effect=async_success,
    )

    with request_1 as m1, request_2 as m2:
        # child lock switch lives on endpoint 2
        (status,) = await valve_dev_1.endpoints[2].on_off.write_attributes(
            {"on_off": 1}
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]
        m1.assert_called_once()
        m2.assert_not_called()

        m1.reset_mock()
        m2.reset_mock()

        # online mode switch lives on endpoint 3
        (status,) = await valve_dev_2.endpoints[3].on_off.write_attributes(
            {"on_off": 0}
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]
        m2.assert_called_once()
        m1.assert_not_called()

        m1.reset_mock()
        m2.reset_mock()

        # opened-window temperature analog output lives on endpoint 2
        (status,) = await valve_dev_1.endpoints[2].analog_output.write_attributes(
            {"present_value": 19}
        )
        assert status == [
            foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        ]
        m1.assert_called_once()
        m2.assert_not_called()


async def test_moes_smoke_co_custom_configuration(moes_smoke_co_cluster, monkeypatch):
    """Verify configuration queries device status with rate limiting."""
    cluster = moes_smoke_co_cluster
    clock = mock.Mock(return_value=100.0)
    command = mock.AsyncMock(return_value=None)
    parent = mock.AsyncMock(return_value=None)

    monkeypatch.setattr(zhaquirks.tuya.tuya_smoke, "monotonic", clock)
    monkeypatch.setattr(cluster, "command", command)
    monkeypatch.setattr(
        zhaquirks.tuya.mcu.TuyaMCUCluster,
        "apply_custom_configuration",
        parent,
    )

    await cluster.apply_custom_configuration()
    command.assert_awaited_once_with(0x03, expect_reply=False)
    assert not cluster._query_pending

    await cluster.apply_custom_configuration()
    assert parent.await_count == 2
    command.assert_awaited_once_with(0x03, expect_reply=False)
    assert not cluster._query_pending
    assert not cluster._confirmed


@pytest.mark.parametrize("frame", ["11 01 03", "19 01 24"])
def test_moes_smoke_co_ignore_unrelated_commands(
    moes_smoke_co_cluster, monkeypatch, frame
):
    """Ignore unrelated commands when scheduling status queries."""
    cluster = moes_smoke_co_cluster
    parent = mock.Mock()
    reserve = mock.Mock(return_value=False)

    monkeypatch.setattr(
        zhaquirks.tuya.mcu.TuyaMCUCluster,
        "handle_cluster_request",
        parent,
    )
    monkeypatch.setattr(cluster, "_reserve_query", reserve)

    header, payload = foundation.ZCLHeader.deserialize(bytes.fromhex(frame))
    assert not payload

    cluster.handle_cluster_request(header, [])

    parent.assert_called_once_with(header, [], dst_addressing=None)
    reserve.assert_not_called()
    assert not cluster._query_pending
    assert not cluster._confirmed
