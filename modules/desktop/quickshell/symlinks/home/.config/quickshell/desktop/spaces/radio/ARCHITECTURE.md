# Radio implementation

## Presentation and lifecycle

Radio registers with the existing `ui/SpaceState` and retained fullscreen host.
It uses Movies' typography, controls, palette, scrollbar and wheel handling on
a solid black background in both desktop theme modes. The Stations label/count,
search and inline filters share the host's top row beside its hide X. The
vertical station list shows country, language, genres, quality choices, playback,
favorites and an optional website action. The default layout stacks names over
metadata and uses Radio Browser's `favicon` URL for station artwork. Compact
rows fit the same information and actions on one line without loading logos.
Rows reserve the website action's width even when no website is available, keeping
quality selectors aligned. The playback heading remains above the list.
One discovery list pins saved favorites without separate browse tabs. Saved
favorites apply search/country/genre filters locally and remain available offline.

Open lazily creates an instance. Hide preserves list position, search/filter
drafts, selected quality and playback. It stops metadata polling, search debounce,
pagination, spinners and open menus. Pending user playback requests may complete
while hidden; restore reads current player state and applies deferred searches.
Close releases both workers and the player without affecting another Space.
Escape dismisses country/genre/quality menus, filter mode, search text, then search
mode before hiding. The host X always hides. Enter plays the selected row; Space
pauses/resumes, or plays the selected row when stopped.

## Provider and player boundaries

`api.py` retains Radio Browser UUIDs, country keys and genre spelling aliases.
Requests use discovered HTTPS mirrors, bounded response sizes/timeouts and finite
100-record pages. AND genre filters expand spelling alternatives into a bounded
union, deduplicating UUIDs and merging popularity order across pages. The expansion
size is checked before building combinations. Eight worker-local cursor sessions
are retained. See the [provider API](https://docs.radio-browser.info/).

`Stations.js` groups equivalent names by country and source website, keeping
distinct codecs/bitrates as stream choices. The group key algorithm and provider
UUIDs are unchanged from the reference implementation. Favorites retain all
available variants. A lookup by group, variant UUID or fragment-free stream URL
identifies favorites. Only favorites that pass the current filters suppress
discovery rows, while the favorite button checks the complete saved set.
Cached catalogue/country/genre reads survive provider failure
with a visible offline warning. The worker indexes hashed JSON snapshots on
first use and keeps the newest 128 within 32 MiB for up to 90 days. Favorites
and artwork are separate. Offline pages disable pagination because cursor
state belongs to the live worker. Saved HTTP stream URLs provide a resolution
fallback when the directory is unavailable.

`RadioService` uses Movies' current Worker transport and ordered control lane.
Network discovery and resolution run outside the control lane, allowing Stop
and state writes to settle while a provider request is pending. UI generations
reject stale searches, resolutions and status replies. Favorite writes settle
before changing the displayed favorites; failures preserve the previous records.
Malformed saved JSON is reported without replacing the original file.

`backend.py` owns one mpv subprocess. Starting a replacement terminates and reaps
the old player; Stop also removes its IPC socket. mpv runs without user config,
video or terminal output. Pause and ICY/song metadata use mpv IPC; transport is
reused from Pictures without starting Pictures or its runtime. Radio supplies its
own current-shell runtime namespace and validates socket ownership/path. Radio
explicitly loads the module-provisioned `mpv-mpris` plugin even with `--no-config`.
It exposes a native session with identity `Radio`, live metadata and play/pause
controls in Sound while the Space is hidden. The plugin follows mpv's lifetime,
so Stop/close removes the session. Sound narrows otherwise ambiguous matches by
the media identity and audio application label when that pair is unique; two
indistinguishable sessions still remain unassigned. Paused/streamless sessions
retain controls in Sound's Playback section. Polling
runs every 2.5 seconds only while visible and playing. No audio-device settings
are changed. SIGTERM invokes bounded cleanup and the shared worker process-group
shutdown, releasing network threads and owned processes on explicit close or shell
exit. Python, mpv and mpv-mpris are declared by the quickshell module. ffplay is no longer a
fallback because mpv is a provisioned dependency with consistent pause/metadata.
An artwork worker uses the shared bounded cache under Radio's own cache
directory. Unavailable icons keep the placeholder. Hiding Radio or choosing
compact rows releases the logo delegates and their worker.

## Nextcloud favorites and station identity

`favorites.py` owns a separate on-demand Worker with an ordered request lane and
a cross-process advisory lock. Local star/unstar writes still atomically replace
`favorites.json` before starting cloud work. A slow Music request cannot block the
playback worker. Star controls wait for an active sync to finish so a stale UI
snapshot cannot overwrite an import. Open/restore, explicit Refresh and successful
local changes trigger sync; a minute timer runs only while visible. An in-flight
save/sync may finish after hide. Close terminates the favorites helper as well as
the playback helper; durable local changes remain for the next open.

`music.py` uses the shared account and Music-specific key from `integrations/`.
Subsonic requests send credentials in HTTPS POST bodies to the instance's fixed
Music REST endpoint. Redirects are refused, replies are bounded, and errors omit
server bodies and credentials. The existing DAV app password is unchanged.

`sync.json` records the account fingerprint, remote-ID/local-UUID links, pending
creates and confirmed catalogue identities. First sync unions both lists, so an
empty local installation cannot erase server stations. Later local removals delete
only linked server IDs; remote removals remove their linked local favorite.
Unknown remote entries import without deleting other stations. Pending create
intent is checkpointed before POST; readback by stream URL reconciles an accepted
request whose response was lost, including a subsequent unstar. Restored links
preserve deletion intent. A changed account, malformed records or a missing local
file with existing sync state stop reconciliation instead of treating data loss
as an unstar. Subsonic lacks conditional/idempotent writes; readback and identity
checks reduce races, but edits from another client during an in-flight request
are reconciled on the next sync.

`matching.py` matches public stream URLs (including HTTP/HTTPS variants) and keeps
verified Radio Browser UUIDs in sync state. Private authenticated/query stream
addresses are never submitted to the public catalogue. Catalogue names,
country/language/genres, homepage and compatible alternate qualities replace bare
cloud labels after a match. Qualities require the same country, station name and
website; format suffixes such as `(AAC 128)` do not split a station. Matching is
cached for a day, including misses. A network failure retains the local station
and reports a retryable warning. Confirmed identities can repair rotating/obsolete
relay addresses. Corrections update the existing Music ID, with read-before-write
and readback verification. If every catalogue stream is marked broken, metadata
is retained with the original saved stream. Unmatched cloud stations retain a
stable synthetic UUID and `source: nextcloud`; playback uses their saved HTTP URL
directly rather than sending that synthetic UUID to Radio Browser.

## Private state and installation

User configuration and state:

- `~/.config/quickshell/desktop/spaces/radio/radio-ui.json`: country, genre,
  row layout and per-station quality preferences.
- `~/.local/share/quickshell/desktop/spaces/radio/favorites.json`: station
  records, stable provider UUIDs and stream variants.
- `~/.local/share/quickshell/desktop/spaces/radio/sync.json`: account-scoped
  remote links, pending writes and verified station matches.

Files use atomic 0600 replacement and their new parent directories use 0700.
Search text and playback state stay in the retained instance. Regenerable API
responses live under `$XDG_CACHE_HOME/quickshell/desktop/spaces/radio/`; sockets
live in an owner-only `quickshell-radio-UID` runtime directory. Neither is backed
up. Nextcloud Music sync also uses the shared `nextcloud.json` and
`nextcloud-music-api-key`, shared by all consumers. They share
the existing Nextcloud integration directory with the DAV app password; Radio has
no separate account configuration.

## Provider selection

The [registry](../../integrations/ARCHITECTURE.md#space-providers) selects one
native source per operation. `radio-browser` provides `stations` and `resolve`.
Launcher and assistant searches and filter lookups use the same source selection
and bounded cache as the Radio worker. Saved streams and cached results remain
available during outages.

Restoring Radio repeats the current search if its first page is a day old.
On first browse, daily restore and manual Refresh, Radio Browser checks saved
station IDs absent from the first page in batches of 80. Missing and failed
variants stay saved but hidden. Nextcloud-only streams bypass this lookup.

## Ambient playback

The Ambient mixer tab loads AmbientMixer.qml on demand. Each generated layer plays a
24-second mono PCM loop through Qt Multimedia. FFmpeg generates each file once
in the Radio cache (about 11 MiB for all ten). The level sum caps the combined
gain. Pausing stops the loops and resuming restarts them. The retained Radio
page owns these sounds independently of station mpv and the Sound drawer.

Named mixes live in Radio's data directory in mixes.json. Layer positions match
Lurkle's ten synthesized sounds. The eleventh slot represents the legacy CC0
Café recording by Ultra-Edward, shown only when added or used in a saved mix.
Six- and ten-level mixes get zero padding. Up to 12 additional Commons or
Freesound recordings retain their source ID, credit, license, URL and level.

Radio stores up to 12 personal recording descriptors in `ambient-pins.json`
separately from mix levels. The worker exposes only a Freesound availability
flag to the toolbar. Commons search retries a temporary API error once with
a smaller result set and reports rate limits without retrying.

Only allowlisted preview and Commons audio URLs are accepted. The worker
checks licensing and duration (3–180 seconds), limits downloads to 16 MB and
pipes audio into FFmpeg for mono WAV playback. The most recent 24 decoded
clips stay in Radio's cache. Playback can reuse them offline until eviction.
Freesound search uses a private token in a non-redirected authorization header.
