# TV Series

Open **Spaces → TV Series** for discovery, search, favorites, anime, cast,
trailers, seasons and episodes. It shares Movies’ cinematic appearance and
supports provider playback, local episodes, subtitles and qBittorrent imports.
My Library filters use saved title metadata.

**Continue** reopens the last episode launched for that series, including anime.
Use **Episodes** to choose another or the reset arrow to clear the bookmark.
Playback time stays with the player. Save playlist or whole-series addresses
under **Watch → Series links**. The link button on each episode opens its
catalogue and saved links. Episode scores depend on the catalogue.

Configure `~/.config/quickshell/desktop/spaces/video/providers.json` (mode 0600)
for TMDB discovery, optional OMDb search, playback and subtitles.
Movies and Series share this file. Give a playback provider `movie_url`,
`series_url` or both. See [provider configuration](../movies/ARCHITECTURE.md#private-configuration-and-provisioning)
for Space-specific entries.
Keep region and player preferences in [media.json](../movies/media.example.json).
Playback templates use
`series_url`; with `{season}`/`{episode}`, Watch opens Episodes to pick
one, otherwise it opens the series page.

For downloads, configure the shared `~/.config/quickshell/desktop/integrations/torrents.json`
using the [qBittorrent example](../../integrations/torrents.example.json) (mode 0600 when it
holds a password or API key). Enable its Web UI
and search plugins. **My Library → Refresh** scans existing episodes under
`Videos/Series` (or your XDG Videos directory) and opens a lightbox for unidentified
files. Hidden folders, samples and trailers are skipped. Select a catalogue match,
check the season and episode (a combined file can use `1-2`), then choose **Import**.
Anime episode numbers without a season default to season 1. Held local deletion removes the
whole season folder; torrent deletion removes the associated torrent and all its
files, including other episodes in a season pack.

Episode files use `S01E01 - Episode title.mkv` inside the series/season folder.
For extra library folders, remove `.example` from
`~/.config/quickshell/desktop/integrations/media-library.json.example` and fill in
the `series` list. These folders stay in place; local deletion removes the selected
file and sidecars.

Local media’s **Subtitles** section can generate `filename.srt` beside the video.
The caption icon uses the Capture menu’s speech model and spoken language;
missing models download on first use. Generation preserves the original language
and existing subtitles, and continues when the Space closes.

Movies and Series have independent preferences and libraries. Accepted qBittorrent
downloads continue after closing the Space.

Media files and mounts need their
own backup. See [architecture](ARCHITECTURE.md) for storage and recovery details.
