"""Tests for Sonoff ZBM5 switch modules."""

from datetime import date
from pathlib import Path
from unittest import mock

import pytest
from zha.application import EntityPlatform, EntityType
from zha.quirks import DEVICE_REGISTRY, QuirkRegistryEntry
from zigpy.zcl import ClusterType, foundation
from zigpy.zcl.clusters.general import OnOff

from tests.common import ClusterListener
import zhaquirks
from zhaquirks.builder.device import QuirkV2Factory
from zhaquirks.builder.metadata import QuirkDefinition, SwitchMetadata, ZCLEnumMetadata
from zhaquirks.const import (
    BUTTON_1,
    BUTTON_2,
    BUTTON_3,
    CLUSTER_ID,
    COMMAND,
    COMMAND_TOGGLE,
    DOUBLE_PRESS,
    ENDPOINT_ID,
    LONG_PRESS,
    SHORT_PRESS,
)
from zhaquirks.sonoff.zbm5 import (
    QUIRK_METADATA,
    ZBM5_KEY_ACTION_MIN_FW_VERSION,
    SonoffCluster,
    SonoffDetachedRelayMask,
    SonoffFastClickMask,
    SonoffInputConfigCluster,
    SonoffKeyAction,
    SonoffWorkMode,
)

zhaquirks.setup()

# model -> number of switch channels
ZBM5_MODELS = {
    "ZBM5-1C-80/86": 1,
    "ZBM5-1C-120": 1,
    "ZBM5-2C-80/86": 2,
    "ZBM5-2C-120": 2,
    "ZBM5-3C-80/86": 3,
    "ZBM5-3C-120": 3,
}

BUTTONS = (BUTTON_1, BUTTON_2, BUTTON_3)

# features introduced with v1.0.9
KEY_ACTION_FEATURES = frozenset({"fast_click", "multi_click"})

# firmware tiers, mirroring ZBM5_FIRMWARE_TIERS in the quirk module
FIRMWARE_TIERS = {
    None: frozenset(),
    ZBM5_KEY_ACTION_MIN_FW_VERSION: KEY_ACTION_FEATURES,
}

# (firmware_version, features exposed on devices reporting that version)
FIRMWARE_CASES = [
    (None, frozenset()),
    (ZBM5_KEY_ACTION_MIN_FW_VERSION - 1, frozenset()),
    (ZBM5_KEY_ACTION_MIN_FW_VERSION, KEY_ACTION_FEATURES),
    (ZBM5_KEY_ACTION_MIN_FW_VERSION + 1, KEY_ACTION_FEATURES),
]


def _zbm5_entries() -> dict[tuple[str, int | None], QuirkRegistryEntry]:
    """Map (model, firmware_version_min) to the registered ZBM5 quirk entry."""
    entries: dict[tuple[str, int | None], QuirkRegistryEntry] = {}

    for entry in DEVICE_REGISTRY:
        if not isinstance(entry.zha_device_factory, QuirkV2Factory):
            continue
        if Path(entry.source.file).stem != "zbm5":
            continue
        for model_info in entry.device_match.applies_to:
            entries[(model_info.model, entry.device_match.firmware_version_min)] = entry

    return entries


ZBM5_ENTRIES = _zbm5_entries()


def _cluster_ids(channels: int) -> dict[int, dict[int, ClusterType]]:
    """Return the cluster map of a ZBM5 device with the given channel count."""
    return {
        endpoint_id: {
            OnOff.cluster_id: ClusterType.Server,
            SonoffCluster.cluster_id: ClusterType.Server,
        }
        for endpoint_id in range(1, channels + 1)
    }


def _quirk_definition(model: str, firmware_version_min: int | None) -> QuirkDefinition:
    """Return the quirk definition of the given firmware tier."""
    entry = ZBM5_ENTRIES[(model, firmware_version_min)]
    return entry.zha_device_factory.quirk_definition


def test_zbm5_quirk_metadata() -> None:
    """The quirk metadata is complete and lists every registered model."""
    assert set(QUIRK_METADATA) == {
        "name",
        "model",
        "version",
        "update_date",
        "author",
        "manufacturer",
        "description",
    }

    assert QUIRK_METADATA["manufacturer"] == "SONOFF"
    assert QUIRK_METADATA["author"] == "SONOFF"
    assert QUIRK_METADATA["name"]
    assert QUIRK_METADATA["version"]
    assert QUIRK_METADATA["description"]
    # the update date is an ISO 8601 date
    assert date.fromisoformat(QUIRK_METADATA["update_date"])

    for model in ZBM5_MODELS:
        assert model in QUIRK_METADATA["model"]


def test_zbm5_registered_models() -> None:
    """Every model is registered once per firmware tier, with matching filters."""
    assert len(ZBM5_ENTRIES) == len(ZBM5_MODELS) * len(FIRMWARE_TIERS)

    tier_min_versions = list(FIRMWARE_TIERS)
    for index, min_version in enumerate(tier_min_versions):
        expected_max = (
            tier_min_versions[index + 1] if index + 1 < len(tier_min_versions) else None
        )
        for model in ZBM5_MODELS:
            match = ZBM5_ENTRIES[(model, min_version)].device_match
            assert match.firmware_version_min == min_version
            assert match.firmware_version_max == expected_max
            # only the oldest tier is the fallback for devices without a version
            assert match.firmware_version_allow_missing is (index == 0)


@pytest.mark.parametrize(("model", "channels"), ZBM5_MODELS.items())
def test_zbm5_clusters(zigpy_device_from_v2_quirk, model, channels) -> None:
    """The quirk replaces the Sonoff cluster and adds the local config cluster."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        model,
        cluster_ids=_cluster_ids(channels),
        firmware_version=ZBM5_KEY_ACTION_MIN_FW_VERSION,
    )

    # the local configuration cluster is only created once, on endpoint 1
    assert isinstance(device.endpoints[1].sonoff_input_config, SonoffInputConfigCluster)

    for endpoint_id in range(1, channels + 1):
        endpoint = device.endpoints[endpoint_id]
        assert isinstance(endpoint.sonoff_cluster, SonoffCluster)
        # the OnOff client cluster is used to send toggle commands per channel
        assert OnOff.cluster_id in endpoint.out_clusters


@pytest.mark.parametrize(
    ("model", "channels", "firmware_version_min", "features"),
    [
        (model, channels, firmware_version_min, features)
        for model, channels in ZBM5_MODELS.items()
        for firmware_version_min, features in FIRMWARE_TIERS.items()
    ],
)
def test_zbm5_entities(model, channels, firmware_version_min, features) -> None:
    """The quirk exposes detach switches, plus fast click on firmware v1.0.9+."""
    supports_fast_click = "fast_click" in features
    definition = _quirk_definition(model, firmware_version_min)

    (work_mode,) = [
        entity
        for entity in definition.entity_metadata
        if isinstance(entity, ZCLEnumMetadata)
    ]
    assert work_mode.attribute_name == SonoffCluster.AttributeDefs.work_mode.name
    assert work_mode.cluster_id == SonoffCluster.cluster_id
    assert work_mode.enum is SonoffWorkMode
    assert work_mode.entity_platform is EntityPlatform.SENSOR
    assert work_mode.entity_type is EntityType.DIAGNOSTIC
    assert work_mode.translation_key == "work_mode"
    assert work_mode.fallback_name == "Work mode"

    switches = {
        entity.attribute_name: entity
        for entity in definition.entity_metadata
        if isinstance(entity, SwitchMetadata)
    }
    assert len(switches) == channels * (2 if supports_fast_click else 1)

    for index in range(1, channels + 1):
        detach_attribute = getattr(
            SonoffInputConfigCluster.AttributeDefs, f"relay_{index}_detached"
        )
        detach_switch = switches[detach_attribute.name]
        assert detach_switch.cluster_id == SonoffInputConfigCluster.cluster_id
        assert detach_switch.endpoint_id == 1
        assert detach_switch.entity_platform is EntityPlatform.SWITCH
        assert detach_switch.entity_type is EntityType.CONFIG
        assert detach_switch.translation_key == "detach_relay"
        assert detach_switch.fallback_name == "Detach relay"

        if not supports_fast_click:
            continue

        fast_click_attribute = getattr(
            SonoffInputConfigCluster.AttributeDefs, f"relay_{index}_fast_click"
        )
        fast_click_switch = switches[fast_click_attribute.name]
        assert fast_click_switch.cluster_id == SonoffInputConfigCluster.cluster_id
        assert fast_click_switch.endpoint_id == 1
        assert fast_click_switch.entity_platform is EntityPlatform.SWITCH
        assert fast_click_switch.entity_type is EntityType.CONFIG
        assert fast_click_switch.translation_key == "fast_click_id"
        assert dict(fast_click_switch.translation_placeholders) == {"id": str(index)}
        assert fast_click_switch.fallback_name == f"Fast click {index}"


@pytest.mark.parametrize(
    ("model", "channels", "firmware_version_min", "features"),
    [
        (model, channels, firmware_version_min, features)
        for model, channels in ZBM5_MODELS.items()
        for firmware_version_min, features in FIRMWARE_TIERS.items()
    ],
)
def test_zbm5_device_automation_triggers(
    model, channels, firmware_version_min, features
) -> None:
    """Every channel exposes short press, plus multi-click on firmware v1.0.9+."""
    supports_multi_click = "multi_click" in features
    definition = _quirk_definition(model, firmware_version_min)
    triggers = {
        tuple(trigger): dict(trigger_data)
        for trigger, trigger_data in definition.device_automation_triggers.items()
    }

    expected = {}
    for index in range(1, channels + 1):
        button = BUTTONS[index - 1]
        expected[(SHORT_PRESS, button)] = {
            COMMAND: COMMAND_TOGGLE,
            ENDPOINT_ID: index,
        }
        if supports_multi_click:
            expected[(DOUBLE_PRESS, button)] = {
                CLUSTER_ID: SonoffCluster.cluster_id,
                ENDPOINT_ID: index,
                COMMAND: SonoffKeyAction.Double_click.name,
            }
            expected[(LONG_PRESS, button)] = {
                CLUSTER_ID: SonoffCluster.cluster_id,
                ENDPOINT_ID: index,
                COMMAND: SonoffKeyAction.Long_press.name,
            }

    assert triggers == expected


@pytest.mark.parametrize(("firmware_version", "features"), FIRMWARE_CASES)
def test_zbm5_quirk_selection_by_firmware(
    zigpy_device_from_v2_quirk, firmware_version, features
) -> None:
    """Devices pick the quirk branch matching their reported firmware version."""
    supports_multi_click = "multi_click" in features
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-1C-80/86",
        cluster_ids=_cluster_ids(1),
        firmware_version=firmware_version,
    )

    trigger_keys = set(device.device_automation_triggers)
    assert (SHORT_PRESS, BUTTON_1) in trigger_keys
    assert ((DOUBLE_PRESS, BUTTON_1) in trigger_keys) is supports_multi_click
    assert ((LONG_PRESS, BUTTON_1) in trigger_keys) is supports_multi_click


@pytest.mark.parametrize(
    ("mask", "expected_states"),
    [
        (SonoffDetachedRelayMask.Relay1, (True, False, False)),
        (
            SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay2,
            (True, True, False),
        ),
        (
            SonoffDetachedRelayMask.Relay1
            | SonoffDetachedRelayMask.Relay2
            | SonoffDetachedRelayMask.Relay3,
            (True, True, True),
        ),
    ],
    ids=["relay1", "relay1+2", "relay1+2+3"],
)
async def test_zbm5_relay_mask_propagation(
    zigpy_device_from_v2_quirk, mask, expected_states
) -> None:
    """Detach relay mask updates propagate to the per-relay local attributes."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBM5-3C-80/86", cluster_ids=_cluster_ids(3)
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    sonoff_listener = ClusterListener(sonoff_cluster)
    local_listener = ClusterListener(local_cluster)

    detach_mask_attr = SonoffCluster.AttributeDefs.detach_relay_mask.id
    relay_1_attr = SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id
    relay_2_attr = SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id
    relay_3_attr = SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id

    sonoff_cluster.update_attribute(detach_mask_attr, mask)

    assert len(sonoff_listener.attribute_updates) == 1
    assert sonoff_listener.attribute_updates[0][0] == detach_mask_attr

    assert local_listener.attribute_updates == [
        (relay_1_attr, expected_states[0]),
        (relay_2_attr, expected_states[1]),
        (relay_3_attr, expected_states[2]),
    ]


@pytest.mark.parametrize(
    ("mask", "expected_states"),
    [
        (SonoffFastClickMask.Relay1, (True, False, False)),
        (
            SonoffFastClickMask.Relay2 | SonoffFastClickMask.Relay3,
            (False, True, True),
        ),
        (SonoffFastClickMask(0), (False, False, False)),
    ],
    ids=["relay1", "relay2+3", "none"],
)
async def test_zbm5_fast_click_mask_propagation(
    zigpy_device_from_v2_quirk, mask, expected_states
) -> None:
    """Fast click mask updates propagate to the per-relay local attributes."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-3C-80/86",
        cluster_ids=_cluster_ids(3),
        firmware_version=ZBM5_KEY_ACTION_MIN_FW_VERSION,
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    sonoff_cluster.update_attribute(
        SonoffCluster.AttributeDefs.fast_click_mask.id, mask
    )

    assert local_listener.attribute_updates == [
        (
            SonoffInputConfigCluster.AttributeDefs.relay_1_fast_click.id,
            expected_states[0],
        ),
        (
            SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.id,
            expected_states[1],
        ),
        (
            SonoffInputConfigCluster.AttributeDefs.relay_3_fast_click.id,
            expected_states[2],
        ),
    ]


async def test_zbm5_write_detach_switch_translates_to_mask(
    zigpy_device_from_v2_quirk,
) -> None:
    """Writing a per-relay detach switch translates into a mask write."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBM5-3C-80/86", cluster_ids=_cluster_ids(3)
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)
    relay_1_attr = SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id

    # Mock at the low level so real write_attributes runs and emits events
    write_response = [
        [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
    ]
    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=write_response),
    ) as mock_write:
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: True}
        )

        # the mask is written to the device instead of the local attribute
        assert mock_write.call_count == 1
        written_attrs = mock_write.call_args[0][0]
        assert len(written_attrs) == 1
        assert (
            written_attrs[0].attrid == SonoffCluster.AttributeDefs.detach_relay_mask.id
        )

        # the local relay states follow the successful mask write
        assert local_listener.attribute_updates == [
            (relay_1_attr, True),
            (SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id, False),
            (SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id, False),
        ]

        # clearing the bit writes the mask back without the relay bit
        local_listener.attribute_updates.clear()
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: False}
        )

        written_attrs = mock_write.call_args[0][0]
        assert written_attrs[0].value.value == SonoffDetachedRelayMask(0)
        assert local_listener.attribute_updates == [
            (relay_1_attr, False),
            (SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id, False),
            (SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id, False),
        ]


async def test_zbm5_write_fast_click_switch_translates_to_mask(
    zigpy_device_from_v2_quirk,
) -> None:
    """Writing a per-relay fast click switch translates into a mask write."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-3C-80/86",
        cluster_ids=_cluster_ids(3),
        firmware_version=ZBM5_KEY_ACTION_MIN_FW_VERSION,
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    write_response = [
        [foundation.WriteAttributesStatusRecord(status=foundation.Status.SUCCESS)]
    ]
    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=write_response),
    ) as mock_write:
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.name: True}
        )

    written_attrs = mock_write.call_args[0][0]
    assert len(written_attrs) == 1
    assert written_attrs[0].attrid == SonoffCluster.AttributeDefs.fast_click_mask.id
    assert written_attrs[0].value.value == SonoffFastClickMask.Relay2

    assert local_listener.attribute_updates == [
        (SonoffInputConfigCluster.AttributeDefs.relay_1_fast_click.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_fast_click.id, False),
    ]


async def test_zbm5_failed_write_does_not_propagate(
    zigpy_device_from_v2_quirk,
) -> None:
    """A failed mask write does not update the local relay states."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF", "ZBM5-1C-80/86", cluster_ids=_cluster_ids(1)
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    write_response = [
        [
            foundation.WriteAttributesStatusRecord(
                status=foundation.Status.FAILURE,
                attrid=SonoffCluster.AttributeDefs.detach_relay_mask.id,
            )
        ]
    ]
    with mock.patch.object(
        sonoff_cluster,
        "write_attributes_raw",
        mock.AsyncMock(return_value=write_response),
    ):
        await local_cluster.write_attributes(
            {SonoffInputConfigCluster.AttributeDefs.relay_1_detached.name: True}
        )

    assert local_listener.attribute_updates == []


async def test_zbm5_apply_custom_configuration_reads_masks(
    zigpy_device_from_v2_quirk,
) -> None:
    """Applying the custom configuration reads both masks during pairing."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-3C-80/86",
        cluster_ids=_cluster_ids(3),
        firmware_version=ZBM5_KEY_ACTION_MIN_FW_VERSION,
    )

    sonoff_cluster = device.endpoints[1].sonoff_cluster
    local_cluster = device.endpoints[1].sonoff_input_config
    local_listener = ClusterListener(local_cluster)

    detach_mask = SonoffDetachedRelayMask.Relay1 | SonoffDetachedRelayMask.Relay2
    fast_click_mask = SonoffFastClickMask.Relay3

    def _read_record(attribute, value):
        return foundation.ReadAttributeRecord(
            attrid=attribute.id,
            status=foundation.Status.SUCCESS,
            value=foundation.TypeValue(type=attribute.zcl_type, value=value),
        )

    # Mock raw ZCL read so the full read_attributes chain runs and fires events
    with mock.patch.object(
        sonoff_cluster,
        "_read_attributes",
        mock.AsyncMock(
            return_value=[
                [
                    _read_record(
                        SonoffCluster.AttributeDefs.detach_relay_mask, detach_mask
                    ),
                    _read_record(
                        SonoffCluster.AttributeDefs.fast_click_mask, fast_click_mask
                    ),
                ]
            ]
        ),
    ) as mock_read:
        await sonoff_cluster.apply_custom_configuration()

    assert mock_read.call_count == 1

    # both masks were read in a single request
    requested_ids = set(mock_read.call_args[0][0])
    assert requested_ids == {
        SonoffCluster.AttributeDefs.detach_relay_mask.id,
        SonoffCluster.AttributeDefs.fast_click_mask.id,
    }

    # the local relay states are populated from the read masks
    assert local_listener.attribute_updates == [
        (SonoffInputConfigCluster.AttributeDefs.relay_1_detached.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_detached.id, True),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_detached.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_1_fast_click.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_2_fast_click.id, False),
        (SonoffInputConfigCluster.AttributeDefs.relay_3_fast_click.id, True),
    ]


@pytest.mark.parametrize("action", list(SonoffKeyAction), ids=lambda a: a.name)
async def test_zbm5_key_action_event(zigpy_device_from_v2_quirk, action) -> None:
    """Key action reports are forwarded as ZHA events named after the enum value."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-1C-80/86",
        cluster_ids=_cluster_ids(1),
        firmware_version=ZBM5_KEY_ACTION_MIN_FW_VERSION,
    )

    cluster = device.endpoints[1].sonoff_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(SonoffCluster.AttributeDefs.key_action.id, action)

    listener.zha_send_event.assert_called_once_with(action.name, {})


async def test_zbm5_non_key_action_does_not_emit_event(
    zigpy_device_from_v2_quirk,
) -> None:
    """Updates of other attributes do not emit key action events."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-1C-80/86",
        cluster_ids=_cluster_ids(1),
        firmware_version=ZBM5_KEY_ACTION_MIN_FW_VERSION,
    )

    cluster = device.endpoints[1].sonoff_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    cluster.update_attribute(
        SonoffCluster.AttributeDefs.work_mode.id, SonoffWorkMode.Router
    )

    assert listener.zha_send_event.call_count == 0


# Report_Attributes frames captured from a ZBM5-2C-80/86 on firmware v1.1.0
# (current_file_version 0x00001100) with a detached relay. The device reports
# key_action (0x0028) as a plain uint8 (0x20), not as an enum8.
ZBM5_V1_1_0_FW_VERSION = 0x00001100
ZBM5_DOUBLE_CLICK_REPORT = bytes.fromhex("082b0a28002002")
ZBM5_LONG_PRESS_REPORT = bytes.fromhex("083a0a28002003")


@pytest.mark.parametrize("endpoint_id", [1, 2])
@pytest.mark.parametrize(
    ("frame", "press_type", "action"),
    [
        (ZBM5_DOUBLE_CLICK_REPORT, DOUBLE_PRESS, SonoffKeyAction.Double_click),
        (ZBM5_LONG_PRESS_REPORT, LONG_PRESS, SonoffKeyAction.Long_press),
    ],
    ids=["double_click", "long_press"],
)
async def test_zbm5_key_action_report_replay(
    zigpy_device_from_v2_quirk, endpoint_id, frame, press_type, action
) -> None:
    """Captured v1.1.0 key action reports emit the event the triggers listen for."""
    device = zigpy_device_from_v2_quirk(
        "SONOFF",
        "ZBM5-2C-80/86",
        cluster_ids=_cluster_ids(2),
        firmware_version=ZBM5_V1_1_0_FW_VERSION,
    )

    cluster = device.endpoints[endpoint_id].sonoff_cluster
    listener = mock.MagicMock()
    cluster.add_listener(listener)

    hdr, args = cluster.deserialize(frame)
    assert hdr.command_id == foundation.GeneralCommand.Report_Attributes
    cluster.handle_message(hdr, args)

    listener.zha_send_event.assert_called_once_with(action.name, {})

    # the emitted event is the one the device automation trigger matches
    trigger = device.device_automation_triggers[(press_type, BUTTONS[endpoint_id - 1])]
    assert trigger == {
        CLUSTER_ID: SonoffCluster.cluster_id,
        ENDPOINT_ID: endpoint_id,
        COMMAND: action.name,
    }
