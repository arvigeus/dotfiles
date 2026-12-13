# Pictures

Fullscreen wallpaper discovery from Wallhaven, Bing Daily and your configured
providers, with favorites, filters, a grid or strip, and full-image previews.
Wallhaven defaults to SFW. Bing searches its recent daily-image window.

Applying an image updates every desktop display and the lock screen. The choice
survives closing Pictures and shell restarts. **Displays → Random Wallhaven
wallpaper** applies a random SFW image without opening Pictures.

Configure `~/.config/quickshell/desktop/spaces/pictures/providers.json` (mode 0600).
For Workshop browsing, point Wallpaper Engine and Games at the same
[Steam credential](../../integrations/ARCHITECTURE.md#space-providers).
Keep Wallpaper Engine paths in a private `pictures.json`. Steam handles subscriptions/downloads; Wallpaper Engine and
Proton must be installed in Steam. Wallpiper playback remains experimental.
Video providers use silent looping MP4 playback and a still frame on the lock
screen.

After reinstalling, apply a wallpaper again. External media/Steam libraries need
their own backup or mounts.

See [architecture and provider configuration](ARCHITECTURE.md).
