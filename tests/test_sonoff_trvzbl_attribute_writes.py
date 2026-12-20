"""Tests for Sonoff TRV-ZBL virtual and device-backed attribute writes."""

import asyncio
from dataclasses import replace
import time
from unittest import mock

import pytest
import zigpy.zcl
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.hvac import Thermostat

from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import (
    CustomSonoffCluster,
    SonoffScheduleDay,
    SonoffSystemMode,
    SonoffTemporaryMode,
    SonoffThermostat,
)

SONOFF = CustomSonoffCluster.AttributeDefs
THERMOSTAT = SonoffThermostat.AttributeDefs


class FakeValve:
    """Record device writes and optionally reject selected attributes."""

    def __init__(self):
        """Initialize an empty write log."""
        self.writes = []
        self.rejected = set()

    async def write(self, cluster, attributes, *args, **kwargs):
        """Record one write and return a ZCL success or failure response."""
        self.writes.append((cluster.cluster_id, dict(attributes), dict(kwargs)))
        status = (
            foundation.Status.FAILURE
            if self.rejected.intersection(attributes)
            else foundation.Status.SUCCESS
        )
        return [[foundation.WriteAttributesStatusRecord(status, 0)]]


def _writes(valve):
    """Return recorded writes without their cluster and keyword metadata."""
    return [(cluster_id, attributes) for cluster_id, attributes, _ in valve.writes]


def _linkage_value(valve):
    """Return the payload written to the remote-attribute linkage attribute."""
    assert len(valve.writes) == 1
    attributes = valve.writes[0][1]
    return attributes[SONOFF.remote_attribute_linkage.name]


@pytest.fixture
def valve():
    """Replace zigpy writes with a deterministic fake device response."""
    fake = FakeValve()
    with mock.patch.object(
        zigpy.zcl.Cluster,
        "write_attributes",
        autospec=True,
        side_effect=fake.write,
    ):
        yield fake


@pytest.fixture
async def clusters(zigpy_device_from_v2_quirk, valve):
    """Return the private and standard Thermostat clusters of a TRV-ZBL."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={
            1: {
                SonoffThermostat.cluster_id: ClusterType.Server,
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    endpoint = device.endpoints[1]
    private = endpoint.in_clusters[CustomSonoffCluster.cluster_id]
    thermostat = endpoint.in_clusters[SonoffThermostat.cluster_id]

    yield private, thermostat

    private.sonoff_trvzbl_cancel_tasks()


@pytest.mark.parametrize(
    ("mode", "duration", "message"),
    [
        (SonoffTemporaryMode.Boost, 61, "whole number of minutes"),
        (SonoffTemporaryMode.Boost, 180 * 60 + 60, "0-180 minutes"),
        (SonoffTemporaryMode.Timer, 1440 * 60 + 60, "0-1440 minutes"),
    ],
)
async def test_temporary_mode_duration_validation(
    clusters, valve, mode, duration, message
):
    """Reject non-minute durations and values above the mode-specific limits."""
    private, _ = clusters

    with pytest.raises(ValueError, match=message):
        await private.write_attributes(
            {
                SONOFF.temporary_mode.name: mode,
                SONOFF.temporary_mode_duration.name: duration,
            }
        )

    assert valve.writes == []


async def test_definition_keyed_temporary_mode_duration_is_validated(clusters, valve):
    """Validate definition-keyed device writes before contacting the valve."""
    private, _ = clusters
    with pytest.raises(ValueError, match="whole number of minutes"):
        await private.write_attributes(
            {
                SONOFF.temporary_mode: SonoffTemporaryMode.Timer,
                SONOFF.temporary_mode_duration: 61,
            }
        )
    assert valve.writes == []

    await private.write_attributes(
        {
            SONOFF.temporary_mode: SonoffTemporaryMode.Timer,
            SONOFF.temporary_mode_duration: 120,
        }
    )
    assert len(valve.writes) == 1
    assert valve.writes[0][1][SONOFF.temporary_mode_duration] == 120


async def test_definition_keyed_schedule_editor_write_is_local(clusters, valve):
    """Consume definition-keyed virtual attributes and update editor state."""
    private, _ = clusters
    await private.write_attributes({SONOFF.schedule_period_2_time: 360})
    assert private.get(SONOFF.schedule_period_2_time.id) == 360
    assert private._sonoff_trvzbl_editor_revision == 1
    assert private._sonoff_trvzbl_editor_dirty
    assert valve.writes == []


@pytest.mark.parametrize("manufacturer", [None, 0x1234])
@pytest.mark.parametrize("key_form", ["id", "equivalent"])
async def test_virtual_key_normalization_in_mixed_write(
    clusters, valve, manufacturer, key_form
):
    """Consume virtual IDs and equivalent definitions without forwarding them."""
    private, _ = clusters
    attr = SONOFF.schedule_period_2_time
    key = attr.id if key_form == "id" else replace(attr, id=SONOFF.child_lock.id)
    attributes = {key: 360, SONOFF.child_lock.name: True}

    await private.write_attributes(attributes, manufacturer=manufacturer)

    assert private.get(attr.id) == 360
    assert private._sonoff_trvzbl_editor_revision == 1
    assert private._sonoff_trvzbl_editor_dirty
    assert valve.writes == [
        (
            CustomSonoffCluster.cluster_id,
            {SONOFF.child_lock.name: True},
            {"manufacturer": manufacturer},
        )
    ]


async def test_numeric_physical_key_respects_manufacturer_before_local_updates(
    zigpy_device_from_v2_quirk,
):
    """Keep zigpy's numeric manufacturer filtering before mixed-write effects."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    private = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    tasks = tuple(private._sonoff_trvzbl_tasks)
    original = private.get(SONOFF.schedule_period_2_time.id)
    try:
        with pytest.raises(KeyError):
            await private.write_attributes(
                {
                    SONOFF.schedule_period_2_time.id: 360,
                    SONOFF.child_lock.id: True,
                },
                manufacturer=0x1234,
            )
        assert private.get(SONOFF.schedule_period_2_time.id) == original
        assert private._sonoff_trvzbl_editor_revision == 0
        assert not private._sonoff_trvzbl_editor_dirty
    finally:
        private.sonoff_trvzbl_cancel_tasks()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_equivalent_physical_definition_uses_zigpy_resolution(
    zigpy_device_from_v2_quirk,
):
    """Zigpy sends the canonical physical attribute, never the virtual key."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={1: {CustomSonoffCluster.cluster_id: ClusterType.Server}},
    )
    private = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    tasks = tuple(private._sonoff_trvzbl_tasks)
    virtual = replace(SONOFF.schedule_period_2_time, id=0x1001)
    physical = replace(SONOFF.child_lock, id=0x1002, manufacturer_code=0x1234)
    raw_write = mock.AsyncMock(
        return_value=[
            [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
        ]
    )
    try:
        with mock.patch.object(private, "write_attributes_raw", raw_write):
            await private.write_attributes(
                {virtual: 360, physical: True}, manufacturer=0x1234
            )

        raw_write.assert_awaited_once()
        assert [attr.attrid for attr in raw_write.await_args.args[0]] == [
            SONOFF.child_lock.id
        ]
        assert raw_write.await_args.kwargs["manufacturer_code"] is None
        assert private.get(SONOFF.schedule_period_2_time.id) == 360
    finally:
        private.sonoff_trvzbl_cancel_tasks()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_numeric_none_mode_with_manufacturer_remains_local(clusters, valve):
    """Keep the local-only None mode working with an explicit manufacturer."""
    private, _ = clusters

    await private.write_attributes(
        {SONOFF.temporary_mode.id: SonoffTemporaryMode.None_}, manufacturer=0x1234
    )

    assert private.get(SONOFF.temporary_mode.id) == SonoffTemporaryMode.None_
    assert valve.writes == []


async def test_unknown_key_fails_before_mixed_write_side_effects(clusters, valve):
    """Resolve the whole write before updating local state or contacting the valve."""
    private, _ = clusters
    original = private.get(SONOFF.schedule_period_2_time.id)

    with pytest.raises(KeyError):
        await private.write_attributes(
            {SONOFF.schedule_period_2_time.name: 360, "unknown_attribute": True}
        )

    assert private.get(SONOFF.schedule_period_2_time.id) == original
    assert private._sonoff_trvzbl_editor_revision == 0
    assert not private._sonoff_trvzbl_editor_dirty
    assert valve.writes == []


async def test_equivalent_editor_definitions_validate_before_mixed_write(
    clusters, valve
):
    """Reject invalid staged editor values before cache or device writes."""
    private, _ = clusters
    private._update_attribute(SONOFF.schedule_period_2_time.id, 360)
    private._update_attribute(SONOFF.schedule_period_3_time.id, 720)
    period_2 = replace(SONOFF.schedule_period_2_time, id=0x1001)
    period_3 = replace(SONOFF.schedule_period_3_time, id=0x1002)
    events = []
    unsubscribe = private.on_event(
        zigpy.zcl.AttributeUpdatedEvent.event_type, events.append
    )
    try:
        with pytest.raises(ValueError, match="must be at least"):
            await private.write_attributes(
                {period_2: 480, period_3: 300, SONOFF.child_lock.name: True}
            )
    finally:
        unsubscribe()

    assert private.get(SONOFF.schedule_period_2_time.id) == 360
    assert private.get(SONOFF.schedule_period_3_time.id) == 720
    assert private._sonoff_trvzbl_editor_revision == 0
    assert not private._sonoff_trvzbl_editor_dirty
    assert events == []
    assert valve.writes == []


@pytest.mark.parametrize("manufacturer", [None, 0x1234])
async def test_equivalent_temporary_mode_definitions_validate_and_forward(
    clusters, valve, manufacturer
):
    """Resolve equivalent definitions for validation and preserve forwarding keys."""
    private, _ = clusters
    mode = replace(SONOFF.temporary_mode, id=0x1001)
    duration = replace(SONOFF.temporary_mode_duration, id=0x1002)
    attributes = {mode: SonoffTemporaryMode.Timer, duration: 61}

    with pytest.raises(ValueError, match="whole number of minutes"):
        await private.write_attributes(attributes, manufacturer=manufacturer)
    assert valve.writes == []

    attributes[duration] = 120
    await private.write_attributes(attributes, manufacturer=manufacturer)
    assert valve.writes == [
        (CustomSonoffCluster.cluster_id, attributes, {"manufacturer": manufacturer})
    ]


@pytest.mark.parametrize("other_form", ["name", "id", "canonical", "equivalent"])
@pytest.mark.parametrize("manufacturer", [None, 0x1234])
async def test_equivalent_definition_duplicate_rejected_before_side_effects(
    clusters, valve, other_form, manufacturer
):
    """Reject aliases that zigpy resolves to the same virtual attribute."""
    private, _ = clusters
    attr = SONOFF.schedule_period_2_time
    equivalent = replace(attr, id=0x1001)
    other = {
        "name": attr.name,
        "id": attr.id,
        "canonical": attr,
        "equivalent": replace(attr, id=0x1002),
    }[other_form]

    with pytest.raises(ValueError, match="same attribute twice"):
        await private.write_attributes(
            {
                SONOFF.schedule_editor_group.name: 1,
                equivalent: 360,
                other: 720,
                SONOFF.child_lock.name: True,
            },
            manufacturer=manufacturer,
        )

    assert private._sonoff_trvzbl_editor_revision == 0
    assert not private._sonoff_trvzbl_editor_dirty
    assert valve.writes == []


async def test_equivalent_linkage_definition_is_consumed_locally(clusters, valve):
    """Encode an equivalent panel target instead of forwarding its virtual key."""
    private, _ = clusters
    target = replace(SONOFF.panel_linkage_target_temperature, id=0x1001)

    await private.write_attributes({target: 2200})

    assert trvzbl._sonoff_trvzbl_decode_panel_linkage(_linkage_value(valve)) == (
        True,
        2200,
    )
    assert private.get(SONOFF.panel_linkage_target_temperature.id) == 2200


@pytest.mark.parametrize(
    "attr",
    [
        SONOFF.weekly_schedule_sunday,
        SONOFF.weekly_schedule_monday,
        SONOFF.weekly_schedule_tuesday,
        SONOFF.weekly_schedule_wednesday,
        SONOFF.weekly_schedule_thursday,
        SONOFF.weekly_schedule_friday,
        SONOFF.weekly_schedule_saturday,
        SONOFF.weekly_schedule_status,
        SONOFF.schedule_editor_apply_status,
        SONOFF.temporary_mode_editor_apply_status,
    ],
)
@pytest.mark.parametrize("key_form", ["name", "id", "definition", "equivalent"])
async def test_read_only_virtual_attributes_are_not_forwarded(
    clusters, valve, attr, key_form
):
    """Reject writes to read-only local attributes before any mixed-write effects."""
    private, _ = clusters
    key = {
        "name": attr.name,
        "id": attr.id,
        "definition": attr,
        "equivalent": replace(attr, id=0x1001),
    }[key_form]

    with pytest.raises(ValueError, match="read-only local attribute"):
        await private.write_attributes(
            {
                SONOFF.schedule_editor_group.name: 1,
                key: "unexpected",
                SONOFF.child_lock.name: True,
            },
            manufacturer=0x1234,
        )

    assert private._sonoff_trvzbl_editor_revision == 0
    assert not private._sonoff_trvzbl_editor_dirty
    assert valve.writes == []


async def test_equivalent_raw_linkage_definition_is_forwarded_and_mirrored(
    clusters, valve
):
    """Preserve a real caller key while mirroring its decoded linkage state."""
    private, _ = clusters
    attr = replace(SONOFF.remote_attribute_linkage, id=0x1001)
    payload = trvzbl.Uint8ArrayPayload(bytes.fromhex("01 01 00 01 03 01 d0 07"))

    await private.write_attributes({attr: payload}, manufacturer=0x1234)

    assert valve.writes == [
        (CustomSonoffCluster.cluster_id, {attr: payload}, {"manufacturer": 0x1234})
    ]
    assert private.get(SONOFF.external_temperature_sensor.id) is True
    assert private.get(SONOFF.external_temperature_input.id) == 2000


async def test_equivalent_setpoint_definition_obeys_boost_guard(
    clusters, valve, monkeypatch
):
    """Block an equivalent setpoint key before any mixed thermostat write."""
    _, thermostat = clusters
    attr = replace(THERMOSTAT.occupied_heating_setpoint, id=0x1001)
    boost = mock.AsyncMock(return_value=True)
    monkeypatch.setattr(thermostat, "_is_boost_mode_active", boost)

    with pytest.raises(
        ValueError, match="cannot be changed while Boost mode is active"
    ):
        await thermostat.write_attributes(
            {attr: 2100, Thermostat.AttributeDefs.system_mode: SonoffSystemMode.Auto}
        )

    boost.assert_awaited_once()
    assert valve.writes == []


@pytest.mark.parametrize(
    "status", [foundation.Status.SUCCESS, foundation.Status.FAILURE]
)
async def test_equivalent_thermostat_definitions_trigger_successful_refreshes(
    clusters, valve, monkeypatch, status
):
    """Handle equivalent setpoints and inherited mode definitions consistently."""
    private, thermostat = clusters
    setpoint = replace(THERMOSTAT.occupied_heating_setpoint, id=0x1001)
    system_mode = Thermostat.AttributeDefs.system_mode
    attributes = {setpoint: 2100, system_mode: SonoffSystemMode.Auto}
    monkeypatch.setattr(
        thermostat, "_is_boost_mode_active", mock.AsyncMock(return_value=False)
    )
    setpoint_refresh = mock.Mock()
    mode_refresh = mock.Mock()
    monkeypatch.setattr(private, "sonoff_trvzbl_on_setpoint_written", setpoint_refresh)
    monkeypatch.setattr(
        private, "_sonoff_trvzbl_schedule_device_work_mode_read", mode_refresh
    )
    if status != foundation.Status.SUCCESS:
        valve.rejected.add(setpoint)

    await thermostat.write_attributes(attributes, manufacturer=0x1234)

    assert valve.writes == [
        (SonoffThermostat.cluster_id, attributes, {"manufacturer": 0x1234})
    ]
    assert setpoint_refresh.call_count == (status == foundation.Status.SUCCESS)
    assert mode_refresh.call_count == (status == foundation.Status.SUCCESS)
    if status == foundation.Status.SUCCESS:
        mode_refresh.assert_called_once_with(delay=5, priority=True)


async def test_thermostat_duplicate_aliases_fail_before_boost_read(
    clusters, valve, monkeypatch
):
    """Reject aliases before the Boost check can perform a device read."""
    _, thermostat = clusters
    attr = THERMOSTAT.occupied_heating_setpoint
    boost = mock.AsyncMock()
    monkeypatch.setattr(thermostat, "_is_boost_mode_active", boost)

    with pytest.raises(ValueError, match="same attribute twice"):
        await thermostat.write_attributes(
            {replace(attr, id=0x1001): 2100, attr.name: 2200}
        )

    boost.assert_not_awaited()
    assert valve.writes == []


async def test_thermostat_manufacturer_mismatch_fails_before_boost_read(
    clusters, valve, monkeypatch
):
    """Reject an invalid numeric manufacturer lookup before any Boost read."""
    _, thermostat = clusters
    boost = mock.AsyncMock()
    monkeypatch.setattr(thermostat, "_is_boost_mode_active", boost)

    with pytest.raises(KeyError):
        await thermostat.write_attributes(
            {THERMOSTAT.occupied_heating_setpoint.id: 2100}, manufacturer=0x1234
        )

    boost.assert_not_awaited()
    assert valve.writes == []


@pytest.mark.parametrize(
    "aliases",
    [
        ("name", "id"),
        ("name", "definition"),
        ("id", "definition"),
    ],
)
@pytest.mark.parametrize("manufacturer", [None, 0x1234])
async def test_duplicate_write_aliases_are_rejected_before_side_effects(
    clusters, valve, aliases, manufacturer
):
    """Reject duplicate virtual and device-backed attribute keys atomically."""
    private, _ = clusters
    attr = SONOFF.schedule_period_2_time
    keys = {"name": attr.name, "id": attr.id, "definition": attr}
    with pytest.raises(ValueError, match="same attribute twice"):
        await private.write_attributes(
            {keys[aliases[0]]: 360, keys[aliases[1]]: 720, SONOFF.child_lock: True},
            manufacturer=manufacturer,
        )
    assert valve.writes == []
    assert private._sonoff_trvzbl_editor_revision == 0
    assert not private._sonoff_trvzbl_editor_dirty


@pytest.mark.parametrize(
    ("mode", "duration"),
    [
        (SonoffTemporaryMode.Boost, 180 * 60),
        (SonoffTemporaryMode.Timer, 1440 * 60),
    ],
)
async def test_temporary_mode_duration_accepts_limits(clusters, valve, mode, duration):
    """Allow the maximum duration for Boost and Timer modes."""
    private, _ = clusters

    await private.write_attributes(
        {
            SONOFF.temporary_mode.name: mode,
            SONOFF.temporary_mode_duration.name: duration,
        }
    )

    assert _writes(valve) == [
        (
            CustomSonoffCluster.cluster_id,
            {
                SONOFF.temporary_mode.name: mode,
                SONOFF.temporary_mode_duration.name: duration,
            },
        )
    ]


async def test_schedule_group_selection_activates_device_group(clusters, valve):
    """Selecting an editor group activates it on the device."""
    private, _ = clusters
    private._update_attribute(SONOFF.weekly_schedule_active_num.id, 2)
    load_schedule = mock.Mock()
    with mock.patch.object(
        trvzbl, "_sonoff_trvzbl_load_cached_schedule", load_schedule
    ):
        await private.write_attributes(
            {SONOFF.schedule_editor_group.name: 1}, manufacturer=0x1234
        )

    assert valve.writes == [
        (
            CustomSonoffCluster.cluster_id,
            {SONOFF.weekly_schedule_active_num.name: 1},
            {"manufacturer": 0x1234},
        )
    ]
    assert private.get(SONOFF.weekly_schedule_active_num.id) == 1
    assert private.get(SONOFF.schedule_editor_group.id) == 1
    assert private._sonoff_trvzbl_editor_revision == 1
    load_schedule.assert_called_once_with(private)


async def test_schedule_group_selection_rejection_preserves_state(clusters, valve):
    """A rejected activation must not change the editor or its confirmation."""
    private, _ = clusters
    private._update_attribute(SONOFF.weekly_schedule_active_num.id, 0)
    private._update_attribute(SONOFF.schedule_editor_group.id, 0)
    private._sonoff_trvzbl_confirmed_fetch_key = (0, 0x02)
    private._sonoff_trvzbl_editor_dirty = True
    valve.rejected.add(SONOFF.weekly_schedule_active_num.name)

    result = await private.write_attributes({SONOFF.schedule_editor_group.name: 1})

    assert result[0][0].status == foundation.Status.FAILURE
    assert private.get(SONOFF.weekly_schedule_active_num.id) == 0
    assert private.get(SONOFF.schedule_editor_group.id) == 0
    assert private._sonoff_trvzbl_confirmed_fetch_key == (0, 0x02)
    assert private._sonoff_trvzbl_editor_dirty
    assert private._sonoff_trvzbl_editor_revision == 0


async def test_schedule_group_selection_rejects_unknown_group(clusters, valve):
    """Reject group values outside the three supported schedule groups."""
    private, _ = clusters

    with pytest.raises(ValueError, match="schedule_group must be 0, 1 or 2"):
        await private.write_attributes({SONOFF.schedule_editor_group.name: 3})

    assert valve.writes == []


async def test_active_schedule_group_write_preserves_editor(clusters, valve):
    """Changing the active group is a separate device write."""
    private, _ = clusters
    private._update_attribute(SONOFF.schedule_editor_group.id, 0)
    private._sonoff_trvzbl_editor_dirty = True
    await private.write_attributes(
        {SONOFF.weekly_schedule_active_num.name: 1}, manufacturer=0x1234
    )

    assert valve.writes == [
        (
            CustomSonoffCluster.cluster_id,
            {SONOFF.weekly_schedule_active_num.name: 1},
            {"manufacturer": 0x1234},
        )
    ]
    assert private.get(SONOFF.schedule_editor_group.id) == 0
    assert private._sonoff_trvzbl_editor_dirty
    assert private._sonoff_trvzbl_editor_revision == 0

    private._update_attribute(SONOFF.weekly_schedule_active_num.id, 2)
    assert private.get(SONOFF.schedule_editor_group.id) == 0
    assert private._sonoff_trvzbl_editor_dirty


async def test_active_schedule_group_rejection_preserves_editor(clusters, valve):
    """Do not change the editor after a rejected active-group write."""
    private, _ = clusters
    private._update_attribute(SONOFF.schedule_editor_group.id, 0)
    valve.rejected.add(SONOFF.weekly_schedule_active_num.name)
    load_schedule = mock.Mock()

    with mock.patch.object(
        trvzbl, "_sonoff_trvzbl_load_cached_schedule", load_schedule
    ):
        result = await private.write_attributes(
            {SONOFF.weekly_schedule_active_num.name: 1}
        )

    assert result[0][0].status == foundation.Status.FAILURE
    assert private.get(SONOFF.schedule_editor_group.id) == 0
    assert private.get(SONOFF.weekly_schedule_active_num.id) is None
    assert private._sonoff_trvzbl_editor_revision == 0
    load_schedule.assert_not_called()


@pytest.mark.parametrize(
    ("write_target", "enabled", "cached_target", "expected"),
    [
        (2200, None, None, (True, 2200)),
        (None, True, 2150, (True, 2150)),
        (None, True, None, (True, None)),
        (None, False, None, (False, None)),
    ],
)
async def test_panel_linkage_attribute_writes(
    clusters, valve, write_target, enabled, cached_target, expected
):
    """Encode panel target and enable changes into the device linkage TLV."""
    private, _ = clusters
    if cached_target is not None:
        private._update_attribute(
            trvzbl.SONOFF_TRVZBL_PANEL_LINKAGE_TARGET_TEMPERATURE_ATTR,
            cached_target,
        )

    attributes = {}
    if write_target is not None:
        attributes[SONOFF.panel_linkage_target_temperature.name] = write_target
    if enabled is not None:
        attributes[SONOFF.panel_linkage_enabled.name] = enabled

    await private.write_attributes(attributes)

    payload = _linkage_value(valve)
    assert trvzbl._sonoff_trvzbl_decode_panel_linkage(payload) == expected
    assert private.get(SONOFF.remote_attribute_linkage.id) == payload
    assert private.get(SONOFF.panel_linkage_enabled.id) is expected[0]
    if expected[1] is not None:
        assert private.get(SONOFF.panel_linkage_target_temperature.id) == expected[1]


@pytest.mark.parametrize(
    ("linkage_attribute", "invalid_value", "error"),
    [
        (
            SONOFF.panel_linkage_target_temperature,
            499,
            "linked target temperature must be 5-30 C",
        ),
        (
            SONOFF.external_temperature_input,
            10001,
            "remote temperature must be between -30 and 100 C",
        ),
    ],
)
async def test_invalid_linkage_input_prevents_schedule_group_write(
    clusters, valve, linkage_attribute, invalid_value, error
):
    """Reject invalid linkage data before activating the requested schedule group."""
    private, _ = clusters

    attributes = {
        SONOFF.schedule_editor_group.name: 1,
        linkage_attribute.name: invalid_value,
    }

    if linkage_attribute == SONOFF.external_temperature_input:
        attributes[SONOFF.external_temperature_sensor.name] = True

    with pytest.raises(ValueError, match=error):
        await private.write_attributes(attributes)

    assert valve.writes == []
    assert private.get(SONOFF.weekly_schedule_active_num.id) is None


async def test_quirk_managed_write_reports_later_failure(clusters, valve):
    """Report a panel-linkage failure after a successful schedule-group write."""
    private, _ = clusters
    valve.rejected.add(SONOFF.remote_attribute_linkage.name)

    result = await private.write_attributes(
        {
            SONOFF.schedule_editor_group.name: 1,
            SONOFF.panel_linkage_enabled.name: True,
            SONOFF.child_lock.name: True,
        }
    )

    assert [record.status for records in result for record in records] == [
        foundation.Status.FAILURE,
        foundation.Status.SUCCESS,
        foundation.Status.SUCCESS,
    ]
    assert not trvzbl._sonoff_trvzbl_write_succeeded(result)


async def test_panel_linkage_rejection_does_not_update_cache(clusters, valve):
    """Keep the old linkage cache when the device rejects a panel-linkage write."""
    private, _ = clusters
    valve.rejected.add(SONOFF.remote_attribute_linkage.name)

    result = await private.write_attributes(
        {SONOFF.panel_linkage_target_temperature.name: 2200}
    )

    assert result[0][0].status == foundation.Status.FAILURE
    assert private.get(SONOFF.remote_attribute_linkage.id) is None
    assert private.get(SONOFF.panel_linkage_enabled.id) is None


@pytest.mark.parametrize("rejected", [False, True])
async def test_panel_disable_takes_precedence_over_target(clusters, valve, rejected):
    """Do not enable or change the cached target when disabling in the same write."""
    private, _ = clusters
    old_payload = trvzbl._sonoff_trvzbl_encode_panel_linkage(1, 2150)
    private._update_attribute(SONOFF.remote_attribute_linkage.id, old_payload)
    if rejected:
        valve.rejected.add(SONOFF.remote_attribute_linkage.name)

    result = await private.write_attributes(
        {
            SONOFF.panel_linkage_enabled.name: False,
            SONOFF.panel_linkage_target_temperature.name: 2200,
        }
    )

    payload = _linkage_value(valve)
    assert trvzbl._sonoff_trvzbl_decode_panel_linkage(payload) == (False, None)
    assert private.get(SONOFF.panel_linkage_target_temperature.id) == 2150
    assert private.get(SONOFF.panel_linkage_enabled.id) is rejected
    assert private.get(SONOFF.remote_attribute_linkage.id) == (
        old_payload if rejected else payload
    )
    assert trvzbl._sonoff_trvzbl_write_succeeded(result) is not rejected


@pytest.mark.parametrize(
    ("enabled", "temperature", "cached_temperature", "sample_age", "expected"),
    [
        (True, 2300, None, None, (True, 2300)),
        (True, None, None, None, (True, None)),
        (False, 2300, None, None, (False, None)),
        (True, None, 2150, 0, (True, 2150)),
        (True, None, 2150, 121, (True, None)),
    ],
)
async def test_external_temperature_sensor_toggle(
    clusters, valve, enabled, temperature, cached_temperature, sample_age, expected
):
    """Enable, disable, or re-enable external temperature with available samples."""
    private, _ = clusters
    if cached_temperature is not None:
        private._update_attribute(
            trvzbl.SONOFF_TRVZBL_EXTERNAL_TEMPERATURE_INPUT_ATTR,
            cached_temperature,
        )
        private._sonoff_trvzbl_remote_sample_time = time.monotonic() - sample_age

    attributes = {SONOFF.external_temperature_sensor.name: enabled}
    if temperature is not None:
        attributes[SONOFF.external_temperature_input.name] = temperature

    await private.write_attributes(attributes)

    payload = _linkage_value(valve)
    assert trvzbl._sonoff_trvzbl_decode_remote_temperature(payload) == expected
    assert private.get(SONOFF.external_temperature_sensor.id) is expected[0]
    if expected[1] is not None:
        assert private.get(SONOFF.external_temperature_input.id) == expected[1]


async def test_external_temperature_input_is_cached_when_sensor_is_disabled(
    clusters, valve
):
    """Cache a sample locally without sending it while the remote sensor is disabled."""
    private, _ = clusters

    await private.write_attributes({SONOFF.external_temperature_input.name: 2175})

    assert valve.writes == []
    assert private.get(SONOFF.external_temperature_input.id) == 2175
    assert private._sonoff_trvzbl_remote_sample_time is not None


async def test_external_temperature_input_is_sent_when_sensor_is_enabled(
    clusters, valve
):
    """Send a new sample immediately when the remote sensor is enabled."""
    private, _ = clusters
    private._update_attribute(SONOFF.external_temperature_sensor.id, True)

    await private.write_attributes({SONOFF.external_temperature_input.name: 2175})

    payload = _linkage_value(valve)
    assert trvzbl._sonoff_trvzbl_decode_remote_temperature(payload) == (True, 2175)


async def test_external_temperature_rejection_does_not_update_linkage_cache(
    clusters, valve
):
    """Do not mirror a remote-temperature state that the device rejected."""
    private, _ = clusters
    valve.rejected.add(SONOFF.remote_attribute_linkage.name)

    result = await private.write_attributes(
        {
            SONOFF.external_temperature_sensor.name: True,
            SONOFF.external_temperature_input.name: 2150,
        }
    )

    assert result[0][0].status == foundation.Status.FAILURE
    assert private.get(SONOFF.remote_attribute_linkage.id) is None
    assert private.get(SONOFF.external_temperature_sensor.id) is None


async def test_local_temperature_calibration_is_written_directly_to_thermostat(
    clusters, valve
):
    """Write calibration directly through the standard Thermostat cluster."""
    _, thermostat = clusters

    await thermostat.write_attributes(
        {THERMOSTAT.local_temperature_calibration.name: 15},
        manufacturer=0x1234,
    )

    assert _writes(valve) == [
        (
            SonoffThermostat.cluster_id,
            {THERMOSTAT.local_temperature_calibration.name: 15},
        )
    ]
    assert valve.writes[0][2] == {"manufacturer": 0x1234}


async def test_local_temperature_calibration_rejection_is_reported(clusters, valve):
    """Report a rejected calibration write through the standard cluster."""
    _, thermostat = clusters
    valve.rejected.add(THERMOSTAT.local_temperature_calibration.name)

    result = await thermostat.write_attributes(
        {THERMOSTAT.local_temperature_calibration.name: 15}
    )

    assert result[0][0].status == foundation.Status.FAILURE
    assert _writes(valve) == [
        (
            SonoffThermostat.cluster_id,
            {THERMOSTAT.local_temperature_calibration.name: 15},
        )
    ]


@pytest.mark.parametrize("invalid_day", ["not-a-day", 0x80])
async def test_schedule_editor_invalid_day_uses_today(clusters, valve, invalid_day):
    """Normalize malformed or unknown schedule day values to today's day bit."""
    private, _ = clusters
    private._update_attribute(
        SONOFF.schedule_editor_day.id, int(SonoffScheduleDay.Monday)
    )
    expected_day = int(SonoffScheduleDay.Friday)
    load_schedule = mock.Mock()

    with (
        mock.patch.object(
            trvzbl, "_sonoff_trvzbl_today_schedule_day", return_value=expected_day
        ),
        mock.patch.object(trvzbl, "_sonoff_trvzbl_load_cached_schedule", load_schedule),
    ):
        await private.write_attributes({SONOFF.schedule_editor_day.name: invalid_day})

    assert private.get(SONOFF.schedule_editor_day.id) == expected_day
    assert private._sonoff_trvzbl_editor_revision == 1
    load_schedule.assert_called_once_with(private)
    assert valve.writes == []


async def test_schedule_editor_period_time_updates_revision_and_dirty_state(
    clusters, valve
):
    """Accept a valid time slot and mark the local schedule editor dirty."""
    private, _ = clusters
    period_time = SONOFF.schedule_period_2_time

    await private.write_attributes({period_time.name: 360})

    assert private.get(period_time.id) == 360
    assert private._sonoff_trvzbl_editor_revision == 1
    assert private._sonoff_trvzbl_editor_dirty is True
    assert valve.writes == []


async def test_schedule_editor_invalid_period_time_restores_old_value(clusters, valve):
    """Roll back an invalid time slot without changing the editor revision."""
    private, _ = clusters
    period_time = SONOFF.schedule_period_2_time
    original = private.get(period_time.id)

    with pytest.raises(ValueError, match="must be at least"):
        await private.write_attributes({period_time.name: 0})

    assert private.get(period_time.id) == original
    assert private._sonoff_trvzbl_editor_revision == 0
    assert private._sonoff_trvzbl_editor_dirty is False
    assert valve.writes == []


async def test_schedule_editor_validates_final_multi_slot_state(clusters, valve):
    """Accept an ordered final schedule even if an intermediate state is invalid."""
    private, _ = clusters
    private._update_attribute(SONOFF.schedule_period_2_time.id, 360)
    private._update_attribute(SONOFF.schedule_period_3_time.id, 720)

    await private.write_attributes(
        {
            SONOFF.schedule_period_2_time.name: 720,
            SONOFF.schedule_period_3_time.name: 1080,
        }
    )

    assert private.get(SONOFF.schedule_period_2_time.id) == 720
    assert private.get(SONOFF.schedule_period_3_time.id) == 1080
    assert private._sonoff_trvzbl_editor_revision == 2
    assert private._sonoff_trvzbl_editor_dirty
    assert valve.writes == []


async def test_invalid_multi_slot_write_has_no_updates_or_radio_writes(clusters, valve):
    """Reject the entire batch before changing cache, events, or device attributes."""
    private, _ = clusters
    private._update_attribute(SONOFF.schedule_period_2_time.id, 360)
    private._update_attribute(SONOFF.schedule_period_3_time.id, 720)
    private._sonoff_trvzbl_editor_revision = 11
    private._sonoff_trvzbl_editor_dirty = True
    events = []
    unsubscribe = private.on_event(
        zigpy.zcl.AttributeUpdatedEvent.event_type, events.append
    )
    try:
        with pytest.raises(ValueError, match="must be at least"):
            await private.write_attributes(
                {
                    SONOFF.schedule_period_2_time.name: 480,
                    SONOFF.schedule_period_3_time.name: 300,
                    SONOFF.panel_linkage_enabled.name: True,
                    SONOFF.child_lock.name: True,
                }
            )
    finally:
        unsubscribe()

    assert private.get(SONOFF.schedule_period_2_time.id) == 360
    assert private.get(SONOFF.schedule_period_3_time.id) == 720
    assert private._sonoff_trvzbl_editor_revision == 11
    assert private._sonoff_trvzbl_editor_dirty
    assert events == []
    assert valve.writes == []


async def test_schedule_day_change_stages_edits_on_new_day_cache(clusters, valve):
    """Load the selected day's schedule before applying and validating slot edits."""
    private, _ = clusters
    monday = int(SonoffScheduleDay.Monday)
    tuesday = int(SonoffScheduleDay.Tuesday)
    private._update_attribute(SONOFF.schedule_editor_day.id, monday)
    private._update_attribute(SONOFF.schedule_period_2_time.id, 120)
    schedule = trvzbl._sonoff_trvzbl_make_schedule(
        0, tuesday, [(0, 2000), (360, 2100), (720, 2200)], "read"
    )
    trvzbl._sonoff_trvzbl_cache_schedule(private, schedule)

    await private.write_attributes(
        {
            SONOFF.schedule_editor_day.name: tuesday,
            SONOFF.schedule_period_2_time.name: 720,
            SONOFF.schedule_period_3_time.name: 1080,
        }
    )

    assert private.get(SONOFF.schedule_editor_day.id) == tuesday
    assert private.get(SONOFF.schedule_period_2_time.id) == 720
    assert private.get(SONOFF.schedule_period_3_time.id) == 1080
    assert private.get(SONOFF.schedule_period_3_temperature.id) == 2200
    assert private._sonoff_trvzbl_editor_loaded_key == (0, tuesday)
    assert private._sonoff_trvzbl_editor_revision == 3
    assert private._sonoff_trvzbl_editor_dirty
    assert valve.writes == []


async def test_invalid_day_and_slot_batch_leaves_editor_unchanged(clusters, valve):
    """Do not publish a day change or load its schedule when staged edits are invalid."""
    private, _ = clusters
    monday = int(SonoffScheduleDay.Monday)
    tuesday = int(SonoffScheduleDay.Tuesday)
    private._update_attribute(SONOFF.schedule_editor_day.id, monday)
    private._update_attribute(SONOFF.schedule_period_2_time.id, 120)
    trvzbl._sonoff_trvzbl_cache_schedule(
        private,
        trvzbl._sonoff_trvzbl_make_schedule(
            0, tuesday, [(0, 2000), (360, 2100), (720, 2200)], "read"
        ),
    )
    events = []
    unsubscribe = private.on_event(
        zigpy.zcl.AttributeUpdatedEvent.event_type, events.append
    )
    try:
        with pytest.raises(ValueError, match="must be at least"):
            await private.write_attributes(
                {
                    SONOFF.schedule_editor_day.name: tuesday,
                    SONOFF.schedule_period_2_time.name: 720,
                }
            )
    finally:
        unsubscribe()

    assert private.get(SONOFF.schedule_editor_day.id) == monday
    assert private.get(SONOFF.schedule_period_2_time.id) == 120
    assert private._sonoff_trvzbl_editor_revision == 0
    assert not private._sonoff_trvzbl_editor_dirty
    assert events == []
    assert valve.writes == []


@pytest.mark.parametrize("key_form", ["id", "name", "definition"])
async def test_local_read_preserves_requested_key(clusters, key_form):
    """Return local values under the caller's exact attribute key."""
    private, _ = clusters
    attr = SONOFF.schedule_editor_period_count
    key = {"id": attr.id, "name": attr.name, "definition": attr}[key_form]

    success, failure = await private.read_attributes([key])

    assert success == {key: 1}
    assert not failure


async def test_local_read_preserves_equivalent_definition_key(clusters):
    """Keep the caller's exact equivalent definition in local read results."""
    private, _ = clusters
    key = replace(SONOFF.schedule_editor_period_count, id=0x1001)

    success, failure = await private.read_attributes([key], manufacturer=0x1234)

    assert success == {key: 1}
    assert not failure


async def test_mixed_local_and_device_reads_preserve_keys(clusters):
    """Merge local and device-backed results without changing caller keys."""
    private, _ = clusters
    local = SONOFF.schedule_editor_period_count.id
    remote = SONOFF.child_lock
    failed = SONOFF.open_window.name
    with mock.patch.object(
        zigpy.zcl.Cluster,
        "read_attributes",
        autospec=True,
        return_value=({remote: True}, {failed: foundation.Status.FAILURE}),
    ) as read:
        success, failure = await private.read_attributes([local, remote, failed])

    assert success == {local: 1, remote: True}
    assert failure == {failed: foundation.Status.FAILURE}
    assert read.await_args.args[1] == [remote, failed]


async def test_local_read_respects_manufacturer_lookup(clusters):
    """Delegate a numeric ID that does not match the requested manufacturer."""
    private, _ = clusters
    attr_id = SONOFF.schedule_editor_period_count.id
    with mock.patch.object(
        zigpy.zcl.Cluster,
        "read_attributes",
        autospec=True,
        return_value=({}, {attr_id: foundation.Status.FAILURE}),
    ) as read:
        success, failure = await private.read_attributes([attr_id], manufacturer=0x1234)

    assert success == {}
    assert failure == {attr_id: foundation.Status.FAILURE}
    assert read.await_args.kwargs["manufacturer"] == 0x1234


@pytest.mark.parametrize(
    "attr", [SONOFF.schedule_editor_period_count, SONOFF.child_lock]
)
async def test_read_rejects_duplicate_attribute_forms(clusters, attr):
    """Match zigpy's duplicate detection for local and device-backed attributes."""
    private, _ = clusters
    with pytest.raises(ValueError, match="Cannot read the same attribute twice"):
        await private.read_attributes([attr.name, attr.id])


async def test_schedule_editor_period_count_and_temperature_are_local(clusters, valve):
    """Cache editor-only values and mark the schedule dirty without radio writes."""
    private, _ = clusters

    await private.write_attributes(
        {
            SONOFF.schedule_editor_period_count.name: 2,
            SONOFF.schedule_period_1_temperature.name: 2200,
        }
    )

    assert private.get(SONOFF.schedule_editor_period_count.id) == 2
    assert private.get(SONOFF.schedule_period_1_temperature.id) == 2200
    assert private._sonoff_trvzbl_editor_revision == 2
    assert private._sonoff_trvzbl_editor_dirty is True
    assert valve.writes == []


async def test_none_temporary_mode_is_only_updated_locally(clusters, valve):
    """Consume the unsupported 0xFF mode locally instead of writing it to firmware."""
    private, _ = clusters

    await private.write_attributes(
        {SONOFF.temporary_mode.name: SonoffTemporaryMode.None_}
    )

    assert valve.writes == []
    assert private.get(SONOFF.temporary_mode.id) == SonoffTemporaryMode.None_


async def test_raw_remote_linkage_write_is_forwarded_and_mirrored(clusters, valve):
    """Forward a raw linkage frame and update its decoded virtual attributes."""
    private, _ = clusters
    payload = trvzbl.Uint8ArrayPayload(bytes.fromhex("01 01 00 01 03 01 d0 07"))

    await private.write_attributes({SONOFF.remote_attribute_linkage.name: payload})

    assert _writes(valve) == [
        (
            CustomSonoffCluster.cluster_id,
            {SONOFF.remote_attribute_linkage.name: payload},
        )
    ]
    assert private.get(SONOFF.remote_attribute_linkage.id) == payload
    assert private.get(SONOFF.external_temperature_sensor.id) is True
    assert private.get(SONOFF.external_temperature_input.id) == 2000


async def test_raw_remote_linkage_rejection_does_not_update_cache(clusters, valve):
    """Do not mirror a raw linkage frame when its write is rejected."""
    private, _ = clusters
    valve.rejected.add(SONOFF.remote_attribute_linkage.name)
    payload = trvzbl.Uint8ArrayPayload(bytes.fromhex("01 01 00 01 03 01 d0 07"))

    result = await private.write_attributes(
        {SONOFF.remote_attribute_linkage.name: payload}
    )

    assert result[0][0].status == foundation.Status.FAILURE
    assert private.get(SONOFF.remote_attribute_linkage.id) is None
    assert private.get(SONOFF.external_temperature_sensor.id) is None


async def test_generic_device_attribute_write_is_forwarded(clusters, valve):
    """Forward unrelated device-backed attributes unchanged to the private cluster."""
    private, _ = clusters

    await private.write_attributes({SONOFF.child_lock.name: True}, manufacturer=0x1234)

    assert _writes(valve) == [
        (CustomSonoffCluster.cluster_id, {SONOFF.child_lock.name: True})
    ]
    assert valve.writes[0][2] == {"manufacturer": 0x1234}
