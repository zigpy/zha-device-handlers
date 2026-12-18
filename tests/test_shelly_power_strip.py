"""Tests for Shelly Power Strip LED controls and RPC transport."""

import asyncio
from contextlib import contextmanager
import json
from types import MethodType
from unittest.mock import patch

import pytest
from zha.application import Platform
from zha.application.platforms.light.const import ColorMode
from zha.quirks import DEVICE_REGISTRY
from zigpy.endpoint import Endpoint, Status as EndpointStatus
from zigpy.exceptions import ZigbeeException
from zigpy.zcl import ClusterType, foundation
from zigpy.zdo.types import NodeDescriptor

from tests.zha_helpers import _patch_cluster, join_device_from_diagnostics, zha_gateway
import zhaquirks
from zhaquirks.shelly.power_strip import rgb_to_xy, xy_to_rgb

zhaquirks.setup()


@pytest.fixture
def strip(zigpy_device_from_v2_quirk):
    """Use the real device's endpoints and custom profile."""
    device = zigpy_device_from_v2_quirk(
        "Shelly",
        "Power Strip",
        endpoint_ids=[1, 2, 3, 4, 239, 242],
        cluster_ids={
            **{
                i: {
                    6: ClusterType.Server,
                    0x0702: ClusterType.Server,
                    0x0B04: ClusterType.Server,
                }
                for i in range(1, 5)
            },
            239: {0xFC01: ClusterType.Server, 0xFC02: ClusterType.Server},
        },
    )
    device.endpoints[239].profile_id = 0xC001
    device.node_desc = NodeDescriptor(
        logical_type=1,
        complex_descriptor_available=0,
        user_descriptor_available=0,
        reserved=0,
        aps_flags=0,
        frequency_band=8,
        mac_capability_flags=0x8E,
        manufacturer_code=0x1490,
        maximum_buffer_size=82,
        maximum_incoming_transfer_size=82,
        server_mask=0,
        maximum_outgoing_transfer_size=82,
        descriptor_capability_field=0,
    )
    return device


@contextmanager
def capture_rpc(strip):
    """Capture real serialized ZCL requests at the radio boundary."""
    writes = []

    async def request(**kwargs):
        hdr, command = strip.endpoints[239].shelly_rpc.deserialize(kwargs["data"])
        assert hdr.command_id == foundation.GeneralCommand.Write_Attributes
        assert hdr.manufacturer == 0x1490
        assert kwargs["profile"] == 0xC001
        assert kwargs["cluster"] == 0xFC01
        assert kwargs["dst_ep"] == 239
        # RPC Data appends bytes. A lost response must not replay a fragment.
        assert kwargs["retries"] == 0
        writes.extend((a.attrid, a.value.value) for a in command.attributes)
        await asyncio.sleep(0)
        return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

    with patch.object(strip, "request", side_effect=request):
        yield writes


@pytest.fixture
def wire(strip):
    """Capture RPC writes from the unit-test device."""
    with capture_rpc(strip) as writes:
        yield writes


def messages(writes):
    """Reassemble RPC frames, checking framing independently of the sender."""
    result = []
    frame = ""
    remaining = 0
    for attrid, value in writes:
        if attrid == 1:
            assert remaining == 0, "RPC frames interleaved"
            remaining = value
            frame = ""
        else:
            assert attrid == 0
            assert 0 < len(value.encode()) <= 40
            frame += value
            remaining -= len(value.encode())
            assert remaining >= 0
            if remaining == 0:
                result.append(json.loads(frame))
    assert remaining == 0
    return result


async def test_rpc_serializes_and_chunks(strip, wire):
    """Send the length and JSON chunks on the Shelly manufacturer/profile."""
    rpc = strip.endpoints[239].shelly_rpc
    await rpc.send_rpc("POWERSTRIP_UI.SetConfig", {"config": {"leds": {"mode": "off"}}})
    assert rpc.get("data") is None
    assert rpc.get("tx_ctl") is None
    assert messages(wire) == [
        {
            "id": 1,
            "method": "POWERSTRIP_UI.SetConfig",
            "params": {"config": {"leds": {"mode": "off"}}},
        }
    ]


async def test_rpc_frames_do_not_interleave(strip, wire):
    """Concurrent callers cannot corrupt the device's single RPC buffer."""
    rpc = strip.endpoints[239].shelly_rpc
    await asyncio.gather(
        rpc.send_rpc("First", {"text": "żółw" * 25}),
        rpc.send_rpc("Second", {"text": "b" * 90}),
    )
    assert [m["method"] for m in messages(wire)] == ["First", "Second"]
    assert messages(wire)[0]["params"]["text"] == "żółw" * 25


@pytest.mark.parametrize("fail_at", [0, 1, 2])
async def test_rpc_failed_write_aborts_and_recovers(strip, fail_at):
    """Abort at the first rejection and reset framing on the next send."""
    rpc = strip.endpoints[239].shelly_rpc
    success = [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]
    failure = [[foundation.WriteAttributesStatusRecord(foundation.Status.FAILURE, 0)]]
    with patch.object(
        rpc, "write_attributes", side_effect=[success] * fail_at + [failure]
    ) as write:
        with pytest.raises(ZigbeeException):
            await rpc.send_rpc(
                "POWERSTRIP_UI.SetConfig", {"config": {"leds": {"mode": "off"}}}
            )
        assert write.call_count == fail_at + 1
    with patch.object(rpc, "write_attributes", return_value=success) as write:
        await rpc.send_rpc("Next", {})
        assert "tx_ctl" in write.call_args_list[0].args[0]


@pytest.mark.parametrize("mode,expected", [(0, "off"), (1, "switch"), (2, "power")])
async def test_led_mode(strip, wire, mode, expected):
    """Map the select option to the documented RPC indication mode."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes({"led_mode": mode})
    assert messages(wire)[0]["params"] == {"config": {"leds": {"mode": expected}}}
    assert leds.get("led_mode") == mode


@pytest.mark.parametrize("state", ["on", "off"])
async def test_rgb_preserves_other_channels_and_settings(strip, wire, state):
    """Changing a channel preserves its peers without rewriting other settings."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes(
        {f"led_{state}_red": 10, f"led_{state}_green": 20, f"led_{state}_blue": 30}
    )
    await leds.write_attributes({f"led_{state}_green": 75})
    assert messages(wire)[-1]["params"] == {
        "config": {"leds": {"colors": {"switch:0": {state: {"rgb": [10, 75, 30]}}}}}
    }
    assert leds.get(f"led_{state}_green") == 75


async def test_first_color_sets_unknown_channels_to_zero(strip, wire):
    """The first color edit defines the whole RGB value without invented readings."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    assert leds.get("led_on_red") is None
    await leds.write_attributes({"led_on_green": 100})
    assert messages(wire)[0]["params"] == {
        "config": {"leds": {"colors": {"switch:0": {"on": {"rgb": [0, 100, 0]}}}}}
    }
    assert [leds.get(f"led_on_{channel}") for channel in ("red", "green", "blue")] == [
        0,
        100,
        0,
    ]
    assert leds.get("led_on_brightness") is None
    assert leds.get("led_mode") is None


@pytest.mark.parametrize(
    "name,colors",
    [
        ("led_on_brightness", {"switch:0": {"on": {"brightness": 0}}}),
        ("led_off_brightness", {"switch:0": {"off": {"brightness": 0}}}),
        ("led_power_brightness", {"power": {"brightness": 0}}),
    ],
)
async def test_brightness_only_changes_brightness(strip, wire, name, colors):
    """Zero brightness is valid and must not overwrite colors or indication mode."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes({name: 0})
    assert messages(wire)[0]["params"] == {"config": {"leds": {"colors": colors}}}
    assert leds.get(name) == 0


@pytest.mark.parametrize(
    "name,value",
    [
        ("led_mode", 3),
        ("led_mode", -1),
        ("led_mode", 1.5),
        ("led_on_red", -1),
        ("led_on_green", 101),
        ("led_off_blue", 0.5),
        ("led_power_brightness", "50"),
        ("led_on_brightness", float("nan")),
    ],
)
async def test_invalid_settings_are_atomic(strip, wire, name, value):
    """Bad input prevents all writes, even when other values are valid."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    result = await leds.write_attributes({"led_off_brightness": 50, name: value})
    assert result[0][0].status == foundation.Status.INVALID_VALUE
    assert wire == []
    assert leds.get("led_off_brightness") is None


async def test_unknown_attribute_rejected(strip, wire):
    """Do not silently accept attributes that cannot be translated to RPC."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    with pytest.raises(KeyError):
        await leds.write_attributes({"not_an_led_setting": 1})
    assert wire == []


async def test_empty_settings_write_is_a_noop(strip, wire):
    """An empty update succeeds without sending RPC or changing saved settings."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes({"led_mode": 2, "led_power_brightness": 25})
    wire.clear()

    result = await leds.write_attributes({})

    assert result == [
        [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
    ]
    assert wire == []
    assert leds.get("led_mode") == 2
    assert leds.get("led_power_brightness") == 25


async def test_reads_and_configuration_are_local(strip, wire):
    """ZHA polling never sends unsupported RPC reads or fake cluster requests."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    assert await leds.read_attributes(["led_mode"]) == (
        {},
        {"led_mode": foundation.Status.FAILURE},
    )
    assert not leds.is_attribute_unsupported("led_mode")
    await leds.bind()
    await leds.configure_reporting("led_on_red", 0, 60, 1)
    assert wire == []
    await leds.write_attributes({"led_mode": 1})
    wire.clear()
    assert await leds.read_attributes(["led_mode"], allow_cache=False) == (
        {"led_mode": 1},
        {},
    )
    assert wire == []


async def test_failed_rpc_does_not_change_last_sent_values(strip, wire):
    """A failure cannot change the remembered RGB, including synthesized peers."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes({"led_on_red": 25})
    with (
        patch.object(strip, "request", side_effect=TimeoutError),
        pytest.raises(TimeoutError),
    ):
        await leds.write_attributes({"led_on_green": 99})
    assert [leds.get(f"led_on_{c}") for c in ("red", "green", "blue")] == [25, 0, 0]
    await leds.write_attributes({"led_on_blue": 50})
    assert messages(wire)[-1]["params"]["config"]["leds"]["colors"]["switch:0"]["on"][
        "rgb"
    ] == [25, 0, 50]


async def test_concurrent_color_changes_preserve_each_other(strip, wire):
    """Compose partial updates inside the lock, not from stale RGB snapshots."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await asyncio.gather(
        leds.write_attributes({"led_on_red": 100}),
        leds.write_attributes({"led_on_blue": 80}),
    )
    assert messages(wire)[-1]["params"]["config"]["leds"]["colors"]["switch:0"]["on"][
        "rgb"
    ] == [100, 0, 80]


async def test_attribute_ids_and_definitions_are_supported(strip, wire):
    """Support ZHA callers using any zigpy attribute identifier form."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes({0: 2, leds.AttributeDefs.led_power_brightness: 100})
    assert messages(wire)[0]["params"] == {
        "config": {"leds": {"mode": "power", "colors": {"power": {"brightness": 100}}}}
    }


async def test_led_controls_from_diagnostics():
    """Operate LEDs on the reported device without sending outlet commands."""
    async with zha_gateway() as gateway:
        device = await join_device_from_diagnostics(
            gateway, "shelly-power-strip.json", DEVICE_REGISTRY
        )
        strip = device.device
        endpoint = strip.endpoints[239]
        # The diagnostics helper stubs endpoint I/O; exercise actual serialization.
        endpoint.request = MethodType(Endpoint.request, endpoint)
        entities = list(device.platform_entities.values())
        mode = next(e for e in entities if e.PLATFORM == Platform.SELECT)
        light = next(e for e in entities if e.unique_id.endswith("led_off_color"))
        with capture_rpc(strip) as writes:
            await mode.async_select_option("Power")
            await light.async_turn_on(xy_color=(0.1724, 0.7468), brightness=51)
        assert messages(writes)[0]["params"] == {"config": {"leds": {"mode": "power"}}}
        assert messages(writes)[1]["params"] == {
            "config": {
                "leds": {
                    "mode": "switch",
                    "colors": {
                        "switch:0": {"off": {"rgb": [0, 100, 0], "brightness": 20}}
                    },
                }
            }
        }
        assert mode.current_option == "Switch"
        assert light.is_on
        assert light.brightness == 51


@pytest.fixture
async def palette_lights(strip, wire):
    """Discover the two palette lights without touching a physical radio."""
    for endpoint_id, endpoint in strip.endpoints.items():
        if endpoint_id == 0:
            continue
        endpoint.status = EndpointStatus.ZDO_INIT
        if endpoint_id in range(1, 5):
            endpoint.profile_id = 0x0104
            endpoint.device_type = 0x010A
        elif endpoint_id == 239:
            endpoint.device_type = 0x2001
        else:
            endpoint.profile_id = 0xA1E0
            endpoint.device_type = 0x0061
        for cluster in endpoint.in_clusters.values():
            if cluster.cluster_id != 0xFC10:
                _patch_cluster(cluster, {})
    async with zha_gateway() as gateway:
        strip._application = gateway.application_controller
        gateway.application_controller.devices[strip.ieee] = strip
        await gateway.async_device_initialized(strip)
        await gateway.async_block_till_done()
        device = gateway.get_device(strip.ieee)
        lights = {
            entity.unique_id.rsplit("-", 1)[-1]: entity
            for entity in device.platform_entities.values()
            if entity.PLATFORM == Platform.LIGHT
        }
        assert wire == [], "Discovery must not send LED settings"
        yield lights


async def test_color_picker_updates_one_palette_atomically(palette_lights, strip, wire):
    """A color plus brightness is one RPC and cannot change the other palette."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes(
        {
            "led_mode": 2,
            "led_off_red": 13,
            "led_off_green": 27,
            "led_off_blue": 42,
            "led_off_brightness": 14,
        }
    )
    wire.clear()
    light = palette_lights["led_on_color"]
    assert light.supported_color_modes == {ColorMode.XY}
    await light.async_turn_on(xy_color=(0.7006, 0.2993), brightness=128)
    assert messages(wire) == [
        {
            "id": 1,
            "method": "POWERSTRIP_UI.SetConfig",
            "params": {
                "config": {
                    "leds": {
                        "mode": "switch",
                        "colors": {
                            "switch:0": {"on": {"rgb": [100, 0, 0], "brightness": 50}}
                        },
                    }
                }
            },
        }
    ]
    assert light.is_on
    assert light.brightness == 128
    assert light.xy_color == pytest.approx((0.701, 0.299), abs=0.001)
    assert [
        leds.get(f"led_off_{name}") for name in ("red", "green", "blue", "brightness")
    ] == [13, 27, 42, 14]


async def test_palette_off_restores_brightness_and_syncs_sliders(
    palette_lights, strip, wire
):
    """Palette off is brightness zero; old controls and both lights stay in sync."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    light = palette_lights["led_off_color"]
    initial_brightness = light.brightness
    initial_color = light.xy_color
    assert initial_brightness is None
    assert initial_color is None
    await light.async_turn_on(xy_color=(0.1724, 0.7468), brightness=51)
    wire.clear()
    await light.async_turn_off()
    assert messages(wire)[0]["params"] == {
        "config": {"leds": {"colors": {"switch:0": {"off": {"brightness": 0}}}}}
    }
    assert not light.is_on
    assert light.brightness == 0
    await light.async_turn_on()
    assert light.brightness == 51
    await leds.write_attributes(
        {
            "led_off_red": 100,
            "led_off_green": 0,
            "led_off_blue": 0,
            "led_off_brightness": 40,
        }
    )
    assert light.brightness == 102
    assert light.xy_color == pytest.approx((0.701, 0.299), abs=0.001)
    await leds.write_attributes({"led_mode": 2})
    assert not light.is_on
    assert leds.get("led_on_brightness") is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"brightness": -1},
        {"brightness": 256},
        {"brightness": float("nan")},
        {"brightness": True},
        {"xy_color": (float("nan"), 0.3)},
        {"xy_color": (-0.1, 0.3)},
        {"xy_color": (1, 0.5)},
        {"xy_color": (0.1, 0)},
    ],
)
async def test_color_picker_rejects_invalid_values(palette_lights, wire, kwargs):
    """Reject invalid inputs before sending or caching settings."""
    with pytest.raises(ValueError):
        await palette_lights["led_on_color"].async_turn_on(**kwargs)
    assert wire == []


async def test_color_picker_failed_rpc_preserves_state(palette_lights, strip):
    """A rejected RPC cannot change the color, brightness or mode shown by HA."""
    light = palette_lights["led_on_color"]
    await light.async_turn_on(xy_color=(0.7006, 0.2993), brightness=51)
    before = light.state
    rpc = strip.endpoints[239].shelly_rpc
    with (
        patch.object(rpc, "send_rpc", side_effect=ZigbeeException("failed")),
        pytest.raises(ZigbeeException),
    ):
        await light.async_turn_on(xy_color=(0.1724, 0.7468), brightness=255)
    assert light.state == before


@pytest.mark.parametrize(
    "method,kwargs",
    [("async_turn_on", {"brightness": 255}), ("async_turn_off", {})],
)
async def test_color_picker_rejected_update_preserves_state(
    palette_lights, strip, wire, method, kwargs
):
    """Surface cluster rejection without publishing or saving a successful change."""
    light = palette_lights["led_on_color"]
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await light.async_turn_on(xy_color=(0.7006, 0.2993), brightness=51)
    await light.async_turn_off()
    await light.async_turn_on(brightness=102)
    before = light.state
    assert before.off_brightness == 51
    wire.clear()
    changes = []
    remove = light.subscribe_state(lambda event: changes.append(dict(event.state_diff)))
    changes.clear()

    async def reject_settings(build):
        # A cluster may reject prepared values by status rather than exception.
        build()
        return [
            [foundation.WriteAttributesStatusRecord(foundation.Status.INVALID_VALUE, 4)]
        ]

    try:
        with (
            patch.object(leds, "update_settings", side_effect=reject_settings),
            pytest.raises(ZigbeeException),
        ):
            await getattr(light, method)(**kwargs)
    finally:
        remove()

    assert light.state == before
    assert changes == []
    assert wire == []


async def test_color_picker_unsubscribes_on_remove(palette_lights, strip):
    """Removing a light must not leave callbacks attached to the LED cache."""
    light = palette_lights["led_on_color"]
    leds = strip.endpoints[239].in_clusters[0xFC10]
    with patch.object(light, "maybe_emit_state_changed_event") as changed:
        leds.update_attribute(1, 100)
        assert changed.called
        await light.on_remove()
        changed.reset_mock()
        leds.update_attribute(1, 50)
        changed.assert_not_called()


async def test_color_picker_zero_does_not_change_mode(palette_lights, strip, wire):
    """Brightness zero must not enable the other palette by selecting Switch."""
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes({"led_mode": 2})
    wire.clear()
    await palette_lights["led_on_color"].async_turn_on(brightness=0)
    assert messages(wire)[0]["params"] == {
        "config": {"leds": {"colors": {"switch:0": {"on": {"brightness": 0}}}}}
    }
    assert leds.get("led_mode") == 2


async def test_color_pickers_concurrent_updates_remain_separate(palette_lights, wire):
    """Simultaneous edits must remain complete, separate RPC frames."""
    await asyncio.gather(
        palette_lights["led_on_color"].async_turn_on(
            xy_color=(0.7006, 0.2993), brightness=51
        ),
        palette_lights["led_off_color"].async_turn_on(
            xy_color=(0.1724, 0.7468), brightness=102
        ),
    )
    frames = messages(wire)
    assert len(frames) == 2
    assert frames[0]["params"]["config"]["leds"]["colors"] == {
        "switch:0": {"on": {"rgb": [100, 0, 0], "brightness": 20}}
    }
    assert frames[1]["params"]["config"]["leds"]["colors"] == {
        "switch:0": {"off": {"rgb": [0, 100, 0], "brightness": 40}}
    }


@pytest.mark.parametrize(
    "rgb",
    [
        (100, 0, 0),
        (0, 100, 0),
        (0, 0, 100),
        (100, 100, 100),
        (100, 50, 25),
        (25, 50, 100),
    ],
)
def test_color_picker_color_roundtrip(rgb):
    """Primary, white and mixed colors must survive the native XY interface."""
    assert xy_to_rgb(rgb_to_xy(rgb)) == pytest.approx(rgb, abs=1)


async def test_palette_off_emits_remembered_brightness(palette_lights):
    """HA must receive the remembered brightness to restore it after restart."""
    light = palette_lights["led_on_color"]
    await light.async_turn_on(brightness=51)
    state = {}
    remove = light.subscribe_state(lambda event: state.update(event.state_diff))
    await light.async_turn_off()
    remove()
    assert state["off_brightness"] == 51


async def test_palette_concurrent_off_on_restores_brightness(palette_lights):
    """Rapidly enabling a palette after disabling it must leave it enabled."""
    light = palette_lights["led_on_color"]
    await light.async_turn_on(brightness=51)
    await asyncio.gather(light.async_turn_off(), light.async_turn_on())
    assert light.is_on
    assert light.brightness == 51


async def test_palette_on_reads_brightness_after_pending_slider_write(
    palette_lights, strip
):
    """A queued legacy brightness write cannot make a later turn-on stay off."""
    light = palette_lights["led_on_color"]
    await light.async_turn_on(brightness=51)
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await asyncio.gather(
        leds.write_attributes({"led_on_brightness": 0}), light.async_turn_on()
    )
    assert light.is_on
    assert light.brightness > 0


async def test_palette_black_color_can_be_restored(palette_lights, strip):
    """A scene may replay a black XY value published from the old RGB sliders."""
    light = palette_lights["led_on_color"]
    leds = strip.endpoints[239].in_clusters[0xFC10]
    await leds.write_attributes(
        {
            "led_mode": 1,
            "led_on_red": 0,
            "led_on_green": 0,
            "led_on_blue": 0,
            "led_on_brightness": 20,
        }
    )
    color = light.xy_color
    await light.async_turn_on(xy_color=color, brightness=light.brightness)
    assert light.xy_color == color == (0, 0)


async def test_color_picker_emits_only_complete_palette(palette_lights):
    """Home Assistant must never see intermediate RGB channels or brightness."""
    light = palette_lights["led_on_color"]
    await light.async_turn_on(xy_color=(0.7006, 0.2993), brightness=51)
    changes = []
    remove = light.subscribe_state(lambda event: changes.append(dict(event.state_diff)))
    changes.clear()  # Ignore the initial state delivered when subscribing.
    try:
        await light.async_turn_on(xy_color=(0.1724, 0.7468), brightness=128)
    finally:
        remove()
    assert len(changes) == 1
    assert changes[0]["brightness"] == 128
    assert changes[0]["xy_color"] == pytest.approx((0.1724, 0.7468), abs=0.001)


@pytest.mark.parametrize("write_fails", [False, True])
async def test_rpc_cancellation_waits_for_inflight_fragment(strip, write_fails):
    """A radio write surviving cancellation cannot overlap the next frame."""
    rpc = strip.endpoints[239].shelly_rpc
    fragment_started = asyncio.Event()
    release_fragment = asyncio.Event()
    sent = []
    in_flight = []

    async def write(attributes, **kwargs):
        async def radio_write():
            if "data" in attributes and not fragment_started.is_set():
                fragment_started.set()
                await release_fragment.wait()
                if write_fails:
                    raise ZigbeeException("Radio write failed after cancellation")
            sent.append(attributes)
            return [[foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]]

        task = asyncio.create_task(radio_write())
        in_flight.append(task)
        # The TI driver's submitted AF send also survives caller cancellation.
        return await asyncio.shield(task)

    with patch.object(rpc, "write_attributes", side_effect=write):
        first = asyncio.create_task(rpc.send_rpc("First", {"text": "x" * 100}))
        await fragment_started.wait()
        first.cancel()
        second = asyncio.create_task(rpc.send_rpc("Second", {}))
        await asyncio.sleep(0)
        first.cancel()  # Cancellation during cleanup must also retain the lock.
        await asyncio.sleep(0)
        waiting_for_fragment = not first.done()
        release_fragment.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        await asyncio.gather(*in_flight, return_exceptions=True)

    assert waiting_for_fragment
    assert list(sent[0]) == ["tx_ctl"]
    reset_index = 1 if write_fails else 2
    if not write_fails:
        assert list(sent[1]) == ["data"]  # Old data settles before reset.
    assert list(sent[reset_index]) == ["tx_ctl"]
    assert json.loads("".join(part["data"] for part in sent[reset_index + 1 :])) == {
        "id": 1,
        "method": "Second",
        "params": {},
    }


def test_color_picker_tiny_positive_y_does_not_overflow():
    """Finite chromaticity coordinates near the boundary remain convertible."""
    assert xy_to_rgb((0.1, 1e-310)) == (0, 0, 100)
