# Movies

Open **Spaces → Movies** for discovery, search, favorites, anime, cast, trailers,
provider playback, local files, subtitles and qBittorrent search/import.
My Library filters use saved title metadata.
Movie details show expected upcoming release dates when known.

Configure `~/.config/quickshell/desktop/spaces/video/providers.json` (mode 0600)
for TMDB discovery, optional OMDb search, playback and subtitles.
Movies and Series share this file. Give a playback provider `movie_url`,
`series_url` or both. See [provider configuration](../movies/ARCHITECTURE.md#private-configuration-and-provisioning)
for Space-specific entries.
Keep region and player preferences in [media.json](media.example.json).
Player/browser windows run independently.
In the poster rail or grid, **Enter / controller A** starts the selected movie
using the current **Watch locally / Watch online** choice.

For downloads, enable qBittorrent’s Web UI and search plugins; configure its
shared connection in `~/.config/quickshell/desktop/integrations/torrents.json` using
[torrents.example.json](../../integrations/torrents.example.json); keep it mode 0600 when it
holds a password or API key. Downloads use `Videos/Movies`
(or your XDG Videos directory). **My Library → Refresh** scans existing files and opens a lightbox for unidentified titles.
Hidden folders, samples and trailers are skipped. Held deletion permanently removes
the movie folder, or the associated torrent and all its downloaded files.

For additional collections, remove `.example` from
`~/.config/quickshell/desktop/integrations/media-library.json.example` and fill in
the `movies` list. These files stay in their existing folders; local deletion
removes the selected file and sidecars rather than the collection.

Local media’s **Subtitles** section can generate `filename.srt` beside the video.
The caption icon uses the Capture menu’s speech model and spoken language;
missing models download on first use. Generation preserves the original language
and existing subtitles, and continues when the Space closes.

Closing Movies leaves accepted qBittorrent downloads running; reopening resumes indexing.

Media files themselves need a separate backup or mount at their original paths.
See [architecture](ARCHITECTURE.md) for configuration and storage details.

Anime cast and crew open in Spaces. Select a credit to follow it across Movies
and Series, or use **AniList** to open the source profile.

Paste IMDb, TMDB, TVmaze or MyAnimeList title links in Movies or Series
search. Cinemeta and TVmaze provide basic discovery without keys. TMDB links
require a TMDB key.
