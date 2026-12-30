"""Tests for Sonoff TRV-ZBL Boost, timer and temporary mode exit."""

from unittest import mock

import pytest
import zigpy.zcl
from zigpy.zcl import ClusterType, foundation

from zhaquirks.sonoff.trvzbl import (
    CustomSonoffCluster,
    SonoffSystemMode,
    SonoffTemporaryMode,
    SonoffTemporaryModeEditor,
    SonoffThermostat,
)

SONOFF = CustomSonoffCluster.AttributeDefs
THERMOSTAT = SonoffThermostat.AttributeDefs


class FakeValve:
    """Stand in for the radio: record writes and answer reads."""

    def __init__(self):
        """Start outside any temporary mode and accept every write."""
        self.writes = []
        self.rejected = set()
        self.values = {SONOFF.temporary_mode.name: SonoffTemporaryMode.None_}

    async def read(self, cluster, attributes, *args, **kwargs):
        """Return the values the valve knows about."""
        success = {a: self.values[a] for a in attributes if a in self.values}
        failure = {
            a: foundation.Status.FAILURE for a in attributes if a not in self.values
        }
        return success, failure

    async def write(self, cluster, attributes, *args, **kwargs):
        """Record a write and accept or reject it."""
        self.writes.append(dict(attributes))
        if self.rejected.intersection(attributes):
            record = foundation.WriteAttributesStatusRecord(
                foundation.Status.FAILURE, 0
            )
        else:
            record = foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)
        return [[record]]


@pytest.fixture
def valve():
    """Replace the zigpy reads and writes underneath the quirk."""
    fake = FakeValve()
    with (
        mock.patch.object(
            zigpy.zcl.Cluster,
            "read_attributes",
            autospec=True,
            side_effect=fake.read,
        ),
        mock.patch.object(
            zigpy.zcl.Cluster,
            "write_attributes",
            autospec=True,
            side_effect=fake.write,
        ),
    ):
        yield fake


@pytest.fixture
async def clusters(zigpy_device_from_v2_quirk, valve):
    """Return the private and thermostat clusters of a quirked device."""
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
    private = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    thermostat = device.endpoints[1].in_clusters[SonoffThermostat.cluster_id]
    thermostat.update_attribute(THERMOSTAT.occupied_heating_setpoint.id, 2100)
    thermostat.update_attribute(THERMOSTAT.system_mode.id, SonoffSystemMode.Auto)

    yield private, thermostat

    private.sonoff_trvzbl_cancel_tasks()


async def _select(private, mode, duration=3600, temperature=2250):
    """Set the local editor the way Home Assistant does."""
    await private.write_attributes(
        {
            SONOFF.temporary_mode_editor_mode.name: mode,
            SONOFF.temporary_mode_editor_duration.name: duration,
            SONOFF.temporary_mode_editor_target_temperature.name: temperature,
        }
    )


def _status(private):
    return private.get(SONOFF.temporary_mode_editor_apply_status.name)


@pytest.mark.parametrize(
    ("requested", "first", "final"),
    [
        (1800, 1860, 1800),
        (10800, 10740, 10800),
        (14400, 10740, 10800),
    ],
)
async def test_boost_apply(clusters, valve, requested, first, final):
    """Write a different duration first, then the capped requested one."""
    private, _ = clusters
    await _select(private, SonoffTemporaryModeEditor.Boost, requested)
    assert valve.writes == []

    await private.temporary_mode_apply()

    assert valve.writes == [
        {
            SONOFF.temporary_mode_duration.name: first,
            SONOFF.temporary_mode.name: SonoffTemporaryMode.Boost,
        },
        {SONOFF.temporary_mode_duration.name: final},
    ]
    assert private.get(SONOFF.temporary_mode_duration.name) == final
    assert private.get(SONOFF.temporary_mode_editor_duration.name) == final
    assert _status(private) == "apply sent"


async def test_boost_apply_with_zero_duration(clusters, valve):
    """Send a zero duration in a single write."""
    private, _ = clusters
    await _select(private, SonoffTemporaryModeEditor.Boost, 0)

    await private.temporary_mode_apply()

    assert valve.writes == [
        {
            SONOFF.temporary_mode_duration.name: 0,
            SONOFF.temporary_mode.name: SonoffTemporaryMode.Boost,
        }
    ]


async def test_timer_apply(clusters, valve):
    """Write the temperature and duration before enabling the timer."""
    private, _ = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer)

    await private.temporary_mode_apply()

    assert valve.writes == [
        {SONOFF.timer_mode_target_temperature.name: 2250},
        {SONOFF.temporary_mode_duration.name: 3600},
        {SONOFF.temporary_mode.name: SonoffTemporaryMode.Timer},
    ]
    assert _status(private) == "apply sent"


@pytest.mark.parametrize(
    ("duration", "temperature"),
    [(86460, 2000), (90, 2000), (3600, 499), (3600, 3001)],
)
async def test_timer_apply_rejects_invalid_values(
    clusters, valve, duration, temperature
):
    """Send nothing when the editor holds an invalid value."""
    private, _ = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer, duration, temperature)

    with pytest.raises(ValueError):
        await private.temporary_mode_apply()

    assert valve.writes == []
    assert _status(private) == "apply failed"


async def test_apply_stops_when_the_valve_rejects_a_write(clusters, valve):
    """Do not enable the timer after a rejected duration."""
    private, _ = clusters
    valve.rejected.add(SONOFF.temporary_mode_duration.name)
    await _select(private, SonoffTemporaryModeEditor.Timer)

    with pytest.raises(ValueError, match="rejected"):
        await private.temporary_mode_apply()

    assert valve.writes == [
        {SONOFF.timer_mode_target_temperature.name: 2250},
        {SONOFF.temporary_mode_duration.name: 3600},
    ]
    assert _status(private) == "apply failed"


async def test_exit_restores_the_previous_state(clusters, valve):
    """Restore the setpoint and system mode captured before the timer."""
    private, thermostat = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer)
    await private.temporary_mode_apply()
    thermostat.update_attribute(THERMOSTAT.occupied_heating_setpoint.id, 2250)
    valve.writes.clear()

    await _select(private, SonoffTemporaryModeEditor.None_)
    await private.temporary_mode_apply()

    assert valve.writes == [
        {THERMOSTAT.occupied_heating_setpoint.name: 2100},
        {THERMOSTAT.system_mode.name: SonoffSystemMode.Auto},
    ]
    assert private.get(SONOFF.temporary_mode.name) == SonoffTemporaryMode.None_
    assert private.get(SONOFF.temporary_mode_duration.name) == 0
    assert _status(private) == "exit sent"


async def test_changing_mode_keeps_the_original_state(clusters, valve):
    """Do not capture the temporary setpoint as the state to restore."""
    private, thermostat = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer)
    await private.temporary_mode_apply()

    valve.values[SONOFF.temporary_mode.name] = SonoffTemporaryMode.Timer
    thermostat.update_attribute(THERMOSTAT.occupied_heating_setpoint.id, 2250)
    await _select(private, SonoffTemporaryModeEditor.Boost)
    await private.temporary_mode_apply()
    valve.writes.clear()

    await private.temporary_mode_exit()

    assert valve.writes[0] == {THERMOSTAT.occupied_heating_setpoint.name: 2100}


async def test_exit_reports_a_rejected_setpoint(clusters, valve):
    """Report a failed exit when the setpoint is rejected."""
    private, _ = clusters
    valve.rejected.add(THERMOSTAT.occupied_heating_setpoint.name)

    with pytest.raises(ValueError, match="rejected"):
        await private.temporary_mode_exit()

    assert _status(private) == "exit failed"


@pytest.mark.parametrize("entry", ["button", "editor"])
@pytest.mark.parametrize("failure", ["rejected", "exception"])
async def test_exit_retries_a_failed_system_mode_restore(
    clusters, valve, entry, failure
):
    """Report partial failure and retain the captured state for a retry."""
    private, thermostat = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer)
    await private.temporary_mode_apply()
    await _select(private, SonoffTemporaryModeEditor.None_)
    assert private._sonoff_trvzbl_temporary_mode_editor_dirty

    exit_action = (
        private.temporary_mode_exit
        if entry == "button"
        else private.temporary_mode_apply
    )
    if failure == "rejected":
        valve.rejected.add(THERMOSTAT.system_mode.name)
    with (
        mock.patch.object(
            thermostat,
            "write_attributes",
            wraps=thermostat.write_attributes,
            side_effect=RuntimeError("transport failed")
            if failure == "exception"
            else None,
        ),
        mock.patch.object(
            private,
            "_sonoff_trvzbl_schedule_temporary_mode_read",
            wraps=private._sonoff_trvzbl_schedule_temporary_mode_read,
        ) as refresh_mode,
        mock.patch.object(
            private,
            "_sonoff_trvzbl_schedule_device_work_mode_read",
            wraps=private._sonoff_trvzbl_schedule_device_work_mode_read,
        ) as refresh_work_mode,
        pytest.raises(
            ValueError if failure == "rejected" else RuntimeError,
            match="rejected" if failure == "rejected" else "transport failed",
        ),
    ):
        await exit_action()

    refresh_mode.assert_called_once_with(delay=5, priority=True)
    refresh_work_mode.assert_called_once_with(delay=5, priority=True)
    assert _status(private) == "exit failed"
    assert private._sonoff_trvzbl_pre_temporary_state == {
        "occupied_heating_setpoint": 2100,
        "system_mode": SonoffSystemMode.Auto,
    }
    assert private.get(SONOFF.temporary_mode.name) == SonoffTemporaryMode.Timer
    assert private.get(SONOFF.temporary_mode_duration.name) == 3600
    assert private.get(SONOFF.temporary_mode_editor_mode.name) == (
        SonoffTemporaryModeEditor.None_
    )
    assert private._sonoff_trvzbl_temporary_mode_editor_dirty

    valve.rejected.clear()
    valve.writes.clear()
    await exit_action()

    assert valve.writes[1] == {THERMOSTAT.system_mode.name: SonoffSystemMode.Auto}
    assert private._sonoff_trvzbl_pre_temporary_state is None
    assert _status(private) == "exit sent"
    assert not private._sonoff_trvzbl_temporary_mode_editor_dirty


async def test_combined_write_reports_failure_before_success(clusters, valve):
    """Report a rejected write even when an earlier quirk-managed write succeeded."""
    private, _ = clusters
    valve.rejected.add(SONOFF.motor_travel_calibration.name)

    result = await private.write_attributes(
        {
            SONOFF.panel_linkage_enabled.name: True,
            SONOFF.motor_travel_calibration.name: True,
        }
    )

    assert result[0][0].status == foundation.Status.FAILURE


async def test_setpoint_is_blocked_during_boost(clusters, valve):
    """Refuse a setpoint change while the valve reports Boost."""
    _, thermostat = clusters
    valve.values[SONOFF.temporary_mode.name] = SonoffTemporaryMode.Boost

    with pytest.raises(ValueError, match="Boost mode is active"):
        await thermostat.write_attributes(
            {THERMOSTAT.occupied_heating_setpoint.name: 2200}
        )

    assert valve.writes == []


async def test_setpoint_is_written_when_the_mode_is_unknown(clusters, valve):
    """Allow a setpoint change when the temporary mode cannot be verified."""
    _, thermostat = clusters
    valve.values.clear()

    await thermostat.write_attributes({THERMOSTAT.occupied_heating_setpoint.name: 2200})

    assert valve.writes == [{THERMOSTAT.occupied_heating_setpoint.name: 2200}]


@pytest.mark.parametrize(
    ("attr", "expected"),
    [
        (SONOFF.temporary_mode_editor_mode, SonoffTemporaryModeEditor.Timer),
        (SONOFF.temporary_mode_editor_duration, 3600),
        (SONOFF.temporary_mode_editor_target_temperature, 2100),
    ],
)
async def test_temporary_editor_defaults_are_available_without_cached_values(
    clusters, attr, expected
):
    """Return temporary editor defaults when the attribute cache is empty."""
    private, _ = clusters
    private._attr_cache._cache.pop(attr.id, None)

    success, failure = await private.read_attributes([attr.name])

    assert not failure
    assert success[attr.name] == expected
    assert private.get(attr.name) == expected


async def test_pending_timer_selection_survives_setpoint_mode_read(clusters, valve):
    """Keep the pending Timer selection when a setpoint write reads 0x6014."""
    private, thermostat = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer)

    # The thermostat setpoint write verifies the current temporary mode.
    await thermostat.write_attributes({THERMOSTAT.occupied_heating_setpoint.name: 2200})

    assert (
        private.get(SONOFF.temporary_mode_editor_mode.name)
        == SonoffTemporaryModeEditor.Timer
    )

    await private.temporary_mode_apply()

    assert valve.writes[-1] == {SONOFF.temporary_mode.name: SonoffTemporaryMode.Timer}
    assert (
        private.get(SONOFF.temporary_mode_editor_mode.name)
        == SonoffTemporaryModeEditor.Timer
    )
    assert not private._sonoff_trvzbl_temporary_mode_editor_dirty


@pytest.mark.parametrize(
    ("device_mode", "matching", "different"),
    [
        (
            SonoffTemporaryMode.Boost,
            SonoffTemporaryModeEditor.Boost,
            SonoffTemporaryModeEditor.Timer,
        ),
        (
            SonoffTemporaryMode.Timer,
            SonoffTemporaryModeEditor.Timer,
            SonoffTemporaryModeEditor.None_,
        ),
        (
            SonoffTemporaryMode.None_,
            SonoffTemporaryModeEditor.None_,
            SonoffTemporaryModeEditor.Boost,
        ),
    ],
)
async def test_editor_selection_matching_device_clears_dirty(
    clusters, device_mode, matching, different
):
    """Compare device and editor modes semantically when selecting a mode."""
    private, _ = clusters
    private._update_attribute(SONOFF.temporary_mode.id, device_mode)
    await _select(private, different)
    assert private._sonoff_trvzbl_temporary_mode_editor_dirty

    await _select(private, matching)

    assert not private._sonoff_trvzbl_temporary_mode_editor_dirty
    private._update_attribute(SONOFF.temporary_mode.id, SonoffTemporaryMode.Timer)
    assert private.get(SONOFF.temporary_mode_editor_mode.id) == (
        SonoffTemporaryModeEditor.Timer
    )


async def test_matching_report_clears_dirty_and_resumes_editor_synchronization(
    clusters,
):
    """A pending selection remains until a matching device report arrives."""
    private, _ = clusters
    await _select(private, SonoffTemporaryModeEditor.Timer)

    private._update_attribute(SONOFF.temporary_mode.id, SonoffTemporaryMode.Boost)
    assert private._sonoff_trvzbl_temporary_mode_editor_dirty
    assert private.get(SONOFF.temporary_mode_editor_mode.id) == (
        SonoffTemporaryModeEditor.Timer
    )

    private._update_attribute(SONOFF.temporary_mode.id, SonoffTemporaryMode.Timer)
    assert not private._sonoff_trvzbl_temporary_mode_editor_dirty
    private._update_attribute(SONOFF.temporary_mode.id, SonoffTemporaryMode.None_)
    assert private.get(SONOFF.temporary_mode_editor_mode.id) == (
        SonoffTemporaryModeEditor.None_
    )


async def test_failed_temporary_mode_apply_keeps_editor_draft(clusters, valve):
    """Keep the pending editor selection after a device rejects Apply."""
    private, _ = clusters
    valve.rejected.add(SONOFF.temporary_mode.name)
    await _select(private, SonoffTemporaryModeEditor.Timer)

    with pytest.raises(ValueError, match="rejected"):
        await private.temporary_mode_apply()

    assert private._sonoff_trvzbl_temporary_mode_editor_dirty

    # A subsequent device read must not replace the pending editor selection.
    await private.read_attributes([SONOFF.temporary_mode.name], allow_cache=False)
    assert (
        private.get(SONOFF.temporary_mode_editor_mode.name)
        == SonoffTemporaryModeEditor.Timer
    )
