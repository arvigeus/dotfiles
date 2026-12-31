# Tests

Run from the repository root with the Python/native dependencies supplied by the
selected modules. Tests use unittest; target a feature with discovery's `-p`:

```sh
env -u DISPLAY -u WAYLAND_DISPLAY -u HYPRLAND_INSTANCE_SIGNATURE \
    QT_QPA_PLATFORM=offscreen PIPEWIRE_REMOTE=dotfiles-tests-unavailable \
    dbus-run-session -- python3 -B -m unittest discover -s tests -v
python3 -B -m unittest discover -s tests -p 'test_generation.py' -v
```

Unset `DISPLAY_PREVIEW_PLATFORM`, `DISPLAY_PREVIEW_DIR` and `GAMESCOPE_LIVE_TEST`
for an ordinary isolated run. Unix sockets must be permitted: private D-Bus,
HTTP/player fixtures and GnuPG agents need them. Some native probes also need
Qt/KDE development headers and a C++ compiler; optional probes report skips when
those dependencies are unavailable.

## Desktop performance

Use `list` to discover available workloads. Select the affected path with
`--workload` and save the raw samples and verdict with `--output`. Capture and
Spaces are the command-line defaults. Use `--all` to run all offscreen workloads,
as the opt-in update check does.

| Workload | Timed endpoint | Minimum median increase to flag |
| --- | --- | --- |
| `capture`, `spaces` | First open until the screenshot control or first Space is usable | 20 ms and 15% |
| `assistant` | First open until the composer is usable and the fixture's local status check finishes | 20 ms and 15% |
| `startup` | Launch of the private session until the shell UI, theme and notifications are ready | 30 ms and 15% |
| `launcher-search` | Edit a query until the expected application row is selected from a 500-entry fixture | 20 ms and 15% |
| `spaces-library` | Open Movies with 1,000 local records, filter to ten, clear and navigate until the requested poster and detail selection agree | 50 ms and 15% |
| `idle-cpu` | CPU time for the live service and its helpers, as a percentage of one core | 0.5 percentage points and 25% |
| `idle-memory` | Anonymous memory for the live service and its helpers | 32 MiB and 15% |

```sh
python3 -B tests/desktop_benchmark.py list
python3 -B tests/desktop_benchmark.py check --against HEAD --workload launcher-search --output /tmp/desktop-check.json
```

Compare against a revision that differs only by the intended change. If the
working tree already contains unrelated edits, take a measurement before
editing and compare it with a second measurement using the same workload.
Use `--same-source` when isolating a package upgrade.

```sh
python3 -B tests/desktop_benchmark.py measure /tmp/desktop-before.json --workload assistant
# After the change:
python3 -B tests/desktop_benchmark.py measure /tmp/desktop-after.json --workload assistant
python3 -B tests/desktop_benchmark.py compare /tmp/desktop-before.json /tmp/desktop-after.json --output /tmp/desktop-check.json
```

The offscreen runner uses the isolated two-output fixture with a fresh process,
cache and private D-Bus session per sample. The launcher includes the production
query debounce. The Assistant uses a stub status response and measures opening
the UI. Git comparisons alternate baseline and candidate order. Reports retain
raw samples, source fingerprints, installed toolchain and power conditions.
An increase must reach both thresholds and have a candidate lower quartile
above the baseline upper quartile to be flagged (exit 2). An increase of that
size with overlapping samples is inconclusive (exit 3).

The library fixture uses a synthetic worker and the actual Space host, search
delay and catalogue. It excludes disk scans, network access and artwork downloads.
The fixture exercises QML readiness before compositor presentation. For a
workload outside these probes, pick an observable outcome and measure it before
and after. Reuse the appropriate
fixture and define readiness in terms of behavior the user can use. Keep a new
probe in the repository when the workload is worth measuring again.

Measure background work on the running desktop with two quiet windows of the
same duration and power conditions. The service defaults to `desktop-shell.service`.
Pass `--unit` with an exact user service name to scope another process tree.

```sh
python3 -B tests/desktop_benchmark.py idle /tmp/idle-before.json
# After the changed service is running and has settled:
python3 -B tests/desktop_benchmark.py idle /tmp/idle-after.json
python3 -B tests/desktop_benchmark.py compare /tmp/idle-before.json /tmp/idle-after.json
```

Idle sampling reads cgroup counters and records display configuration when
Hyprland IPC is available. Keep the desktop workload and display state fixed
throughout both measurements. Each run rejects service restarts, detected
suspend, sampled power-policy changes and display changes between endpoints.

Use [power-study](../modules/hardware/power/ARCHITECTURE.md#measurement-and-recovery)
for battery, [mpv diagnostics](../modules/media/video/mpv/ARCHITECTURE.md#validation)
for playback and [boot timings](../modules/system/boot/ARCHITECTURE.md) for boot
regressions. Check compositor frame pacing and input on a native Wayland session.

## Fixture boundaries

`support.py` owns repository paths, helper loading, display snapshots, fake
Hyprland IPC and shared QML setup. `support.run_qml()` copies production components
into temporary XDG trees, substitutes only native surfaces/helpers and checks
both completion and QML diagnostics. `support.private_bus()` disables service
activation; use it for native service fixtures so they cannot activate real
portals/daemons or register with the user's tray/notification server.

Keep hardware mutations behind fake adapters. Tests must never capture host
microphone/camera audio, play sound, change radios/power/displays, touch the real
clipboard or delete real caches. Deletion/refusal checks still need temporary
HOME/XDG trees. Encryption uses disposable GnuPG homes and keys; package/session
checks use stub commands. User-launched detached fixture processes must be reaped.

Prefer observable results: published files, preserved data, protocol replies,
request ordering and real production QML state. Cover failure/cancellation and
ownership boundaries where they can lose data or leave work running. Avoid
snapshots of package lists, exact widget structure, source substrings and absence
of retired implementations. Native configuration invariants remain useful when
they guard a concrete interaction, such as plugin merge order or firewall scope.

## Native checks

Offscreen fixtures cannot establish compositor focus/stacking, multi-output scale
or hotplug behavior, device authorization, audible playback, real capture quality
or download completion. Check the changed path with disposable data after apply;
inspect installed links, `hyprctl configerrors`, service state and journal errors.

`DISPLAY_PREVIEW_PLATFORM=wayland` opens real preview windows; use deliberately.
Native tooltip tests on offset outputs may require moving the compositor pointer,
since Qt's simulated move does not reliably reach that output. Restore it after
checking. The opt-in `GAMESCOPE_LIVE_TEST=1` probe is documented in the
[Gamescope architecture](../modules/gaming/gamescope-session/ARCHITECTURE.md).
See [mpv diagnostics](../modules/media/video/mpv/ARCHITECTURE.md#validation) for
physical render measurements and [Capture](../modules/desktop/quickshell/ARCHITECTURE.md#capture)
for the Qt camera-enumeration workaround and its removal probe.
