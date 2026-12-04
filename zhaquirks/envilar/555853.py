"""ENVILAR 555853 two-gang dimmer."""

from zhaquirks.builder import QuirkBuilder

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
    .add_to_registry()
)
