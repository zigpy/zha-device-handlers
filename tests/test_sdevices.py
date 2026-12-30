"""Tests for SDevices quirks."""

from unittest import mock

import pytest
from zigpy.profiles import zha as zha_profile
from zigpy.zcl import ClusterType, ReportingConfig, foundation
from zigpy.zcl.clusters.closures import WindowCovering, WindowCoveringMode
from zigpy.zcl.clusters.general import DeviceTemperature, MultistateInput, OnOff
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.hvac import Thermostat, UserInterface
from zigpy.zcl.clusters.smartenergy import Metering

from tests.common import ButtonEventRecorder
import zhaquirks
from zhaquirks.clusters import CustomCluster
from zhaquirks.sdevices import (
    SDevicesButtonCluster,
    SDevicesCluster,
    SDevicesDeviceTemperatureCluster,
    SDevicesNewButtonCluster,
    SDevicesOnOffCluster,
    SDevicesTwoButtonCluster,
)
from zhaquirks.sdevices.thermostat import SDevicesThermostatCluster

zhaquirks.setup()

PRESENT_VALUE = MultistateInput.AttributeDefs.present_value.id


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ("SBDV-00196", "SBDV-00197", "SBDV-00301"))
async def test_single_button_event_entity(model, zigpy_device_from_v2_quirk):
    """The working input fires standard events; only observed release is exposed."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        model,
        cluster_ids={1: {MultistateInput.cluster_id: ClusterType.Server}},
    )
    recorder = await ButtonEventRecorder.create(device)
    expected_types = ["single_press", "multi_press", "long_press_start"]
    if model == "SBDV-00197":
        expected_types.append("long_press_end")
    assert recorder.event_types() == {"button_1": expected_types}

    cluster = device.endpoints[1].multistate_input
    for value in (1, 2, 0, 0, 255):
        cluster.update_attribute(PRESENT_VALUE, value)
    expected_events = [
        ("button_1", "single_press"),
        ("button_1", "multi_press", {"press_count": 2}),
        ("button_1", "long_press_start"),
        ("button_1", "long_press_start"),
    ]
    if model == "SBDV-00197":
        expected_events.append(("button_1", "long_press_end"))
    assert recorder.pop() == expected_events


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ("SBDV-00199", "SBDV-00200", "SBDV-00302"))
async def test_two_channel_button_event_entities(model, zigpy_device_from_v2_quirk):
    """Each switch channel gets its own event; unobserved release stays out."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        model,
        cluster_ids={
            1: {MultistateInput.cluster_id: ClusterType.Server},
            2: {MultistateInput.cluster_id: ClusterType.Server},
        },
    )
    for endpoint_id in (1, 2):
        device.endpoints[endpoint_id].profile_id = zha_profile.PROFILE_ID
    recorder = await ButtonEventRecorder.create(device)
    assert recorder.event_types() == {
        "button_1": ["single_press", "multi_press", "long_press_start"],
        "button_2": ["single_press", "multi_press", "long_press_start"],
    }
    assert recorder.entities["button_1"].child_device.id == "1"
    assert recorder.entities["button_2"].child_device.id == "2"

    for endpoint_id in (1, 2):
        cluster = device.endpoints[endpoint_id].multistate_input
        assert isinstance(cluster, (SDevicesTwoButtonCluster, SDevicesNewButtonCluster))
        for value in (1, 2, 0, 255):
            cluster.update_attribute(PRESENT_VALUE, value)
    assert recorder.pop() == [
        ("button_1", "single_press"),
        ("button_1", "multi_press", {"press_count": 2}),
        ("button_1", "long_press_start"),
        ("button_2", "single_press"),
        ("button_2", "multi_press", {"press_count": 2}),
        ("button_2", "long_press_start"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ("SBDV-00199", "SBDV-00200", "SBDV-00302"))
async def test_cover_mode_has_no_button_event_entities(
    model, zigpy_device_from_v2_quirk
):
    """Cover signatures without MultistateInput do not expose inert buttons."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        model,
        cluster_ids={3: {WindowCovering.cluster_id: ClusterType.Server}},
    )
    recorder = await ButtonEventRecorder.create(device)
    assert recorder.event_types() == {}


def _make_thermostat(zigpy_device_from_v2_quirk) -> SDevicesThermostatCluster:
    """Create an SBDV-00205 with its standard Thermostat server cluster."""
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00205",
        cluster_ids={1: {Thermostat.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[1].thermostat
    assert isinstance(cluster, SDevicesThermostatCluster)
    return cluster


def test_thermostat_status_bitmaps_update_boolean_attributes(
    zigpy_device_from_v2_quirk,
):
    """Status bitmaps are split into the individual diagnostic flags."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)

    cluster._update_attribute(cluster.AttributeDefs.sensor_error.id, None)  # noqa: SLF001
    cluster._update_attribute(cluster.AttributeDefs.sensor_error.id, 0b101)
    cluster._update_attribute(cluster.AttributeDefs.event_status.id, 0b1010)
    cluster._update_attribute(0xFFFF, 1)  # noqa: SLF001

    assert cluster.get("sensor_error_remote_disconnected") is True
    assert cluster.get("sensor_error_local_disconnected") is False
    assert cluster.get("sensor_error_short_circuit") is True
    assert cluster.get("status_heat_inefficient") is False
    assert cluster.get("status_antifrost") is True
    assert cluster.get("status_open_window") is False
    assert cluster.get("status_invalid_time") is True


def test_thermostat_schedule_helpers_validate_and_format():
    """Schedule helper methods reject malformed data and format transitions."""
    with pytest.raises(TypeError, match="Schedule must be a string"):
        SDevicesThermostatCluster._parse_schedule(None)

    with pytest.raises(ValueError, match="Expected 2 schedule values"):
        SDevicesThermostatCluster._format_schedule([360], 1)

    assert SDevicesThermostatCluster._format_schedule([1080, 1750], 1) == "18:00/17.5"


@pytest.mark.asyncio
async def test_thermostat_mixed_schedule_read_and_write(
    zigpy_device_from_v2_quirk,
):
    """Regular attributes continue to use the base read/write implementation."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster.update_attribute(
        Thermostat.AttributeDefs.local_temperature.id,
        2000,
    )
    cluster.command = mock.AsyncMock()

    success, failure = await cluster.read_attributes(
        [Thermostat.AttributeDefs.local_temperature.name, "schedule_monday"],
        only_cache=True,
    )

    assert success["schedule_monday"] is None
    assert failure == {}
    assert cluster.command.await_count == 0

    regular_result = [
        foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)
    ]
    with mock.patch.object(
        CustomCluster,
        "write_attributes",
        new=mock.AsyncMock(return_value=[regular_result]),
    ):
        result = await cluster.write_attributes(
            {
                Thermostat.AttributeDefs.local_temperature.name: 2000,
                "schedule_monday": "06:00/20",
            }
        )

    assert len(result[0]) == 2


@pytest.mark.parametrize(
    "mode, values, count",
    (
        (Thermostat.SeqMode.Cool, [1080, 1750], 1),
        (Thermostat.SeqMode.Heat, [], 1),
    ),
)
def test_thermostat_ignores_unsupported_schedule_responses(
    zigpy_device_from_v2_quirk, mode, values, count
):
    """Unsupported modes and malformed responses do not update local schedules."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    hdr = mock.Mock(
        command_id=Thermostat.ClientCommandDefs.get_weekly_schedule_response.id
    )
    args = mock.Mock(
        day_of_week_for_sequence=Thermostat.SeqDayOfWeek.Monday,
        mode_for_sequence=mode,
        values=values,
        num_transitions_for_sequence=count,
    )

    cluster.handle_cluster_request(hdr, args)

    assert cluster.get("schedule_monday") is None


def test_thermostat_delegates_unknown_cluster_commands(
    zigpy_device_from_v2_quirk,
):
    """Unknown commands retain the standard cluster handling."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster.handle_cluster_request(mock.Mock(command_id=0xFF), object())


@pytest.mark.asyncio
async def test_thermostat_schedule_write_groups_identical_days(
    zigpy_device_from_v2_quirk,
):
    """Identical day schedules are sent as one standard ZCL schedule command."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster.command = mock.AsyncMock()
    schedule = "18:00/17.5 06:00/20"

    result = await cluster.write_attributes(
        {
            "schedule_monday": schedule,
            "schedule_tuesday": schedule,
        }
    )

    set_days = Thermostat.SeqDayOfWeek.Monday | Thermostat.SeqDayOfWeek.Tuesday
    assert cluster.command.await_args_list == [
        mock.call(
            Thermostat.ServerCommandDefs.set_weekly_schedule.id,
            2,
            set_days,
            Thermostat.SeqMode.Heat,
            [360, 2000, 1080, 1750],
            expect_reply=False,
        ),
        mock.call(
            Thermostat.ServerCommandDefs.get_weekly_schedule.id,
            Thermostat.SeqDayOfWeek.Monday,
            Thermostat.SeqMode.Heat,
            expect_reply=False,
        ),
        mock.call(
            Thermostat.ServerCommandDefs.get_weekly_schedule.id,
            Thermostat.SeqDayOfWeek.Tuesday,
            Thermostat.SeqMode.Heat,
            expect_reply=False,
        ),
    ]
    assert cluster.get("schedule_monday") == schedule
    assert cluster.get("schedule_tuesday") == schedule
    assert all(record.status == foundation.Status.SUCCESS for record in result[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schedule, error",
    (
        ("6:00/20", "HH:MM/temperature"),
        ("06:00/20.1", "HH:MM/temperature"),
        ("06:00/50.5", "between 0 and 50"),
        (" ".join(f"{hour:02d}:00/20" for hour in range(11)), "no more than 10"),
    ),
)
async def test_thermostat_schedule_write_validation(
    zigpy_device_from_v2_quirk, schedule, error
):
    """Invalid schedules fail locally and are never sent to the thermostat."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster.command = mock.AsyncMock()

    with pytest.raises(ValueError, match=error):
        await cluster.write_attributes({"schedule_monday": schedule})

    cluster.command.assert_not_awaited()


def test_thermostat_schedule_response_updates_all_returned_days(
    zigpy_device_from_v2_quirk,
):
    """A standard Get Weekly Schedule response populates local day strings."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    days = Thermostat.SeqDayOfWeek.Monday | Thermostat.SeqDayOfWeek.Tuesday
    hdr = mock.Mock(
        command_id=Thermostat.ClientCommandDefs.get_weekly_schedule_response.id
    )
    args = Thermostat.ClientCommandDefs.get_weekly_schedule_response.schema(
        num_transitions_for_sequence=2,
        day_of_week_for_sequence=days,
        mode_for_sequence=Thermostat.SeqMode.Heat,
        values=[1080, 1750, 360, 2000],
    )

    cluster.handle_cluster_request(hdr, args)

    expected = "06:00/20 18:00/17.5"
    assert cluster.get("schedule_monday") == expected
    assert cluster.get("schedule_tuesday") == expected
    assert cluster.get("schedule_sunday") is None


@pytest.mark.asyncio
async def test_thermostat_schedule_is_loaded_on_configuration(
    zigpy_device_from_v2_quirk,
):
    """Configuration binds reporting and requests each weekday separately."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster.bind = mock.AsyncMock()
    cluster.command = mock.AsyncMock()

    await cluster.apply_custom_configuration()

    cluster.bind.assert_awaited_once()
    assert cluster.command.await_args_list == [
        mock.call(
            Thermostat.ServerCommandDefs.get_weekly_schedule.id,
            day,
            Thermostat.SeqMode.Heat,
            expect_reply=False,
        )
        for day in (
            Thermostat.SeqDayOfWeek.Monday,
            Thermostat.SeqDayOfWeek.Tuesday,
            Thermostat.SeqDayOfWeek.Wednesday,
            Thermostat.SeqDayOfWeek.Thursday,
            Thermostat.SeqDayOfWeek.Friday,
            Thermostat.SeqDayOfWeek.Saturday,
            Thermostat.SeqDayOfWeek.Sunday,
        )
    ]


@pytest.mark.asyncio
async def test_thermostat_schedule_read_is_local_and_refreshes_device(
    zigpy_device_from_v2_quirk,
):
    """Manage Zigbee device reads the cache while requesting a fresh schedule."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster.update_attribute(
        cluster.AttributeDefs.schedule_monday.id,
        "06:00/20 18:00/17.5",
    )
    cluster.command = mock.AsyncMock()

    success, failure = await cluster.read_attributes(["schedule_monday"])

    assert success == {"schedule_monday": "06:00/20 18:00/17.5"}
    assert failure == {}
    cluster.command.assert_awaited_once_with(
        Thermostat.ServerCommandDefs.get_weekly_schedule.id,
        Thermostat.SeqDayOfWeek.Monday,
        Thermostat.SeqMode.Heat,
        expect_reply=False,
    )

    cluster.command.reset_mock()
    assert await cluster.read_attributes(["schedule_monday"], only_cache=True) == (
        {"schedule_monday": "06:00/20 18:00/17.5"},
        {},
    )
    cluster.command.assert_not_awaited()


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

    socket = zigpy_device_from_v2_quirk("SDevices", "SBDV-00202")
    socket_reporting_cluster = socket.endpoints[1].sdevices_cluster
    socket_reporting_cluster.bind = mock.AsyncMock()
    await socket_reporting_cluster.apply_custom_configuration()
    socket_reporting_cluster.bind.assert_awaited_once()

    device_temperature_cluster = socket.endpoints[1].device_temperature
    device_temperature_cluster.bind = mock.AsyncMock()
    await device_temperature_cluster.apply_custom_configuration()
    device_temperature_cluster.bind.assert_not_awaited()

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
async def test_clusters_retain_firmware_reporting_configuration(
    zigpy_device_from_v2_quirk,
):
    """SDevices clusters acknowledge reporting setup without sending a command."""
    socket = zigpy_device_from_v2_quirk("SDevices", "SBDV-00202")
    clusters_and_attributes = (
        (
            socket.endpoints[1].on_off,
            OnOff.AttributeDefs.on_off,
            SDevicesOnOffCluster,
        ),
        (
            socket.endpoints[1].device_temperature,
            DeviceTemperature.AttributeDefs.current_temperature,
            SDevicesDeviceTemperatureCluster,
        ),
        (
            socket.endpoints[1].sdevices_cluster,
            SDevicesCluster.AttributeDefs.rms_voltage_mv,
            SDevicesCluster,
        ),
    )

    for cluster, attribute, cluster_class in clusters_and_attributes:
        assert isinstance(cluster, cluster_class)
        cluster._configure_reporting = mock.AsyncMock()
        result = await cluster.configure_reporting_multiple(
            {
                attribute: ReportingConfig(
                    min_interval=1,
                    max_interval=2,
                    reportable_change=1,
                )
            }
        )
        assert result == {attribute: foundation.Status.SUCCESS}
        cluster._configure_reporting.assert_not_awaited()

    cover = zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00199",
        endpoint_ids=[3],
        cluster_ids={
            3: {WindowCovering.cluster_id: ClusterType.Server},
        },
    )
    cover_cluster = cover.endpoints[3].window_covering
    cover_cluster._configure_reporting = mock.AsyncMock()
    attribute = WindowCovering.AttributeDefs.current_position_lift_percentage
    result = await cover_cluster.configure_reporting_multiple(
        {
            attribute: ReportingConfig(
                min_interval=1,
                max_interval=2,
                reportable_change=1,
            )
        }
    )
    assert result == {attribute: foundation.Status.SUCCESS}
    cover_cluster._configure_reporting.assert_not_awaited()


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


def test_thermostat_rtc_status_flags(zigpy_device_from_v2_quirk):
    """The RTC warning bitmap updates two independent diagnostic sensors."""
    device = _make_complete_thermostat(zigpy_device_from_v2_quirk)
    cluster = device.endpoints[1].sdevices_cluster
    cluster.update_attribute(0x5001, 0x01)
    assert cluster.get("rtc_unavailable") is True
    assert cluster.get("rtc_data_not_valid") is False
    cluster.update_attribute(0x5001, 0x02)
    assert cluster.get("rtc_unavailable") is False
    assert cluster.get("rtc_data_not_valid") is True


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


def _make_complete_thermostat(zigpy_device_from_v2_quirk):
    """Create an SBDV-00205 with every cluster replaced by the quirk."""
    return zigpy_device_from_v2_quirk(
        "SDevices",
        "SBDV-00205",
        cluster_ids={
            1: {
                DeviceTemperature.cluster_id: ClusterType.Server,
                Thermostat.cluster_id: ClusterType.Server,
                UserInterface.cluster_id: ClusterType.Server,
                SDevicesCluster.cluster_id: ClusterType.Server,
                Diagnostic.cluster_id: ClusterType.Server,
            }
        },
    )


def test_thermostat_status_bitmaps_are_split(zigpy_device_from_v2_quirk):
    """Emergency, sensor-error and event-status bits update independently."""
    device = _make_complete_thermostat(zigpy_device_from_v2_quirk)
    proprietary = device.endpoints[1].sdevices_cluster
    thermostat = device.endpoints[1].thermostat

    emergency_flags = {
        "emergency_overcurrent": 0x04,
        "emergency_overheat": 0x08,
        "emergency_no_load": 0x10,
        "emergency_no_data": 0x20,
        "emergency_wrong_data": 0x40,
    }
    for attribute_name, bit in emergency_flags.items():
        proprietary.update_attribute(
            SDevicesCluster.AttributeDefs.emergency_shutoff_state.id, bit
        )
        assert proprietary.get(attribute_name) is True
        assert all(
            proprietary.get(other) is False
            for other in emergency_flags
            if other != attribute_name
        )

    for source, flags in (
        (
            SDevicesThermostatCluster.AttributeDefs.sensor_error.id,
            {
                "sensor_error_remote_disconnected": 0x01,
                "sensor_error_local_disconnected": 0x02,
                "sensor_error_short_circuit": 0x04,
            },
        ),
        (
            SDevicesThermostatCluster.AttributeDefs.event_status.id,
            {
                "status_heat_inefficient": 0x01,
                "status_antifrost": 0x02,
                "status_open_window": 0x04,
                "status_invalid_time": 0x08,
            },
        ),
    ):
        for attribute_name, bit in flags.items():
            thermostat.update_attribute(source, bit)
            assert thermostat.get(attribute_name) is True
            assert all(
                thermostat.get(other) is False
                for other in flags
                if other != attribute_name
            )


@pytest.mark.asyncio
async def test_thermostat_suppresses_configure_reporting(
    zigpy_device_from_v2_quirk,
):
    """ZHA reporting requests do not overwrite SDevices firmware defaults."""
    cluster = _make_thermostat(zigpy_device_from_v2_quirk)
    cluster._configure_reporting = mock.AsyncMock()
    attribute = Thermostat.AttributeDefs.local_temperature

    result = await cluster.configure_reporting_multiple(
        {
            attribute: ReportingConfig(
                min_interval=1,
                max_interval=2,
                reportable_change=1,
            )
        }
    )

    assert result == {attribute: foundation.Status.SUCCESS}
    cluster._configure_reporting.assert_not_awaited()


@pytest.mark.parametrize("endpoint_id", (1, 2, 4, 5))
def test_new_switch_generation_actions(endpoint_id, zigpy_device_from_v2_quirk):
    """New button endpoints emit every converter action with the right channel."""
    model = "SBDV-00301" if endpoint_id == 1 else "SBDV-00302"
    device = zigpy_device_from_v2_quirk(
        "SDevices",
        model,
        cluster_ids={endpoint_id: {MultistateInput.cluster_id: ClusterType.Server}},
    )
    cluster = device.endpoints[endpoint_id].multistate_input
    listener = mock.MagicMock()
    cluster.add_listener(listener)
    expected_endpoint = endpoint_id - 3 if endpoint_id in (4, 5) else endpoint_id
    for value, action in (
        (0, "hold"),
        (1, "single"),
        (2, "double"),
        (4, "both"),
        (5, "on"),
        (6, "off"),
        (255, "hold_release"),
    ):
        cluster.update_attribute(PRESENT_VALUE, value)
        expected_action = (
            "both" if action == "both" else f"{action}_switch_{expected_endpoint}"
        )
        listener.zha_send_event.assert_called_with(expected_action, {})

    listener.zha_send_event.reset_mock()
    cluster.update_attribute(PRESENT_VALUE, 3)
    listener.zha_send_event.assert_not_called()
