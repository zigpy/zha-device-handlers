# Shelly Power Strip Gen4 LED controls

The quirk for `Shelly` / `Power Strip` (S4PL-00416EU) adds:

- **LED color (socket on)** and **LED color (socket off)**: native color pickers
  with brightness, shared by all four sockets according to their relay state.
- **LED indication mode**: Off, Switch, or Power.
- **LED brightness (Power mode)**: brightness while the firmware selects colors
  according to power consumption.

Eight optional RGB/brightness sliders are disabled by default. The four physical
outlet switches and meters retain their normal behavior.

Turning a palette light on selects Switch mode and sends color and brightness
in one RPC. Turning it off sets only that palette's brightness to zero. Turning
it on again restores remembered brightness, or uses 100% if none is known. These
actions configure the indicators; they do not switch the outlets. RGB components
are normalized independently of brightness. Night-mode settings are untouched.

## State and firmware limitations

On affected Shelly firmware, RPC results cannot reliably be read over Zigbee.
The controls remember the last settings successfully sent through ZCL; a transport
acknowledgement does not confirm RPC application success. There is no RPC polling
or automatic initialization write. Cached settings start unknown until written or
restored from Zigpy's attribute cache; a new palette light initially appears off
with unknown color and brightness. Changes through another interface do not
synchronize.

The optional RGB sliders preserve the other cached channels. On the first channel
edit, unknown peer channels become zero. The native color picker sends a complete
RGB palette. Brightness-only edits preserve the existing color.

## TI ZNP coordinator prerequisite

Shelly RPC uses endpoint 239 and profile `0xC001`. Recent Z-Stack firmware with the
default zigpy-znp configuration selects coordinator endpoint 1 (`0x0104`), so the
LED controls require a matching coordinator endpoint and profile-based selection:

```yaml
zha:
  zigpy_config:
    additional_endpoints:
      - endpoint: 239
        profile: 0xC001
        device_type: 0x2001
        device_version: 0
        input_clusters: []
        output_clusters: [0xFC01, 0xFC02]
    znp_config:
      prefer_endpoint_1: false
```

Merge these entries into the existing configuration, preserving other endpoints
and driver settings, then restart Home Assistant. `prefer_endpoint_1` changes
endpoint selection for the entire ZNP network, so verify other devices afterward.
This was tested with a SONOFF ZBDongle-P, firmware `20250321`; no firmware flash,
network reset or re-pairing was required. Other radio drivers need their custom
profile handling verified separately. The quirk does not change radio settings.

## References

- [Shelly PowerStrip API](https://shelly-api-docs.shelly.cloud/gen2/Devices/Gen4/ShellyPowerStripG4/)
- [Shelly RPC cluster](https://shelly-api-docs.shelly.cloud/gen2/Integrations/Zigbee/CustomClusters/RPCCluster/)
- [Zigbee2MQTT support and readback limits](https://www.zigbee2mqtt.io/devices/S4PL-00416EU.html)
- [Issue #5859 and original diagnostics](https://github.com/zigpy/zha-device-handlers/issues/5859)

The test diagnostics are extracted from #5859, with the redacted IEEE address
replaced by a dummy address. Unused integration metadata and attributes without
values or unsupported status are omitted.
