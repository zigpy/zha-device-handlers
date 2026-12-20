"""Focused tests for Shelly Wi-Fi entity refreshes."""

from types import MethodType, SimpleNamespace

from zhaquirks.shelly import wifi


class _WeakrefableCluster:
    """Small key object for the per-cluster refresh lock."""


async def test_delayed_refresh_uses_production_attribute_reader(monkeypatch):
    """The delayed refresh invokes the real read and state-notification path."""
    cluster = _WeakrefableCluster()
    delays = []
    reads = []
    state_changes = []

    async def sleep(delay):
        delays.append(delay)

    async def safe_read(cluster_arg, attributes, **kwargs):
        reads.append((cluster_arg, attributes, kwargs))
        return {"enable": False, "status": "disconnected", "ip": ""}

    monkeypatch.setattr(wifi.asyncio, "sleep", sleep)
    monkeypatch.setattr(wifi, "safe_read", safe_read)
    entity = SimpleNamespace(
        _cluster=cluster,
        maybe_emit_state_changed_event=lambda: state_changes.append(True),
    )
    entity._refresh_wifi_attributes = MethodType(
        wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes, entity
    )

    await wifi.ShellyWiFiEnableSwitch._refresh_wifi_attributes_after_delay(entity)

    assert delays == [wifi.SHELLY_WIFI_STATUS_REFRESH_DELAY]
    assert reads == [
        (
            cluster,
            ["enable", "status", "ip"],
            {"allow_cache": False, "only_cache": False},
        )
    ]
    assert state_changes == [True]
