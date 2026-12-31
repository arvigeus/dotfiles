# Movies implementation

## Scope and integration

Movies uses the shared [Spaces lifecycle](../../../../../../../ARCHITECTURE.md#spaces).
TV Series reuses its browser, controls and workers with independent storage; see
[Series architecture](../series/ARCHITECTURE.md). Related anime may switch Spaces
only while the requesting page is shown. Players/browser targets launch through
Apps/UWSM; there is no embedded player.

## Presentation contract

Spaces use one cinematic dark palette in both desktop modes. `MovieStyle.qml`
owns near-black surfaces, white text and red actions; only typography follows the
shell. Shared `Movie*` controls apply it without restyling shell controls.
The host owns the edge-to-edge backdrop and single toolbar: pages provide
`backdropTarget` / `toolbarTarget`, bind toolbar visibility to activation and keep
the host's hide control reachable over popups. Do not add in-page Spaces links.

Catalogue tabs and toolbar actions share ordering across Spaces. Right-side icon
buttons use the toolbar variant of `MovieIconButton` (42 logical pixels wide) and generally put
search, filters, refresh, layout, settings and notifications in that order.
Toolbar search uses the clearable `MovieInput`: its clear action retains focus,
closing search clears the query, and Escape clears before closing. Filter buttons
remain highlighted while non-default filters apply. The favorite variant of
`MovieIconButton` owns the filled-star and selected treatment; single and split
primary buttons use the same accent colors for idle, hover and press.
`ArtworkCard` supplies the selected, hover and focus styling for portrait cards
and Streaming's widescreen cards; aspect ratio, text and badges remain configurable.
`MovieStyle.Panel` supplies full-area and centered panel geometry and the shared
surface, padding, title and close controls. Centered panels retain their own
modal and dismissal policies, so editing and review flows keep their safeguards.
Refresh retains
query/filters and displayed results while replacing metadata; Favorites rereads
saved state. My Library scans immediately, showing `LocalScan` only for unidentified
files. Review is modeless and defers while hidden. Only explicit Import publishes
a chosen match. Provider failures may retain saved catalogues with an offline
warning. Refresh must not cancel pending playback or unrelated tab requests.

Use cropped artwork and directional gradients for legibility without obscuring
the opposite side. Rating links retain full-color service marks, readable scores
and accessible names. `Catalogue.update()` reconciles identity-keyed JSON payloads
to preserve delegates, decoded images and scroll position. It inserts contiguous
runs of new rows in a single model operation and deduplicates appended pages.
The returned array and model have identical order, so individual artwork and
detail updates can patch the payload at the corresponding index.
This differs from the role-based shell `ui/Models.js`. `ScrollArea` sizes to its
single child unless content dimensions are explicit.

The main Space catalogues opt into `WheelScroll.smoothSteps`. A full wheel
notch moves immediately and eases to its destination over 100 ms. In grids
and horizontal rails, further notches in the same direction retarget the
scheduled frame without another intermediate layout pass. Vertical lists
apply the first part of each step immediately. Reversing direction drops
the remaining travel. Fractional wheels and touchpad gestures keep their
direct paths. Keyboard repositioning, native movement
and hiding the view interrupt the animation. Only an active step needs frames.

Movies, Series, Books, Games, Pictures and Streaming recycle cards in their
grids and rails. `ArtworkCard` creates image buffers on the first usable source.
Hiding or pooling a card clears both buffers but keeps the objects for reuse,
so the next record cannot crossfade from a previous record's image. Radio
and Television close the quality menu and clear the logo URL on pooling.
During a burst the empty image object can be reused. Any left in the pool
are unloaded when the motion ends.
During a wheel burst or native flick, cards and logos keep loaded pixels and
can reuse resolved URLs. New remote requests wait until motion settles.
Buffered cards outside the viewport also defer cold requests. If layout
moves a new card offscreen before dispatch, its listener withdraws immediately.

`ActivityIndicator` derives concurrent tasks/progress from live request and job
snapshots. It animates only while active/pending and disappears while idle/hidden.
Canvas allocation/visibility changes must repaint it. Completed jobs belong to
activity panels; transfer-start failures are retained there and announced on the
desktop. Catalogue, setup and contextual errors with nearby recovery controls
stay local. Embedded scan/download/
subtitle panels use `showStatus: false` to avoid duplicate routine notices.
Movies, Series, Games and Books reuse Music's `OperationCenter` for torrent activity;
the panel lists the selected title's torrents and retains review and hold-to-delete
actions. `TorrentService` reports observed import/review transitions to the desktop
notification server, without replaying the initial snapshot. Monitoring continues
while an accepted download is active and the Space is hidden; closing the Space
leaves qBittorrent running but stops UI notifications until it is reopened.

Before starting a torrent worker, the monitor asks the catalogue worker for
finished downloads in the Space's library. A missing torrent table or empty
queue yields an empty list. Imported and review records use the same snapshot
format as live jobs. An unfinished row, a failed read or a concurrent torrent
operation redirects the poll to the dedicated worker. Once started it stays
with the page to preserve searches and scan review tokens. Only video filename
matching loads GuessIt and its language tables.

Selection and tab generations prevent older replies from clearing newer loading
state or replacing content; `resetSelection()` clears all per-title requests.
External title cards return to Overview even when the same title is selected.
Their selection generation pins the destination through TMDB-to-IMDb ID hydration,
so late catalogue replies cannot replace it. Playback resolves the provider's
required IMDb/TMDB identity in the backend even if UI hydration is still pending.
Explicit card playback waits for provider initialization and the selected title's
file inventory, preferring a matching local file, then the first Watch online
provider. Hiding the page, changing title or opening another card cancels queued
card playback before it starts.

Return/Enter on the Movies catalogue rail/grid triggers the current Watch split
button action, preserving its local/online selection and provider index. Disabled
or pending Watch actions and key auto-repeat do not submit another playback
request. Series catalogue activation still selects the title so episode choice
remains explicit; filmography activation also remains title selection.
`test_catalogue_enter_uses_the_current_watch_choice_once` exercises local,
explicit online, online-only, busy and unavailable cases with a non-launching
worker fixture.

`ProgressiveImage` owns cached preview/full layers. Backdrops retain their old
image for up to one second, then use the current poster until the new backdrop
is ready; failure retains the poster. Buffers reset on source changes. Pictures
previews clear the prior original immediately, and logos reset immediately.
Decode both layers for physical surface size.

## Upcoming movie releases

Movie details append TMDB's `release_dates` to the existing request and retain
the earliest known worldwide first, theatrical (types 2/3), and home (digital,
physical or TV: types 4/5/6) dates in `releaseDates`. The main release date also
contributes to the first date only. Dates are validated calendar days; no date is
estimated from a theatrical window or missing metadata. Empty refreshed dates
replace old dates. Catalogue saves preserve them, and artwork replies cannot
replace the detail response's release dates. Existing detail caches without this
field are refreshed when a TMDB key is configured; subsequent reads use the usual
24-hour detail cache and explicit Refresh bypass.

The selected movie shows expected future theatrical/home dates, or its future
first date when neither is known. A past theatrical date is mentioned only beside
a future home date. Missing dates, a home release today or earlier, Series, and
local copies produce no note. The note waits for local inventory, compares days
in the desktop's time zone, and expires on the release day even with cached
metadata. A minute timer updates the day only while a note is shown and the Space
is active; showing the Space also updates it. Dates describe release schedules,
not download availability or current cinema screenings.

## Artwork and response caches

`ImageCache.qml` coalesces duplicate artwork requests through `ArtworkCache.qml`.
Each instance dispatches up to four distinct URLs to match the worker pool.
Canceling the last listener removes an undispatched URL. In-flight downloads
can still fill the cache. The in-memory URL map retains up to 2,000 results
in access order with a one-hour lifetime.
Games, Pictures and Books use independent instances of this component with their
own cache namespaces. Movies, Series and Streaming share the default `ImageCache`
instance and its `movies` namespace. The cache lazily owns a Python
worker while image consumers exist. `image_cache.py` downloads to atomic files in
`$XDG_CACHE_HOME/quickshell/desktop/spaces/movies/artwork/` (normally
`~/.local/cache/quickshell/desktop/spaces/movies/artwork` in this configuration). SHA-256 filenames
contain no source URLs. Images are private (0600; directory 0700), limited to
20 MiB each, 256 MiB total and 2,000 files. Files expire after 30 days without a
disk-cache access; startup and downloads prune expired/oldest entries. Shell
restart retains complete cached files. The worker stops once its last image
consumer closes; only that worker's unfinished downloads are removed. Abandoned partial files are
pruned after a day. No personal library state lives in this directory.

`CachedImage.qml` cancels stale listeners when a delegate changes or dies, resolves
remote URLs to local cache files, and exposes a loading state covering both
fetching and decoding. Gallery spinners hide when that state finishes, including
failures. `CrossfadeImage` keeps source identity separate from the local cache URL.
Qt's decoded-image cache stays enabled; cover images decode at their rendered
width and output scale, capped by the component's requested resolution. Grid and
rail cache buffers retain nearby delegates for quick scroll reversals. An evicted
image can still be decoded from disk without another provider download.
Opaque backdrops fade the incoming buffer over the previous frame at full
opacity. Both buffer orders use the same stacking rule. Failed loads keep
the fallback or previous buffer during retry without animating empty pixels.
With Qt's software renderer, each shading gradient is cached as a strip along
its varying axis. GPU rendering uses the native gradients.

`MediaService.fetch()` retains up to 80 successful metadata/detail/tab responses
for 15 minutes and coalesces identical pending reads. Keys use title identity,
so enriching a title record does not defeat the cache. Warm selections bypass the
90 ms hydration debounce used for rapidly browsing unseen titles. Explicit refresh clears
this memory cache and bypasses the backend metadata cache. Mutating operations,
local-file inventory, favorites and playback resolution always reach the worker.
The SQLite cache keeps provider responses across instance/shell restarts. Each
metadata worker start drops responses older than 30 days, except title records
used by a personal row (favorite, note, URL) or a local file: favorites and the
My Library view are built from them. Never clear title records as artwork-cache
maintenance.

The shared HTTP helper covers Movies and Series metadata, anime sources,
OpenSubtitles API calls, Books, Games, Music catalogue requests, Radio Browser,
IPTV-org and XMLTV. It honors `Retry-After` on HTTP 429 and 503 as seconds or
an HTTP date. A 429 without a usable future deadline starts a one-minute wait. Requests to that host fail
locally with the remaining wait until the deadline passes. Cached results remain
available. The deadline is shared across workers and Space restarts through
`$XDG_RUNTIME_DIR/quickshell-media-retry.sqlite`, with an in-process fallback
when runtime storage is unavailable.

## Workers and persistence

Provider logic stays here. `Worker.qml` owns one bounded JSON-lines Python process,
request IDs, startup queuing, deadlines and callbacks. `worker.py` writes each
response as one strict ASCII JSON line: undecodable file names arrive as escaped
surrogates, and NaN or an unserializable result settles only that request as an
error. Otherwise one bad value would stall the request or make QML fail every
pending one. Each backend has its own
process group so close releases ffprobe/ffmpeg children as well as the worker.
Quickshell 0.3.2 SIGKILLs a destroyed `Process`, so by default the backend runs
under `timeout 0 setpriv --pdeathsig TERM`: killing that supervisor on Space
close or shell reload delivers one SIGTERM, and the backend's `own_process_group`
cleanup still runs for every Space using this worker. Only the Pictures wallpaper
runtime sets `gracefulStop: false`, because its renderer handoff expects SIGKILL.
The torrent worker attempts bounded cleanup of only its own remote search jobs.
qBittorrent and user-launched players/browsers have independent lifetimes.
Ordinary imports publish complete files without replacing an existing destination;
cross-filesystem copies keep their source until publication and remove in-flight
temporary files on worker close. `local.publish()` and `place()` use a hard link,
or `renameat2(RENAME_NOREPLACE)` where the filesystem has none (vfat, exFAT);
subtitle writes and Music downloads use the same primitives. Each torrent job's
`torrent-locks/` file serializes imports across workers and is removed once the
job is imported or needs review. Interrupted indexing can be recovered through
My Library's Refresh scanner.
Scan includes the default library, completed downloads and configured extra
library roots, deduplicating overlapping locations before import. Extra roots
retain their existing directories and movie filenames; TV basenames still follow
the episode convention. qBittorrent renames its own files without relocating an
extra collection. Flat movie collections use per-video `.nfo` identities. Local
deletion in extra roots removes only the selected video and associated sidecars.
Scan walks visible folders only and skips samples, `-trailer` files and
Extras/Samples/Trailers folders. `movie.nfo` identifies only its folder's single
feature; `tvshow.nfo` may sit one level above Season folders.
Downloaded torrents belong to qBittorrent; closing Movies stops monitoring and
importing, and opening it resumes from saved job records. Do not stop that shared
client to close a Space.

Metadata requests may finish while hidden. Selection/browse generations reject
stale responses. Hidden views stop pagination, search polling and background
artwork presentation; active torrent imports keep their five-second monitor.
Idle hidden torrent monitoring stops. Favorites, IMDb/TMDB aliases, custom older
notes/URLs, local file records and torrent import records remain in
`$XDG_DATA_HOME/quickshell/desktop/spaces/movies/library.sqlite`. Metadata refresh
preserves personal records.

My Library exposes the same genre, country, year, score, vote-count and sorting
controls as Browse. `MediaBrowser.filteredLocalTitles()` applies these to saved
metadata, alongside text search, without requesting a catalogue page. Country
matching accepts stored names and ISO codes. Active numeric bounds exclude
unknown values; sorting places unknown values last. Reset restores the local
inventory, and an empty filtered result is distinct from an empty library.

The initial inventory doubles as the first local catalogue. While My Library is
visible, local searches and filters reuse its records. Refresh and library changes
read a new inventory. Hiding or leaving My Library releases the unfiltered snapshot.
A completed search stays in place on restore. Only an interrupted debounce resumes.
Artwork replies update the snapshot even when a search has since hidden the row.

One SQLite query
resolves the inventory's aliases and cached metadata via `json_each`. File paths
and torrent state always come from the local inventory. After scrolling settles,
the visible grid or rail requests missing posters in batches of up to eight.
Selection owns its own metadata requests. Only one poster batch runs per page,
and each title is attempted once per browse. Hiding stops further batches.

SQLite uses short transactions and per-request connections.
Cache entries in the database are included with personal records; image caches,
large media, sockets and generated OpenSubtitles sessions are not portable inputs.

## Private configuration and provisioning

Movies and Series read the same ordered registry at
`~/.config/quickshell/desktop/spaces/video/providers.json` (0600).
Region, player, library and UI state remain per Space.

An entry applies to both Spaces by default. For playback, include only the
routes the provider supports. Each Space skips providers missing its URL.
For separate bindings, put `"space": "movies"` or `"space": "series"`
on the entry alongside `id`. Filtering happens before credential resolution
and ID/name uniqueness checks, so disjoint entries may reuse names and IDs.
Use separate entries for different anime commands or service credentials.

```json
{
    "providers": [
        {"id": "example", "adapter": "playback", "name": "Example",
         "settings": {"movie_url": "https://example.org/movie/{tmdbId}",
                      "series_url": "https://example.org/tv/{tmdbId}/{season}/{episode}"}},
        {"id": "anime", "space": "series", "adapter": "anime", "name": "Anime",
         "settings": {"strategy": "web", "url": "https://example.org/anime/{anilistId}/{episode}"}}
    ]
}
```

These examples show playback entries only. Keep the other integrations in
the same array.

- `media.json` holds the region and optional player argv. A player requires mode 0600.
- The [registry](../../integrations/ARCHITECTURE.md#space-providers) supplies
  `tmdb`, `omdb`, `mdblist`, `watchmode` (each uses `env.API_KEY`), `mal`
  (`env.CLIENT_ID`) and `opensubtitles` (`env.API_KEY`, `env.USERNAME`,
  `env.PASSWORD`, `settings.languages`). Each playback template has its own
  ID, name, `adapter` of `playback`, and `settings.movie_url` or `settings.series_url`.
  Multiple anime sources use the `anime` adapter with individual settings.
- `~/.config/quickshell/desktop/spaces/movies/media-ui.ini`: view preferences.
  `Settings.value()` returns INI booleans as `"true"`/`"false"` strings once read
  from disk, so restore them by comparing with `"true"`.
- `~/.local/share/quickshell/desktop/spaces/movies/library.sqlite`: personal/library state.

The anime adapter settings can use `strategy: "command"` with a
`command` argument array and optional `audio_mode` (`sub` by default, or `dub`).
The worker starts the command only for a playback request, without a shell.
`{config_dir}` expands to the directory containing the resolved `providers.json`
target. The command reads one JSON object with `op: "resolve"`, `malId`,
`anilistId` (null if unavailable),
`episode` (defaults to 1 for a film) and `mode`. It returns one JSON object
with `success: true`, an HTTPS `url`, and optional HTTPS `referer` and
`subtitle` URLs for mpv. Failures return `success: false` and an `error`
message. The worker allows up to 40 seconds and stops the command when the
Space closes. Movies and Series can share a single command entry.

An anime source with `strategy: "web"` opens an HTTPS URL in the browser. Give
it either a `url` template using `{title}`, `{malId}`, `{anilistId}`, `{episode}` and `{mode}`,
or a `command` using the same protocol as stream commands. Web commands also
receive `title`, `originalTitle` and `aliases`, and only need to return a URL
on success.

`~/.config/quickshell/desktop/integrations/media-library.json` is user-owned and
independent of private provider settings. Only `media-library.json.example` is a
copied `files/home/` asset; the active file is never generated or reconciled by
dotfiles. Its object has `movies` and `series` arrays of existing absolute directory
paths (`~` and `$HOME` expand). For example:

```json
{"movies": ["~/Videos/Ghibli"], "series": []}
```

The workers reread it on scans/imports; missing configuration means no extra roots.
Invalid JSON, invalid list values or unavailable directories fail with a visible
error before scanning. Reads are bounded regular-file reads without symlink
following. No credentials belong here.

Examples are secret-free and do not get copied over user configuration. Keys remain in Python;
QML sees provider labels and resolved playback targets. Worker stderr is reduced
to one generic diagnostic per two-second burst rather than publishing provider
exceptions or URLs.

All Spaces read one qBittorrent connection from
`~/.config/quickshell/desktop/integrations/torrents.json`. See [shared integration settings](../../integrations/ARCHITECTURE.md#qbittorrent)
for authentication. Torrent jobs, libraries and worker
lifetimes remain independent per Space.

## Generated subtitles

The shared `Subtitles.qml` panel includes one caption icon beside the selected
local file, switching to a cancel action while that file's SRT job runs. Tooltips
expose the model/language from Capture preferences. `capture/FileSpeech.qml`
uses the retained capture socket owner; generation does not require an
OpenSubtitles account and continues while browsing another title/episode or after
closing the Space. Other paths cannot cancel the active job. Completion refreshes
the selected inventory, and reopening a title reads any completed sidecar.
The same panel serves Movies and TV Series; episode filenames determine their
own output names. See the shell's [speech architecture](../../../../../../../ARCHITECTURE.md)
for file limits, frozen options, publication and cancellation guarantees.

## Profile searches

The catalogue caches search modes separately. Profile cards have their own
identity namespace and open the filmography pane without title hydration or
playback. TMDB supplies people when configured. TVmaze supplies series people
and regular cast and crew credits otherwise. AniList searches all characters
or staff by name. The profile scopes appearances to anime.
