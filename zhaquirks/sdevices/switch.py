"""SDevices smart wall switches.

Covers the native SDevices wall switches:

* SBDV-00196  Smart Wall Switch (with neutral, single button)
* SBDV-00197  Smart Wall Switch (with optional neutral, single button)
* SBDV-00199  Smart Wall Switch (with neutral, two buttons)
* SBDV-00200  Smart Wall Switch (with optional neutral, two buttons)

The "optional neutral" models (00197 / 00200) additionally expose
``power_profile`` / ``led_indication_type`` / ``neutral_presence``.

The two-button models (00199 / 00200) are dual-mode: they announce either as a
two-gang switch (relays on EP1/EP2) or as a window covering (EP3). Both signatures
share one quirk registration per model; covering-mode entity metadata lives in
``cover.py``.

The relays are exposed as ``switch`` entities: the endpoint device type is set
to ``ON_OFF_OUTPUT`` so ZHA maps the ``OnOff`` cluster to the switch platform,
matching the reference ``zigbee-herdsman-converters`` implementation.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import zigpy.device
from zigpy.profiles import zha
import zigpy.types as t
from zigpy.zcl import ClusterType
from zigpy.zcl.clusters.general import MultistateInput, OnOff

from zhaquirks.builder import (
    ButtonEvent,
    ButtonEventType,
    EntityType,
    QuirkBuilder,
    UnitOfTime,
)
from zhaquirks.const import (
    BUTTON_1,
    BUTTON_2,
    COMMAND,
    DOUBLE_PRESS,
    LONG_PRESS,
    SHORT_PRESS,
)
from zhaquirks.device import CustomZigpyDevice
from zhaquirks.sdevices import (
    SDEVICES,
    ButtonEventMode,
    LedIndicationType,
    PowerProfile,
    RelayMode,
    SDevicesButtonCluster,
    SDevicesCluster,
    SDevicesDiagnosticCluster,
    SDevicesOnOffCluster,
    SDevicesReportingCluster,
    SDevicesTwoButtonCluster,
    SDevicesWindowCoveringCluster,
)
from zhaquirks.sdevices.cover import _add_cover_entities

if TYPE_CHECKING:
    from zigpy.application import ControllerApplication

_READ_ON_STARTUP = {"attribute_initialized_from_cache": False}


def _add_button_event(
    qb: QuirkBuilder,
    *,
    number: int,
    endpoint_id: int,
    release_command: str | None = None,
    child_device_id: str | None = None,
) -> QuirkBuilder:
    """Expose button reports through HA's standard event entity."""
    button = BUTTON_1 if number == 1 else BUTTON_2
    events = [
        ButtonEvent(
            event_type=ButtonEventType.SINGLE_PRESS,
            trigger=(SHORT_PRESS, button),
        ),
        ButtonEvent(
            event_type=ButtonEventType.MULTI_PRESS,
            trigger=(DOUBLE_PRESS, button),
            press_count=2,
        ),
        ButtonEvent(
            event_type=ButtonEventType.LONG_PRESS_START,
            trigger=(LONG_PRESS, button),
        ),
    ]
    if release_command is not None:
        events.append(
            ButtonEvent(
                event_type=ButtonEventType.LONG_PRESS_END,
                event_data={COMMAND: release_command},
            )
        )
    return qb.button_event_numbered(
        number=number,
        events=events,
        cluster_id=MultistateInput.cluster_id,
        cluster_type=ClusterType.Server,
        endpoint_id=endpoint_id,
        child_device_id=child_device_id,
    )


class SDevicesSwitchCoverDevice(CustomZigpyDevice):
    """Clone dual-mode switches and expose every present OnOff endpoint as switch."""

    def __init__(
        self,
        application: ControllerApplication,
        ieee: t.EUI64,
        nwk: t.NWK,
        replaces: zigpy.device.Device,
    ) -> None:
        """Preserve the interviewed signature while correcting relay device types."""
        super().__init__(application, ieee, nwk, replaces)
        for endpoint in self.non_zdo_endpoints:
            if OnOff.cluster_id in endpoint.in_clusters:
                endpoint.device_type = zha.DeviceType.ON_OFF_OUTPUT


def _add_channel(qb: QuirkBuilder, endpoint_id: int) -> QuirkBuilder:
    """Match the child device ID and name used by ZHA's automatic split."""
    return qb.child_device(
        str(endpoint_id),
        endpoint_id=endpoint_id,
        translation_key="channel",
        translation_placeholders={"index": str(endpoint_id)},
        fallback_name=f"Channel {endpoint_id}",
    )


def _add_optional_neutral(qb: QuirkBuilder, *, endpoint_id: int = 1) -> QuirkBuilder:
    """Add the extra entities of the "optional neutral" models (00197 / 00200)."""
    return (
        qb.enum(
            "power_profile",
            PowerProfile,
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            entity_type=EntityType.CONFIG,
            child_device_id=None,
            translation_key="power_profile",
            fallback_name="Power profile",
            **_READ_ON_STARTUP,
        )
        .enum(
            "led_indication_type",
            LedIndicationType,
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            entity_type=EntityType.CONFIG,
            child_device_id=None,
            translation_key="led_indication_type",
            fallback_name="LED indication type",
            **_READ_ON_STARTUP,
        )
        .binary_sensor(
            "neutral_presence",
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id=None,
            translation_key="neutral_presence",
            fallback_name="Neutral presence",
            **_READ_ON_STARTUP,
        )
    )


def _add_led_entities(
    qb: QuirkBuilder, *, endpoint_id: int, include_on: bool
) -> QuirkBuilder:
    """Add the LED indicator entities for one endpoint.

    ``include_on`` adds the ON-state LED set; the OFF-state set is always added.
    """
    if include_on:
        qb = (
            qb.switch(
                "led_indicator_on_enable",
                SDevicesCluster.cluster_id,
                endpoint_id=endpoint_id,
                entity_type=EntityType.CONFIG,
                translation_key="led_indicator_on_enable",
                fallback_name="LED indicator (on)",
                **_READ_ON_STARTUP,
            )
            .number(
                "led_indicator_on_h",
                SDevicesCluster.cluster_id,
                endpoint_id=endpoint_id,
                min_value=0,
                max_value=359,
                step=1,
                unit="°",
                entity_type=EntityType.CONFIG,
                translation_key="led_indicator_on_h",
                fallback_name="LED hue (on)",
                **_READ_ON_STARTUP,
            )
            .number(
                "led_indicator_on_s",
                SDevicesCluster.cluster_id,
                endpoint_id=endpoint_id,
                min_value=0,
                max_value=254,
                step=1,
                entity_type=EntityType.CONFIG,
                translation_key="led_indicator_on_s",
                fallback_name="LED saturation (on)",
                **_READ_ON_STARTUP,
            )
            .number(
                "led_indicator_on_b",
                SDevicesCluster.cluster_id,
                endpoint_id=endpoint_id,
                min_value=1,
                max_value=254,
                step=1,
                entity_type=EntityType.CONFIG,
                translation_key="led_indicator_on_b",
                fallback_name="LED brightness (on)",
                **_READ_ON_STARTUP,
            )
        )
    return (
        qb.switch(
            "led_indicator_off_enable",
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            entity_type=EntityType.CONFIG,
            translation_key="led_indicator_off_enable",
            fallback_name="LED indicator (off)",
            **_READ_ON_STARTUP,
        )
        .number(
            "led_indicator_off_h",
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            min_value=0,
            max_value=359,
            step=1,
            unit="°",
            entity_type=EntityType.CONFIG,
            translation_key="led_indicator_off_h",
            fallback_name="LED hue (off)",
            **_READ_ON_STARTUP,
        )
        .number(
            "led_indicator_off_s",
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            min_value=0,
            max_value=254,
            step=1,
            entity_type=EntityType.CONFIG,
            translation_key="led_indicator_off_s",
            fallback_name="LED saturation (off)",
            **_READ_ON_STARTUP,
        )
        .number(
            "led_indicator_off_b",
            SDevicesCluster.cluster_id,
            endpoint_id=endpoint_id,
            min_value=1,
            max_value=254,
            step=1,
            entity_type=EntityType.CONFIG,
            translation_key="led_indicator_off_b",
            fallback_name="LED brightness (off)",
            **_READ_ON_STARTUP,
        )
    )


def _add_gang(qb: QuirkBuilder, endpoint_id: int) -> QuirkBuilder:
    """Add the per-gang config entities of a two-button switch (00199 / 00200)."""
    qb = qb.enum(
        "sdevices_relay_decouple",
        RelayMode,
        OnOff.cluster_id,
        endpoint_id=endpoint_id,
        entity_type=EntityType.CONFIG,
        translation_key="relay_mode",
        fallback_name="Relay mode",
        **_READ_ON_STARTUP,
    )
    qb = qb.enum(
        "button_event_mode",
        ButtonEventMode,
        SDevicesCluster.cluster_id,
        endpoint_id=endpoint_id,
        entity_type=EntityType.CONFIG,
        translation_key="event_mode",
        fallback_name="Event mode",
        **_READ_ON_STARTUP,
    )
    qb = qb.switch(
        "button_enable_multi_click",
        SDevicesCluster.cluster_id,
        endpoint_id=endpoint_id,
        entity_type=EntityType.CONFIG,
        translation_key="allow_double_click",
        fallback_name="Allow double click",
        **_READ_ON_STARTUP,
    )
    qb = qb.number(
        "sdevices_move_rate",
        SDevicesCluster.cluster_id,
        endpoint_id=endpoint_id,
        min_value=0,
        max_value=255,
        step=1,
        entity_type=EntityType.CONFIG,
        translation_key="move_rate",
        fallback_name="Move rate",
        **_READ_ON_STARTUP,
    )
    return _add_led_entities(qb, endpoint_id=endpoint_id, include_on=True)


def _single_button_switch(
    manufacturer: str, model: str, *, optional_neutral: bool = False
) -> QuirkBuilder:
    """Build a single-button SDevices wall switch (00196 / 00197)."""
    qb = (
        # Relay EP1 -> switch platform (device type ON_OFF_OUTPUT).
        QuirkBuilder(manufacturer, model)
        .replaces_endpoint(1, device_type=zha.DeviceType.ON_OFF_OUTPUT)
        .replaces(SDevicesOnOffCluster)
        .replaces(SDevicesButtonCluster)
        .replaces(SDevicesDiagnosticCluster)
        .replaces(SDevicesReportingCluster if optional_neutral else SDevicesCluster)
        .enum(
            "sdevices_relay_decouple",
            RelayMode,
            OnOff.cluster_id,
            entity_type=EntityType.CONFIG,
            translation_key="relay_mode",
            fallback_name="Relay mode",
            **_READ_ON_STARTUP,
        )
        .enum(
            "button_event_mode",
            ButtonEventMode,
            SDevicesCluster.cluster_id,
            entity_type=EntityType.CONFIG,
            translation_key="event_mode",
            fallback_name="Event mode",
            **_READ_ON_STARTUP,
        )
        .switch(
            "button_enable_multi_click",
            SDevicesCluster.cluster_id,
            entity_type=EntityType.CONFIG,
            translation_key="allow_double_click",
            fallback_name="Allow double click",
            **_READ_ON_STARTUP,
        )
        .switch(
            "child_lock",
            SDevicesCluster.cluster_id,
            entity_type=EntityType.CONFIG,
            translation_key="child_lock",
            fallback_name="Child lock",
            **_READ_ON_STARTUP,
        )
        .number(
            "sdevices_move_rate",
            SDevicesCluster.cluster_id,
            min_value=0,
            max_value=255,
            step=1,
            entity_type=EntityType.CONFIG,
            translation_key="move_rate",
            fallback_name="Move rate",
            **_READ_ON_STARTUP,
        )
    )
    qb = _add_led_entities(qb, endpoint_id=1, include_on=True)
    qb = (
        qb.sensor(
            "sdevices_uptime_s",
            SDevicesDiagnosticCluster.cluster_id,
            unit=UnitOfTime.SECONDS,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="uptime",
            fallback_name="Uptime",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "number_of_resets",
            SDevicesDiagnosticCluster.cluster_id,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="resets_count",
            fallback_name="Resets count",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_button1_clicks",
            SDevicesDiagnosticCluster.cluster_id,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="pairing_button_clicks",
            fallback_name="Pairing button clicks",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_button2_clicks",
            SDevicesDiagnosticCluster.cluster_id,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="wall_button_clicks",
            fallback_name="Wall button clicks",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_relay1_switches",
            SDevicesDiagnosticCluster.cluster_id,
            entity_type=EntityType.DIAGNOSTIC,
            translation_key="relay_switches_1",
            fallback_name="Relay 1 switches",
            **_READ_ON_STARTUP,
        )
        .device_automation_triggers(
            {
                (SHORT_PRESS, BUTTON_1): {COMMAND: "button_single"},
                (DOUBLE_PRESS, BUTTON_1): {COMMAND: "button_double"},
                (LONG_PRESS, BUTTON_1): {COMMAND: "button_hold"},
            }
        )
    )
    if optional_neutral:
        qb = _add_optional_neutral(qb, endpoint_id=1)
    return _add_button_event(
        qb,
        number=1,
        endpoint_id=1,
        release_command="button_hold_release" if model == "SBDV-00197" else None,
    )


def _two_button_switch(
    manufacturer: str, model: str, *, optional_neutral: bool = False
) -> QuirkBuilder:
    """Build both signatures of a two-button SDevices switch (00199 / 00200)."""
    qb = (
        QuirkBuilder(manufacturer, model)
        .zigpy_device_class(SDevicesSwitchCoverDevice)
        .replace_cluster_occurrences(
            SDevicesOnOffCluster, replace_client_instances=False
        )
        .replace_cluster_occurrences(
            SDevicesTwoButtonCluster, replace_client_instances=False
        )
        .replace_cluster_occurrences(
            SDevicesWindowCoveringCluster, replace_client_instances=False
        )
        .replace_cluster_occurrences(
            SDevicesDiagnosticCluster, replace_client_instances=False
        )
        .replace_cluster_occurrences(
            SDevicesReportingCluster, replace_client_instances=False
        )
    )
    for endpoint_id in (1, 2):
        qb = _add_channel(qb, endpoint_id)
    for endpoint_id in (1, 2):
        qb = _add_gang(qb, endpoint_id)
    qb = qb.switch(
        "child_lock",
        SDevicesCluster.cluster_id,
        endpoint_id=1,
        entity_type=EntityType.CONFIG,
        child_device_id=None,
        translation_key="child_lock",
        fallback_name="Child lock",
        **_READ_ON_STARTUP,
    )
    qb = (
        qb.sensor(
            "sdevices_uptime_s",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            unit=UnitOfTime.SECONDS,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id=None,
            translation_key="uptime",
            fallback_name="Uptime",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "number_of_resets",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id=None,
            translation_key="resets_count",
            fallback_name="Resets count",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_button1_clicks",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id=None,
            translation_key="pairing_button_clicks",
            fallback_name="Pairing button clicks",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_button2_clicks",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id="1",
            translation_key="button_clicks",
            fallback_name="Button clicks",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_button3_clicks",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id="2",
            translation_key="button_clicks",
            fallback_name="Button clicks",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_relay1_switches",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id="1",
            translation_key="relay_switches",
            fallback_name="Relay switches",
            **_READ_ON_STARTUP,
        )
        .sensor(
            "sdevices_relay2_switches",
            SDevicesDiagnosticCluster.cluster_id,
            endpoint_id=1,
            entity_type=EntityType.DIAGNOSTIC,
            child_device_id="2",
            translation_key="relay_switches",
            fallback_name="Relay switches",
            **_READ_ON_STARTUP,
        )
        .device_automation_triggers(
            {
                (SHORT_PRESS, BUTTON_1): {COMMAND: "single_switch_1"},
                (DOUBLE_PRESS, BUTTON_1): {COMMAND: "double_switch_1"},
                (LONG_PRESS, BUTTON_1): {COMMAND: "hold_switch_1"},
                (SHORT_PRESS, BUTTON_2): {COMMAND: "single_switch_2"},
                (DOUBLE_PRESS, BUTTON_2): {COMMAND: "double_switch_2"},
                (LONG_PRESS, BUTTON_2): {COMMAND: "hold_switch_2"},
            }
        )
    )
    qb = _add_cover_entities(qb)
    if optional_neutral:
        qb = _add_optional_neutral(qb, endpoint_id=1)
        qb = _add_optional_neutral(qb, endpoint_id=3)
    for endpoint_id in (1, 2):
        qb = _add_button_event(
            qb,
            number=endpoint_id,
            endpoint_id=endpoint_id,
            child_device_id=str(endpoint_id),
        )
    return qb


_single_button_switch(SDEVICES, "SBDV-00196").add_to_registry()
_single_button_switch(SDEVICES, "SBDV-00197", optional_neutral=True).add_to_registry()
_two_button_switch(SDEVICES, "SBDV-00199").add_to_registry()
_two_button_switch(SDEVICES, "SBDV-00200", optional_neutral=True).add_to_registry()
