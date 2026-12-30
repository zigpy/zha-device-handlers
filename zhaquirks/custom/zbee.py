"""Quirks for steanlab ZBee e-paper ESL tags (1.54" to 4.37")."""

from typing import Final

import zigpy.types as t
from zigpy.zcl import foundation
from zigpy.zcl.foundation import (
    BaseAttributeDefs,
    BaseCommandDefs,
    ZCLAttributeDef,
    ZCLCommandDef,
)

from zhaquirks import CustomCluster
from zhaquirks.builder import EntityPlatform, EntityType, QuirkBuilder


class RawBytes(bytes):
    """Raw bytes without length prefix for ZCL img_data chunks."""

    def serialize(self) -> bytes:
        """Serialize raw payload unchanged."""
        return self

    @classmethod
    def deserialize(cls, data: bytes) -> tuple["RawBytes", bytes]:
        """Deserialize all remaining bytes."""
        return cls(data), b""


class ZBeePanelAccent(t.enum8):
    """Display accent color options."""

    Normal = 0x00
    Yellow = 0x01
    Red = 0x02


class ZBee420PanelAccent(t.enum8):
    """Display accent color options for 3-color BWR panels."""

    Normal = 0x00
    Red = 0x02


class ZBeePanelLed(t.enum8):
    """Notification RGB LED blink color options."""

    Off = 0x00
    Red = 0x01
    Green = 0x02
    Blue = 0x03
    Yellow = 0x04


class ZBee154PanelLayout(t.enum8):
    """Display layout options for ZBee154."""

    Classic = 0x00
    Sensor = 0x01
    Alert = 0x02
    QR = 0x03
    Chart = 0x04


class ZBeePanelLayout(t.enum8):
    """Display layout options for ZBee213/350/420/437."""

    Classic = 0x00
    Sensor = 0x01
    Alert = 0x02
    QR = 0x03
    Chart = 0x04
    Custom = 0x05
    Dashboard = 0x06


class ZBee154PanelStatus(t.enum8):
    """Last panel operation status for ZBee154."""

    OK = 0x00
    Refreshing = 0x01
    LowBatterySkip = 0x02
    BusyTimeout = 0x03
    QRError = 0x04


class ZBee213PanelStatus(t.enum8):
    """Last panel operation status for ZBee213."""

    OK = 0x00
    Refreshing = 0x01
    LowBatterySkip = 0x02
    BusyTimeout = 0x03
    QRError = 0x04
    ImgError = 0x05


class ZBee350PanelStatus(t.enum8):
    """Last panel operation status for ZBee350 and ZBee420."""

    OK = 0x00
    Refreshing = 0x01
    LowBatterySkip = 0x02
    BusyTimeout = 0x03
    QRError = 0x04
    WaveformBad = 0x05
    ImgError = 0x06


class ZBee437PanelStatus(t.enum8):
    """Last panel operation status for ZBee437."""

    OK = 0x00
    Refreshing = 0x01
    LowBatterySkip = 0x02
    BusyTimeout = 0x03
    QRError = 0x04
    ImgError = 0x05
    WaveformBad = 0x06


class ZBeePanelRotation(t.enum8):
    """Runtime display rotation options."""

    Rotate0 = 0x00
    Rotate90 = 0x01
    Rotate180 = 0x02
    Rotate270 = 0x03


class ZBee154PanelCluster(CustomCluster):
    """Cluster 0xFC00 for ZBee154 e-paper tag."""

    cluster_id = 0xFC00
    name = "ZBee Panel"
    ep_attribute = "zbee_panel"
    manufacturer_id_override = foundation.ZCLHeader.NO_MANUFACTURER_ID

    class AttributeDefs(BaseAttributeDefs):
        """Attribute definitions for cluster 0xFC00."""

        line1: Final = ZCLAttributeDef(
            id=0x0000,
            type=t.CharacterString,
            access="rw",
            is_manufacturer_specific=False,
        )
        line2: Final = ZCLAttributeDef(
            id=0x0001,
            type=t.CharacterString,
            access="rw",
            is_manufacturer_specific=False,
        )
        line3: Final = ZCLAttributeDef(
            id=0x0002,
            type=t.CharacterString,
            access="rw",
            is_manufacturer_specific=False,
        )
        line4: Final = ZCLAttributeDef(
            id=0x0003,
            type=t.CharacterString,
            access="rw",
            is_manufacturer_specific=False,
        )
        accent: Final = ZCLAttributeDef(
            id=0x0004,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        panel_timeouts: Final = ZCLAttributeDef(
            id=0x0005,
            type=t.uint8_t,
            access="rp",
            is_manufacturer_specific=False,
        )
        notify_led: Final = ZCLAttributeDef(
            id=0x0006,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        panel_temp_raw: Final = ZCLAttributeDef(
            id=0x0007,
            type=t.uint16_t,
            access="rp",
            is_manufacturer_specific=False,
        )
        invert: Final = ZCLAttributeDef(
            id=0x0008,
            type=t.Bool,
            access="rw",
            is_manufacturer_specific=False,
        )
        icon: Final = ZCLAttributeDef(
            id=0x0009,
            type=t.uint16_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        layout: Final = ZCLAttributeDef(
            id=0x000A,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=False,
        )
        refresh_seq: Final = ZCLAttributeDef(
            id=0x000B,
            type=t.uint16_t,
            access="rp",
            is_manufacturer_specific=False,
        )
        panel_status: Final = ZCLAttributeDef(
            id=0x000C,
            type=t.uint8_t,
            access="rp",
            is_manufacturer_specific=False,
        )
        rotation: Final = ZCLAttributeDef(
            id=0x000D,
            type=t.uint8_t,
            access="rw",
            is_manufacturer_specific=False,
        )


class ZBeePanelCluster(ZBee154PanelCluster):
    """Cluster 0xFC00 with compressed custom image commands."""

    class ServerCommandDefs(BaseCommandDefs):
        """Server command definitions for custom image streaming."""

        img_begin: Final = ZCLCommandDef(
            id=0x10,
            schema={
                "total_len": t.uint32_t,
                "crc32": t.uint32_t,
                "format": t.uint8_t,
            },
            is_manufacturer_specific=False,
        )
        img_data: Final = ZCLCommandDef(
            id=0x11,
            schema={"offset": t.uint32_t, "data": RawBytes},
            is_manufacturer_specific=False,
        )
        img_end: Final = ZCLCommandDef(
            id=0x12,
            schema={},
            is_manufacturer_specific=False,
        )
        img_abort: Final = ZCLCommandDef(
            id=0x13,
            schema={},
            is_manufacturer_specific=False,
        )


def _register_zbee_quirk(
    model: str,
    *,
    cluster_cls: type[ZBee154PanelCluster],
    layout_enum: type[t.enum8],
    accent_enum: type[t.enum8],
    status_enum: type[t.enum8],
    max_icon_id: int,
) -> None:
    """Register a ZBee v2 quirk for the given model."""
    (
        QuirkBuilder("steanlab", model)
        .replaces(cluster_cls, endpoint_id=1)
        .enum(
            cluster_cls.AttributeDefs.layout.name,
            layout_enum,
            cluster_cls.cluster_id,
            endpoint_id=1,
            translation_key="panel_layout",
            fallback_name="Layout",
        )
        .number(
            cluster_cls.AttributeDefs.icon.name,
            cluster_cls.cluster_id,
            endpoint_id=1,
            min_value=0,
            max_value=max_icon_id,
            step=1,
            translation_key="panel_icon",
            fallback_name="Icon ID",
        )
        .enum(
            cluster_cls.AttributeDefs.accent.name,
            accent_enum,
            cluster_cls.cluster_id,
            endpoint_id=1,
            translation_key="panel_accent",
            fallback_name="Accent",
        )
        .enum(
            cluster_cls.AttributeDefs.notify_led.name,
            ZBeePanelLed,
            cluster_cls.cluster_id,
            endpoint_id=1,
            translation_key="panel_notify_led",
            fallback_name="Notify LED",
        )
        .switch(
            cluster_cls.AttributeDefs.invert.name,
            cluster_cls.cluster_id,
            endpoint_id=1,
            translation_key="panel_invert",
            fallback_name="Invert",
        )
        .enum(
            cluster_cls.AttributeDefs.rotation.name,
            ZBeePanelRotation,
            cluster_cls.cluster_id,
            endpoint_id=1,
            translation_key="panel_rotation",
            fallback_name="Rotation",
        )
        .enum(
            cluster_cls.AttributeDefs.panel_status.name,
            status_enum,
            cluster_cls.cluster_id,
            endpoint_id=1,
            entity_platform=EntityPlatform.SENSOR,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="panel_status",
            fallback_name="Panel status",
        )
        .sensor(
            cluster_cls.AttributeDefs.panel_timeouts.name,
            cluster_cls.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="panel_timeouts",
            fallback_name="Panel timeouts",
        )
        .sensor(
            cluster_cls.AttributeDefs.panel_temp_raw.name,
            cluster_cls.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="panel_temp_raw",
            fallback_name="Panel temp raw",
        )
        .sensor(
            cluster_cls.AttributeDefs.refresh_seq.name,
            cluster_cls.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="panel_refresh_seq",
            fallback_name="Refresh seq",
        )
        .add_to_registry()
    )


_register_zbee_quirk(
    "ZBee154",
    cluster_cls=ZBee154PanelCluster,
    layout_enum=ZBee154PanelLayout,
    accent_enum=ZBeePanelAccent,
    status_enum=ZBee154PanelStatus,
    max_icon_id=24,
)
_register_zbee_quirk(
    "ZBee213",
    cluster_cls=ZBeePanelCluster,
    layout_enum=ZBeePanelLayout,
    accent_enum=ZBeePanelAccent,
    status_enum=ZBee213PanelStatus,
    max_icon_id=32,
)
_register_zbee_quirk(
    "ZBee350",
    cluster_cls=ZBeePanelCluster,
    layout_enum=ZBeePanelLayout,
    accent_enum=ZBeePanelAccent,
    status_enum=ZBee350PanelStatus,
    max_icon_id=32,
)
_register_zbee_quirk(
    "ZBee420",
    cluster_cls=ZBeePanelCluster,
    layout_enum=ZBeePanelLayout,
    accent_enum=ZBee420PanelAccent,
    status_enum=ZBee350PanelStatus,
    max_icon_id=32,
)
_register_zbee_quirk(
    "ZBee437",
    cluster_cls=ZBeePanelCluster,
    layout_enum=ZBeePanelLayout,
    accent_enum=ZBeePanelAccent,
    status_enum=ZBee437PanelStatus,
    max_icon_id=32,
)
