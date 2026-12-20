"""Tests for the Sonoff TRV-ZBL schedule editor and its local cache."""

import logging
from unittest import mock

import pytest

from zhaquirks.sonoff import trvzbl


class FakeEditorCluster:
    """Minimal cluster cache for testing schedule editor helpers."""

    def __init__(self):
        """Initialize editor defaults and synchronization state."""
        self._attr_cache = dict(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS)
        self._attr_cache[trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR] = 0x02
        self._sonoff_trvzbl_editor_revision = 0
        self._sonoff_trvzbl_editor_dirty = False
        self._sonoff_trvzbl_editor_loaded_key = None
        self._sonoff_trvzbl_fetch_deadline = 0.0
        self._sonoff_trvzbl_fetch_editor_revision = None
        self.updated = []

    def _update_attribute(self, attrid, value):
        """Mirror an attribute update into the local cache."""
        self._attr_cache[attrid] = value
        self.updated.append((attrid, value))

    def get(self, attrid):
        """Return one cached attribute."""
        return self._attr_cache.get(attrid)


@pytest.fixture
def cluster():
    """Return an isolated in-memory schedule editor cluster."""
    return FakeEditorCluster()


def _time_attr(index):
    return trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[index]


def _temperature_attr(index):
    return trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TEMP_ATTRS[index]


def _schedule(transitions, *, active_num=0, day=0x02, text="00:00/20"):
    """Build the decoded schedule shape consumed by editor helpers."""
    return {
        "active_num": active_num,
        "day_of_week": day,
        "editor_transitions": transitions,
        "schedule": text,
    }


def test_get_attr_uses_today_for_missing_or_invalid_day(cluster):
    """Normalize missing and invalid day values to the host's current day."""
    attrid = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR

    with mock.patch.object(
        trvzbl, "_sonoff_trvzbl_today_schedule_day", return_value=0x20
    ):
        cluster._attr_cache.pop(attrid)
        assert trvzbl._sonoff_trvzbl_get_attr(cluster, attrid) == 0x20

        cluster._attr_cache[attrid] = "not-a-day"
        assert trvzbl._sonoff_trvzbl_get_attr(cluster, attrid) == 0x20
        assert cluster.get(attrid) == 0x20

        cluster._attr_cache[attrid] = 0x80
        assert trvzbl._sonoff_trvzbl_get_attr(cluster, attrid) == 0x20
        assert cluster.get(attrid) == 0x20


def test_get_attr_preserves_valid_day(cluster):
    """Keep a valid schedule day bit unchanged."""
    attrid = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR
    cluster._attr_cache[attrid] = 0x08

    assert trvzbl._sonoff_trvzbl_get_attr(cluster, attrid) == 0x08
    assert cluster.updated == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({1: trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME}, "slot 1 must be 00:00"),
        ({1: 30}, "slot 1 must be 00:00"),
        ({1: 1440}, "slot 1 must be below 24:00 or NULL"),
        ({2: 1440}, "slot 2 must be below 24:00 or NULL"),
        ({2: 0}, "slot 2 must be at least 00:30 or NULL"),
    ],
)
def test_validate_schedule_times_rejects_invalid_order_or_bounds(
    cluster, changes, message
):
    """Reject invalid first slots, out-of-day times and non-increasing entries."""
    for index, value in changes.items():
        cluster._attr_cache[_time_attr(index)] = value

    with pytest.raises(ValueError, match=message):
        trvzbl._sonoff_trvzbl_validate_schedule_times(cluster)


def test_validate_schedule_times_accepts_null_slots_and_increasing_times(cluster):
    """Allow unused slots while validating populated times in ascending order."""
    cluster._attr_cache[_time_attr(2)] = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    cluster._attr_cache[_time_attr(3)] = 360
    cluster._attr_cache[_time_attr(4)] = 720

    trvzbl._sonoff_trvzbl_validate_schedule_times(cluster)


def test_build_editor_payload_serializes_populated_slots(cluster):
    """Build a compact payload and omit unused editor slots."""
    cluster._attr_cache[trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_GROUP_ATTR] = 2
    cluster._attr_cache[trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_DAY_ATTR] = 0x20
    cluster._attr_cache[_time_attr(2)] = 360
    cluster._attr_cache[_temperature_attr(2)] = 2150
    cluster._attr_cache[_time_attr(3)] = 1080
    cluster._attr_cache[_temperature_attr(3)] = 1900

    payload, active_num, day, transitions = trvzbl._sonoff_trvzbl_build_editor_payload(
        cluster
    )

    assert payload == bytes.fromhex(
        "01 01 02 03 20 01 00 00 f4 01 68 01 66 08 38 04 6c 07"
    )
    assert (active_num, day) == (2, 0x20)
    assert transitions == [(0, 500), (360, 2150), (1080, 1900)]


def test_build_editor_payload_skips_null_slots(cluster):
    """Keep later populated slots when an intermediate slot is unused."""
    cluster._attr_cache[_time_attr(2)] = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    cluster._attr_cache[_time_attr(3)] = 420
    cluster._attr_cache[_temperature_attr(3)] = 2050

    payload, active_num, day, transitions = trvzbl._sonoff_trvzbl_build_editor_payload(
        cluster
    )

    assert payload[3] == 2
    assert transitions == [(0, 500), (420, 2050)]
    assert (active_num, day) == (0, 0x02)


@pytest.mark.parametrize(
    ("attrid", "value", "message"),
    [
        (
            trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_TIME_ATTRS[1],
            trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME,
            "slot 1 must be 00:00",
        ),
        (_time_attr(2), 1440, "schedule_period_2_time must be below 1440"),
        (_time_attr(2), 0, "strictly increasing"),
        (_temperature_attr(1), 499, "temperature must be 5.0-30.0 C"),
        (_temperature_attr(1), 3001, "temperature must be 5.0-30.0 C"),
    ],
)
def test_build_editor_payload_rejects_invalid_fields(cluster, attrid, value, message):
    """Reject invalid period times and temperatures before serialization."""
    cluster._attr_cache[attrid] = value

    with pytest.raises(ValueError, match=message):
        trvzbl._sonoff_trvzbl_build_editor_payload(cluster)


def test_update_editor_from_schedule_returns_false_for_empty_transitions(cluster):
    """Do not load a schedule without any transition data."""
    assert (
        trvzbl._sonoff_trvzbl_update_editor_from_schedule(cluster, _schedule([]))
        is False
    )


def test_update_editor_from_schedule_ignores_other_group_or_day(cluster):
    """Do not load a response for a different group or operating day."""
    assert (
        trvzbl._sonoff_trvzbl_update_editor_from_schedule(
            cluster, _schedule([(0, 2000)], active_num=1)
        )
        is False
    )
    assert (
        trvzbl._sonoff_trvzbl_update_editor_from_schedule(
            cluster, _schedule([(0, 2000)], day=0x04)
        )
        is False
    )


def test_update_editor_from_schedule_keeps_unsaved_edits_outside_fetch_window(
    cluster,
):
    """Preserve dirty local changes when there is no active fetch window."""
    cluster._sonoff_trvzbl_editor_dirty = True
    original = cluster.get(_temperature_attr(1))

    with mock.patch.object(trvzbl.time, "monotonic", return_value=100.0):
        applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(
            cluster, _schedule([(0, 2000)])
        )

    assert applied is False
    assert cluster.get(_temperature_attr(1)) == original
    assert cluster._sonoff_trvzbl_editor_dirty is True


def test_update_editor_from_schedule_rejects_response_after_newer_fetch_edit(cluster):
    """Reject a fetch response if the editor revision changed during the fetch."""
    cluster._sonoff_trvzbl_fetch_deadline = 200.0
    cluster._sonoff_trvzbl_fetch_editor_revision = 3
    cluster._sonoff_trvzbl_editor_revision = 4

    with mock.patch.object(trvzbl.time, "monotonic", return_value=100.0):
        applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(
            cluster, _schedule([(0, 2000)])
        )

    assert applied is False


def test_update_editor_from_schedule_rejects_non_grid_time_and_resets_slots(
    cluster, caplog
):
    """Reject device times that cannot be represented by the 30-minute editor."""
    cluster._sonoff_trvzbl_editor_loaded_key = (0, 0x02)
    cluster._attr_cache[_time_attr(2)] = 360
    cluster._attr_cache[_temperature_attr(2)] = 2200

    with caplog.at_level(logging.WARNING):
        applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(
            cluster, _schedule([(0, 2000), (45, 2100)])
        )

    assert applied is False
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster.get(_time_attr(2)) == trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    assert cluster.get(_temperature_attr(2)) == 500
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "unsupported times (not 30 min steps)"
    )
    assert "outside the 30-minute editor grid" in caplog.text


def test_update_editor_from_schedule_stops_at_repeated_transition_time(cluster):
    """Stop editor population at the first repeated time used as device padding."""
    applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(
        cluster, _schedule([(0, 2000), (360, 2100), (360, 2200), (720, 2300)])
    )

    assert applied is True
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR) == 2
    assert cluster.get(_time_attr(1)) == 0
    assert cluster.get(_temperature_attr(1)) == 2000
    assert cluster.get(_time_attr(2)) == 360
    assert cluster.get(_temperature_attr(2)) == 2100
    assert cluster.get(_time_attr(3)) == trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    assert cluster._sonoff_trvzbl_editor_loaded_key == (0, 0x02)
    assert cluster._sonoff_trvzbl_editor_dirty is False
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch loaded"
    )


def test_update_editor_from_schedule_force_loads_dirty_editor(cluster):
    """Allow a forced cache load to replace dirty values and mark the cache state."""
    cluster._sonoff_trvzbl_editor_dirty = True
    cluster._sonoff_trvzbl_fetch_deadline = 200.0
    cluster._sonoff_trvzbl_fetch_editor_revision = 1
    cluster._sonoff_trvzbl_editor_revision = 2

    applied = trvzbl._sonoff_trvzbl_update_editor_from_schedule(
        cluster, _schedule([(0, 1850), (480, 2100)]), force=True
    )

    assert applied is True
    assert cluster.get(_temperature_attr(1)) == 1850
    assert cluster.get(_temperature_attr(2)) == 2100
    assert cluster._sonoff_trvzbl_editor_dirty is False
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "loaded from cache"
    )


def test_schedule_cache_is_initialized_and_stores_each_day(cluster):
    """Create the cache lazily and split a multi-day response into day entries."""
    assert trvzbl._sonoff_trvzbl_schedule_cache(cluster) == {}
    schedule = _schedule([(0, 2000)], day=0x06)

    trvzbl._sonoff_trvzbl_cache_schedule(cluster, schedule)
    cache = trvzbl._sonoff_trvzbl_schedule_cache(cluster)

    assert set(cache) == {(0, 0x02), (0, 0x04)}
    assert cache[(0, 0x02)]["day_name"] == "Monday"
    assert cache[(0, 0x04)]["day_name"] == "Tuesday"
    assert cache[(0, 0x02)]["editor_transitions"] == [(0, 2000)]
    assert cache[(0, 0x04)]["editor_transitions"] == [(0, 2000)]
    assert cache[(0, 0x02)] is not cache[(0, 0x04)]


def test_reset_editor_slots_restores_all_period_defaults(cluster):
    """Clear all cached time and temperature slots to the documented defaults."""
    for attrid in trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_SLOT_ATTRS:
        cluster._attr_cache[attrid] = 123

    trvzbl._sonoff_trvzbl_reset_editor_slots(cluster)

    for attrid in trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_SLOT_ATTRS:
        expected = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_DEFAULTS[attrid]
        assert cluster.get(attrid) == expected


def test_invalidate_group_removes_only_that_groups_cached_schedules(cluster):
    """Forget every day for one group without disturbing other groups."""
    cache = trvzbl._sonoff_trvzbl_schedule_cache(cluster)
    cache.update({(0, 0x02): {}, (0, 0x04): {}, (1, 0x02): {}})
    cluster._sonoff_trvzbl_editor_loaded_key = (0, 0x02)

    trvzbl._sonoff_trvzbl_invalidate_group(cluster, 0)

    assert cache == {(1, 0x02): {}}
    assert cluster._sonoff_trvzbl_editor_loaded_key is None


def test_load_cached_schedule_resets_editor_when_cache_is_missing(cluster):
    """Reset stale editor slots and status when the selected schedule is unknown."""
    cluster._attr_cache[_time_attr(2)] = 360
    cluster._attr_cache[_temperature_attr(2)] = 2200
    cluster._sonoff_trvzbl_editor_loaded_key = (1, 0x04)
    cluster._sonoff_trvzbl_editor_dirty = True

    trvzbl._sonoff_trvzbl_load_cached_schedule(cluster)

    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_editor_dirty is False
    assert cluster.get(_time_attr(2)) == trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    assert cluster.get(_temperature_attr(2)) == 500
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "not fetched"
    )


def test_load_cached_schedule_populates_editor_from_group_day_cache(cluster):
    """Restore the selected group/day values from the schedule cache."""
    schedule = _schedule([(0, 1900), (600, 2150)])
    trvzbl._sonoff_trvzbl_cache_schedule(cluster, schedule)

    trvzbl._sonoff_trvzbl_load_cached_schedule(cluster)

    assert cluster._sonoff_trvzbl_editor_loaded_key == (0, 0x02)
    assert cluster._sonoff_trvzbl_editor_dirty is False
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_PERIOD_COUNT_ATTR) == 2
    assert cluster.get(_temperature_attr(1)) == 1900
    assert cluster.get(_time_attr(2)) == 600
    assert cluster.get(_temperature_attr(2)) == 2150
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "loaded from cache"
    )


def test_load_cached_schedule_rejects_unsupported_times(cluster):
    """Cached schedules outside the editor's time grid cannot be loaded."""
    schedule = _schedule([(0, 1900), (45, 2150)])
    trvzbl._sonoff_trvzbl_cache_schedule(cluster, schedule)

    trvzbl._sonoff_trvzbl_load_cached_schedule(cluster)

    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster.get(_temperature_attr(1)) == 500
    assert cluster.get(_time_attr(2)) == trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_NULL_TIME
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "unsupported times (not 30 min steps)"
    )
