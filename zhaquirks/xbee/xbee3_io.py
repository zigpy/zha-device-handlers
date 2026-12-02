"""Digi XBee 3 module."""

from zigpy.profiles import zha
from zigpy.zcl.clusters.general import AnalogOutput

from zhaquirks.xbee import (
    LEGACY_PIN_ENDPOINT,
    PWM_PINS,
    XBeePWM,
    is_xbee_device,
    xbee_quirk,
)

is_xbee3 = is_xbee_device(zha.DeviceType.LEVEL_CONTROL_SWITCH)

builder = xbee_quirk(is_xbee3, model="XBee3")

for output, pin in enumerate(PWM_PINS):
    builder.adds_entity(
        XBeePWM,
        output=output,
        unique_id_suffix=f"{LEGACY_PIN_ENDPOINT + pin}-{AnalogOutput.cluster_id}",
        translation_key="pwm_output",
        translation_placeholders={"number": str(output)},
        fallback_name=f"PWM output {output}",
    )

builder.add_to_registry()
