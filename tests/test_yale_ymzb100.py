"""Tests for the Yale Doorman V2N (YMZB-100) quirk."""

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.clusters.closures import DoorLock
from zigpy.zcl.clusters.general import Basic, PowerConfiguration

from tests.common import wait_for_zigpy_tasks
import zhaquirks
from zhaquirks.yale import ymzb100

zhaquirks.setup()

NWK = 0x1E48
CHALLENGE = bytes.fromhex("254a944af6ecd3ad5ad6c5e3cdf38f1e")
EXPECTED_DIGEST = "6ded3eff93c99e0f30ee8acb3582a135c8390e60b59405879bc9a10fc40268f6"
EXPECTED_FUTUREHOME_DIGEST = (
    "0fdd95329c01b4a894ac323da46f7b195d99818acd09b84b33f817de52564ecd"
)

# Frames captured on the wire: `09`, the TSN, then the command id and its payload.
CHALLENGE_FRAME = bytes.fromhex("0915fe254a944af6ecd3ad5ad6c5e3cdf38f1e")
PARAM_RSP_FRAME = bytes.fromhex("09031900000103")
PRODUCT_DATA_FRAME = bytes.fromhex("09041b002922015065")
HEARTBEAT_FRAME = bytes.fromhex("0902300029b101")
REPLACE_NOW_FRAME = bytes.fromhex("0902300029a700")
ALARM_TAG_UNLOCK_FRAME = bytes.fromhex("0977301400210e")
USER_ADDED_FRAME = bytes.fromhex("090631000202")
UNKNOWN_TAG_FRAME = bytes.fromhex("090e380000ff01020304ffffff")
# The same report with a body too short to hold a UID.
SHORT_UNKNOWN_TAG_FRAME = bytes.fromhex("090f380000ffff")
SESSION_ESTABLISHED_FRAME = bytes.fromhex("09083b")
# Frames the capture does not have: a `0x25` report, an unknown parameter id and an unknown command.
INTEGRATION_MODE_ACT_FRAME = bytes.fromhex("090c250100")
UNKNOWN_PARAMETER_FRAME = bytes.fromhex("09041900009903")
UNKNOWN_COMMAND_FRAME = bytes.fromhex("090d7700")
# The `0x25` a user's service call carries: the quirk records it and re-sends it on every `0x3B`.
INTEGRATION_COMMAND_ID = (
    ymzb100.Ymzb100EaccCluster.ServerCommandDefs.integration_mode_activation.id
)
# The link-status heartbeat, in all three of its alarm types.
LINK_STATUS_FRAMES = (
    HEARTBEAT_FRAME,
    bytes.fromhex("0902300029b301"),
    bytes.fromhex("0902300029b401"),
)


@pytest.fixture
def doorman_cluster(MockAppController, ieee_mock):
    """Put the quirk's cluster on a bare endpoint of a mock device."""
    MockAppController.request.reset_mock()
    device = MockAppController.add_device(ieee_mock, t.NWK(NWK))
    return ymzb100.Ymzb100EaccCluster(device.add_endpoint(ymzb100.ENDPOINT_ID))


def _sent_frames(app):
    """Return the `0xEACC` frames the cluster put on the wire."""
    return [call.kwargs["data"] for call in app.request.call_args_list]


def _alarm_frame(alarm_type: int, alarm_level: int = 0x00) -> bytes:
    """Return the captured `0x30` header carrying another alarm type and level."""
    return REPLACE_NOW_FRAME[:5] + bytes([alarm_type, alarm_level])


def _fake_door_lock(
    cluster, monkeypatch, lock_state, door_state=DoorLock.DoorState.Closed
):
    """Add a DoorLock cluster that answers from fixed values instead of the radio."""
    door_lock = cluster.endpoint.add_input_cluster(DoorLock.cluster_id)
    values = {
        DoorLock.AttributeDefs.lock_state.id: lock_state,
        DoorLock.AttributeDefs.door_state.id: door_state,
    }

    async def read_attributes(attribute_ids, allow_cache=True):
        """Answer from the fixed values, and fill the cache as a real read does."""
        for attribute_id, value in values.items():
            door_lock.update_attribute(attribute_id, value)
        return {
            attribute_id: values[attribute_id] for attribute_id in attribute_ids
        }, {}

    reads = AsyncMock(side_effect=read_attributes)
    monkeypatch.setattr(door_lock, "read_attributes", reads)
    monkeypatch.setattr(door_lock, "configure_reporting", AsyncMock(return_value=[]))
    return reads


def test_digest_covers_the_challenge_the_network_address_and_the_quirk_key():
    """`SHA256(challenge || BE16(nwk) || enable key)`, as the module verifies it."""
    key = ymzb100.EVA_ENABLE_KEY
    digest = ymzb100.compute_auth_digest(CHALLENGE, NWK, key)

    assert digest.hex() == EXPECTED_DIGEST
    assert ymzb100.compute_auth_digest(CHALLENGE, 0x481E, key) != digest


@pytest.mark.parametrize(
    ("slot", "code", "code_bytes"),
    (
        (1, "123456", bytes([0x01, 0x00, 0x12, 0x34, 0x56])),
        (1, "12345", bytes([0x01, 0x00, 0x12, 0x34, 0x5F])),
        (2, "012345", bytes([0x02, 0x00, 0x01, 0x23, 0x45])),
    ),
)
def test_integration_payload_packs_the_code(slot, code, code_bytes):
    """`0x25` is `slot, 0x00, code[3], 0xff x12`; a 5-digit code ends in a `0xF` nibble."""
    payload = ymzb100.encode_integration_mode_activation(slot, code)

    assert payload == code_bytes + bytes([0xFF]) * 12
    assert len(payload) == ymzb100.INTEGRATION_PAYLOAD_LENGTH
    assert ymzb100.unpack_integration_code(payload[2:5]) == code


@pytest.mark.parametrize("code", ("1234", "1234567", "12345a"))
def test_integration_payload_refuses_other_codes(code):
    """The lock accepts 5 or 6 digits and nothing else."""
    with pytest.raises(ValueError):
        ymzb100.encode_integration_mode_activation(1, code)


@pytest.mark.parametrize(
    ("alarm_type", "alarm_level", "action", "lock_state"),
    (
        (0x12, 1, "keypad_lock", DoorLock.LockState.Locked),
        (0x21, 14, "tag_unlock", DoorLock.LockState.Unlocked),
        (0x23, 0, "door_opened", None),
        (0xB4, 1, "unknown", None),
    ),
)
def test_alarm_tables(alarm_type, alarm_level, action, lock_state):
    """Alarm types map to an action, and some of them to a lock state."""
    assert ymzb100.alarm_action(alarm_type, alarm_level) == action
    assert ymzb100.lock_state_from_alarm(alarm_type) == lock_state


@pytest.mark.parametrize(
    ("value", "label"),
    (
        (0, "open"),
        (1, "closed"),
        (2, "error_jammed"),
        (4, "error_unspecified"),
    ),
)
def test_door_state_labels(value, label):
    """DoorLock attribute 3 is the door state: 2 is both the jammed and the force-open pair."""
    assert ymzb100.door_state_converter(value) == label


async def test_challenge_is_answered_with_the_digest(
    doorman_cluster, MockAppController
):
    """Every `0xFE` gets the `0x19` frame holding the digest, then the read pass starts."""
    hdr, args = doorman_cluster.deserialize(CHALLENGE_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    frames = _sent_frames(MockAppController)
    ack = frames[0]

    assert ack[0] == 0x19
    assert ack[2] == ymzb100.Ymzb100EaccCluster.ServerCommandDefs.auth_response.id
    assert ack[3:] == bytes.fromhex(EXPECTED_DIGEST)
    assert ack == ymzb100.build_auth_response_frame(
        ack[1], CHALLENGE, NWK, ymzb100.EVA_ENABLE_KEY
    )

    # The wake pass asks for the configuration parameters, and nothing else: the endpoint has none
    # of the standard clusters the reads would go to.
    parameter_reads = [frame for frame in frames[1:] if frame[2] == 0xFC]
    assert [frame[3] for frame in parameter_reads] == [
        parameter.id for parameter in ymzb100.PARAMETERS
    ]
    assert all(frame[0] == 0x11 for frame in parameter_reads)


async def test_challenge_is_answered_with_every_known_key(
    doorman_cluster, MockAppController
):
    """One `0x19` frame per known key, each holding that key's digest."""
    hdr, args = doorman_cluster.deserialize(CHALLENGE_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    acks = [
        frame
        for frame in _sent_frames(MockAppController)
        if frame[2] == ymzb100.Ymzb100EaccCluster.ServerCommandDefs.auth_response.id
    ]

    assert len(acks) == len(ymzb100.ENABLE_KEYS)
    assert [ack[3:] for ack in acks] == [
        bytes.fromhex(EXPECTED_DIGEST),
        bytes.fromhex(EXPECTED_FUTUREHOME_DIGEST),
    ]
    assert acks == [
        ymzb100.build_auth_response_frame(ack[1], CHALLENGE, NWK, key)
        for ack, key in zip(acks, ymzb100.ENABLE_KEYS, strict=True)
    ]


async def test_short_challenge_is_not_answered(doorman_cluster, MockAppController):
    """A `0xFE` that is not 16 bytes leaves the gate closed."""
    hdr, _ = doorman_cluster.deserialize(CHALLENGE_FRAME)
    args = SimpleNamespace(payload=[1, 2, 3])

    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert not [frame for frame in _sent_frames(MockAppController) if frame[2] == 0xFE]


async def test_an_alarm_report_sets_the_action_and_re_reads_the_lock(
    doorman_cluster, monkeypatch
):
    """`0x30` names the action, then re-reads the lock for the state the entities publish."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    reads = _fake_door_lock(doorman_cluster, monkeypatch, lock_state=2)

    # The heartbeat is the frame the module usually sends first: it consumes the one-shot read pass,
    # which resets `action` to `unknown`.
    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("action") == "tag_unlock"
    assert reads.await_count == wake_reads + 1


@pytest.mark.parametrize(
    ("alarm_type", "alarm_level"), ((0x23, 0x00), (0x09, 0x00), (0xA1, 0x03))
)
async def test_door_state_alarms_leave_the_state_to_the_read_back(
    doorman_cluster, monkeypatch, alarm_type, alarm_level
):
    """A `0x23`/`0x09`/`0xA1` frame names an action; DoorLock attribute 3 decides the state."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    _fake_door_lock(
        doorman_cluster,
        monkeypatch,
        lock_state=DoorLock.LockState.Locked,
        door_state=DoorLock.DoorState.Closed,
    )
    door_lock = doorman_cluster.endpoint.door_lock

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    hdr, args = doorman_cluster.deserialize(_alarm_frame(alarm_type, alarm_level))
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    # The frame would have said the door opened or jammed; the read-back says closed, and it wins.
    assert door_lock.get(DoorLock.AttributeDefs.door_state.name) == (
        DoorLock.DoorState.Closed
    )


@pytest.mark.parametrize(
    ("alarm_type", "alarm_level", "lock_state", "door_state"),
    (
        (0x12, 0x00, DoorLock.LockState.Locked, DoorLock.DoorState.Undefined),
        (0x21, 0x00, DoorLock.LockState.Unlocked, DoorLock.DoorState.Undefined),
        (0x23, 0x00, DoorLock.LockState.Not_fully_locked, DoorLock.DoorState.Open),
        (0x23, 0x01, DoorLock.LockState.Not_fully_locked, DoorLock.DoorState.Closed),
        (
            0x09,
            0x00,
            DoorLock.LockState.Not_fully_locked,
            DoorLock.DoorState.Error_jammed,
        ),
        (
            0xA1,
            0x03,
            DoorLock.LockState.Not_fully_locked,
            DoorLock.DoorState.Error_forced_open,
        ),
    ),
)
async def test_an_alarm_pair_writes_the_door_lock_cache(
    doorman_cluster, monkeypatch, alarm_type, alarm_level, lock_state, door_state
):
    """The alarm's own pair goes straight into the DoorLock cache, before any read answers."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    door_lock = doorman_cluster.endpoint.add_input_cluster(DoorLock.cluster_id)
    monkeypatch.setattr(door_lock, "read_attributes", AsyncMock(return_value=({}, {})))
    monkeypatch.setattr(door_lock, "configure_reporting", AsyncMock(return_value=[]))
    door_lock.update_attribute(
        DoorLock.AttributeDefs.lock_state.id, DoorLock.LockState.Not_fully_locked
    )
    door_lock.update_attribute(
        DoorLock.AttributeDefs.door_state.id, DoorLock.DoorState.Undefined
    )

    hdr, args = doorman_cluster.deserialize(_alarm_frame(alarm_type, alarm_level))
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert door_lock.get(DoorLock.AttributeDefs.lock_state.name) == lock_state
    assert door_lock.get(DoorLock.AttributeDefs.door_state.name) == door_state


@pytest.mark.parametrize("frame", LINK_STATUS_FRAMES)
async def test_link_status_heartbeat_leaves_the_action_alone(
    doorman_cluster, monkeypatch, frame
):
    """`0xB1`/`0xB3`/`0xB4` are link status, so they leave the last real event in `action`."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    _fake_door_lock(doorman_cluster, monkeypatch, lock_state=2)

    # The first frame consumes the one-shot read pass, which resets `action` to `unknown`.
    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    hdr, args = doorman_cluster.deserialize(frame)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("action") == "tag_unlock"


async def test_replace_now_sets_the_battery_bit_until_the_next_heartbeat(
    doorman_cluster,
):
    """`0xA7` asks for new batteries; the next report's status byte decides the bit again."""
    hdr, args = doorman_cluster.deserialize(REPLACE_NOW_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("battery_low") is True

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("battery_low") is False


async def test_a_contradicting_door_state_read_is_repeated(
    doorman_cluster, monkeypatch
):
    """The lock's serial status can lag its alarm, so a state that contradicts it is read again."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_RETRY_DELAY", 0)
    reads = _fake_door_lock(doorman_cluster, monkeypatch, lock_state=1)

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert reads.await_count == wake_reads + 2


async def test_parameter_response_fills_the_parameter_attribute(doorman_cluster):
    """`0x19` answers a `0xFC` read into the parameter's own attribute."""
    hdr, args = doorman_cluster.deserialize(PARAM_RSP_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("silent_mode") == 3


async def test_product_data_names_the_model_and_the_three_versions(doorman_cluster):
    """`0x1B` carries the lock's model and its packed BCD versions."""
    hdr, args = doorman_cluster.deserialize(PRODUCT_DATA_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("lock_model") == "Unknown(0x01)"
    assert doorman_cluster.get("lock_firmware_version") == "2.2"
    assert doorman_cluster.get("lock_hardware_version") == "5.0"
    assert doorman_cluster.get("lock_api_version") == "6.5"


async def test_an_unknown_tag_report_names_the_tag_uid(doorman_cluster):
    """`0x38` carries the UID of the tag the lock rejected; no other frame reports it."""
    hdr, args = doorman_cluster.deserialize(UNKNOWN_TAG_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("unknown_tag") == "01020304"


async def test_a_short_unknown_tag_body_leaves_the_last_uid_alone(doorman_cluster):
    """A body without four UID bytes after its `0xff` prefix is not a tag id."""
    hdr, args = doorman_cluster.deserialize(UNKNOWN_TAG_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    hdr, args = doorman_cluster.deserialize(SHORT_UNKNOWN_TAG_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("unknown_tag") == "01020304"


async def test_a_user_report_only_carries_the_status_byte(doorman_cluster):
    """`0x31`/`0x32` name a slot, which has no entity; the status byte still sets the battery."""
    hdr, args = doorman_cluster.deserialize(USER_ADDED_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert doorman_cluster.get("battery_low") is False


async def test_session_established_re_sends_the_recorded_request(
    doorman_cluster, MockAppController
):
    """`0x25` is recorded wherever it comes from, and re-sent once per `0x3B`."""
    payload = [0x01, 0x00, 0x12, 0x34, 0x56] + [0xFF] * 12
    await doorman_cluster.command(
        ymzb100.Ymzb100EaccCluster.ServerCommandDefs.integration_mode_activation.id,
        payload=payload,
    )

    hdr, args = doorman_cluster.deserialize(SESSION_ESTABLISHED_FRAME)
    doorman_cluster.handle_message(hdr, args)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    requests = [
        call
        for call in MockAppController.request.call_args_list
        if call.kwargs["data"][2] == 0x25
    ]
    # The service call itself, then one re-send: the duplicate `0x3B` is inside the rate limit.
    assert len(requests) == 2
    assert all(call.kwargs["expect_reply"] is False for call in requests)
    # zigpy builds the service call with `0x01` frame control, the quirk's own frame sets `0x11`.
    assert requests[0].kwargs["data"][0] == 0x01
    resend = requests[1].kwargs["data"]
    assert resend[0] == 0x11
    assert resend[3:] == bytes(payload)


@pytest.mark.parametrize(
    ("method", "args", "payload"),
    (
        ("datek_delete_user", (7,), "0107"),
        ("get_configuration_parameter", (0x10,), "fc10"),
        ("set_configuration_parameter", (0x10, 100), "fd1064"),
    ),
)
async def test_declared_commands_put_their_arguments_on_the_wire(
    doorman_cluster, MockAppController, method, args, payload
):
    """The declared server commands serialize to the payloads the module parses."""
    await getattr(doorman_cluster, method)(*args)

    assert _sent_frames(MockAppController)[-1][2:] == bytes.fromhex(payload)


async def test_write_attributes_sends_the_parameter_command(
    doorman_cluster, MockAppController
):
    """A writable parameter is written as `0xFD`, and the shadow keeps the written value."""
    result = await doorman_cluster.write_attributes({"arm_hold_time": 100})

    assert result == [
        [foundation.WriteAttributesStatusRecord(foundation.Status.SUCCESS)]
    ]
    assert _sent_frames(MockAppController)[-1][2:] == bytes([0xFD, 0x10, 0x64])
    assert doorman_cluster.get("arm_hold_time") == 100


async def test_write_attributes_updates_the_shadow_despite_the_cache_flag(
    doorman_cluster,
):
    """The shadow is the only feedback there is, so `update_cache=False` does not turn it off."""
    await doorman_cluster.write_attributes({"arm_hold_time": 100}, update_cache=False)

    assert doorman_cluster.get("arm_hold_time") == 100


async def test_write_attributes_uses_the_wire_domain_of_a_boolean_parameter(
    doorman_cluster, MockAppController
):
    """`auto_relock` on is `0xff` on the wire, which is the switch entity's on value."""
    await doorman_cluster.write_attributes({"auto_relock": True})

    assert _sent_frames(MockAppController)[-1][2:] == bytes([0xFD, 0x02, 0xFF])


async def test_write_attributes_refuses_read_only_and_invalid_values(
    doorman_cluster, MockAppController
):
    """A read-only shadow, an unknown attribute and an out-of-range value never reach the wire."""
    assert await doorman_cluster.write_attributes({"action": "unknown"}) == [
        [foundation.WriteAttributesStatusRecord(foundation.Status.READ_ONLY)]
    ]
    assert await doorman_cluster.write_attributes({"not_an_attribute": 1}) == [
        [
            foundation.WriteAttributesStatusRecord(
                foundation.Status.UNSUPPORTED_ATTRIBUTE
            )
        ]
    ]
    assert await doorman_cluster.write_attributes({"arm_hold_time": 5}) == [
        [foundation.WriteAttributesStatusRecord(foundation.Status.FAILURE)]
    ]
    assert not _sent_frames(MockAppController)


@pytest.mark.parametrize(
    ("command_name", "code_field", "code", "packed"),
    (
        ("set_pin_code", "pin_code", "1234", bytes.fromhex("1234")),
        ("set_rfid_code", "rfid_code", "04aabbccdd", bytes.fromhex("04aabbccdd")),
    ),
)
def test_slot_record_keeps_the_stock_fields_and_packs_the_code(
    command_name, code_field, code, packed
):
    """`0x0101` carries the code as length-prefixed raw bytes; every other field is zigpy's."""
    quirk_command = getattr(ymzb100.Ymzb100DoorLock.ServerCommandDefs, command_name)
    stock_command = getattr(DoorLock.ServerCommandDefs, command_name)
    values = {
        "user_id": 2,
        "user_status": DoorLock.UserStatus.Enabled,
        "user_type": DoorLock.UserType.Unrestricted,
    }

    for field in stock_command.schema.fields:
        if field.name == code_field:
            assert getattr(quirk_command.schema, code_field).type is ymzb100.SlotCode
        else:
            assert getattr(quirk_command.schema, field.name).type is field.type

    record = quirk_command.schema(**values, **{code_field: ymzb100.SlotCode(code)})
    expected = b"".join(
        (
            t.LVBytes(packed)
            if field.name == code_field
            else field.type(values[field.name])
        ).serialize()
        for field in stock_command.schema.fields
    )

    assert record.serialize() == expected


def test_signature_filter():
    """The filter pins the manufacturer code; the device's cluster lists are not its business."""
    device = SimpleNamespace(
        node_desc=SimpleNamespace(manufacturer_code=ymzb100.MANUFACTURER_CODE),
    )
    assert ymzb100.matches_signature(device)

    other_module = SimpleNamespace(
        node_desc=SimpleNamespace(manufacturer_code=0x1337),
    )
    assert not ymzb100.matches_signature(other_module)

    assert ymzb100.matches_signature(SimpleNamespace(node_desc=None, endpoints={}))


async def test_the_wake_pass_reads_the_standard_clusters_once(
    doorman_cluster, monkeypatch
):
    """The one read pass fills the standard clusters' own caches, once per session."""
    basic = doorman_cluster.endpoint.add_input_cluster(Basic.cluster_id)
    basic_reads = AsyncMock(return_value=({}, {}))
    monkeypatch.setattr(basic, "read_attributes", basic_reads)
    power = doorman_cluster.endpoint.add_input_cluster(PowerConfiguration.cluster_id)
    power_reads = AsyncMock(return_value=({}, {}))
    monkeypatch.setattr(power, "read_attributes", power_reads)

    for _ in range(2):
        hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
        doorman_cluster.handle_message(hdr, args)
        await wait_for_zigpy_tasks()

    basic_reads.assert_awaited_once_with(
        [
            Basic.AttributeDefs.app_version.id,
            Basic.AttributeDefs.hw_version.id,
            Basic.AttributeDefs.sw_build_id.id,
        ],
        allow_cache=False,
    )
    power_reads.assert_awaited_once_with(
        [PowerConfiguration.AttributeDefs.battery_voltage.id], allow_cache=False
    )


@pytest.mark.parametrize(
    ("challenge", "nwk", "key"),
    (
        (CHALLENGE[:-1], NWK, ymzb100.EVA_ENABLE_KEY),
        (CHALLENGE + b"\x00", NWK, ymzb100.EVA_ENABLE_KEY),
        (CHALLENGE, NWK, ymzb100.EVA_ENABLE_KEY[:-1]),
        (CHALLENGE, 0x10000, ymzb100.EVA_ENABLE_KEY),
        (CHALLENGE, -1, ymzb100.EVA_ENABLE_KEY),
    ),
)
def test_no_digest_from_a_malformed_challenge_key_or_address(challenge, nwk, key):
    """A wrong length or an address that is not 16 bits would only fail the module's check."""
    with pytest.raises(ValueError):
        ymzb100.compute_auth_digest(challenge, nwk, key)


def test_no_auth_response_frame_from_a_short_challenge():
    """The frame signs whatever it is handed, so the challenge length is checked first."""
    with pytest.raises(ValueError):
        ymzb100.build_auth_response_frame(
            1, CHALLENGE[:-1], NWK, ymzb100.EVA_ENABLE_KEY
        )


def test_pack_digits_refuses_a_half_byte():
    """The lock packs two decimal digits per byte, so an odd code cannot be packed."""
    with pytest.raises(ValueError):
        ymzb100.pack_digits("123")


@pytest.mark.parametrize("slot", (-1, 0x100))
def test_an_integration_request_refuses_a_slot_outside_one_byte(slot):
    """The slot is one byte on the wire, and the payload is re-mapped positionally."""
    with pytest.raises(ValueError):
        ymzb100.encode_integration_mode_activation(slot, "123456")


def test_alarm_type_zero_is_no_event():
    """`0x30` with alarm type 0 reports nothing, so `action` keeps its last value."""
    assert ymzb100.alarm_action(0, 0x01) is None


@pytest.mark.parametrize("value", (0x1A, 0xA1, 0x100))
def test_a_version_that_is_not_bcd_is_not_published(value):
    """A nibble above 9 is no packed BCD version, so the attribute keeps its last value."""
    assert ymzb100.decode_packed_bcd(value) is None


@pytest.mark.parametrize(
    "code_bytes", (b"\x12\x34", b"\x12\x34\x5a", b"\x12\x34\x56\x78")
)
def test_unpack_integration_code_refuses_bytes_that_are_no_code(code_bytes):
    """A code is 5 or 6 decimal digits; a wrong length or a hex nibble is not one."""
    assert ymzb100.unpack_integration_code(code_bytes) is None


@pytest.mark.parametrize("payload", (None, "123456", SimpleNamespace()))
def test_integration_request_refuses_a_payload_that_is_not_bytes(payload):
    """The recorded pair is decoded from the bytes a service call carries."""
    assert ymzb100.decode_integration_request(payload) is None


def test_integration_request_refuses_a_payload_of_the_wrong_length():
    """The module re-maps exactly 17 bytes; another length is not a request it accepts."""
    for length in (
        ymzb100.INTEGRATION_PAYLOAD_LENGTH - 1,
        ymzb100.INTEGRATION_PAYLOAD_LENGTH + 1,
    ):
        assert ymzb100.decode_integration_request(bytes(length)) is None


def test_integration_request_refuses_a_payload_without_a_code():
    """Three code bytes that are not decimal digits are not a door code."""
    payload = bytes([0x01, 0x00]) + b"\xaa\xaa\xaa" + bytes([0xFF]) * 12

    assert ymzb100.decode_integration_request(payload) is None


def test_a_parameter_command_refuses_an_unknown_id():
    """Only the six declared parameters can be asked for or written."""
    with pytest.raises(ValueError):
        ymzb100.encode_get_configuration_parameter(0x03)
    with pytest.raises(ValueError):
        ymzb100.encode_set_configuration_parameter(0x03, 0x01)


def test_a_boolean_cannot_be_written_to_a_parameter_with_three_values():
    """A switch's on/off is only a value of a parameter with exactly two of them."""
    silent_mode = ymzb100.PARAMETERS_BY_ID[0x01]

    with pytest.raises(ValueError):
        ymzb100.validate_parameter(silent_mode, True)


@pytest.mark.parametrize("value", ("quiet", object()))
def test_a_parameter_value_that_is_not_a_number_is_refused(value):
    """Only something that parses as an integer is a value the lock could take."""
    arm_hold_time = ymzb100.PARAMETERS_BY_ID[0x10]

    with pytest.raises(ValueError):
        ymzb100.validate_parameter(arm_hold_time, value)


def test_a_parameter_value_outside_the_parameters_domain_is_refused():
    """`auto_relock` is 0x00 or 0xff on the wire, not the 0x42 between them."""
    auto_relock = ymzb100.PARAMETERS_BY_ID[0x02]

    with pytest.raises(ValueError):
        ymzb100.validate_parameter(auto_relock, 0x42)


@pytest.mark.parametrize("value", (b"\x12\x34", "1234", [0x12, 0x34], (0x12, 0x34)))
def test_slot_code_wraps_hex_and_a_byte_list_in_a_length_prefixed_field(value):
    """A service call passes the packed code as hex or as a JSON byte list; both serialize."""
    assert ymzb100.SlotCode(value).serialize() == bytes.fromhex("021234")


def test_slot_code_accepts_the_locks_full_code_width():
    """The lock's own record allows up to 32 bytes, more than any PIN or tag needs."""
    assert ymzb100.SlotCode(bytes(ymzb100.SLOT_CODE_MAX_BYTES)).serialize() == (
        bytes([ymzb100.SLOT_CODE_MAX_BYTES]) + bytes(ymzb100.SLOT_CODE_MAX_BYTES)
    )


@pytest.mark.parametrize("value", (1234, None, SimpleNamespace()))
def test_slot_code_refuses_anything_that_is_not_bytes(value):
    """An int would become that many zero bytes, which is not the code the user meant."""
    with pytest.raises(ValueError):
        ymzb100.SlotCode(value)


@pytest.mark.parametrize("value", (b"", bytes(ymzb100.SLOT_CODE_MAX_BYTES + 1)))
def test_slot_code_refuses_an_empty_or_oversized_code(value):
    """Both ends matter: an empty field is not a code, and the field holds 32 bytes."""
    with pytest.raises(ValueError):
        ymzb100.SlotCode(value)


async def test_an_integration_mode_report_only_wakes_the_module(
    doorman_cluster, monkeypatch
):
    """A `0x25` report says the module is awake; its two bytes carry nothing to publish."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    reads = _fake_door_lock(doorman_cluster, monkeypatch, lock_state=2)

    hdr, args = doorman_cluster.deserialize(INTEGRATION_MODE_ACT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    # One read, the wake pass's own: the report scheduled none and wrote no attribute, not even
    # the status byte the other reports carry.
    assert reads.await_count == 1
    assert doorman_cluster.get("action") == "unknown"
    assert doorman_cluster.get("battery_low") is None


async def test_an_unknown_command_is_only_logged(
    doorman_cluster, MockAppController, caplog
):
    """The module sends ids the quirk does not decode; they get a log line and no reply."""
    hdr, args = doorman_cluster.deserialize(UNKNOWN_COMMAND_FRAME)
    with caplog.at_level(logging.DEBUG):
        doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert "Unhandled 0xEACC command 0x77" in caplog.text
    # Nothing was answered, and the wake pass still ran.
    assert [frame[2] for frame in _sent_frames(MockAppController)] == [0xFC] * len(
        ymzb100.PARAMETERS
    )


async def test_a_parameter_response_for_an_unknown_id_only_logs(
    doorman_cluster, caplog
):
    """An id the lock was not asked about has no attribute, so none is invented for it."""
    hdr, args = doorman_cluster.deserialize(UNKNOWN_PARAMETER_FRAME)
    with caplog.at_level(logging.DEBUG):
        doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert "0x19 for unknown parameter 0x99" in caplog.text
    assert doorman_cluster.get("silent_mode") is None
    # The status prefix is still applied: every report carries it.
    assert doorman_cluster.get("battery_low") is False


async def test_a_session_report_without_a_recorded_request_sends_nothing(
    doorman_cluster, MockAppController
):
    """`0x3B` only re-sends a `0x25` the user issued; with none, nothing goes back."""
    hdr, args = doorman_cluster.deserialize(SESSION_ESTABLISHED_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert not [frame for frame in _sent_frames(MockAppController) if frame[2] == 0x25]


@pytest.mark.parametrize(
    ("payload", "logged"),
    (
        (SimpleNamespace(), "0x25 payload is not bytes; not recorded"),
        (
            [0x01, 0x00, 0x12, 0x34, 0x56] + [0xFF] * 11,
            "0x25 payload of 16 bytes, slot 01, is not a slot with a 5 or 6 digit code",
        ),
    ),
)
async def test_a_0x25_that_does_not_build_a_frame_is_not_kept(
    doorman_cluster, MockAppController, caplog, payload, logged
):
    """A payload zigpy cannot serialize is logged, and a later `0x3B` re-sends nothing."""
    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises((TypeError, ValueError)),
    ):
        await doorman_cluster.command(INTEGRATION_COMMAND_ID, payload=payload)

    hdr, args = doorman_cluster.deserialize(SESSION_ESTABLISHED_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert logged in caplog.text
    # No `0x25` at all: the refused frame never went out, and the `0x3B` had nothing to re-send.
    assert [frame[2] for frame in _sent_frames(MockAppController)] == [0xFC] * len(
        ymzb100.PARAMETERS
    )


async def test_a_0x25_whose_code_is_not_decimal_is_sent_but_not_re_sent(
    doorman_cluster, MockAppController, caplog
):
    """The user's own frame goes out; the pair is only kept when a code can be unpacked."""
    payload = [0x01, 0x00, 0xAA, 0xAA, 0xAA] + [0xFF] * 12
    with caplog.at_level(logging.DEBUG):
        await doorman_cluster.command(INTEGRATION_COMMAND_ID, payload=payload)

    hdr, args = doorman_cluster.deserialize(SESSION_ESTABLISHED_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert "is not a slot with a 5 or 6 digit code" in caplog.text
    assert (
        len([frame for frame in _sent_frames(MockAppController) if frame[2] == 0x25])
        == 1
    )


async def test_a_challenge_without_a_payload_is_logged_and_ignored(
    doorman_cluster, MockAppController, caplog
):
    """A decoded `0xFE` always has a payload; a hand-made one without is not answered."""
    hdr, _ = doorman_cluster.deserialize(CHALLENGE_FRAME)
    with caplog.at_level(logging.DEBUG):
        doorman_cluster.handle_message(hdr, SimpleNamespace())
    await wait_for_zigpy_tasks()

    assert "0xFE challenge without a payload" in caplog.text
    assert not [frame for frame in _sent_frames(MockAppController) if frame[2] == 0xFE]


async def test_a_failed_auth_response_send_does_not_escape(
    doorman_cluster, monkeypatch, caplog
):
    """A sleepy module may not be reachable when it asks; the quirk logs it and carries on."""
    monkeypatch.setattr(
        doorman_cluster, "_send_frame", AsyncMock(side_effect=asyncio.TimeoutError)
    )

    hdr, args = doorman_cluster.deserialize(CHALLENGE_FRAME)
    with caplog.at_level(logging.DEBUG):
        doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert "0xFE auth response not sent" in caplog.text
    # The gate stays closed, but the dispatch ran to its end: the wake pass reset `action`.
    assert doorman_cluster.get("action") == "unknown"


async def test_a_failed_door_state_read_leaves_the_alarm_state_in_the_cache(
    doorman_cluster, monkeypatch
):
    """A sleeping module answers no read; the cache keeps the state the alarm wrote."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_RETRY_DELAY", 0)
    _fake_door_lock(doorman_cluster, monkeypatch, lock_state=DoorLock.LockState.Locked)
    door_lock = doorman_cluster.endpoint.door_lock

    # The heartbeat consumes the one-shot wake pass, whose read fills the cache.
    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    monkeypatch.setattr(
        door_lock, "read_attributes", AsyncMock(side_effect=asyncio.TimeoutError)
    )
    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    # The alarm is still named, and the state it wrote stays in the cache.
    assert doorman_cluster.get("action") == "tag_unlock"
    assert door_lock.get(DoorLock.AttributeDefs.lock_state.name) == (
        DoorLock.LockState.Unlocked
    )


async def test_a_failed_door_state_read_is_retried_once(doorman_cluster, monkeypatch):
    """A raise on the read is retried once, like a value that contradicts the alarm."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_RETRY_DELAY", 0)
    reads = _fake_door_lock(
        doorman_cluster, monkeypatch, lock_state=DoorLock.LockState.Locked
    )

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    reads.side_effect = [
        asyncio.TimeoutError,
        (
            {
                DoorLock.AttributeDefs.lock_state.id: DoorLock.LockState.Unlocked,
                DoorLock.AttributeDefs.door_state.id: DoorLock.DoorState.Closed,
            },
            {},
        ),
    ]
    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert reads.await_count == wake_reads + 2


async def test_a_failed_door_state_re_read_stops_there(doorman_cluster, monkeypatch):
    """The second read is a courtesy; when it fails, the first read's value stands."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_RETRY_DELAY", 0)
    reads = _fake_door_lock(
        doorman_cluster, monkeypatch, lock_state=DoorLock.LockState.Locked
    )

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    # The unlock contradicts the cached state, so it is read again, and that read fails.
    reads.side_effect = [
        (
            {
                DoorLock.AttributeDefs.lock_state.id: DoorLock.LockState.Locked,
                DoorLock.AttributeDefs.door_state.id: DoorLock.DoorState.Closed,
            },
            {},
        ),
        asyncio.TimeoutError,
    ]
    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert reads.await_count == wake_reads + 2
    assert doorman_cluster.get("action") == "tag_unlock"


async def test_a_failed_wake_read_is_skipped(doorman_cluster, monkeypatch):
    """A cluster that does not answer is logged and skipped; the pass reads the next one."""
    basic = doorman_cluster.endpoint.add_input_cluster(Basic.cluster_id)
    monkeypatch.setattr(
        basic, "read_attributes", AsyncMock(side_effect=asyncio.TimeoutError)
    )
    power = doorman_cluster.endpoint.add_input_cluster(PowerConfiguration.cluster_id)
    power_reads = AsyncMock(return_value=({}, {}))
    monkeypatch.setattr(power, "read_attributes", power_reads)

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    power_reads.assert_awaited_once_with(
        [PowerConfiguration.AttributeDefs.battery_voltage.id], allow_cache=False
    )
    assert basic.get(Basic.AttributeDefs.app_version.name) is None


async def test_a_failed_parameter_read_ends_the_parameter_pass(
    doorman_cluster, monkeypatch, caplog
):
    """While the module is asleep, one failed `0xFC` ends the pass instead of six failures."""
    send = AsyncMock(side_effect=asyncio.TimeoutError)
    monkeypatch.setattr(doorman_cluster, "_send_command", send)

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    with caplog.at_level(logging.DEBUG):
        doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert send.await_count == 1
    assert "0xFC read of silent_mode not sent" in caplog.text


async def test_a_refused_reporting_configuration_is_skipped(
    doorman_cluster, monkeypatch, caplog
):
    """A module that ignores configure reporting is asked for both attributes all the same."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    _fake_door_lock(doorman_cluster, monkeypatch, lock_state=2)
    door_lock = doorman_cluster.endpoint.door_lock
    configure = AsyncMock(side_effect=asyncio.TimeoutError)
    monkeypatch.setattr(door_lock, "configure_reporting", configure)

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    with caplog.at_level(logging.DEBUG):
        doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert [call.args[0] for call in configure.await_args_list] == [
        DoorLock.AttributeDefs.lock_state.id,
        DoorLock.AttributeDefs.door_state.id,
    ]
    assert "Configure reporting 0x00 failed" in caplog.text


async def test_a_frame_after_a_minute_refreshes_the_door_state(
    doorman_cluster, monkeypatch
):
    """The module never reports attributes 0/3, so any frame after a minute re-reads them."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    reads = _fake_door_lock(
        doorman_cluster, monkeypatch, lock_state=DoorLock.LockState.Locked
    )

    # The heartbeat consumes the one-shot wake pass, whose read sets the slow-refresh clock.
    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    # A minute later, a frame that maps to no state change at all still re-reads the lock.
    doorman_cluster._door_state_slow_at -= ymzb100.DOOR_STATE_SLOW_REFRESH
    hdr, args = doorman_cluster.deserialize(USER_ADDED_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert reads.await_count == wake_reads + 1


async def test_an_alarm_burst_is_one_door_state_read(doorman_cluster, monkeypatch):
    """Alarms arrive in bursts; the debounce keeps a burst to a single read."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DEBOUNCE", 0.01)
    reads = _fake_door_lock(
        doorman_cluster, monkeypatch, lock_state=DoorLock.LockState.Unlocked
    )

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    for _ in range(3):
        hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
        doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert reads.await_count == wake_reads + 1


async def test_a_second_alarm_inside_the_debounce_window_is_read(
    doorman_cluster, monkeypatch
):
    """An event inside the window moves the read to the window's end instead of losing it."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DEBOUNCE", 0.01)
    reads = _fake_door_lock(
        doorman_cluster, monkeypatch, lock_state=DoorLock.LockState.Unlocked
    )

    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    wake_reads = reads.await_count

    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()
    assert reads.await_count == wake_reads + 1

    # Open a window right before the second alarm, so it lands inside the window.
    doorman_cluster._door_state_read_at = time.monotonic()
    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert reads.await_count == wake_reads + 2


async def test_an_alarm_without_a_door_lock_cluster_reads_nothing(
    doorman_cluster, monkeypatch
):
    """The alarm schedules the read itself; an endpoint with no DoorLock has none to read."""
    monkeypatch.setattr(ymzb100, "DOOR_STATE_READ_DELAY", 0)

    # The heartbeat consumes the one-shot wake pass, which would reset `action` again.
    hdr, args = doorman_cluster.deserialize(HEARTBEAT_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    hdr, args = doorman_cluster.deserialize(ALARM_TAG_UNLOCK_FRAME)
    doorman_cluster.handle_message(hdr, args)
    await wait_for_zigpy_tasks()

    assert getattr(doorman_cluster.endpoint, "door_lock", None) is None
    assert doorman_cluster.get("action") == "tag_unlock"
