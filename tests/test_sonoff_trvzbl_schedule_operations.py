"""Tests for the Sonoff TRV-ZBL schedule transport operations."""

import asyncio
from unittest import mock

import pytest
from zha.exceptions import ZHAException
import zigpy.zcl
from zigpy.zcl import ClusterType, foundation

from zhaquirks.sonoff import trvzbl
from zhaquirks.sonoff.trvzbl import CustomSonoffCluster


def _make_schedule_cluster(zigpy_device_from_v2_quirk):
    """Create a real TRV-ZBL custom cluster with a selected schedule group."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "TRV-ZBL",
        cluster_ids={
            1: {
                CustomSonoffCluster.cluster_id: ClusterType.Server,
            }
        },
    )
    cluster = device.endpoints[1].in_clusters[CustomSonoffCluster.cluster_id]
    defs = CustomSonoffCluster.AttributeDefs

    cluster._update_attribute(defs.schedule_editor_group.id, 2)
    cluster._update_attribute(defs.schedule_editor_day.id, 0x02)

    return cluster


def _mark_editor_loaded(cluster):
    """Mark the selected group and day as fetched into the local editor."""
    cluster._sonoff_trvzbl_editor_loaded_key = (2, 0x02)
    cluster._sonoff_trvzbl_confirmed_fetch_key = (2, 0x02)


def _dispatch_schedule_response(cluster, payload):
    """Deliver a raw schedule response through the normal Zigbee message path."""
    frame = (
        foundation.ZCLHeader.cluster(
            tsn=1,
            command_id=0x13,
            direction=foundation.Direction.Server_to_Client,
        ).serialize()
        + payload
    )
    hdr, args = cluster.deserialize(frame)
    cluster.handle_message(hdr, args)


@pytest.fixture
async def schedule_cluster(zigpy_device_from_v2_quirk):
    """Create a schedule cluster and tear down its device tasks."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    yield cluster
    tasks = tuple(cluster._sonoff_trvzbl_tasks)
    cluster.endpoint.device.on_remove()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize(("status", "expected"), [(0, "applied"), (1, "apply failed")])
async def test_schedule_apply_ack_before_transport_returns(
    schedule_cluster, monkeypatch, status, expected
):
    """Preserve a matching ACK received during the transport await."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)

    async def send(**kwargs):
        assert (
            cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
            == "apply sent"
        )
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    if status:
        with pytest.raises(ValueError, match="device rejected"):
            await cluster.schedule_apply()
    else:
        await cluster.schedule_apply()
    assert (
        cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == expected
    )


@pytest.mark.parametrize(("status", "expected"), [(0, "applied"), (1, "apply failed")])
async def test_schedule_apply_transport_error_after_ack(
    schedule_cluster, monkeypatch, status, expected
):
    """Do not invalidate a confirmed device response when transport later fails."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)

    async def send(**kwargs):
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))
        raise RuntimeError("transport failed")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_apply()
    assert (
        cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == expected
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)


@pytest.mark.parametrize("acknowledged", [False, True])
async def test_schedule_apply_cancellation_during_transport(
    schedule_cluster, monkeypatch, acknowledged
):
    """Keep a confirmed ACK; otherwise mark an interrupted send unconfirmed."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    started = asyncio.Event()

    async def send(**kwargs):
        if acknowledged:
            _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied" if acknowledged else "apply unconfirmed"
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key == (
        (2, 0x02) if acknowledged else None
    )


@pytest.mark.parametrize(("status", "expected"), [(0, "applied"), (1, "apply failed")])
async def test_schedule_apply_cancellation_after_ack_before_wait_resumes(
    schedule_cluster, monkeypatch, status, expected
):
    """Keep the device's result when cancellation races with a completed ACK."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.sleep(0)
        ack = cluster._sonoff_trvzbl_pending_apply["future"]
        assert not ack.done()
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, status)))
        assert ack.done() and not ack.cancelled()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_pending_apply is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            expected
        )
        assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
        assert 2 not in cluster._sonoff_trvzbl_uncertain_schedule_groups
        assert ((2, 0x02) in cluster._sonoff_trvzbl_schedule_cache) == (status == 0)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("01 00 02 02 02 01 00 00 d0 07 68 01 66 08", "fetch loaded"),
        (
            "01 00 02 02 02 01 00 00 d0 07 2d 00 66 08",
            "unsupported times (not 30 min steps)",
        ),
    ],
)
async def test_schedule_fetch_response_before_transport_returns(
    schedule_cluster, monkeypatch, payload, expected
):
    """Keep the received status when the response precedes transport completion."""
    cluster = schedule_cluster

    async def send(**kwargs):
        assert (
            cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
            == "fetch sent"
        )
        _dispatch_schedule_response(cluster, bytes.fromhex(payload))

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    await cluster.schedule_fetch()
    assert (
        cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == expected
    )
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (
        (2, 0x02) if expected == "fetch loaded" else None
    )


@pytest.mark.parametrize("response_during_send", [False, True])
async def test_schedule_apply_requires_confirmed_fetch(
    schedule_cluster, monkeypatch, response_during_send
):
    """Only a matching fetch response permits applying the selected schedule."""
    cluster = schedule_cluster
    response = bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
    _mark_editor_loaded(cluster)

    async def send_fetch(**kwargs):
        if response_during_send:
            _dispatch_schedule_response(cluster, response)

    monkeypatch.setattr(cluster, "schedule_group_raw", send_fetch)
    await cluster.schedule_fetch()
    if not response_during_send:
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        for payload in (
            "01 00 01 01 02 01 00 00 d0 07",
            "01 00 02 01 04 01 00 00 d0 07",
        ):
            _dispatch_schedule_response(cluster, bytes.fromhex(payload))
            assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        with pytest.raises(ZHAException, match="Run Schedule fetch"):
            await cluster.schedule_apply()
        _dispatch_schedule_response(cluster, response)

    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)

    async def send_apply(**kwargs):
        _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))

    monkeypatch.setattr(cluster, "schedule_group_raw", send_apply)
    await cluster.schedule_apply()
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied"
    )


async def test_unsolicited_and_cached_schedules_do_not_confirm_fetch(
    schedule_cluster, monkeypatch
):
    """Neither an unsolicited response nor a cache reload enables apply."""
    cluster = schedule_cluster
    send = mock.AsyncMock()
    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "not fetched"
    )
    with pytest.raises(ZHAException, match="Run Schedule fetch"):
        await cluster.schedule_apply()

    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_editor_day.name: 0x04}
    )
    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_editor_day.name: 0x02}
    )
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Run Schedule fetch"):
        await cluster.schedule_apply()
    send.assert_not_awaited()


@pytest.mark.parametrize("selection", ["group", "day"])
async def test_schedule_selection_change_invalidates_confirmed_fetch(
    schedule_cluster, monkeypatch, selection
):
    """Changing away and back must not restore confirmation from cache."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(
        zigpy.zcl.Cluster,
        "write_attributes",
        mock.AsyncMock(
            return_value=[
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0)]
            ]
        ),
    )
    await cluster.schedule_fetch()
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    attr = getattr(cluster.AttributeDefs, f"schedule_editor_{selection}")
    other, original = (1, 2) if selection == "group" else (0x04, 0x02)
    await cluster.write_attributes({attr.name: other})
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    await cluster.write_attributes({attr.name: original})
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Run Schedule fetch"):
        await cluster.schedule_apply()


@pytest.mark.parametrize("selection", ["group", "day"])
async def test_same_schedule_selection_preserves_confirmed_fetch(
    schedule_cluster, monkeypatch, selection
):
    """Re-selecting the same group or day does not invalidate confirmation."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(
        zigpy.zcl.Cluster,
        "write_attributes",
        mock.AsyncMock(
            return_value=[
                [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS, 0)]
            ]
        ),
    )
    await cluster.schedule_fetch()
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    attr = getattr(cluster.AttributeDefs, f"schedule_editor_{selection}")
    await cluster.write_attributes({attr.name: 2})
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)


async def test_selection_change_invalidates_outstanding_fetch(
    schedule_cluster, monkeypatch
):
    """A late response cannot confirm a fetch invalidated by a day change."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    day = cluster.AttributeDefs.schedule_editor_day
    await cluster.write_attributes({day.name: 0x04})
    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))
    await cluster.write_attributes({day.name: 0x02})
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    with pytest.raises(ZHAException, match="Run Schedule fetch"):
        await cluster.schedule_apply()


async def test_expired_fetch_response_does_not_confirm_fetch(
    schedule_cluster, monkeypatch
):
    """A response outside the fetch window cannot confirm a later apply."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    assert cluster._sonoff_trvzbl_fetch_request_key == (2, 0x02)
    events = []
    unsubscribe = cluster.on_event(
        zigpy.zcl.AttributeUpdatedEvent.event_type, events.append
    )
    try:
        with mock.patch.object(
            trvzbl.time,
            "monotonic",
            return_value=cluster._sonoff_trvzbl_fetch_deadline + 1,
        ):
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
            assert cluster._sonoff_trvzbl_fetch_request_key is None
            _dispatch_schedule_response(
                cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
            )
    finally:
        unsubscribe()

    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
    assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == 2000
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch unconfirmed"
    )
    assert not any(
        event.attribute_id == trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR
        and event.value == "fetch loaded"
        for event in events
    )
    with pytest.raises(ZHAException, match="Run Schedule fetch"):
        await cluster.schedule_apply()


async def test_fetch_response_at_deadline_is_confirmed(schedule_cluster, monkeypatch):
    """A matching response at the inclusive deadline still confirms the fetch."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    with mock.patch.object(
        trvzbl.time, "monotonic", return_value=cluster._sonoff_trvzbl_fetch_deadline
    ):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
    assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch loaded"
    )


@pytest.mark.parametrize("changed", [False, True])
async def test_expired_fetch_preserves_dirty_editor(
    schedule_cluster, monkeypatch, changed
):
    """Keep local edits and avoid a stale fetch status after an expired response."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    temperature = cluster.AttributeDefs.schedule_period_1_temperature
    await cluster.schedule_fetch()
    value = 2150 if changed else cluster.get(temperature.id)
    await cluster.write_attributes({temperature.name: value})

    with mock.patch.object(
        trvzbl.time, "monotonic", return_value=cluster._sonoff_trvzbl_fetch_deadline + 1
    ):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )

    assert cluster.get(temperature.id) == value
    assert cluster._sonoff_trvzbl_editor_dirty is True
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch superseded" if changed else "fetch unconfirmed"
    )


async def test_expired_fetch_keeps_unsupported_time_status(
    schedule_cluster, monkeypatch
):
    """Do not replace an unsupported-schedule error with an expiry status."""
    cluster = schedule_cluster
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    await cluster.schedule_fetch()
    with mock.patch.object(
        trvzbl.time, "monotonic", return_value=cluster._sonoff_trvzbl_fetch_deadline + 1
    ):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 02 02 01 00 00 d0 07 2d 00 66 08")
        )
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "unsupported times (not 30 min steps)"
    )


async def test_schedule_fetch_superseded_by_editor_change(
    schedule_cluster, monkeypatch
):
    """Preserve newer editor values while caching a superseded fetch response."""
    cluster = schedule_cluster
    defs = cluster.AttributeDefs
    temperature = defs.schedule_period_1_temperature
    status = trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    _mark_editor_loaded(cluster)

    await cluster.schedule_fetch()
    assert cluster.get(status) == "fetch sent"
    deadline = cluster._sonoff_trvzbl_fetch_deadline
    fetch_revision = cluster._sonoff_trvzbl_fetch_editor_revision

    await cluster.write_attributes({temperature.name: 2150})
    assert cluster.get(status) == "fetch superseded"
    assert cluster._sonoff_trvzbl_fetch_deadline == deadline
    assert cluster._sonoff_trvzbl_fetch_editor_revision == fetch_revision

    _dispatch_schedule_response(cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07"))

    assert cluster.get(status) == "fetch superseded"
    assert cluster.get(temperature.id) == 2150
    assert cluster._sonoff_trvzbl_editor_dirty is True
    assert cluster._sonoff_trvzbl_editor_loaded_key is None
    assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
    assert cluster._sonoff_trvzbl_schedule_cache[(2, 0x02)]["editor_transitions"] == [
        (0, 2000)
    ]


@pytest.mark.parametrize(
    "status", ["not fetched", "fetch loaded", "fetch failed", "apply sent", "applied"]
)
async def test_schedule_editor_change_preserves_other_statuses(
    schedule_cluster, status
):
    """Do not replace unrelated schedule statuses when editing a slot."""
    cluster = schedule_cluster
    cluster._update_attribute(
        trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR, status
    )

    await cluster.write_attributes(
        {cluster.AttributeDefs.schedule_period_1_temperature.name: 2150}
    )

    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == status


@pytest.mark.parametrize(
    "response",
    [None, "01 00 01 01 02 01 00 00 d0 07", "01 00 02 01 04 01 00 00 d0 07"],
)
async def test_schedule_fetch_cancellation_before_matching_response(
    schedule_cluster, monkeypatch, response
):
    """Clear fetch tracking when an interrupted send has no matching response."""
    cluster = schedule_cluster
    started = asyncio.Event()
    release = asyncio.Event()

    async def send(**kwargs):
        if response is not None:
            _dispatch_schedule_response(cluster, bytes.fromhex(response))
        started.set()
        await release.wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert cluster._sonoff_trvzbl_pending_fetch["completed"] is False
        assert cluster._sonoff_trvzbl_fetch_deadline > 0
        assert cluster._sonoff_trvzbl_fetch_editor_revision == 0

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_fetch_deadline == 0.0
        assert cluster._sonoff_trvzbl_fetch_editor_revision is None
        assert cluster._sonoff_trvzbl_fetch_request_key is None
        assert cluster._sonoff_trvzbl_pending_fetch is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch unconfirmed"
        )
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
        assert cluster._sonoff_trvzbl_confirmed_fetch_key is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch unconfirmed"
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_schedule_fetch_cancellation_after_matching_response(
    schedule_cluster, monkeypatch
):
    """Preserve the received schedule and tracking when a send is interrupted."""
    cluster = schedule_cluster
    started = asyncio.Event()
    release = asyncio.Event()

    async def send(**kwargs):
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 d0 07")
        )
        started.set()
        await release.wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert cluster._sonoff_trvzbl_pending_fetch["completed"] is True
        deadline = cluster._sonoff_trvzbl_fetch_deadline
        revision = cluster._sonoff_trvzbl_fetch_editor_revision
        assert deadline > 0
        assert revision == 0

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_fetch_deadline == deadline
        assert cluster._sonoff_trvzbl_fetch_editor_revision == revision
        assert cluster._sonoff_trvzbl_pending_fetch is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "fetch loaded"
        )
        assert cluster._sonoff_trvzbl_editor_loaded_key == (2, 0x02)
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (2, 0x02)
        assert cluster.get(cluster.AttributeDefs.schedule_period_1_temperature.id) == (
            2000
        )
        assert (2, 0x02) in cluster._sonoff_trvzbl_schedule_cache
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("response", ["matching", "other_group", "other_day", "none"])
async def test_schedule_fetch_transport_error_respects_matching_response(
    schedule_cluster, monkeypatch, response
):
    """Only a matching response prevents transport failure from replacing its status."""
    cluster = schedule_cluster
    payloads = {
        "matching": "01 00 02 01 02 01 00 00 d0 07",
        "other_group": "01 00 01 01 02 01 00 00 d0 07",
        "other_day": "01 00 02 01 04 01 00 00 d0 07",
    }

    async def send(**kwargs):
        if response != "none":
            _dispatch_schedule_response(cluster, bytes.fromhex(payloads[response]))
        raise RuntimeError("transport failed")

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_fetch()

    status = cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
    assert status == ("fetch loaded" if response == "matching" else "fetch failed")
    if response == "matching":
        assert cluster._sonoff_trvzbl_fetch_deadline > 0
        assert cluster._sonoff_trvzbl_fetch_editor_revision == 0
    else:
        assert cluster._sonoff_trvzbl_fetch_deadline == 0
        assert cluster._sonoff_trvzbl_fetch_editor_revision is None


async def test_schedule_apply_sends_payload_and_waits_for_matching_ack(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Complete apply only after the matching group acknowledges the write."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    cluster._sonoff_trvzbl_editor_dirty = True
    expected_payload = trvzbl._sonoff_trvzbl_build_editor_payload(cluster)[0]
    send = mock.AsyncMock()
    monkeypatch.setattr(cluster, "schedule_group_raw", send)

    apply_task = asyncio.create_task(cluster.schedule_apply())
    await asyncio.sleep(0)

    send.assert_awaited_once_with(
        data=expected_payload,
        expect_reply=False,
    )
    pending = cluster._sonoff_trvzbl_pending_apply
    assert pending is not None
    assert pending["active_num"] == 2
    assert not pending["future"].done()

    # A successful response for another group must not resolve this operation.
    _dispatch_schedule_response(cluster, bytes.fromhex("01 01 03 00"))
    assert cluster._sonoff_trvzbl_pending_apply is pending
    assert not pending["future"].done()

    _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 00"))
    await apply_task

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster._sonoff_trvzbl_editor_dirty is False
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "applied"
    )


async def test_schedule_apply_raises_when_device_rejects_write(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Propagate a non-success status returned by the device."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())

    apply_task = asyncio.create_task(cluster.schedule_apply())
    await asyncio.sleep(0)

    _dispatch_schedule_response(cluster, bytes.fromhex("01 01 02 01"))

    with pytest.raises(ValueError, match="device rejected"):
        await apply_task

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply failed"
    )
    assert 2 not in cluster._sonoff_trvzbl_uncertain_schedule_groups


async def test_schedule_apply_clears_pending_state_when_send_fails(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Invalidate the selected group when the command cannot be sent."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(
        cluster,
        "schedule_group_raw",
        mock.AsyncMock(side_effect=RuntimeError("transport failed")),
    )

    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_apply()

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply failed"
    )
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups


async def test_schedule_apply_marks_timeout_as_unconfirmed(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Clear the pending write and mark it unconfirmed when no ACK arrives."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS", 0.001)

    with pytest.raises(TimeoutError):
        await cluster.schedule_apply()

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups


@pytest.mark.parametrize("old_status", [0, 1])
@pytest.mark.parametrize("readback", ["matching", "mismatch", "missing"])
async def test_uncertain_schedule_apply_requires_matching_readback(
    schedule_cluster, monkeypatch, old_status, readback
):
    """A delayed ACK cannot confirm a later write after an unconfirmed apply."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    monkeypatch.setattr(trvzbl, "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS", 0)
    with pytest.raises(TimeoutError):
        await cluster.schedule_apply()
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups

    cluster._update_attribute(cluster.AttributeDefs.schedule_editor_day.id, 0x04)
    cluster._update_attribute(
        cluster.AttributeDefs.schedule_period_1_temperature.id, 2100
    )
    cluster._sonoff_trvzbl_editor_loaded_key = (2, 0x04)
    cluster._sonoff_trvzbl_confirmed_fetch_key = (2, 0x04)
    cluster._sonoff_trvzbl_editor_dirty = True
    monkeypatch.setattr(
        trvzbl,
        "SONOFF_TRVZBL_APPLY_ACK_TIMEOUT_SECONDS",
        0 if readback == "missing" else 10,
    )
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    read_started = asyncio.Event()
    release_read = asyncio.Event()

    async def send(*, data, expect_reply):
        if data[1] == 1:
            write_started.set()
            await release_write.wait()
        else:
            assert data == bytes.fromhex("01 00 02")
            read_started.set()
            await release_read.wait()

    monkeypatch.setattr(cluster, "schedule_group_raw", send)
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.wait_for(write_started.wait(), timeout=1)
        _dispatch_schedule_response(cluster, bytes((1, 1, 2, old_status)))
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 04 01 00 00 34 08")
        )
        assert cluster._sonoff_trvzbl_editor_dirty
        assert (2, 0x04) not in cluster._sonoff_trvzbl_schedule_cache
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "apply sent"
        )

        release_write.set()
        await asyncio.wait_for(read_started.wait(), timeout=1)
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 02 01 02 01 00 00 34 08")
        )
        _dispatch_schedule_response(
            cluster, bytes.fromhex("01 00 01 01 04 01 00 00 34 08")
        )
        assert not cluster._sonoff_trvzbl_pending_apply["future"].done()
        if readback != "missing":
            temperature = "34 08" if readback == "matching" else "d0 07"
            padding = " 00 00 34 08" if readback == "matching" else ""
            count = "02" if readback == "matching" else "01"
            _dispatch_schedule_response(
                cluster,
                bytes.fromhex(f"01 00 02 {count} 04 01 00 00 {temperature}{padding}"),
            )
        release_read.set()

        if readback == "matching":
            await task
            assert 2 not in cluster._sonoff_trvzbl_uncertain_schedule_groups
            assert not cluster._sonoff_trvzbl_editor_dirty
            assert (
                cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
                == "applied"
            )
            assert (2, 0x04) in cluster._sonoff_trvzbl_schedule_cache
        else:
            with pytest.raises(TimeoutError if readback == "missing" else ValueError):
                await task
            assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups
            assert cluster._sonoff_trvzbl_editor_dirty
            assert (
                cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR)
                == "apply unconfirmed"
            )
            assert (2, 0x04) not in cluster._sonoff_trvzbl_schedule_cache
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("matched", [False, True])
async def test_cancellation_after_readback_before_wait_resumes(
    schedule_cluster, monkeypatch, matched
):
    """Preserve confirmed or mismatched verification after cancellation races."""
    cluster = schedule_cluster
    _mark_editor_loaded(cluster)
    cluster._sonoff_trvzbl_uncertain_schedule_groups.add(2)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())
    task = asyncio.create_task(cluster.schedule_apply())
    try:
        await asyncio.sleep(0)
        pending = cluster._sonoff_trvzbl_pending_apply
        assert pending["readback_requested"]
        ack = pending["future"]
        assert not ack.done()
        temperature = "f4 01" if matched else "d0 07"
        _dispatch_schedule_response(
            cluster,
            bytes.fromhex(f"01 00 02 01 02 01 00 00 {temperature}"),
        )
        assert ack.done() and not ack.cancelled()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cluster._sonoff_trvzbl_pending_apply is None
        assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
            "applied" if matched else "apply unconfirmed"
        )
        assert (2 in cluster._sonoff_trvzbl_uncertain_schedule_groups) is not matched
        assert cluster._sonoff_trvzbl_confirmed_fetch_key == (
            (2, 0x02) if matched else None
        )
        assert ((2, 0x02) in cluster._sonoff_trvzbl_schedule_cache) is matched
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_schedule_apply_marks_cancellation_as_unconfirmed(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Clear the pending write when the caller cancels while waiting for ACK."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    _mark_editor_loaded(cluster)
    monkeypatch.setattr(cluster, "schedule_group_raw", mock.AsyncMock())

    apply_task = asyncio.create_task(cluster.schedule_apply())
    await asyncio.sleep(0)
    assert cluster._sonoff_trvzbl_pending_apply is not None

    apply_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await apply_task

    assert cluster._sonoff_trvzbl_pending_apply is None
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "apply unconfirmed"
    )
    assert 2 in cluster._sonoff_trvzbl_uncertain_schedule_groups


async def test_schedule_fetch_sends_selected_group_and_tracks_editor_revision(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Send the selected group fetch and record the editor revision and deadline."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    cluster._sonoff_trvzbl_editor_revision = 7
    send = mock.AsyncMock()
    monkeypatch.setattr(cluster, "schedule_group_raw", send)

    await cluster.schedule_fetch()

    send.assert_awaited_once_with(data=bytes.fromhex("01 00 02"), expect_reply=False)
    assert cluster._sonoff_trvzbl_fetch_deadline > 0
    assert cluster._sonoff_trvzbl_fetch_editor_revision == 7
    assert cluster.get(trvzbl.SONOFF_TRVZBL_SCHEDULE_EDITOR_APPLY_STATUS_ATTR) == (
        "fetch sent"
    )


async def test_schedule_fetch_clears_fetch_window_when_send_fails(
    zigpy_device_from_v2_quirk,
    monkeypatch,
):
    """Reset fetch tracking when the raw schedule read cannot be sent."""
    cluster = _make_schedule_cluster(zigpy_device_from_v2_quirk)
    cluster._sonoff_trvzbl_editor_revision = 3
    monkeypatch.setattr(
        cluster,
        "schedule_group_raw",
        mock.AsyncMock(side_effect=RuntimeError("transport failed")),
    )

    with pytest.raises(RuntimeError, match="transport failed"):
        await cluster.schedule_fetch()

    assert cluster._sonoff_trvzbl_fetch_deadline == 0.0
    assert cluster._sonoff_trvzbl_fetch_editor_revision is None
