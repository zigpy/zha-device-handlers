"""Tests for SDevices quirks."""

from unittest import mock

import pytest
from zigpy.profiles import zha
from zigpy.zcl import ClusterType, ReportingConfig, foundation
from zigpy.zcl.clusters.closures import WindowCovering, WindowCoveringMode
from zigpy.zcl.clusters.general import DeviceTemperature, MultistateInput, OnOff
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.smartenergy import Metering

import zhaquirks
from zhaquirks.builder.metadata import NumberMetadata, SwitchMetadata, ZCLEnumMetadata
from zhaquirks.const import (
    BUTTON_1,
    BUTTON_2,
    COMMAND,
    DOUBLE_PRESS,
    LONG_PRESS,
    SHORT_PRESS,
)
from zhaquirks.sdevices import (
    SDevicesButtonCluster,
    SDevicesCluster,
    SDevicesTwoButtonCluster,
    SDevicesWindowCoveringCluster,
)
from zhaquirks.sdevices.socket import _socket
from zhaquirks.sdevices.switch import _single_button_switch, _two_button_switch

zhaquirks.setup()

PRESENT_VALUE = MultistateInput.AttributeDefs.present_value.id


@pytest.mark.parametrize("model", ("SBDV-00196", "SBDV-00197"))
def test_single_button_actions(zigpy_device_from_v2_quirk, model):
    """A single-button switch emits button_single/double/hold events."""
    device = zigpy_device_from_v2_quirk("SDevices", model)

    cluster = device.endpoints[1].multistate_input
    assert isinstance(cluster, SDevicesButtonCluster)

    listener = mock.MagicMock()
    cluster.add_listener(listener)

    # unknown present_value -> no event
    cluster.update_attribute(PRESENT_VALUE, 5)
    assert listener.zha_send_event.call_count == 0

    for value, action in (
        (1, "button_single"),
        (2, "button_double"),
        (0, "button_hold"),
    ):
        cluster.update_attribute(PRESENT_VALUE, value)
        listener.zha_send_event.assert_called_with(action, {})


@pytest.mark.parametrize("model", ("SBDV-00199", "SBDV-00200"))
@pytest.mark.parametrize("endpoint", (1, 2))
def test_two_button_actions(zigpy_device_from_v2_quirk, model, endpoint):
    """A two-button switch emits per-endpoint {single,double,hold}_switch_N events."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        model,
        cluster_ids={
            1: {
                OnOff.cluster_id: ClusterType.Server,
                MultistateInput.cluster_id: ClusterType.Server,
            },
            2: {
                OnOff.cluster_id: ClusterType.Server,
                MultistateInput.cluster_id: ClusterType.Server,
            },
        },
    )

    cluster = device.endpoints[endpoint].multistate_input
    assert isinstance(cluster, SDevicesTwoButtonCluster)

    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(PRESENT_VALUE, 5)
    assert listener.zha_send_event.call_count == 0

    for value, raw in ((1, "single"), (2, "double"), (0, "hold")):
        cluster.update_attribute(PRESENT_VALUE, value)
        listener.zha_send_event.assert_called_with(f"{raw}_switch_{endpoint}", {})


@pytest.mark.asyncio
async def test_button_clusters_bind(zigpy_device_from_v2_quirk):
    """Report sources bind without changing firmware reporting defaults."""
    single = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00196",
        cluster_ids={
            1: {
                MultistateInput.cluster_id: ClusterType.Server,
                Diagnostic.cluster_id: ClusterType.Server,
            }
        },
    )
    single_cluster = single.endpoints[1].multistate_input
    single_cluster.bind = mock.AsyncMock()
    await single_cluster.apply_custom_configuration()
    single_cluster.bind.assert_awaited_once()

    diagnostic_cluster = single.endpoints[1].diagnostic
    diagnostic_cluster.bind = mock.AsyncMock()
    await diagnostic_cluster.apply_custom_configuration()
    diagnostic_cluster.bind.assert_awaited_once()

    dual = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        cluster_ids={
            1: {MultistateInput.cluster_id: ClusterType.Server},
            2: {MultistateInput.cluster_id: ClusterType.Server},
        },
    )
    for endpoint_id in (1, 2):
        dual_cluster = dual.endpoints[endpoint_id].multistate_input
        dual_cluster.bind = mock.AsyncMock()
        await dual_cluster.apply_custom_configuration()
        dual_cluster.bind.assert_awaited_once()


@pytest.mark.asyncio
async def test_manufacturer_cluster_binding_matches_report_sources(
    zigpy_device_from_v2_quirk,
):
    """Bind 0xFCCF only where the reference device emits attribute reports."""
    no_neutral = zigpy_device_from_v2_quirk("SDevices", "SBDV-00196")
    no_neutral_cluster = no_neutral.endpoints[1].sdevices_cluster
    no_neutral_cluster.bind = mock.AsyncMock()
    await no_neutral_cluster.apply_custom_configuration()
    no_neutral_cluster.bind.assert_not_awaited()

    optional_neutral = zigpy_device_from_v2_quirk("SDevices", "SBDV-00197")
    optional_neutral_cluster = optional_neutral.endpoints[1].sdevices_cluster
    optional_neutral_cluster.bind = mock.AsyncMock()
    await optional_neutral_cluster.apply_custom_configuration()
    optional_neutral_cluster.bind.assert_awaited_once()

    dual = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        cluster_ids={
            1: {SDevicesCluster.cluster_id: ClusterType.Server},
            2: {SDevicesCluster.cluster_id: ClusterType.Server},
        },
    )
    for endpoint_id, should_bind in ((1, True), (2, False)):
        cluster = dual.endpoints[endpoint_id].sdevices_cluster
        cluster.bind = mock.AsyncMock()
        await cluster.apply_custom_configuration()
        if should_bind:
            cluster.bind.assert_awaited_once()
        else:
            cluster.bind.assert_not_awaited()

    cover = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        endpoint_ids=[3],
        cluster_ids={3: {SDevicesCluster.cluster_id: ClusterType.Server}},
    )
    cover_cluster = cover.endpoints[3].sdevices_cluster
    cover_cluster.bind = mock.AsyncMock()
    await cover_cluster.apply_custom_configuration()
    cover_cluster.bind.assert_awaited_once()


@pytest.mark.asyncio
async def test_cover_mode_bit_write_preserves_other_bits(
    zigpy_device_from_v2_quirk,
):
    """Writing one synthetic cover-mode switch preserves every unrelated bit."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        endpoint_ids=[3],
        cluster_ids={3: {WindowCovering.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[3].window_covering
    mode_attr = WindowCovering.AttributeDefs.window_covering_mode
    initial_mode = (
        WindowCoveringMode.Motor_direction_reversed
        | WindowCoveringMode.LEDs_display_feedback
    )
    cluster.update_attribute(mode_attr.id, initial_mode)

    cluster.write_attributes_raw = mock.AsyncMock(
        return_value=(
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
        )
    )
    await cluster.write_attributes({"cover_calibration_mode": True})

    ((written,),), _ = cluster.write_attributes_raw.call_args
    assert written.attrid == mode_attr.id
    assert written.value.value == (
        initial_mode | WindowCoveringMode.Run_in_calibration_mode
    )
    assert cluster.get("cover_calibration_mode") is True
    assert cluster.get("cover_led_feedback") is True


@pytest.mark.asyncio
async def test_cover_mode_bit_write_reads_uncached_mode(
    zigpy_device_from_v2_quirk,
):
    """An uncached Mode is read before clearing a bit and other writes pass through."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        endpoint_ids=[3],
        cluster_ids={3: {WindowCovering.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[3].window_covering
    mode_attr = WindowCovering.AttributeDefs.window_covering_mode
    initial_mode = (
        WindowCoveringMode.Run_in_calibration_mode
        | WindowCoveringMode.LEDs_display_feedback
    )
    cluster.read_attributes = mock.AsyncMock(
        return_value=({mode_attr.name: initial_mode}, {})
    )
    cluster.write_attributes_raw = mock.AsyncMock(
        return_value=(
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)],
        )
    )

    await cluster.write_attributes(
        {"cover_calibration_mode": False, "velocity_lift": 25}
    )

    cluster.read_attributes.assert_awaited_once()
    ((written),), _ = cluster.write_attributes_raw.call_args
    written_values = {record.attrid: record.value.value for record in written}
    assert written_values == {
        WindowCovering.AttributeDefs.velocity_lift.id: 25,
        mode_attr.id: WindowCoveringMode.LEDs_display_feedback,
    }
    assert cluster.get("cover_calibration_mode") is False
    assert cluster.get("cover_led_feedback") is True


@pytest.mark.asyncio
async def test_cover_mode_bit_write_fails_without_current_mode(
    zigpy_device_from_v2_quirk,
):
    """A synthetic bit cannot be safely written if Mode cannot be read."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        endpoint_ids=[3],
        cluster_ids={3: {WindowCovering.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[3].window_covering
    cluster.read_attributes = mock.AsyncMock(return_value=({}, {}))
    cluster.write_attributes_raw = mock.AsyncMock()

    with pytest.raises(
        ValueError, match="Unable to read WindowCovering.Mode before updating it"
    ):
        await cluster.write_attributes({"cover_calibration_mode": True})

    cluster.write_attributes_raw.assert_not_awaited()


@pytest.mark.parametrize(
    ("model", "endpoint_id", "value", "action"),
    (
        ("SBDV-00196", 1, 255, "button_hold_release"),
        ("SBDV-00199", 1, 255, "hold_release_switch_1"),
        ("SBDV-00199", 2, 4, "both"),
    ),
)
def test_existing_switch_extra_actions(
    model, endpoint_id, value, action, zigpy_device_from_v2_quirk
):
    """Existing switch models emit all button values from the converter."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        model,
        cluster_ids={endpoint_id: {MultistateInput.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[endpoint_id].multistate_input
    listener = mock.MagicMock()
    cluster.add_listener(listener)
    cluster.update_attribute(PRESENT_VALUE, value)
    listener.zha_send_event.assert_called_once_with(action, {})


def test_socket_emergency_flags_split_from_bitmap(zigpy_device_from_v2_quirk):
    """The emergency bitmap is split into per-flag attributes on attribute update."""
    device = zigpy_device_from_v2_quirk("SDevices", "SBDV-00202")
    cluster = device.endpoints[1].sdevices_cluster

    # one flag at a time -> only that flag's synthetic attribute flips
    for attr_name, bitmap in (
        ("emergency_overvoltage", 0x01),
        ("emergency_undervoltage", 0x02),
        ("emergency_overcurrent", 0x04),
        ("emergency_overheat", 0x08),
        ("emergency_no_data", 0x20),
        ("emergency_wrong_data", 0x40),
    ):
        cluster.update_attribute(0x3001, bitmap)
        assert cluster.get(attr_name) is True
        others = {
            "emergency_overvoltage",
            "emergency_undervoltage",
            "emergency_overcurrent",
            "emergency_overheat",
            "emergency_no_data",
            "emergency_wrong_data",
        } - {attr_name}
        assert all(cluster.get(other) is False for other in others)

    # all flags at once -> all set
    cluster.update_attribute(0x3001, 0x6F)
    assert all(
        cluster.get(n) is True
        for n in (
            "emergency_overvoltage",
            "emergency_undervoltage",
            "emergency_overcurrent",
            "emergency_overheat",
            "emergency_no_data",
            "emergency_wrong_data",
        )
    )


@pytest.mark.asyncio
async def test_optional_metering_keeps_firmware_reporting(
    zigpy_device_from_v2_quirk,
):
    """Energy setup binds and reads scaling without reprogramming reports."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00202",
        cluster_ids={1: {Metering.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].in_clusters[Metering.cluster_id]
    cluster.bind = mock.AsyncMock()
    cluster.read_attributes = mock.AsyncMock()
    cluster._configure_reporting = mock.AsyncMock()

    await cluster.apply_custom_configuration()
    cluster.bind.assert_awaited_once()
    cluster.read_attributes.assert_awaited_once_with(["multiplier", "divisor"])

    attribute = Metering.AttributeDefs.current_summ_delivered
    result = await cluster.configure_reporting_multiple(
        {
            attribute: ReportingConfig(
                min_interval=1, max_interval=2, reportable_change=1
            )
        }
    )
    assert result == {attribute: foundation.Status.SUCCESS}
    cluster._configure_reporting.assert_not_awaited()
