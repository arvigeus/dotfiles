# Zephyrus hardware integration

`config.json` owns the asusctl dependency. The module's
host check installs its assets only for the Zephyrus host.

`gaming-session.conf` leaves the compositor GPU on `auto`: in hybrid mode the
connected laptop/external outputs belong to the integrated 680M, while MUX
changes can route them elsewhere. Gamescope selects the output's GPU; Steam and
games use the discrete GPU through switcheroo-control. See the
[gaming launcher](../../../gaming/gamescope-session/ARCHITECTURE.md).

Local inference uses the RX 6800S only. User-unit drop-ins set Mesa's
device-select layer (`MESA_VK_DEVICE_SELECT=1002:73ef` with
`MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE=1`) for the
[llama.cpp router](../../../ai/llama-cpp/ARCHITECTURE.md) and Pip's
[transcriber](../../../desktop/quickshell/ARCHITECTURE.md#transcription);
otherwise ggml splits the router's layers across both Vulkan devices, starting
with the 680M, and whisper.cpp picks the 680M. In Eco mode, without
the dGPU, Mesa falls back to its default device.

## Keyboard lighting

`symlinks/home/.config/devices/keyboard/backends/asus.py` supplies the ASUS provider
for the shell's [keyboard lighting interface](../../../desktop/quickshell/ARCHITECTURE.md#keyboard).
It augments native `asus:*kbd_backlight` records with the built-in keyboard label
and capabilities from the installed daemon's `xyz.ljones.Aura` D-Bus interface.
Reads never activate the daemon. Only one unambiguous laptop Aura object may
attach to the platform LED; generic Linux brightness remains usable without it.

Effects intersect `SupportedBasicModes` with the adapter's supported handlers.
The RGB preset palette exists only for an active color-capable effect; rainbow
modes hide it. ASUS accepts continuous RGB values, so the swatches are convenience
presets rather than a discrete hardware palette. Effect changes set `LedMode`
using its public numeric ID. Color changes preserve opaque nested enum wire
values and the current speed/direction, and set both breathing colors to the
chosen swatch. Never construct the nested mode value from the public mode number:
Aura's derived enum encoding differs for Pulse. The daemon owns preference
persistence; the shell adds none.

## Battery care and performance

`symlinks/home/.config/devices/power/backends/asus.py` extends the desktop's
[power drawers](../../../desktop/quickshell/ARCHITECTURE.md#battery-and-performance).
It discovers `ChargeControlEndThreshold` through `SupportedProperties` on
`xyz.ljones.Platform` at `/xyz/ljones`. Reads never activate asusd. Charge limits
use the byte-valued property setter and remain persisted by asusd. The adapter
rechecks the unique daemon owner and observed limit before writing, and confirms
both after writing. The supported range is 20–100%, in integer steps, matching
asusd's setter. The shared gauge renders the actual applied value.
Unsupported or unavailable controllers expose no charge-limit controls.

Standard hwmon fan RPM and DRM metrics remain in the shared read-only backend.
The Performance drawer exposes the three coordinated modes; CPU boost and ASUS
profile selection have no independent shell controls. Hardware control ownership
and application integration are defined in the
[power architecture](../../power/ARCHITECTURE.md).
