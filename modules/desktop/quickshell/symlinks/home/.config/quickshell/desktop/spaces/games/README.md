# Games

Open **Spaces → Games** for Steam/Epic/GOG/itch.io libraries, IGDB discovery, favorites,
ProtonDB ratings, title artwork, playtime and HowLongToBeat estimates.
Installed Steam games and public store descriptions work without API keys.

In **My Games**, use **+** to save an HTTPS game URL. The name defaults to the
hostname. My Games includes saved sites and scanned ROMs alongside store games.
Use **Filters** to narrow by source or open **Favorites** for starred games.

The header cog opens **Games settings**, with Performance, store connections and
Tools. Choose an overlay, position, size and frame limit; library games have
**Settings** for overrides, a preferred store copy, reset and installation
folders. Frame limiting also works with the overlay hidden. Changes apply to
the next game launch through Games. Proton selection is available for Epic;
**Tools → ProtonPlus** manages installed runners and Steam compatibility settings.

Enable performance controls on the Steam and GOG settings pages with Steam or
Heroic closed. Reopen the launcher afterwards; subsequent preference changes
need no launcher restart. Repeat Steam setup after adding new Steam games.

The NSFW filter uses Steam/GOG labels. Unlabelled games and GOG's unlisted
products can remain visible; the filter is not a complete content classification.
See [classification details](ARCHITECTURE.md#native-content-filtering).

Configure `~/.config/quickshell/desktop/spaces/games/providers.json` (mode 0600).
A Twitch application's client ID and secret enable IGDB Browse. A Steam Web API
key and 17-digit SteamID64 enable ownership checks for a public profile.
See [provider settings](ARCHITECTURE.md) for the keys.
Use **Settings → Epic Games → Connect Epic**, or `legendary auth`;
the Legendary module
supplies its launcher and UMU. Steam and Legendary accounts require sign-in
after a fresh installation. Epic purchases appear after **Refresh**; Games
re-reads Epic ownership every few hours and keeps the saved list while Epic is
unreachable. After an uninstall, the store button updates once the launcher
finishes. Epic installations show progress on the store button and speed/ETA
below it; the notifications bell lists tracked installs and the selected game's
torrent downloads. Downloads continue when Games
closes, and reopening restores their progress. Click Install again to retry a
failed download.

For GOG, enable the `gaming/launchers/heroic` module, sign into GOG in Heroic and
refresh its library, then refresh Games. Native and Flatpak Heroic are supported;
Heroic supplies GOGdl, so no additional Python library or GOG API key is needed.
Install opens Heroic's confirmation; play uses its existing Wine/Proton settings
and cloud-save support. Use **Manage in Heroic** for updates and uninstalling.
Refresh Heroic first when purchases or installations change; Games reads its
cached library and does not sign into GOG itself.

For itch.io, the `gaming/launchers/itch` module supplies the installer for the
[itch desktop app](https://itch.io/app). Sign in and refresh its library, then
refresh Games. Cached purchases and bundle games appear alongside installed
games in My Games. Install opens itch's confirmation; **Manage in itch** handles
updates and uninstalling. Current itch versions launch installed games directly,
with performance preferences; older versions use the app's launch confirmation
and need updating for performance controls. Games uses itch's local cache, so
purchases missing there require a refresh in itch first.

Steam's custom title/hero artwork takes priority. When HowLongToBeat has no match,
click its clock to enter a game link or ID. Estimates
and descriptions stay available offline after their first successful lookup.

Browse's **Find** tab uses qBittorrent search and imports completed game files;
it is hidden for library games. Use the game's
folder button to open its imported files.
Configure the shared `~/.config/quickshell/desktop/integrations/torrents.json` using the
[connection example](../../integrations/torrents.example.json); the managed local client
only needs `{"url":"http://127.0.0.1:8080"}`; keep the file mode 0600 if you add a
password or API key. Imported archives/installers open in
the file manager; they are never automatically executed.

Game files, Wine prefixes,
saves, Heroic settings and custom Steam artwork need their own backup. See
[architecture](ARCHITECTURE.md) for storage, provider and lifecycle details.

### Retro

Put ROMs in `~/Games/ROMs`, choose **Retro** in Browse's **Genres** selector,
select a system and refresh. Refresh scans local files and downloads the selected
system's No-Intro catalogue when available. Use a system subfolder such as `md/`
or `psx/` for ambiguous ZIP, BIN and ISO files. Prefer cue sheets for multi-track
games.
**Setup** shows the emulator and missing dependencies. Enter launches a local
copy or opens the first compatible web link. Supply your own games and firmware.

Override the folder with `rom_root` in `games.json`. See
[retro settings](ARCHITECTURE.md#retro) for emulator overrides.

**Look up on Hasheous** sends the selected release's SHA-1 to Hasheous.
A mapped game can use your existing IGDB credentials. **RomM** opens your
server's player when configured. See [retro settings](ARCHITECTURE.md#retro).

PlayStation, DOS and arcade systems use local files only for discovery.
Keep arcade ZIPs intact under `mame/` or `fbneo/`. Amiga, Atari, ColecoVision,
C64, DOS and FinalBurn Neo need additional cores or standalone emulators.
