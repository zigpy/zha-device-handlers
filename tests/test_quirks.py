"""General quirk tests."""

from __future__ import annotations

import collections
import importlib
import json
import keyword
from pathlib import Path
import pkgutil
import sys
from unittest import mock

import pytest
from zha.quirks import DeviceRegistry
from zigpy import zcl
import zigpy.device
import zigpy.endpoint
import zigpy.profiles
import zigpy.types as t
from zigpy.zcl import foundation
import zigpy.zdo.types

import zhaquirks
from zhaquirks import const
import zhaquirks.bosch.motion
from zhaquirks.builder import QuirkBuilder
from zhaquirks.builder.metadata import ReportingConfig
import zhaquirks.centralite.cl_3310S
from zhaquirks.clusters import CustomCluster
from zhaquirks.const import (
    ARGS,
    COMMAND,
    COMMAND_MOVE,
    COMMAND_MOVE_COLOR_TEMP,
    COMMAND_MOVE_ON_OFF,
    COMMAND_MOVE_SATURATION,
    COMMAND_MOVE_TO_LEVEL_ON_OFF,
    COMMAND_MOVE_TO_SATURATION,
    COMMAND_STEP,
    COMMAND_STEP_COLOR_TEMP,
    COMMAND_STEP_HUE,
    COMMAND_STEP_ON_OFF,
    COMMAND_STEP_SATURATION,
    COMMAND_STOP,
    COMMAND_STOP_ON_OFF,
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MANUFACTURER,
    MODEL,
    MODELS_INFO,
    NODE_DESCRIPTOR,
    OUTPUT_CLUSTERS,
    PARAMS,
    PROFILE_ID,
    SKIP_CONFIGURATION,
)
from zhaquirks.device import CustomZigpyDevice
import zhaquirks.innr.innr_sp120_plug
import zhaquirks.konke
import zhaquirks.legacy as zq
from zhaquirks.legacy import CustomDevice
import zhaquirks.philips
from zhaquirks.xiaomi import XIAOMI_NODE_DESC
import zhaquirks.xiaomi.aqara.vibration_aq1
import zhaquirks.yale.realliving

zhaquirks.setup()

ALL_QUIRK_CLASSES = []
for manufacturer in zq.DEVICE_REGISTRY.registry_v1.values():
    for model_quirk_list in manufacturer.values():
        for quirk in model_quirk_list:
            if quirk in ALL_QUIRK_CLASSES:
                continue
            ALL_QUIRK_CLASSES.append(quirk)

del quirk, model_quirk_list, manufacturer


ALL_ZIGPY_CLUSTERS = frozenset(zcl.clusters.CLUSTERS_BY_NAME.values())


SIGNATURE_ALLOWED = {
    ENDPOINTS,
    MANUFACTURER,
    MODEL,
    MODELS_INFO,
    NODE_DESCRIPTOR,
}
SIGNATURE_EP_ALLOWED = {
    DEVICE_TYPE,
    INPUT_CLUSTERS,
    PROFILE_ID,
    OUTPUT_CLUSTERS,
}
SIGNATURE_REPLACEMENT_ALLOWED = {
    ENDPOINTS,
    MANUFACTURER,
    MODEL,
    NODE_DESCRIPTOR,
    SKIP_CONFIGURATION,
}


@pytest.mark.parametrize("quirk", ALL_QUIRK_CLASSES)
def test_quirk_replacements(quirk: CustomDevice) -> None:
    """Test all quirks have a replacement."""

    assert quirk.signature
    assert quirk.replacement

    assert quirk.replacement[ENDPOINTS]


@pytest.fixture
def raw_device() -> zigpy.device.Device:
    """Raw device."""
    app = mock.MagicMock()
    ieee = zigpy.types.EUI64.convert("11:22:33:44:55:66:77:88")
    nwk = 0x1234
    return zigpy.device.Device(app, ieee, nwk)


def test_dev_from_signature_incomplete_sig(raw_device: zigpy.device.Device) -> None:
    """Test device initialization from quirk's based on incomplete signature."""

    class BadSigNoSignature(zhaquirks.QuickInitDevice):
        pass

    with pytest.raises(AssertionError):
        BadSigNoSignature.from_signature(raw_device, model="test_model")

    class BadSigNoModel(zhaquirks.QuickInitDevice):
        signature = {
            MODELS_INFO: [("manufacturer_1", "model_1")],
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
            ENDPOINTS: {
                3: {
                    PROFILE_ID: zigpy.profiles.zha.PROFILE_ID,
                    DEVICE_TYPE: zigpy.profiles.zha.DeviceType.LEVEL_CONTROL_SWITCH,
                    INPUT_CLUSTERS: [1, 6],
                    OUTPUT_CLUSTERS: [0x19],
                }
            },
        }

    with pytest.raises(KeyError):
        BadSigNoModel.from_signature(raw_device)

    # require model in method, if none is present in signature
    BadSigNoModel.from_signature(raw_device, model="model_model")

    # require manufacturer, if no signature[MODELS_INFO]
    BadSigNoModel.signature.pop(MODELS_INFO)
    with pytest.raises(KeyError):
        BadSigNoModel.from_signature(raw_device, model="model_model")
    BadSigNoModel.signature[MANUFACTURER] = "some manufacturer"
    BadSigNoModel.from_signature(raw_device, model="model_model")

    ep_sig_complete = {
        PROFILE_ID: zigpy.profiles.zha.PROFILE_ID,
        DEVICE_TYPE: zigpy.profiles.zha.DeviceType.LEVEL_CONTROL_SWITCH,
        INPUT_CLUSTERS: [1, 6],
        OUTPUT_CLUSTERS: [0x19],
    }

    class BadSigIncompleteEp(zhaquirks.QuickInitDevice):
        signature = {
            MANUFACTURER: "manufacturer",
            MODEL: "model",
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
            ENDPOINTS: {3: {**ep_sig_complete}},
        }

    BadSigIncompleteEp.from_signature(raw_device)

    for missing_item in ep_sig_complete:
        incomplete_ep = {**ep_sig_complete}
        incomplete_ep.pop(missing_item)
        BadSigIncompleteEp.signature[ENDPOINTS][3] = incomplete_ep
        with pytest.raises(KeyError):
            BadSigIncompleteEp.from_signature(raw_device)


@pytest.mark.parametrize(
    "quirk_signature",
    (
        {
            ENDPOINTS: {
                1: {
                    PROFILE_ID: 11,
                    DEVICE_TYPE: 22,
                    INPUT_CLUSTERS: [0, 1, 4],
                    OUTPUT_CLUSTERS: [0, 6, 8, 768],
                }
            },
            MANUFACTURER: "manufacturer_3",
            MODEL: "model_3",
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
        },
        {
            ENDPOINTS: {
                2: {
                    PROFILE_ID: 33,
                    DEVICE_TYPE: 44,
                    INPUT_CLUSTERS: [0, 0x0201, 0x0402],
                    OUTPUT_CLUSTERS: [0x0019, 0x0401],
                },
                5: {
                    PROFILE_ID: 55,
                    DEVICE_TYPE: 66,
                    INPUT_CLUSTERS: [0, 6, 8],
                    OUTPUT_CLUSTERS: [0x0019, 0x0500],
                },
            },
            MANUFACTURER: "manufacturer_4",
            MODEL: "model_4",
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
        },
        {
            ENDPOINTS: {
                2: {
                    PROFILE_ID: 33,
                    DEVICE_TYPE: 44,
                    INPUT_CLUSTERS: [0, 0x0201, 0x0402],
                    OUTPUT_CLUSTERS: [0x0019, 0x0401],
                },
                5: {
                    PROFILE_ID: 55,
                    DEVICE_TYPE: 66,
                    INPUT_CLUSTERS: [0, 6, 8],
                    OUTPUT_CLUSTERS: [0x0019, 0x0500],
                },
            },
            MODELS_INFO: (("LUMI", "model_4"),),
            MODEL: "model_4",
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
        },
        {
            ENDPOINTS: {
                1: {
                    "profile_id": 260,
                    "device_type": 0x0100,
                    INPUT_CLUSTERS: [
                        0x0000,
                        0x0003,
                        0x0004,
                        0x0005,
                        0x0006,
                        0x0702,
                        0x0B05,
                    ],
                    OUTPUT_CLUSTERS: [0x000A, 0x0019],
                },
                2: {
                    "profile_id": 260,
                    "device_type": 0x0103,
                    INPUT_CLUSTERS: [0x0000, 0x0003, 0x0B05],
                    OUTPUT_CLUSTERS: [0x0003, 0x0006],
                },
            },
            MANUFACTURER: "manufacturer 5",
            MODEL: "model 5",
            NODE_DESCRIPTOR: XIAOMI_NODE_DESC,
        },
    ),
)
def test_dev_from_signature(
    raw_device: zigpy.device.Device, quirk_signature: dict
) -> None:
    """Test device initialization from quirk's based on signature."""

    class QuirkDevice(zhaquirks.QuickInitDevice):
        signature = quirk_signature

    device = QuirkDevice.from_signature(raw_device)
    assert device.status == zigpy.device.Status.ENDPOINTS_INIT
    if MANUFACTURER in quirk_signature:
        assert device.manufacturer == quirk_signature[MANUFACTURER]
    else:
        assert device.manufacturer == "LUMI"
    assert device.model == quirk_signature[MODEL]

    ep_signature = quirk_signature[ENDPOINTS]
    assert len(device.endpoints) == len(ep_signature) + 1  # ZDO endpoint
    for ep_id, ep_data in ep_signature.items():
        assert ep_id in device.endpoints
        ep = device.endpoints[ep_id]
        assert ep.status == zigpy.endpoint.Status.ZDO_INIT
        assert ep.profile_id == ep_data[PROFILE_ID]
        assert ep.device_type == ep_data[DEVICE_TYPE]
        assert list(ep.in_clusters) == ep_data[INPUT_CLUSTERS]
        assert list(ep.out_clusters) == ep_data[OUTPUT_CLUSTERS]


@pytest.mark.parametrize(
    "quirk",
    (q for q in ALL_QUIRK_CLASSES if issubclass(q, zhaquirks.QuickInitDevice)),
)
def test_quirk_quickinit(quirk: CustomDevice) -> None:
    """Make sure signature in QuickInit Devices have all required attributes."""

    if not issubclass(quirk, zhaquirks.QuickInitDevice):
        return

    assert quirk.signature.get(MODELS_INFO) or quirk.signature[MANUFACTURER]
    assert quirk.signature[NODE_DESCRIPTOR]
    assert quirk.signature[ENDPOINTS]
    for ep_id, ep_data in quirk.signature[ENDPOINTS].items():
        assert ep_id
        assert PROFILE_ID in ep_data
        assert DEVICE_TYPE in ep_data
        assert isinstance(ep_data[INPUT_CLUSTERS], list)
        assert isinstance(ep_data[OUTPUT_CLUSTERS], list)


@pytest.mark.parametrize(
    "quirk",
    ALL_QUIRK_CLASSES,
)
def test_signature(quirk: CustomDevice) -> None:
    """Make sure signature look sane for all custom devices."""

    def _check_range(cluster: zcl.Cluster) -> bool:
        for range in zcl.Cluster._registry_range:
            if range[0] <= cluster <= range[1]:
                return True
        return False

    # enforce new style of signature
    assert quirk.signature is not None
    assert ENDPOINTS in quirk.signature

    numeric = [eid for eid in quirk.signature if isinstance(eid, int)]  # type: ignore[unreachable]
    assert not numeric

    assert set(quirk.signature).issubset(SIGNATURE_ALLOWED)
    models_info = quirk.signature.get(MODELS_INFO)
    if models_info is not None:
        for manufacturer, model in models_info:
            if manufacturer is not None:
                assert isinstance(manufacturer, str)
                assert manufacturer
            if model is not None:
                assert isinstance(model, str)
                assert model

    for m_m in (MANUFACTURER, MODEL):
        value = quirk.signature.get(m_m)
        if value is not None:
            assert isinstance(value, str)
            assert value

    # Check that the signature data is OK
    ep_signature = quirk.signature[ENDPOINTS]
    for ep_id, ep_data in ep_signature.items():
        assert isinstance(ep_id, int)
        assert 0x01 <= ep_id <= 0xFE
        assert set(ep_data).issubset(SIGNATURE_EP_ALLOWED)
        for sig_attr in (DEVICE_TYPE, PROFILE_ID):
            value = ep_data.get(sig_attr)
            if value is not None:
                assert isinstance(value, int)
                assert 0x0000 <= value <= 0xFFFF
        for clusters_type in (INPUT_CLUSTERS, OUTPUT_CLUSTERS):
            clusters = ep_data.get(clusters_type)
            if clusters is not None:
                assert all(isinstance(cluster_id, int) for cluster_id in clusters)
                assert all(0 <= cluster_id <= 0xFFFF for cluster_id in clusters)

        for m_m in (MANUFACTURER, MODEL):
            value = ep_data.get(m_m)
            if value is not None:
                assert isinstance(value, str)
                assert value

    # Check that the replacement data is OK
    assert set(quirk.replacement).issubset(SIGNATURE_REPLACEMENT_ALLOWED)
    for ep_id, ep_data in quirk.replacement[ENDPOINTS].items():
        assert isinstance(ep_id, int)
        assert 0x01 <= ep_id <= 0xFE
        assert set(ep_data).issubset(SIGNATURE_EP_ALLOWED)

        for sig_attr in (DEVICE_TYPE, PROFILE_ID):
            value = ep_data.get(sig_attr)
            if value is not None:
                assert isinstance(value, int)
                assert 0x0000 <= value <= 0xFFFF

        for clusters_type in (INPUT_CLUSTERS, OUTPUT_CLUSTERS):
            clusters = ep_data.get(clusters_type, [])
            for cluster in clusters:
                if clusters is not None:
                    if isinstance(cluster, int):
                        assert cluster in zcl.Cluster._registry or _check_range(cluster)
                    else:
                        assert issubclass(cluster, zcl.Cluster)

        for m_m in (MANUFACTURER, MODEL):
            value = ep_data.get(m_m)
            if value is not None:
                assert isinstance(value, str)
                assert value

        node_desc = ep_data.get(NODE_DESCRIPTOR)
        if node_desc is not None:
            assert isinstance(node_desc, zigpy.zdo.types.NodeDescriptor)


@pytest.mark.parametrize(
    "quirk",
    [
        quirk_cls
        for quirk_cls in ALL_QUIRK_CLASSES
        if quirk_cls
        not in (
            # Some quirks do not yet have model info:
            zhaquirks.xbee.xbee_io.XBeeSensor,
            zhaquirks.xbee.xbee3_io.XBee3Sensor,
            zhaquirks.tuya.ts0201.MoesTemperatureHumidtySensorWithScreen,
            zhaquirks.smartthings.tag_v4.SmartThingsTagV4,
            zhaquirks.smartthings.multi.SmartthingsMultiPurposeSensor,
            zhaquirks.netvox.z308e3ed.Z308E3ED,
            zhaquirks.gledopto.soposhgu10.SoposhGU10,
        )
    ],
)
def test_signature_model_info_given(quirk: CustomDevice) -> None:
    """Verify that quirks have MODELS_INFO, MODEL or MANUFACTURER in their signature."""

    if (
        not quirk.signature.get(MODELS_INFO)
        and not quirk.signature.get(MODEL)
        and not quirk.signature.get(MANUFACTURER)
    ):
        pytest.fail(
            f"Quirk {quirk} does not have MODELS_INFO, MODEL or MANUFACTURER in its signature. "
            f"At least one of these is required."
        )


@pytest.mark.parametrize("quirk", ALL_QUIRK_CLASSES)
def test_quirk_importable(quirk: CustomDevice) -> None:
    """Ensure all quirks can be imported with a normal Python `import` statement."""

    path = f"{quirk.__module__}.{quirk.__name__}"
    assert all(
        m and m.isidentifier() and not keyword.iskeyword(m) for m in path.split(".")
    ), f"{path} is not importable"


def test_quirk_modules_importable() -> None:
    """Ensure every quirk module, including v2 quirks, can be imported with `import`."""

    invalid = [
        module.name
        for module in pkgutil.walk_packages(zhaquirks.__path__, "zhaquirks.")
        if not all(
            part.isidentifier() and not keyword.iskeyword(part)
            for part in module.name.split(".")
        )
    ]
    assert not invalid, f"Modules are not importable: {invalid}"


def test_quirk_loading_error(tmp_path: Path, caplog) -> None:
    """Ensure quirks silently fail to load."""

    custom_quirks = tmp_path / "custom_zha_quirks"
    custom_quirks.mkdir()

    (custom_quirks / "__init__.py").touch()

    (custom_quirks / "bosch").mkdir()
    (custom_quirks / "bosch/__init__.py").touch()

    # Syntax errors are swallowed
    (custom_quirks / "bosch/custom_quirk.py").write_text("1/")

    caplog.clear()
    zhaquirks.setup(custom_quirks_path=str(custom_quirks))
    assert (
        "Unexpected exception importing custom quirk 'bosch.custom_quirk'"
        in caplog.text
    )
    assert "SyntaxError" in caplog.text

    # And so are import errors
    (custom_quirks / "bosch/custom_quirk.py").write_text("from os import foobarbaz7")

    caplog.clear()
    zhaquirks.setup(custom_quirks_path=str(custom_quirks))
    assert (
        "Unexpected exception importing custom quirk 'bosch.custom_quirk'"
        in caplog.text
    )
    assert "cannot import name 'foobarbaz7' from 'os'" in caplog.text


CUSTOM_V1_QUIRK = '''
"""Custom v1 quirk."""

from zigpy.profiles import zha
from zigpy.zcl.clusters.general import Basic, OnOff

from zhaquirks.const import (
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MODELS_INFO,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
)
from zhaquirks.legacy import CustomDevice

ENDPOINT = {
    PROFILE_ID: zha.PROFILE_ID,
    DEVICE_TYPE: zha.DeviceType.NON_COLOR_CONTROLLER,
    INPUT_CLUSTERS: [Basic.cluster_id],
    OUTPUT_CLUSTERS: [OnOff.cluster_id],
}


class __NAME__(CustomDevice):
    """Custom remote."""

    signature = {MODELS_INFO: [__MODEL_INFO__], ENDPOINTS: {1: ENDPOINT}}
    replacement = {ENDPOINTS: {1: ENDPOINT}}
'''


def test_custom_quirk_registration_error(tmp_path: Path, caplog) -> None:
    """Ensure a custom quirk that fails to register is skipped."""

    custom_quirks = tmp_path / "custom_zha_quirks"
    custom_quirks.mkdir()

    # ZHA's registry rejects an entry without a manufacturer and a model
    (custom_quirks / "bad_remote.py").write_text(
        CUSTOM_V1_QUIRK.replace("__NAME__", "BadRemote").replace(
            "__MODEL_INFO__", "(None, None)"
        )
    )
    # The registry rejects the second model after indexing the first one
    (custom_quirks / "mixed_remote.py").write_text(
        CUSTOM_V1_QUIRK.replace("__NAME__", "MixedRemote").replace(
            "__MODEL_INFO__", '("custom", "MixedRemote"), (None, None)'
        )
    )
    (custom_quirks / "good_remote.py").write_text(
        CUSTOM_V1_QUIRK.replace("__NAME__", "GoodRemote").replace(
            "__MODEL_INFO__", '("custom", "GoodRemote")'
        )
    )

    try:
        caplog.clear()
        zhaquirks.setup(custom_quirks_path=str(custom_quirks))

        assert "Failed to register custom quirk" in caplog.text
        assert "must specify a manufacturer and/or model" in caplog.text

        labels = {entry.source.label for entry in zhaquirks.ZHA_DEVICE_REGISTRY}
        assert "GoodRemote" in labels
        assert "BadRemote" not in labels
        assert "MixedRemote" not in labels
    finally:
        # Purge the custom quirks again, so they don't leak into other tests. A failed
        # drain leaves its quirks queued, which would make the setup below raise too
        zhaquirks.PENDING_LEGACY_QUIRKS.clear()
        for path in custom_quirks.glob("*.py"):
            path.unlink()
        zhaquirks.setup(custom_quirks_path=str(custom_quirks))
        sys.modules.pop("good_remote", None)
        sys.modules.pop("bad_remote", None)
        sys.modules.pop("mixed_remote", None)


def test_register_pending_quirks_error_handling(
    monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    """Ensure only the custom quirk drain swallows registration failures."""

    def fail(cls: type) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(zhaquirks, "_legacy_quirk_to_registry_entry", fail)

    class Dummy:
        pass

    monkeypatch.setattr(zhaquirks, "PENDING_LEGACY_QUIRKS", [Dummy])

    # A built-in quirk failing to register is a bug in this repo and must stay loud
    with pytest.raises(ValueError, match="boom"):
        zhaquirks._register_pending_quirks()

    zhaquirks._register_pending_quirks(swallow_errors=True)
    assert "Failed to register custom quirk" in caplog.text
    assert not zhaquirks.PENDING_LEGACY_QUIRKS


def test_custom_quirk_loading(
    zigpy_device_from_quirk: CustomDevice, tmp_path: Path
) -> None:
    """Make sure custom quirks take priority over regular quirks."""

    device = zigpy_device_from_quirk(
        zhaquirks.bosch.motion.ISWZPR1WP13, apply_quirk=False
    )
    assert type(device) is zigpy.device.Device

    # Make sure our target quirk will load after we re-setup zhaquirks
    zhaquirks.setup()
    assert type(zq.get_device(device)) is zhaquirks.bosch.motion.ISWZPR1WP13

    custom_quirks = tmp_path / "custom_zha_quirks"
    custom_quirks.mkdir()

    # Make our own custom quirk
    (custom_quirks / "__init__.py").touch()

    (custom_quirks / "bosch").mkdir()
    (custom_quirks / "bosch/__init__.py").touch()
    (custom_quirks / "bosch/custom_quirk.py").write_text(
        '''
"""Device handler for Bosch motion sensors."""
from zigpy.profiles import zha
from zhaquirks.legacy import CustomDevice
from zigpy.zcl.clusters.general import Basic, Identify, Ota, PollControl
from zigpy.zcl.clusters.homeautomation import Diagnostic
from zigpy.zcl.clusters.measurement import TemperatureMeasurement
from zigpy.zcl.clusters.security import IasZone

from zhaquirks import PowerConfigurationCluster

from zhaquirks.bosch import BOSCH
from zhaquirks.const import (
    DEVICE_TYPE,
    ENDPOINTS,
    INPUT_CLUSTERS,
    MODELS_INFO,
    OUTPUT_CLUSTERS,
    PROFILE_ID,
)

class TestReplacementISWZPR1WP13(CustomDevice):
    """Custom device representing Bosch motion sensors."""

    signature = {
        #  <SimpleDescriptor endpoint=1 profile=260 device_type=1026
        #  device_version=0
        #  input_clusters=[0, 1, 3, 1026, 1280, 32, 2821]
        #  output_clusters=[25]>
        MODELS_INFO: [(BOSCH, "ISW-ZPR1-WP13")],
        ENDPOINTS: {
            5: {
                PROFILE_ID: zha.PROFILE_ID,
                DEVICE_TYPE: zha.DeviceType.IAS_ZONE,
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    PowerConfigurationCluster.cluster_id,
                    Identify.cluster_id,
                    PollControl.cluster_id,
                    TemperatureMeasurement.cluster_id,
                    IasZone.cluster_id,
                    Diagnostic.cluster_id,
                ],
                OUTPUT_CLUSTERS: [Ota.cluster_id],
            }
        },
    }

    replacement = {
        ENDPOINTS: {
            5: {
                INPUT_CLUSTERS: [
                    Basic.cluster_id,
                    PowerConfigurationCluster.cluster_id,
                    Identify.cluster_id,
                    PollControl.cluster_id,
                    TemperatureMeasurement.cluster_id,
                    IasZone.cluster_id,
                    Diagnostic.cluster_id,
                ],
                OUTPUT_CLUSTERS: [Ota.cluster_id],
            }
        }
    }
'''
    )

    zhaquirks.setup(custom_quirks_path=str(custom_quirks))

    assert not isinstance(zq.get_device(device), zhaquirks.bosch.motion.ISWZPR1WP13)
    assert type(zq.get_device(device)).__name__ == "TestReplacementISWZPR1WP13"

    # The custom quirk must also resolve through ZHA's runtime registry, not only the
    # legacy `get_device` path: the two are drained separately during `setup()`, and a
    # custom quirk imported after the initial drain must still reach ZHA's registry.
    resolved = zhaquirks.ZHA_DEVICE_REGISTRY.resolve(device)
    assert type(resolved).__name__ == "TestReplacementISWZPR1WP13"


def test_zigpy_custom_cluster_pollution() -> None:
    """Ensure all quirks subclass `CustomCluster`."""
    non_zigpy_clusters = {
        cluster
        for cluster in zcl.Cluster._registry.values()
        if not cluster.__module__.startswith("zigpy.")
    }

    if non_zigpy_clusters:
        raise RuntimeError(
            f"Custom clusters must subclass `CustomCluster`: {non_zigpy_clusters}"
        )


@pytest.mark.parametrize(
    "module_name",
    sorted({q.__module__ for q in ALL_QUIRK_CLASSES}),
)
def test_no_module_level_device_automation_triggers(module_name: str) -> None:
    """Ensure no quirk module has a module-level `device_automation_triggers` dict."""

    mod = importlib.import_module(module_name)
    assert not hasattr(mod, "device_automation_triggers")


@pytest.mark.parametrize("quirk", ALL_QUIRK_CLASSES)
def test_migrated_lighting_automation_triggers(quirk: CustomDevice) -> None:
    """Ensure quirks with lighting or level control clusters are using PARAMS."""

    if not hasattr(quirk, "device_automation_triggers"):
        return

    for event in quirk.device_automation_triggers.values():
        if COMMAND not in event:
            continue

        command = event[COMMAND]

        # We only consider lighting commands for now
        if command in (
            COMMAND_MOVE_SATURATION,
            COMMAND_MOVE_TO_SATURATION,
            COMMAND_MOVE_COLOR_TEMP,
            COMMAND_STEP_HUE,
            COMMAND_STEP_SATURATION,
            COMMAND_STEP_COLOR_TEMP,
        ):
            cluster = zcl.clusters.lighting.Color
        elif command in (
            COMMAND_MOVE,
            COMMAND_MOVE_ON_OFF,
            COMMAND_STEP,
            COMMAND_STEP_ON_OFF,
            COMMAND_STOP,
            COMMAND_STOP_ON_OFF,
            COMMAND_MOVE_TO_LEVEL_ON_OFF,
        ):
            cluster = zcl.clusters.general.LevelControl
        else:
            continue

        if ARGS in event:
            raise ValueError(f"ARGS should be migrated to PARAMS: {command!r}")
        elif PARAMS not in event:
            continue

        schema = cluster.commands_by_name[command].schema
        schema(**event[PARAMS])


KNOWN_DUPLICATE_TRIGGERS = {
    zhaquirks.aurora.aurora_dimmer.AuroraDimmerBatteryPowered: [
        [
            # XXX: why is this constant defined in the module?
            (zhaquirks.aurora.aurora_dimmer.COLOR_UP, const.RIGHT),
            (zhaquirks.aurora.aurora_dimmer.COLOR_UP, const.LEFT),
        ],
        [
            (zhaquirks.aurora.aurora_dimmer.COLOR_DOWN, const.RIGHT),
            (zhaquirks.aurora.aurora_dimmer.COLOR_DOWN, const.LEFT),
        ],
    ],
    zhaquirks.paulmann.fourbtnremote.PaulmannRemote4Btn: [
        [
            (const.LONG_RELEASE, const.BUTTON_1),
            (const.LONG_RELEASE, const.BUTTON_2),
        ],
        [
            (const.LONG_RELEASE, const.BUTTON_3),
            (const.LONG_RELEASE, const.BUTTON_4),
        ],
    ],
}


# XXX: Test does not handle v2 quirks
@pytest.mark.parametrize(
    "quirk",
    [q for q in ALL_QUIRK_CLASSES if getattr(q, "device_automation_triggers", None)],
)
def test_quirk_device_automation_triggers_unique(quirk):
    """Ensure all quirks have unique device automation triggers."""

    events = collections.defaultdict(list)

    for trigger, event in quirk.device_automation_triggers.items():
        # XXX: Dictionary objects are not hashable
        frozen_event = json.dumps(event, sort_keys=True)
        events[frozen_event].append((trigger, event))

    for triggers_and_events in events.values():
        triggers = [trigger for trigger, _ in triggers_and_events]

        if len(triggers_and_events) > 1:
            if (
                quirk in KNOWN_DUPLICATE_TRIGGERS
                and triggers in KNOWN_DUPLICATE_TRIGGERS[quirk]
            ):
                fail_func = pytest.xfail
            else:
                fail_func = pytest.fail

            triggers_text = "\n".join(
                [f" * {event} <- {trigger}" for trigger, event in triggers_and_events]
            )
            fail_func(f"Triggers are not unique for {quirk}:\n{triggers_text}")


@pytest.mark.parametrize(
    "quirk",
    [
        quirk_cls
        for quirk_cls in ALL_QUIRK_CLASSES
        if quirk_cls
        not in (
            zhaquirks.xbee.xbee_io.XBeeSensor,
            zhaquirks.xbee.xbee3_io.XBee3Sensor,
        )
    ],
)
def test_attributes_updated_not_replaced(quirk: CustomDevice) -> None:
    """Verify no quirks subclass a ZCL cluster but delete its attributes list."""

    base_cluster_attrs_name = {}
    base_cluster_attrs_id = {}

    for cluster in zcl.clusters.CLUSTERS_BY_NAME.values():
        assert cluster.ep_attribute not in base_cluster_attrs_name
        base_cluster_attrs_name[cluster.ep_attribute] = set(
            cluster.attributes_by_name.keys()
        )
        base_cluster_attrs_id[cluster.cluster_id] = set(
            cluster.attributes_by_name.keys()
        )

    for ep_data in quirk.replacement[ENDPOINTS].values():
        for cluster in ep_data.get(INPUT_CLUSTERS, []) + ep_data.get(
            OUTPUT_CLUSTERS, []
        ):
            if (
                isinstance(cluster, int)
                or not issubclass(cluster, zcl.Cluster)
                or cluster in ALL_ZIGPY_CLUSTERS
            ):
                continue

            assert issubclass(cluster, CustomCluster)

            # Check if attributes match based on cluster endpoint attribute
            if not (
                base_cluster_attrs_name.get(cluster.ep_attribute, set())
                <= set(cluster.attributes_by_name.keys())
            ):
                missing_attrs = base_cluster_attrs_name[cluster.ep_attribute] - set(
                    cluster.attributes_by_name.keys()
                )

                # A few are expected to fail and are handled by ZHA
                if cluster not in (
                    zhaquirks.centralite.cl_3310S.SmartthingsRelativeHumidityCluster,
                ):
                    pytest.fail(
                        f"Cluster {cluster} with endpoint name {cluster.ep_attribute!r}"
                        f" does not contain all named attributes: {missing_attrs}"
                    )

            # Check if attributes match based on cluster ID
            if not (
                base_cluster_attrs_id.get(cluster.cluster_id, set())
                <= set(cluster.attributes_by_name.keys())
            ):
                missing_attrs = base_cluster_attrs_id[cluster.cluster_id] - set(
                    cluster.attributes_by_name.keys()
                )

                # A few are expected to fail and are handled by ZHA
                if cluster not in (
                    zhaquirks.konke.KonkeOnOffCluster,
                    zhaquirks.xiaomi.aqara.vibration_aq1.VibrationAQ1.MultistateInputCluster,
                ):
                    pytest.fail(
                        f"Cluster {cluster} with endpoint ID 0x{cluster.cluster_id:04X}"
                        f" does not contain all named attributes: {missing_attrs}"
                    )

            base_clusters = set(cluster.__mro__) & ALL_ZIGPY_CLUSTERS

            # Completely custom cluster
            if len(base_clusters) == 0:
                continue
            elif len(base_clusters) > 1:
                pytest.fail(f"Cluster has more than one zigpy base class: {cluster}")

            base_cluster = list(base_clusters)[0]

            # Ensure the attribute IDs are extended
            base_attr_ids = set(base_cluster.attributes)
            quirk_attr_ids = set(cluster.attributes)

            if not base_attr_ids <= quirk_attr_ids:
                pytest.fail(
                    f"Cluster {cluster} deletes parent class's attributes instead of"
                    f" extending them: {base_attr_ids - quirk_attr_ids}"
                )

            # Ensure the attribute names are extended
            base_attr_names = {a.name for a in base_cluster.attributes.values()}
            quirk_attr_names = {a.name for a in cluster.attributes.values()}

            if not base_attr_names <= quirk_attr_names and cluster not in (
                # XXX: Test to be updated for mf-attributes with same ID as ZCL ones
                zhaquirks.philips.PhilipsOccupancySensing,
            ):
                pytest.fail(
                    f"Cluster {cluster} deletes parent class's attributes instead of"
                    f" extending them: {base_attr_names - quirk_attr_names}"
                )


@pytest.mark.parametrize("quirk", ALL_QUIRK_CLASSES)
def test_no_duplicate_clusters(quirk: CustomDevice) -> None:
    """Verify no quirks contain clusters with duplicate cluster ids in the replacement."""

    def check_for_duplicate_cluster_ids(clusters) -> None:
        used_cluster_ids = set()

        for cluster in clusters:
            if isinstance(cluster, int):
                cluster_id = cluster
            else:
                cluster_id = cluster.cluster_id

            if cluster_id in used_cluster_ids:
                pytest.fail(
                    f"Cluster ID 0x{cluster_id:04X} is used more than once in the"
                    f" replacement for endpoint {ep_id} in {quirk}"
                )
            used_cluster_ids.add(cluster_id)

    for ep_id, ep_data in quirk.replacement[ENDPOINTS].items():  # noqa: B007
        check_for_duplicate_cluster_ids(ep_data.get(INPUT_CLUSTERS, []))
        check_for_duplicate_cluster_ids(ep_data.get(OUTPUT_CLUSTERS, []))


@pytest.mark.parametrize(
    "quirk",
    [
        quirk_cls
        for quirk_cls in ALL_QUIRK_CLASSES
        if quirk_cls
        not in (
            # -- Tuya devices --
            # remove duplicated OnOff from input cluster (Tuya remotes):
            zhaquirks.tuya.ts004f.TuyaSmartRemote004F,
            zhaquirks.tuya.ts004f.TuyaSmartRemote004FROK,
            zhaquirks.tuya.ts004f.TuyaSmartRemote004FDMS,
            zhaquirks.tuya.ts004f.TuyaSmartRemote004FSK,
            zhaquirks.tuya.ts004f.TuyaSmartRemote004FSK_v2,
            # swap OnOff from input to output cluster (Tuya remotes):
            zhaquirks.tuya.ts0041.TuyaSmartRemote0041TOPlusA,
            zhaquirks.tuya.ts0041.TuyaSmartRemote0041TOPlusB,
            zhaquirks.tuya.ts0042.TuyaSmartRemote0042TOPlusA,
            zhaquirks.tuya.ts0043.TuyaSmartRemote0043TOPlusB,
            zhaquirks.tuya.ts0043.TuyaSmartRemote0043TOPlusC,
            zhaquirks.tuya.ts0044.TuyaSmartRemote0044TOPlusB,
            zhaquirks.tuya.ts0046.TuyaSmartRemote0046,
            # swap TuyaZBExternalSwitchTypeCluster input to output cluster (Tuya plug):
            zhaquirks.tuya.ts011f_plug.Plug_v6,
            #
            # -- Xiaomi/Aqara devices --
            # swap OnOff from input to output cluster (binary sensor):
            zhaquirks.xiaomi.aqara.magnet_aq2.MagnetAQ2,
            # swap OnOff from input to output cluster (Aqara remotes):
            zhaquirks.xiaomi.aqara.sensor_switch_aq3.SwitchAQ3,
            zhaquirks.xiaomi.aqara.switch_aq2.SwitchAQ2,
            # remove MultistateInput output cluster (Xiaomi cube):
            zhaquirks.xiaomi.aqara.cube.Cube,
            zhaquirks.xiaomi.aqara.cube_aqgl01.CubeAQGL01,
            # also add OTA input cluster (Aqara cube):
            zhaquirks.xiaomi.aqara.cube_aqgl01.CubeCAGL02,
            # remove custom Xiaomi output cluster (E1 curtain driver):
            zhaquirks.xiaomi.aqara.driver_curtain_e1.DriverE1,
            # remove random AnalogInput input cluster (Aqara remote + temp sensor):
            zhaquirks.xiaomi.aqara.remote_b186acn01.RemoteB186ACN01,
            zhaquirks.xiaomi.aqara.remote_b186acn01.Remote86SW1,
            zhaquirks.xiaomi.aqara.remote_b286acn01.RemoteB286ACN01,
            zhaquirks.xiaomi.aqara.remote_b286acn01.Remote86SW2,
            zhaquirks.xiaomi.mija.sensor_ht.Weather,
            # remove Time input cluster (Aqara switch):
            zhaquirks.xiaomi.aqara.switch_t1.SwitchT1Alt2,
            zhaquirks.xiaomi.aqara.switch_t1.SwitchT1,
            # remove OnOff output cluster (Aqara switch):
            zhaquirks.xiaomi.aqara.switch_t1.SwitchT1Alt3,
            # remove OTA input cluster (Aqara remote + motion sensor):
            zhaquirks.xiaomi.mija.motion.Motion,
            zhaquirks.xiaomi.mija.sensor_switch.MijaButton,
            # remove a bunch of incorrect output clusters (LUMI/Keen temp sensor):
            zhaquirks.keenhome.weather.TemperatureHumidtyPressureSensor,
            # this just exposed all ZCL clusters, remove a lot (Aqara light):
            zhaquirks.xiaomi.aqara.light_aqcn2.LightAqcn02,
            # DoorLock cluster that's actually a MultistateInput cluster
            # removed as output cluster (Aqara vibration sensor):
            zhaquirks.xiaomi.aqara.vibration_aq1.VibrationAQ1,
            #
            # -- IKEA devices --
            # removes Group input cluster (IKEA remote):
            zhaquirks.ikea.twobtnremote.IkeaRodretRemote2BtnNew,
            zhaquirks.ikea.somrigsmartbtn.IkeaSomrigSmartButton,
            # remove WindowCovering input cluster (IKEA remote):
            zhaquirks.ikea.twobtnremote.IkeaTradfriRemote2BtnZLL,
            #
            # -- other devices --
            # adds DoorLock cluster to output clusters (Yale door locks):
            zhaquirks.yale.realliving.YRD210PBDB220TSLL,
            zhaquirks.yale.realliving.YRD220240TSDB,
            # remove LevelControl input cluster (Adurolight remote):
            zhaquirks.aduro.adurolightncc.AdurolightNCC,
            # add a bunch of output clusters (Zhongxing motion sensor):
            zhaquirks.zhongxing.motion.SN10ZW,
            # remove Tuya clusters from input and output clusters (ZLinky):
            zhaquirks.lixee.zlinky.ZLinkyTICFWV14,
            zhaquirks.lixee.zlinky.ZLinkyTICFWV15,
        )
    ],
)
def test_suspicious_cluster_moves(quirk: CustomDevice) -> None:
    """Verify that no quirks do suspicious moves or copy/pastes of clusters."""
    for ep_id, ep_data in quirk.replacement[ENDPOINTS].items():
        # Originals
        orig_in_clusters = set(
            quirk.signature.get(ENDPOINTS, {}).get(ep_id, {}).get(INPUT_CLUSTERS, [])
        )
        orig_out_clusters = set(
            quirk.signature.get(ENDPOINTS, {}).get(ep_id, {}).get(OUTPUT_CLUSTERS, [])
        )

        # New
        new_in_clusters = {
            cluster if isinstance(cluster, int) else cluster.cluster_id
            for cluster in ep_data.get(INPUT_CLUSTERS, [])
        }
        new_out_clusters = {
            cluster if isinstance(cluster, int) else cluster.cluster_id
            for cluster in ep_data.get(OUTPUT_CLUSTERS, [])
        }

        added_in_clusters = set(new_in_clusters) - set(orig_in_clusters)
        added_out_clusters = set(new_out_clusters) - set(orig_out_clusters)

        removed_in_clusters = set(orig_in_clusters) - set(new_in_clusters)
        removed_out_clusters = set(orig_out_clusters) - set(new_out_clusters)

        # Moved clusters
        in_clusters_moved_to_out = added_out_clusters & removed_in_clusters
        out_clusters_moved_to_in = added_in_clusters & removed_out_clusters

        if in_clusters_moved_to_out:
            pytest.fail(
                f"Quirk {quirk!r} moved input to output cluster on EP {ep_id}: {in_clusters_moved_to_out!r}"
            )

        if out_clusters_moved_to_in:
            pytest.fail(
                f"Quirk {quirk!r} moved output to input cluster on EP {ep_id}: {out_clusters_moved_to_in!r}"
            )

        # Mirrored clusters
        out_mirrored_to_in = added_in_clusters & orig_out_clusters
        in_mirrored_to_out = added_out_clusters & orig_in_clusters

        if out_mirrored_to_in:
            pytest.fail(
                f"Quirk {quirk!r} mirrored output to input cluster on EP {ep_id}: {out_mirrored_to_in!r}"
            )

        if in_mirrored_to_out:
            pytest.fail(
                f"Quirk {quirk!r} mirrored input to output cluster on EP {ep_id}: {in_mirrored_to_out!r}"
            )

        # Removed clusters where one exists of the opposite type
        removed_duplicate_in_clusters = removed_in_clusters & orig_out_clusters
        removed_duplicate_out_clusters = removed_out_clusters & orig_in_clusters

        if removed_duplicate_in_clusters:
            pytest.fail(
                f"Quirk {quirk!r} removed input cluster that has output cluster with same ID on EP {ep_id}: {removed_duplicate_in_clusters!r}"
            )

        if removed_duplicate_out_clusters:
            pytest.fail(
                f"Quirk {quirk!r} removed output cluster that has input cluster with same ID on EP {ep_id}: {removed_duplicate_out_clusters!r}"
            )


@pytest.mark.parametrize("use_builder_constants", [False, True])
async def test_custom_cluster_constant_attributes_supported(
    device_mock, use_builder_constants: bool
) -> None:
    """Ensure constant attributes are never reported as unsupported."""
    registry = DeviceRegistry()

    class TestCluster(CustomCluster):
        """Test cluster."""

        cluster_id = 0x1234

        class AttributeDefs(foundation.BaseAttributeDefs):
            """Attribute definitions."""

            constant_attr = foundation.ZCLAttributeDef(id=1, type=t.uint8_t)
            device_attr = foundation.ZCLAttributeDef(id=2, type=t.uint8_t)

    if use_builder_constants:
        (
            QuirkBuilder(device_mock.manufacturer, device_mock.model)
            .adds(
                TestCluster,
                constant_attributes={TestCluster.AttributeDefs.constant_attr: 10},
            )
            .add_to_registry(registry)
        )
    else:
        TestCluster._CONSTANT_ATTRIBUTES = {
            TestCluster.AttributeDefs.constant_attr.id: 10
        }
        (
            QuirkBuilder(device_mock.manufacturer, device_mock.model)
            .adds(TestCluster)
            .add_to_registry(registry)
        )

    device = registry.resolve(device_mock)
    cluster = device.endpoints[1].in_clusters[TestCluster.cluster_id]
    assert isinstance(cluster, TestCluster)

    constant_attr = TestCluster.AttributeDefs.constant_attr
    device_attr = TestCluster.AttributeDefs.device_attr

    # the device marked both attributes unsupported before the quirk was applied
    cluster._attr_cache.mark_unsupported(constant_attr)
    cluster._attr_cache.mark_unsupported(device_attr)

    # the constant is still supported, like `get()` still returns it
    for attr in (constant_attr, constant_attr.id, constant_attr.name):
        assert not cluster.is_attribute_unsupported(attr)
    assert cluster.get(constant_attr.name) == 10

    # attributes without a constant still follow the device
    assert cluster.is_attribute_unsupported(device_attr)

    # unknown attributes are left to zigpy
    with pytest.raises(KeyError):
        cluster.is_attribute_unsupported("unknown_attr")


async def test_local_data_cluster(device_mock) -> None:
    """Ensure reading attributes from a LocalDataCluster works as expected."""
    registry = DeviceRegistry()

    class TestLocalCluster(zhaquirks.LocalDataCluster):
        """Test cluster."""

        cluster_id = 0x1234
        _CONSTANT_ATTRIBUTES = {1: 10}
        _DEFAULT_VALUES = {3: 42}
        _VALID_ATTRIBUTES = [2]

        class AttributeDefs(foundation.BaseAttributeDefs):
            """Attribute definitions."""

            constant_attr = foundation.ZCLAttributeDef(id=1, type=t.uint8_t)
            valid_attr = foundation.ZCLAttributeDef(id=2, type=t.uint8_t)
            default_attr = foundation.ZCLAttributeDef(id=3, type=t.uint8_t)

    (
        QuirkBuilder(device_mock.manufacturer, device_mock.model)
        .adds(TestLocalCluster)
        .add_to_registry(registry)
    )
    device = registry.resolve(device_mock)
    cluster = device.endpoints[1].in_clusters[0x1234]
    assert isinstance(cluster, TestLocalCluster)

    events = []
    cluster.on_event(zcl.AttributeReadEvent.event_type, events.append)

    # reading constant attribute works, without caching or emitting it
    assert await cluster.read_attributes([1]) == ({1: 10}, {})
    assert 1 not in cluster._attr_cache
    assert events == []

    # reading valid attribute returns None with success status
    assert await cluster.read_attributes([2]) == ({2: None}, {})

    # reading default value attribute returns the default
    assert await cluster.read_attributes([3]) == ({3: 42}, {})

    # get() returns default value when no cached value exists
    assert cluster.get(3) == 42
    assert cluster.get("default_attr") == 42

    # get() returns cached value over default value
    cluster._update_attribute(3, 99)
    assert await cluster.read_attributes([3]) == ({3: 99}, {})
    assert cluster.get(3) == 99
    assert cluster.get("default_attr") == 99

    # get() returns constant attribute
    assert cluster.get(1) == 10
    assert cluster.get("constant_attr") == 10

    # get() returns provided default for unknown attributes
    assert cluster.get(0xFF, 123) == 123
    # valid attribute with no cached value and no default value returns None
    assert cluster.get(2) is None

    # bind/unbind/configure_reporting are no-ops that return success
    assert await cluster.bind() == (foundation.Status.SUCCESS,)
    assert await cluster.unbind() == (foundation.Status.SUCCESS,)

    configure_rsp = await cluster.configure_reporting(
        cluster.AttributeDefs.constant_attr, 0, 300, 1
    )
    assert (
        configure_rsp[cluster.AttributeDefs.constant_attr] == foundation.Status.SUCCESS
    )

    configure_rsp = await cluster.configure_reporting_multiple(
        {
            cluster.AttributeDefs.constant_attr: ReportingConfig(
                min_interval=0, max_interval=300, reportable_change=1
            ),
        }
    )
    assert (
        configure_rsp[cluster.AttributeDefs.constant_attr] == foundation.Status.SUCCESS
    )


@pytest.mark.parametrize("use_builder_constants", [False, True])
async def test_custom_cluster_constant_attributes_not_cached(
    device_mock, use_builder_constants: bool
) -> None:
    """Ensure constant attributes are served on read without being cached."""
    registry = DeviceRegistry()

    class TestCluster(CustomCluster):
        """Test cluster."""

        cluster_id = 0x1234

        class AttributeDefs(foundation.BaseAttributeDefs):
            """Attribute definitions."""

            constant_attr = foundation.ZCLAttributeDef(id=1, type=t.uint8_t)
            device_attr = foundation.ZCLAttributeDef(id=2, type=t.uint8_t)

    if use_builder_constants:
        (
            QuirkBuilder(device_mock.manufacturer, device_mock.model)
            .adds(
                TestCluster,
                constant_attributes={TestCluster.AttributeDefs.constant_attr: 10},
            )
            .add_to_registry(registry)
        )
    else:
        TestCluster._CONSTANT_ATTRIBUTES = {
            TestCluster.AttributeDefs.constant_attr.id: 10
        }
        (
            QuirkBuilder(device_mock.manufacturer, device_mock.model)
            .adds(TestCluster)
            .add_to_registry(registry)
        )

    device = registry.resolve(device_mock)
    cluster = device.endpoints[1].in_clusters[TestCluster.cluster_id]
    assert isinstance(cluster, TestCluster)

    constant_attr = TestCluster.AttributeDefs.constant_attr
    device_attr = TestCluster.AttributeDefs.device_attr

    events = []
    for event_type in (
        zcl.AttributeReadEvent.event_type,
        zcl.AttributeUpdatedEvent.event_type,
    ):
        cluster.on_event(event_type, events.append)

    rsp = [
        [
            foundation.ReadAttributeRecord(
                attrid=device_attr.id,
                status=foundation.Status.SUCCESS,
                value=foundation.TypeValue(type=None, value=t.uint8_t(5)),
            )
        ]
    ]

    with mock.patch.object(
        cluster, "_read_attributes", mock.AsyncMock(return_value=rsp)
    ) as read_mock:
        success, failure = await cluster.read_attributes(
            [constant_attr.name, device_attr.name]
        )

    # only the non-constant attribute is read from the device
    assert read_mock.call_count == 1
    assert read_mock.mock_calls[0].args[0] == [device_attr.id]

    assert success == {constant_attr.name: 10, device_attr.name: 5}
    assert failure == {}

    # the constant is neither cached nor emitted, so it is not persisted
    assert constant_attr.id not in cluster._attr_cache
    assert device_attr.id in cluster._attr_cache
    assert [event.attribute_id for event in events] == [device_attr.id]

    # it is still served by `get()` and cache-only reads
    assert cluster.get(constant_attr.name) == 10
    assert await cluster.read_attributes([constant_attr.id], only_cache=True) == (
        {constant_attr.id: 10},
        {},
    )

    # reading only constant attributes does not send a request at all
    with mock.patch.object(cluster, "_read_attributes", mock.AsyncMock()) as read_mock:
        assert await cluster.read_attributes([constant_attr]) == (
            {constant_attr: 10},
            {},
        )

    assert read_mock.call_count == 0
    assert constant_attr.id not in cluster._attr_cache

    # a stale unsupported mark from before the quirk applied does not hide the constant
    cluster._attr_cache.mark_unsupported(constant_attr)
    assert not cluster.is_attribute_unsupported(constant_attr.name)
    assert cluster.get(constant_attr.name) == 10
    assert await cluster.read_attributes([constant_attr], allow_cache=True) == (
        {constant_attr: 10},
        {},
    )

    # a stale cached value, e.g. persisted under an older quirk, is ignored too
    cluster._attr_cache.set_value(constant_attr, 99)
    assert await cluster.read_attributes([constant_attr], allow_cache=True) == (
        {constant_attr: 10},
        {},
    )

    # reading the same constant attribute twice is rejected, like any other attribute
    with pytest.raises(ValueError, match="Cannot read the same attribute twice"):
        await cluster.read_attributes([constant_attr.id, constant_attr.name])

    # unknown attributes are left to zigpy, which rejects them before any request
    for unknown_attr in (0xFFFF, "unknown_attr"):
        with (
            mock.patch.object(
                cluster, "_read_attributes", mock.AsyncMock()
            ) as read_mock,
            pytest.raises(KeyError),
        ):
            await cluster.read_attributes([constant_attr, unknown_attr])

        assert read_mock.call_count == 0


async def test_custom_quirk_removed(
    zigpy_device_from_quirk: CustomDevice, tmp_path: Path
) -> None:
    """Ensure a custom quirk that was removed no longer applies after a reload."""
    raw_device = zigpy_device_from_quirk(
        zhaquirks.bosch.motion.ISWZPR1WP13, apply_quirk=False
    )
    raw_device.manufacturer = "custom"
    raw_device.model = "RemovedRemote"
    raw_device.endpoints = {0: raw_device.endpoints[0]}
    endpoint = raw_device.add_endpoint(1)
    endpoint.profile_id = zigpy.profiles.zha.PROFILE_ID
    endpoint.device_type = zigpy.profiles.zha.DeviceType.NON_COLOR_CONTROLLER
    endpoint.add_input_cluster(zcl.clusters.general.Basic.cluster_id)
    endpoint.add_output_cluster(zcl.clusters.general.OnOff.cluster_id)

    quirk_file = tmp_path / "removed_remote.py"
    quirk_file.write_text(
        CUSTOM_V1_QUIRK.replace("__NAME__", "RemovedRemote").replace(
            "__MODEL_INFO__", '("custom", "RemovedRemote")'
        )
    )

    def applied() -> tuple[str, str]:
        return (
            type(zq.get_device(raw_device)).__name__,
            type(zhaquirks.ZHA_DEVICE_REGISTRY.resolve(raw_device)).__name__,
        )

    try:
        zhaquirks.setup(custom_quirks_path=str(tmp_path))
        assert applied() == ("RemovedRemote", "RemovedRemote")

        quirk_file.unlink()
        zhaquirks.setup(custom_quirks_path=str(tmp_path))
        assert applied() == (type(raw_device).__name__,) * 2
    finally:
        # Purge the custom quirk even if an assertion failed before it was removed
        quirk_file.unlink(missing_ok=True)
        zhaquirks.setup(custom_quirks_path=str(tmp_path))
        sys.modules.pop("removed_remote", None)


@pytest.mark.parametrize(
    ("cluster_cls", "trigger"),
    [
        (
            zhaquirks.MotionWithReset,
            lambda cluster: cluster.handle_cluster_request(
                foundation.ZCLHeader.cluster(1, const.ZONE_STATUS_CHANGE_COMMAND),
                [zcl.clusters.security.IasZone.ZoneStatus.Alarm_2],
            ),
        ),
        (zhaquirks.MotionOnEvent, lambda cluster: cluster.motion_event()),
        (zhaquirks.OccupancyOnEvent, lambda cluster: cluster.occupancy_event()),
        (
            zhaquirks.OccupancyWithReset,
            lambda cluster: cluster.update_attribute(const.OCCUPANCY_STATE, 1),
        ),
    ],
)
async def test_reset_timer_restarted(device_mock, cluster_cls, trigger) -> None:
    """Ensure another event restarts the reset timer, so only the last one resets."""
    device_mock.motion_bus = zhaquirks.Bus()
    device_mock.occupancy_bus = zhaquirks.Bus()
    cluster = cluster_cls(device_mock.endpoints[1], is_server=True)

    with mock.patch.object(cluster, "_loop") as loop:
        loop.call_later.side_effect = lambda *args: mock.Mock()
        trigger(cluster)
        first_timer = cluster._timer_handle
        assert first_timer.cancel.call_count == 0

        trigger(cluster)

    # Each timer calls the method that turns the sensor off
    assert [c.args[1] for c in loop.call_later.mock_calls] == [cluster._turn_off] * 2
    assert first_timer.cancel.call_count == 1
    assert cluster._timer_handle is not first_timer
    assert cluster._timer_handle.cancel.call_count == 0


async def test_group_bound_cluster(device_mock) -> None:
    """Ensure binding adds the coordinator to the group and binds to the group."""

    class TestCluster(zhaquirks.GroupBoundCluster, zcl.clusters.general.OnOff):
        """Test cluster."""

    cluster = TestCluster(device_mock.endpoints[1], is_server=False)
    application = device_mock.application
    coordinator = mock.AsyncMock()

    with (
        mock.patch.object(
            application, "get_device", return_value=coordinator
        ) as get_device,
        mock.patch.object(device_mock.zdo, "Bind_req", mock.AsyncMock()) as bind_req,
    ):
        await cluster.bind()

    get_device.assert_called_once_with(application.state.node_info.ieee)
    coordinator.add_to_group.assert_awaited_once_with(0x30, name=mock.ANY)
    (ieee, endpoint_id, cluster_id, destination), _ = bind_req.call_args
    assert (ieee, endpoint_id, cluster_id) == (device_mock.ieee, 1, 0x0006)
    assert destination.addrmode == 1  # group
    assert destination.nwk == 0x30


@pytest.mark.parametrize("voltage", [0, 0xFF])
async def test_power_configuration_invalid_voltage(device_mock, voltage: int) -> None:
    """Ensure an invalid battery voltage does not change the battery percentage."""
    cluster = zhaquirks.PowerConfigurationCluster(
        device_mock.endpoints[1], is_server=True
    )
    voltage_id = cluster.AttributeDefs.battery_voltage.id

    cluster.update_attribute(voltage_id, 22)
    percentage = cluster.get("battery_percentage_remaining")
    assert 0 < percentage < 200

    cluster.update_attribute(voltage_id, voltage)
    assert cluster.get("battery_percentage_remaining") == percentage


async def test_level_control_move_direction_reset(device_mock) -> None:
    """Ensure a stop is only attributed to the move right before it."""
    cluster = zhaquirks.LevelControlWithMoveDirection(
        device_mock.endpoints[1], is_server=False
    )
    listener = mock.Mock()
    cluster.add_listener(listener)
    commands = cluster.ServerCommandDefs

    cluster.handle_cluster_request(
        foundation.ZCLHeader.cluster(1, commands.move.id), [0, 83]
    )
    for tsn in (2, 3):
        cluster.handle_cluster_request(
            foundation.ZCLHeader.cluster(tsn, commands.stop.id), []
        )

    assert listener.zha_send_event.mock_calls == [
        mock.call(const.COMMAND_MOVE_UP_RELEASE, [])
    ]


SIGNATURE_ENDPOINT = {
    PROFILE_ID: 0x0104,
    DEVICE_TYPE: 0x0051,
    INPUT_CLUSTERS: [0x0000, 0xEF00],
    OUTPUT_CLUSTERS: [0x000A, 0x0019],
}


@pytest.mark.parametrize(
    ("endpoints", "expected"),
    [
        ({1: SIGNATURE_ENDPOINT}, True),
        ({1: SIGNATURE_ENDPOINT, 2: SIGNATURE_ENDPOINT}, False),
        ({1: {**SIGNATURE_ENDPOINT, PROFILE_ID: 0xC05E}}, False),
        ({1: {**SIGNATURE_ENDPOINT, DEVICE_TYPE: 0x0100}}, False),
        ({1: {**SIGNATURE_ENDPOINT, INPUT_CLUSTERS: [0x0000]}}, False),
        ({1: {**SIGNATURE_ENDPOINT, OUTPUT_CLUSTERS: [0x0019]}}, False),
    ],
)
async def test_signature_matches_each_part(
    device_mock, endpoints: dict, expected: bool
) -> None:
    """Ensure a difference in any one part of the signature prevents a match."""
    assert zq.signature_matches({ENDPOINTS: endpoints})(device_mock) is expected


async def test_signature_matches_extra_endpoint(device_mock) -> None:
    """Ensure a device with more endpoints than the signature does not match."""
    device_mock.add_endpoint(2)

    assert (
        zq.signature_matches({ENDPOINTS: {1: SIGNATURE_ENDPOINT}})(device_mock) is False
    )


async def test_quirked_device_keeps_state(device_mock) -> None:
    """Ensure a quirked device keeps the state of the device it replaces."""
    device_mock.original_signature = {"manufacturer": "manufacturer"}
    device_mock.last_seen = 1700000000.0
    device_mock.relays = [t.NWK(0x1234)]
    device_mock.lqi = 123
    device_mock.rssi = -45

    device = CustomZigpyDevice(
        device_mock.application, device_mock.ieee, device_mock.nwk, device_mock
    )

    for name in ("last_seen", "relays", "lqi", "rssi", "original_signature"):
        assert getattr(device, name) == getattr(device_mock, name)


@pytest.mark.parametrize(
    "reported, cached",
    [
        (0x00, 0),  # empty
        (0x32, 100),  # 50 %, doubled to the ZCL half-percent scale
        (0x64, 200),  # 100 %
        (0xFF, 0xFF),  # invalid or unknown, kept as is
    ],
)
async def test_doubling_power_config_cluster(zigpy_device_from_quirk, reported, cached):
    """Test that the doubling cluster doubles reported percentages but not 0xFF."""
    PowerConfiguration = zcl.clusters.general.PowerConfiguration
    device = zigpy_device_from_quirk(zhaquirks.yale.realliving.YRD210PBDB220TSLL)
    power_cluster = device.endpoints[1].power
    assert isinstance(power_cluster, zhaquirks.DoublingPowerConfigurationCluster)

    # Report_Attributes: battery_percentage_remaining (0x0021), uint8 (0x20)
    device.packet_received(
        t.ZigbeePacket(
            profile_id=260,
            cluster_id=PowerConfiguration.cluster_id,
            src_ep=1,
            dst_ep=1,
            data=t.SerializableBytes(
                bytes([0x18, 0x01, 0x0A, 0x21, 0x00, 0x20, reported])
            ),
        )
    )

    assert power_cluster.get("battery_percentage_remaining") == cached

    # Clearing the attribute through zigpy's `None` path does not raise
    power_cluster.update_attribute(
        PowerConfiguration.AttributeDefs.battery_percentage_remaining.id, None
    )
    assert power_cluster.get("battery_percentage_remaining") is None
