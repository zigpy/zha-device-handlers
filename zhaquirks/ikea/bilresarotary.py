"""IKEA Bilresa rotary (scroll wheel) remote control."""

from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import LevelControl

from zhaquirks.builder import QuirkBuilder
from zhaquirks.event import LevelEvent
from zhaquirks.ikea import IKEA

(
    QuirkBuilder(IKEA, "09BA")
    # The wheel only sends the absolute level it moved to, not the direction or steps
    .adds_entity(
        LevelEvent,
        endpoint_id=1,
        cluster_id=LevelControl.cluster_id,
        cluster_type=ClusterType.Client,
        unique_id_suffix="scroll_wheel",
        translation_key="scroll_wheel",
        fallback_name="Scroll wheel",
    )
    .add_to_registry()
)
