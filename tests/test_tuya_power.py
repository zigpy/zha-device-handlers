"""Tests for Tuya quirks."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from zha.quirks import DEVICE_REGISTRY
from zigpy.appdb import PersistingListener
from zigpy.zcl import foundation
from zigpy.zcl.clusters.general import Basic

import zhaquirks
import zhaquirks.tuya

zhaquirks.setup()


@pytest.mark.parametrize(
    "msg,attr_suffix,expected_power,expected_current,expected_volt",
    [
        (b"\t0\x02\x00\xd3\x06\x00\x00\x08\tn\x00\nA\x00\x01\xa6", "", 422, 2625, 2414),
        (b"\t2\x02\x00Z\x06\x00\x00\x08\ts\x00\n9\x00\x01\xa5", "", 421, 2617, 2419),
        (b"\t2\x02\x00Z\x06\x00\x00\x08\ts\x00\n9\x00\x91\xa5", "", -2037, 2617, 2419),
        (
            b"\t0\x02\x00\xd3\x07\x00\x00\x08\tn\x00\nA\x00\x01\xa6",
            "_ph_b",
            422,
            2625,
            2414,
        ),
        (
            b"\t2\x02\x00Z\x07\x00\x00\x08\ts\x00\n9\x00\x01\xa5",
            "_ph_b",
            421,
            2617,
            2419,
        ),
        (
            b"\t0\x02\x00\xd3\x08\x00\x00\x08\tn\x00\nA\x00\x01\xa6",
            "_ph_c",
            422,
            2625,
            2414,
        ),
        (
            b"\t2\x02\x00Z\x08\x00\x00\x08\ts\x00\n9\x00\x01\xa5",
            "_ph_c",
            421,
            2617,
            2419,
        ),
    ],
)
async def test_ts0601_electrical_measurement_multi_dp_converter(
    zigpy_device_from_v2_quirk,
    msg,
    attr_suffix,
    expected_power,
    expected_current,
    expected_volt,
):
    """Test converter for multiple electrical attributes mapped to the same tuya datapoint."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_nslr42tt", "TS0601")
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    electrical_meas_cluster = ep.electrical_measurement
    assert electrical_meas_cluster.get("active_power" + attr_suffix) == expected_power
    assert electrical_meas_cluster.get("rms_current" + attr_suffix) == expected_current
    assert electrical_meas_cluster.get("rms_voltage" + attr_suffix) == expected_volt


@pytest.mark.parametrize(
    "msg,expected_power",
    [
        (b"\x19\x8a\x02\x00\x0f\t\x02\x00\x04\x00\x00\x00\x80", 128),
        (b"\x19\x8a\x02\x00\x0f\t\x02\x00\x04\x19\x99\x99\x00", -156),
    ],
)
async def test_ts0601_power_converter(zigpy_device_from_v2_quirk, msg, expected_power):
    """Test converter for power."""

    quirked = zigpy_device_from_v2_quirk("_TZE200_nslr42tt", "TS0601")
    ep = quirked.endpoints[1]

    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    assert tuya_manufacturer.get("power") == expected_power


@pytest.mark.parametrize(
    "msg,expected_volt,expected_current,expected_power",
    [
        # Captured on a TO-Q-SA1 (_TZE284_pglpvdar) with no load: 235.3 V, 0 A, 0 W
        (b"\t1\x02\x00\xd3\x06\x00\x00\x08\t1\x00\x00\x00\x00\x00\x00", 2353, 0, 0),
        # Example from the Tuya DP description: 217.6 V, 1.000 A, 10000 W
        (
            b"\t1\x02\x00\xd4\x06\x00\x00\x08\x08\x80\x00\x03\xe8\x00\x27\x10",
            2176,
            1000,
            10000,
        ),
    ],
)
async def test_tongou_to_q_sa1_phase_dp(
    zigpy_device_from_v2_quirk, msg, expected_volt, expected_current, expected_power
):
    """Test DP 6 decoding and the data query spell of the Tongou TO-Q-SA1."""

    quirked = zigpy_device_from_v2_quirk("_TZE284_pglpvdar", "TS0601")
    assert quirked.tuya_spell_data_query

    ep = quirked.endpoints[1]
    tuya_manufacturer = ep.tuya_manufacturer
    hdr, data = tuya_manufacturer.deserialize(msg)
    status = tuya_manufacturer.handle_get_data(data.data)
    assert status == foundation.Status.SUCCESS

    electrical_meas_cluster = ep.electrical_measurement
    assert electrical_meas_cluster.get("rms_voltage") == expected_volt
    assert electrical_meas_cluster.get("rms_current") == expected_current
    assert electrical_meas_cluster.get("active_power") == expected_power


@pytest.mark.parametrize("manufacturer", ["_TZE284_pglpvdar", "_TZE284_4hdbt6rn"])
async def test_tongou_frequency_and_power_factor(
    zigpy_device_from_v2_quirk, manufacturer
):
    """Keep hundredths of a Hz across ZCL reads and report power factor in percent."""
    device = zigpy_device_from_v2_quirk(manufacturer, "TS0601")
    ep = device.endpoints[1]
    # Synthetic Tuya frame with DP 32 = 5002 (50.02 Hz) and DP 50 = 96 (96%).
    frame = bytes.fromhex(
        "09 31 02 00 d3 20 02 00 04 00 00 13 8a 32 02 00 04 00 00 00 60"
    )
    _, data = ep.tuya_manufacturer.deserialize(frame)
    assert ep.tuya_manufacturer.handle_get_data(data.data) == foundation.Status.SUCCESS

    cluster = ep.electrical_measurement
    values, failures = await cluster.read_attributes(
        ["ac_frequency", "power_factor"], allow_cache=False
    )
    assert not failures
    assert values == {"ac_frequency": 5002, "power_factor": 96}
    assert cluster.get("ac_frequency_multiplier") == 1
    assert cluster.get("ac_frequency_divisor") == 100
    assert cluster.get("ac_voltage_divisor") == 10
    assert cluster.get("ac_current_divisor") == 1000


TONGOU_MODELS = ("_TZE284_pglpvdar", "_TZE284_4hdbt6rn")


@pytest.fixture(params=TONGOU_MODELS)
def tongou_meter(zigpy_device_from_v2_quirk, request):
    """Build the meter with its ZHA device factory and a simulated gateway."""
    meter = zigpy_device_from_v2_quirk(request.param, "TS0601")
    return _tongou_zha_device(meter)


def _tongou_zha_device(meter):
    meter.endpoints[1].profile_id = 0x0104
    meter.endpoints[1].device_type = 0x0051
    gateway = MagicMock()
    gateway.async_create_background_task.side_effect = lambda coro, **kw: (
        asyncio.create_task(coro)
    )
    return meter._quirk_registry_entry.zha_device_factory(meter, gateway)


def report(meter, payload):
    """Pass a simulated data report through Tuya deserialization."""
    mcu = meter.device.endpoints[1].tuya_manufacturer
    _, data = mcu.deserialize(bytes.fromhex("09 31 02 00 d3 " + payload))
    assert mcu.handle_get_data(data.data) == foundation.Status.SUCCESS


async def test_tongou_alarms(tongou_meter):
    """Retain switch entities, but send enum DPs for all six alarms."""
    mcu = tongou_meter.device.endpoints[1].tuya_manufacturer
    alarms = {
        101: "balance_alarm",
        102: "overvoltage_alarm",
        103: "undervoltage_alarm",
        104: "overcurrent_alarm",
        105: "overpower_alarm",
        107: "temperature_alarm",
    }
    report(tongou_meter, " ".join(f"{dp:02x} 04 00 01 01" for dp in alarms))
    entities = {
        getattr(e, "_attribute_name", None): e for e in tongou_meter.discover_entities()
    }
    with patch.object(mcu, "command", new_callable=AsyncMock) as command:
        for dp, name in alarms.items():
            switch = entities[name]
            assert switch.is_on
            for value, toggle in (
                (0, switch.async_turn_off),
                (1, switch.async_turn_on),
            ):
                await toggle()
                await asyncio.sleep(0)
                command.assert_awaited_once()
                assert command.await_args.args[1].serialize()[2:] == bytes(
                    [dp, 4, 0, 1, value]
                )
                assert switch.is_on == bool(value)
                command.reset_mock()
        await mcu.write_attributes({"prepayment_switch": 1})
        await asyncio.sleep(0)
        assert command.await_args.args[1].serialize()[2:] == bytes([11, 1, 0, 1, 1])


async def test_tongou_reset_buttons(tongou_meter):
    """Each press writes one true BOOL, even on repeated presses."""
    mcu = tongou_meter.device.endpoints[1].tuya_manufacturer
    with patch.object(mcu, "command", new_callable=AsyncMock) as command:
        entities = list(tongou_meter.discover_entities())
        command.assert_not_called()
        for dp, name in (
            (12, "clear_remaining_energy"),
            (34, "clear_forward_energy"),
            (113, "restore_default"),
        ):
            (button,) = [
                e for e in entities if getattr(e, "_attribute_name", None) == name
            ]
            for _ in range(2):
                await button.async_press()
                await asyncio.sleep(0)
                command.assert_awaited_once()
                assert command.await_args.args[1].serialize()[2:] == bytes(
                    [dp, 1, 0, 1, 1]
                )
                command.reset_mock()


async def test_tongou_watchdog_without_store(tongou_meter):
    """A stale timer must not send anything when persistence is unavailable and off."""
    settings = tongou_meter.device.endpoints[1].tongou_keep_alive
    with patch.object(settings, "_settings_store", return_value=None):
        settings.start()
        assert not settings.get("keep_alive")
        settings._tick()
        assert settings._timer is None
        assert settings._wake_task is None
        await settings.stop()


async def test_tongou_legacy_power(tongou_meter):
    """Preserve the legacy negative-power conversion for a synthetic DP 6 frame."""
    report(tongou_meter, "06 00 00 08 09 26 00 00 92 99 99 86")
    assert (
        tongou_meter.device.endpoints[1].electrical_measurement.get("active_power")
        == -20
    )


async def test_tongou_overpower_threshold(tongou_meter):
    """Check DP 119 bounds and single-watt writes against meter reports."""
    mcu = tongou_meter.device.endpoints[1].tuya_manufacturer
    threshold = next(
        entity
        for entity in tongou_meter.discover_entities()
        if getattr(entity, "_attribute_name", None) == "overpower_threshold"
    )
    assert threshold.native_min_value == 5
    assert threshold.native_max_value == 12000
    assert threshold.native_step == 1

    with patch.object(mcu, "command", new_callable=AsyncMock) as command:
        for watts, raw in (
            (5, "00 00 00 05"),
            (999, "00 00 03 e7"),
            (1500, "00 00 05 dc"),
            (1501, "00 00 05 dd"),
            (12000, "00 00 2e e0"),
        ):
            payload = f"77 02 00 04 {raw}"
            report(tongou_meter, payload)
            assert threshold.native_value == watts
            await threshold.async_set_native_value(watts)
            await asyncio.sleep(0)
            command.assert_awaited_once()
            assert command.await_args.args[1].serialize()[2:] == bytes.fromhex(payload)
            command.reset_mock()


async def test_tongou_measurements(tongou_meter):
    """Check a loaded meter and synthetic high bytes after a local read."""
    report(
        tongou_meter,
        "06 00 00 08 08 f2 00 00 c3 00 00 2b 83 02 00 04 00 00 01 0e 01 02 00 04 00 00 00 01",
    )
    entities = {
        getattr(e, "_attribute_name", None): e for e in tongou_meter.discover_entities()
    }
    assert entities["temperature"].entity_category == "diagnostic"
    assert entities["temperature"].native_value == 27
    assert entities["energy"].native_value == 0.01
    assert entities["rms_voltage"].native_value == 229
    assert entities["rms_current"].native_value == 0.195
    assert entities["active_power"].native_value == 43
    report(tongou_meter, "06 00 00 08 08 f2 01 00 03 01 00 09")
    cluster = tongou_meter.device.endpoints[1].electrical_measurement
    values, errors = await cluster.read_attributes(
        ["rms_current", "active_power"], allow_cache=False
    )
    assert not errors
    assert values == {"rms_current": 65539, "active_power": 65545}
    report(tongou_meter, "06 00 00 03 01 02 03")
    assert cluster.get("rms_voltage") == 2290
    assert cluster.get("active_power") == 65545


async def test_tongou_watchdog(tongou_meter):
    """Test local controls, timing, duplicate initialization and the wire format."""
    ep = tongou_meter.device.endpoints[1]
    settings = ep.tongou_keep_alive
    await tongou_meter.async_initialize(from_cache=True)
    entities = {
        getattr(e, "_attribute_name", None): e
        for e in tongou_meter.platform_entities.values()
    }
    switch = entities["keep_alive"]
    interval = entities["keep_alive_interval"]
    assert not switch.is_on
    assert interval.native_value == 20
    assert settings._timer is None
    with patch.object(
        ep.tuya_manufacturer, "command", new_callable=AsyncMock
    ) as command:
        await switch.async_turn_on()
        first = settings._timer
        loop = asyncio.get_running_loop()
        assert first.when() - loop.time() == pytest.approx(30, abs=1)
        await interval.async_set_native_value(15)
        assert settings._timer is first
        await interval.async_set_native_value(20)
        await tongou_meter.async_initialize()
        assert settings._timer is first
        assert settings.WAKE_DELAY == 2
        first.cancel()
        with patch.object(settings, "WAKE_DELAY", 0):
            settings._tick()
            task = settings._wake_task
            assert settings._timer.when() - loop.time() == pytest.approx(1200, abs=1)
            settings._timer.cancel()
            settings._tick()
            assert settings._wake_task is task
            await task
        assert [c.args[1].serialize()[2:] for c in command.await_args_list] == [
            bytes([109, 4, 0, 1, 1]),
            bytes([109, 4, 0, 1, 0]),
        ]
        assert all(
            c.args[0] == ep.tuya_manufacturer.mcu_write_command
            and not c.kwargs["expect_reply"]
            for c in command.await_args_list
        )
        previous = settings._timer
        await interval.async_set_native_value(5)
        assert previous.cancelled()
        assert settings._timer.when() - loop.time() == pytest.approx(300, abs=1)
        for invalid in (0, 4, 30, 120):
            result = await settings.write_attributes({"keep_alive_interval": invalid})
            assert result[0][0].status == foundation.Status.INVALID_VALUE
            assert interval.native_value == 5
        await switch.async_turn_off()
        assert settings._timer is None
        assert command.await_count == 2
    await tongou_meter.on_remove()


async def test_tongou_watchdog_reload(tongou_meter):
    """Restore cached settings and finish the pair even on errors and removal."""
    ep = tongou_meter.device.endpoints[1]
    settings = ep.tongou_keep_alive
    await settings.write_attributes({"keep_alive": 1, "keep_alive_interval": 29})
    assert not settings._timer
    await tongou_meter.async_initialize(from_cache=True)
    assert settings._timer is not None
    settings._timer.cancel()
    with (
        patch.object(
            ep.tuya_manufacturer, "command", new_callable=AsyncMock
        ) as command,
        patch.object(settings, "WAKE_DELAY", 0),
    ):
        command.side_effect = [TimeoutError(), TimeoutError(), None]
        settings._tick()
        timer = settings._timer
        assert timer.when() - asyncio.get_running_loop().time() == pytest.approx(
            1740, abs=1
        )
        await tongou_meter.on_remove()
        assert timer.cancelled()
        assert settings._timer is None
        assert settings._wake_task.done()
        assert [c.args[1].serialize()[-1] for c in command.await_args_list] == [1, 0, 0]


async def test_tongou_configuration(tongou_meter):
    """Keep the settings query and preserve frequency after explicit refresh."""
    ep = tongou_meter.device.endpoints[1]
    with (
        patch.object(ep.basic, "read_attributes", new_callable=AsyncMock),
        patch.object(
            ep.tuya_manufacturer, "command", new_callable=AsyncMock
        ) as command,
    ):
        await tongou_meter.device.apply_custom_configuration()
        command.assert_awaited_once_with(zhaquirks.tuya.TUYA_QUERY_DATA)
    report(tongou_meter, "20 02 00 04 00 00 13 8a 32 02 00 04 00 00 00 60")
    sensors = [
        e
        for e in tongou_meter.discover_entities()
        if getattr(e, "_attribute_name", None) in ("ac_frequency", "power_factor")
    ]
    assert len(sensors) == 2
    for sensor in sensors:
        await sensor.async_update()
        assert (
            sensor.native_value
            == {"ac_frequency": 50.02, "power_factor": 96}[sensor._attribute_name]
        )


async def test_tongou_watchdog_frames(tongou_meter):
    """Exercise the scheduler and the entire ZCL frame encoder up to the radio."""
    ep = tongou_meter.device.endpoints[1]
    settings = ep.tongou_keep_alive
    sent = []
    first = asyncio.Event()

    async def capture(**kwargs):
        assert kwargs["cluster"] == 0xEF00
        assert kwargs["command_id"] == 0
        sent.append(kwargs["data"][-5:])
        first.set()

    with (
        patch.object(ep, "request", side_effect=capture),
        patch.object(settings, "START_DELAY", 0),
        patch.object(settings, "WAKE_DELAY", 0),
    ):
        await tongou_meter.async_initialize(from_cache=True)
        await settings.write_attributes({"keep_alive": True})
        await asyncio.wait_for(first.wait(), timeout=2)
        await settings.write_attributes({"keep_alive": False})
        await tongou_meter.on_remove()
        assert sent == [
            bytes.fromhex("6d 04 00 01 01"),
            bytes.fromhex("6d 04 00 01 00"),
        ]
        assert settings._timer is None


async def test_tongou_watchdog_store(tongou_meter, zigpy_device_from_v2_quirk):
    """Recreate the cluster with no attribute cache, including on older zigpy in CI."""
    meter = tongou_meter.device
    store = MagicMock()
    values = {}
    store.namespace.return_value = values
    with patch.object(type(meter), "store", store, create=True):
        settings = meter.endpoints[1].tongou_keep_alive
        await settings.write_attributes({"keep_alive_interval": 15})
        await settings.write_attributes({"keep_alive": True})
        await settings.write_attributes({"keep_alive_interval": 30})
        await tongou_meter.on_remove()

        def restart():
            device = zigpy_device_from_v2_quirk(meter.manufacturer, "TS0601")
            cluster = device.endpoints[1].tongou_keep_alive
            cluster.start()
            return cluster

        restored = restart()
        assert restored.get("keep_alive")
        assert restored.get("keep_alive_interval") == 15
        assert restored._timer is not None
        await restored.write_attributes({"keep_alive": False})
        await restored.stop()
        disabled = restart()
        assert not disabled.get("keep_alive")
        assert disabled.get("keep_alive_interval") == 15
        assert disabled._timer is None
        await disabled.stop()
        values.update(enabled="false", interval=99)
        invalid = restart()
        assert not invalid.get("keep_alive")
        assert invalid.get("keep_alive_interval") == 20
        assert invalid._timer is None
        await invalid.stop()


@pytest.mark.parametrize("manufacturer", TONGOU_MODELS)
async def test_tongou_watchdog_database(
    tmp_path, manufacturer, ieee_mock, MockAppController
):
    """Restore through a new zigpy application and SQLite connection."""
    pytest.importorskip("zigpy.store")
    path = str(tmp_path / "zigbee.db")
    for expected in (None, True, False):
        app = type(MockAppController)(
            {"device": {"path": "/dev/ttyUSB0"}, "database": path}
        )
        app.register_device_resolver(DEVICE_REGISTRY.resolve)
        db = await PersistingListener.new(path, app)
        try:
            await db.load()
            if expected is None:
                raw = app.add_device(ieee_mock, 0x1234)
                ep = raw.add_endpoint(1)
                ep.profile_id = 0x0104
                ep.device_type = 0x0051
                basic = ep.add_input_cluster(Basic.cluster_id)
                basic.update_attribute(
                    Basic.AttributeDefs.manufacturer.id, manufacturer
                )
                basic.update_attribute(Basic.AttributeDefs.model.id, "TS0601")
                raw.manufacturer = manufacturer
                raw.model = "TS0601"
                db.raw_device_initialized(raw)
                device = DEVICE_REGISTRY.resolve(raw)
            else:
                device = app.get_device(ieee_mock)
            settings = device.endpoints[1].tongou_keep_alive
            zha_meter = _tongou_zha_device(device)
            await zha_meter.async_initialize(from_cache=True)
            entities = {
                getattr(e, "_attribute_name", None): e
                for e in zha_meter.platform_entities.values()
            }
            switch = entities["keep_alive"]
            interval = entities["keep_alive_interval"]
            try:
                assert bool(switch.is_on) is bool(expected)
                assert interval.native_value == (20 if expected is None else 15)
                assert (settings._timer is not None) is bool(expected)
                if expected is None:
                    await interval.async_set_native_value(15)
                    await switch.async_turn_on()
                    other = app.add_device(type(ieee_mock)(b"other123"), 0x2345)
                    other.manufacturer = manufacturer
                    other.model = "TS0601"
                    other.add_endpoint(1)
                    isolated = (
                        DEVICE_REGISTRY.resolve(other).endpoints[1].tongou_keep_alive
                    )
                    isolated.start()
                    assert not isolated.get("keep_alive")
                    assert isolated.get("keep_alive_interval") == 20
                    await isolated.stop()
                elif expected:
                    await switch.async_turn_off()
            finally:
                await zha_meter.on_remove()
        finally:
            await db.shutdown()
