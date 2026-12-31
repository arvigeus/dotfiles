# Hyprland

This module configures the desktop and its session. Edit the Lua files under
`symlinks/home/.config/hypr/`; Hyprland reloads them automatically. After
something rewrites several of them at once, such as a Git checkout, pull or
rebase, automatic reload can pick up a mix of old and new files. Use
**Spaces → Restart → Reload desktop**, or run `hyprctl reload config-only` to
reload Hyprland on its own. Run `hyprctl configerrors` to see configuration errors.

Alt+Tab focuses and centers the next column to the right, wrapping from the last
column to the first. Win+Left/Right also wrap between columns.

The first click on an inactive window only focuses it; click again to interact.

`human-type 'text to type'` types text with natural pauses. Use `--delay 3` to
allow time to focus the target. Win+Shift+V types the current text clipboard into
the focused field; release the shortcut keys promptly before typing begins.

## Desktop and gaming mode

The desktop starts automatically on TTY1. Win+1 opens Spaces. Hold
its **Switch to gaming mode** button for two seconds to enter Steam's dedicated
gaming session. Ctrl+Shift+Tab opens Performance, and Ctrl+Alt+Delete launches
btop in Kitty. Steam's **Go to Desktop** or **Exit Steam** returns to the desktop.
Rebooting always starts Hyprland.

On the desktop, focused fullscreen games recognized through Proton, Steam or
Gamescope suppress ordinary notification popups. Critical alerts still appear.
Switching away resumes normal delivery without changing Do Not Disturb.

Use `vram-prioritize COMMAND [ARG ...]` for a VRAM-heavy game. In Steam, set
the individual game's launch options to `vram-prioritize %command%`. This
protects the largest VRAM pool without changing which GPU runs the game.
Start the game directly if its launcher reuses an existing process.

Under memory pressure, concurrent local AI requests can slow down even after
the game closes. The wrapper leaves loaded models alone.

**Restart → Reload session** starts a fresh desktop session, closing running applications.
Gaming exits, startup failures and a compositor startup timeout return to Hyprland.
Returning from gaming can take about 30 seconds while Steam and Gamescope shut down.
If gaming mode stops responding, press Ctrl+Alt+F2, log in, run
`session-mode desktop`, then return with Ctrl+Alt+F1.

Per-machine Gamescope settings (`SYSTEM_GAMING_GPU`, `SYSTEM_GAMING_HDR`,
`SYSTEM_GAMING_OUTPUT`) go in `/etc/gaming-session.conf` or
`~/.config/gaming-session.conf`.
GPU `auto` selects the GPU wired to the preferred display; Steam and games
use the discrete GPU when available. Run `gaming-session --check` to validate
settings without leaving the desktop. Startup logs are available with
`journalctl -t gaming-session -b`.

## Locking

**Win+L** locks the desktop.

To change the lock screen's appearance, edit `~/.config/hypr/hyprlock.conf`.
Changes take effect the next time you lock.

If Win+L does nothing, check `systemctl --user status hypridle.service`.

## Idle and sleep

After 5 minutes without input, displays turn off.
After 6 minutes, the desktop locks. After 30 minutes, the system suspends.
It also locks before suspend and turns displays back on when waking.
Applications can keep the desktop awake through idle or sleep inhibitors.

To adjust the timeouts, edit `~/.config/hypr/hypridle.conf`, then run:

```sh
systemctl --user restart hypridle.service
```

The Display drawer offers Night light and Keep awake. If Night light is
unavailable, check `systemctl --user status hyprsunset.service`.
Edit `~/.config/hypr/hyprsunset.conf` to set its temperature or timed profiles.

The [original Steam Controller](../../hardware/peripherals/steam-controller/README.md)
also controls the desktop without Steam, with launcher and drawer buttons and
automatic handoff when Steam starts.

## Screenshots and recording

| Shortcut             | Action                              |
| -------------------- | ----------------------------------- |
| Print or Win+Shift+S | Select an area to capture           |
| Win+Shift+Print      | Select an area without editing      |
| Win+Print            | Capture the focused window          |
| Win+Ctrl+Print       | Select a window to capture          |
| Shift+Print          | Capture the current display         |
| Win+Shift+R          | Record an area / stop recording      |
| Win+Shift+D          | Start / finish local dictation       |
| Win+Space            | Talk to Pip (tap / hold)             |
| Win+Shift+Space      | Type a message to Pip                |

Screenshots are saved under your Pictures directory in `Screenshots` and copied
to the clipboard before the editor opens. While selecting an area, hold Space
to move the rectangle; release Space to resize it before releasing the mouse.

The Capture drawer's **Open in editor** setting applies to these screenshot
shortcuts; Win+Shift+Print always skips editing. Ksnip is the default editor.
Satty remains available with
`DESKTOP_SCREENSHOT_EDITOR=satty desktop-screenshot edit`. Without the editor, a
notification confirms the saved file.
The shell's [Capture drawer](../quickshell/README.md#capture) adds display capture
with a delay, GPU Screen Recorder controls and a webcam test. Win+Shift+R selects
an area when idle and stops the active recording.

## File dialogs and screen sharing

If a file dialog hangs or screen sharing fails, check the portal logs:

```sh
journalctl --user -b -u xdg-desktop-portal.service -u xdg-desktop-portal-hyprland.service -u xdg-desktop-portal-gtk.service
```

See [implementation notes](ARCHITECTURE.md) for portal configuration.
