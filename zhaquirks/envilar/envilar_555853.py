"""ENVILAR 555853 two-gang dimmer."""

from zigpy.zcl.clusters.general import LevelControl, OnOff

from zhaquirks.builder import QuirkBuilder

# Endpoints 1 and 2 are the two dimmer channels. Endpoints 3 and 4 (device type
# 0xffff) are phantom outputs with the same On/Off and Level Control clusters,
# which would add a switch and duplicate config entities each. Remove those
# clusters so only the two channels remain, as for the Samotech SM309-S-2CH.
(
    QuirkBuilder("ENVILAR", "555853")
    .child_device(
        "1",
        endpoint_id=1,
        translation_key="channel",
        translation_placeholders={"index": "1"},
        fallback_name="Channel 1",
    )
    .child_device(
        "2",
        endpoint_id=2,
        translation_key="channel",
        translation_placeholders={"index": "2"},
        fallback_name="Channel 2",
    )
    .removes(OnOff.cluster_id, endpoint_id=3)
    .removes(LevelControl.cluster_id, endpoint_id=3)
    .removes(OnOff.cluster_id, endpoint_id=4)
    .removes(LevelControl.cluster_id, endpoint_id=4)
    .add_to_registry()
)
