# Music implementation

## Presentation and ownership

`Main.qml` is a retained `SpaceState`/`SpaceHost` page with the same black immersive
surface and controls as Radio. A fresh instance opens My Library, all songs, with
no filters. Tabs preserve in-memory queries, navigation, results and scroll.
The general search filters songs; `MusicPicker.qml` owns searchable, virtualized
artist/album/playlist menus. Artist and album pickers are grouped with Genres
and Playlists behind the filter button in My Library. Top-level
views open in Songs, including when restoring older preferences with a different
category.
Library pickers read saved metadata immediately.
Artist pages enrich their header independently of song reads, first from
Subsonic `getArtistInfo2`, then Apple when needed. Server artist images carry an
access token, so the cloud worker caches them and QML gets a local file. Enrichment
never changes the library identity or playback source. Songs and Albums remain
separate views.

`MusicInfo.qml` has separate read-only and editing states. Opening it requests
`song-info`: Subsonic `getSong` supplies fresh server metadata, the read-only
`playCount` property and Music-relative path. Existing local files override tags
and format details through FFprobe, while retaining the server play count; server
failures preserve local previews and any previously known count. Missing play
counts are omitted rather than becoming zero. Info also starts a `file-tags`
request for uncached songs, merging embedded fields (including stored lyrics) and
available duration/rate/bit-depth/channel/bitrate details from bounded DAV reads.
A separate request loads saved server lyrics for uncached Nextcloud songs from
the search index. Embedded tags and explicit draft edits take precedence in Info.
A cache miss reads Subsonic and stores the result for both Info and search.
The background index validates these entries against DAV file versions.
A complete local `song-info` result is reused without another tag read. This never
downloads/caches a complete song or starts a lyrics-provider lookup.
All tag fields remain visible, with placeholders for
missing values. Format/rate/bit-depth details reflect whatever the source exposes.
A missing server path disables saving and moving rather than guessing a filename;
the metadata draft can still be edited while its preview resolves.
The title and muted subtitle with file details and play count share the header
with the editing controls: Edit metadata becomes Cancel while editing, with Save
beside it.

Edit metadata immediately enables every field and the cover pencil, reusing the
metadata already loaded by Info. `knownFields`
distinguishes unavailable values from known empty tags; `touched` records explicit
user intent, including clearing an unknown field. `changes` contains only touched
values that differ from known originals. Preview and embedded-tag results update
originals and untouched fields, never replacing touched drafts. Embedded tags take
precedence over late API previews. Save does not wait for background reads.
Unknown fields remain editable after a read failure, with an explicit reload
action and clear buttons. Independent song, tag-read and lyrics generations reject
late results after saves, closing or switching songs. Cancel discards edits and
invalidates provider lookups while existing metadata reads continue to fill the
read-only view. Reloading metadata retains edits and updates their comparison baseline.

The cover image itself has no click action. The pencil opens a Qt Quick
file picker with `DontUseNativeDialog` and `Popup.Item`, keeping it inside the
shell's overlay window. Escape rejects the picker before cancelling editing or
closing Info. Hiding Music closes the picker and Info while retaining drafts.
The chooser inherits the window palette, so temporary per-role bindings apply
Music's palette while it is visible and restore the previous values on closing.

Fetch lyrics is explicit in both states. It reads existing local/server lyrics
first, then configured providers when necessary. A successful fetch on a library
song enters editing and stages the lyrics as an explicit change, even when their
embedded state is unknown. Entering editing never starts a lyrics lookup;
stored lyrics may already be visible from Info. Manual lyric or lookup-identity
edits supersede an in-flight lookup. A lookup never writes tags. Results use the bounded lyrics cache;
an explicit fetch refreshes it. Song generations reject stale replies, and closing
an unfinished preview permits it to retry on reopening.
Nextcloud Music's [Subsonic interface](https://github.com/nc-music/music/blob/master/lib/Controller/SubsonicController.php)
provides lyric reads but no lyric/tag write endpoint. Fetch therefore remains a
read operation; persistence uses metadata editing and the conditional DAV upload.

Save prepares/downloads the local file, reads its authoritative tags, applies only
the explicit patch and explicitly uploads the resulting file. Downloaded songs
remain in `~/Music`,
including new local songs. Successful saves return to viewing mode. An upload
failure retains the locally saved version and enables an explicit retry. Cancel
editing discards unsaved drafts. Info owns its file-job ID, so background jobs
cannot settle its operation; worker exit settles accepted jobs before clearing
state. No automatic lyrics-provider lookups, tag writes, uploads or retries occur while viewing.
Values already present in the file skip tag rewriting; publishing an identical
server file skips uploading. A captured local signature or remote preview ETag is
checked before editing, in addition to the conditional DAV commit. QML holds the
signature as an opaque string: nanosecond mtimes exceed exact JavaScript numbers.
A cached copy without local edits is first replaced by a newer server version
(edited elsewhere); Info must then be reopened before editing. Failures before
local saving retain the draft; upload failures retain the saved file and permit
a retry without rewriting tags.

The path field and Move button stay at the bottom, outside the metadata editor.
A path draft disables Edit metadata; editing disables the path and Move. Move jobs
carry no tag/cover edits and never prepare or download audio. No delete action or
automatic media eviction exists; adding deletion requires an explicit interface
action with hold-to-confirm.

The `ListView` instantiates visible delegates and reads metadata pages ahead of
its lower edge. The toolbar saves the row layout in `music-ui.json` across
catalogue views. The default stacks titles over metadata and loads row
thumbnails after scrolling settles, for the current viewport. Compact rows put
metadata and its links alongside the title and skip row artwork reads. In-flight
requests can fill a retained row with the same identity. The Info header and
player request thumbnails independently.
For catalogue artists, the header keeps the portrait used to open the page;
the detail response supplies one only if the initial record has no portrait.
`artwork.py` isolates thumbnail requests from browsing and file jobs. It prefers
embedded art in cached files, uses authenticated Subsonic POST requests for remote
art, and reuses the shared image cache for public catalogue art. Album/account
identity coalesces server reads; local signatures invalidate extracted thumbnails.
Only local image URLs reach QML for Nextcloud art. Download and status
slots remain reserved on every song row so caching does not move adjacent columns.
The status slot holds the upload indicator, or the library mark on catalogue songs. Placeholder dimensions stay
fixed when art is absent or loading. Paging/search/network/file
work stays in Python workers, outside the QML render thread. Popup requests and
page requests have separate cancellation scopes. Escape dismisses popups, filters,
search and entity history before hiding. Hide stops visual polling and folder
observation. Close destroys the page and its workers/player.

Opening Music starts the library worker alongside settings initialization.
Song information loads on first use. Pooled list rows suspend artwork and video
lookups. History and tab snapshots restore the keyboard index with the scroll
position. A pending query takes priority over pagination, and indexed searches
use a shorter delay than remote searches.

## Catalogue snapshots and local observation

`cloud.py` uses the shared `integrations/subsonic.py` authenticated POST transport.
`cloud_index.py` builds a complete account-scoped SQLite catalogue in 500-item
batches, then atomically publishes it. Queries return 200-item pages with folded
Unicode search, indexed order and artist/album relationships. Refresh runs in a
background thread while the previous snapshot stays readable. Library playback
queues read the complete collection the list shows, independently of displayed
pages: entity pages ignore the library's genre and upload filters, and playlists
play their loaded rows. If a queue no longer contains the chosen song, the visible
list plays instead. Playlists use cached `getPlaylists` and `getPlaylist` reads;
entry order is retained.
Provider caches are account-scoped, bounded and usable offline after a successful
read. Authentication errors never select another account's cache.

A short result page gives an exact total from its offset and length. Full pages
and empty pages at nonzero offsets need a count in the same SQLite transaction.

Song searches and their playback queues always match folded catalogue metadata.
The toggle beside the library search field saves `includeLyrics` in
`music-ui.json`. It defaults on and also enables matches against folded lyrics.
The setting applies to indexed song searches, including artist and album pages,
and to the queues built from those results. The catalogue worker publishes
metadata first, then lists the Nextcloud Music directories over DAV. It uses the
audio ETag and the ETags
of matching `.lrc` sidecars as the lyric version. Added, moved and changed
songs use `getLyricsBySongId`; unchanged songs reuse the saved result, including
confirmed empty lyrics. Removed songs are pruned and remote lyrics join by song
ID and path. The worker stores folded text from all returned lyric versions and
the preferred display text in private, account-scoped `lyrics.sqlite`. Up to
three requests run concurrently and each committed batch is searchable offline.
Reopening resumes missing work.
The visible library checks the Music root ETag around five minutes after the
previous pass ends. A completed check with the same root ETag can reuse the
catalogue for up to fifteen minutes and skip directory listings while the
catalogue's song IDs and paths still match. Manual refresh checks all directories
and can interrupt lyric fetching. Older entries with folded lyrics remain valid
for search. Song properties fill in their display text on demand.

The merged library also searches embedded lyrics from local audio metadata.
Pending edits take precedence for those tracks. Otherwise, indexed server lyrics
take precedence for cloud songs, with local tags available before the server
result arrives.

`inventory.py` observes ordinary files in `~/Music` on opening/restoring My Library,
after file jobs, and every five seconds while visible. The observer performs no
network requests or file mutations. Symlinks, hidden files/directories and unknown
extensions are skipped and never followed, so every path stays inside Music. It caches FFprobe metadata by inode/size/nanosecond mtime,
so unchanged songs are not reprobed. Unreadable files, or a failed observation,
show an inline warning in My Library until the next clean observation.

Following the shared header contract, actionable degraded states stay inline
beside errors: that library warning and a view's saved-results warning (such as
Nextcloud being unavailable). Unlike errors they neither stop paging nor offer
Retry. Routine confirmations, such as a cached song, are not shown.

The regenerable `local.sqlite` inventory and `library.sqlite` merged snapshot live
beside the remote `catalogue.sqlite` in the account's cache directory. A changed
inventory, remote snapshot or set of local associations (baselines, pending
uploads and moves) builds a new merged database, then publishes it atomically. Failure preserves the previous readable view and permits retry.
Server-relative paths identify cache copies, avoiding duplicate rows. Cached file tags
override stale server metadata in search, including while the server indexes a save.
Cached copies keep the server's album and artists while their tags still name
them. Local albums group by album artist, so featured artists and compilations
stay one album. Local-only artists/albums join existing names or receive stable
local identities. Missing cache bytes remove
only local availability; the remote record remains. Media payloads are never
removed. The observer operates independently of the background remote index build.

## File operations and tag editing

`file_tags.py` exposes a seekable, read-only DAV range reader to Mutagen. HEAD
provides the file size and strong ETag; each GET uses `Range` and `If-Match`,
requires a matching 206/Content-Range/version and reads only the requested bytes.
An ignored Range is closed before its body is consumed. A final conditional HEAD
checks the version. Requests use the existing account-scoped DAV opener and keep
credentials inside Python. Reads cache 64 KiB blocks in memory, bounded to 8 MiB,
128 requests and a 25-second preview deadline (each request at most 8 seconds).
Unsupported formats, oversized metadata, network failures or missing range
support leave fields unknown; they never fall back to downloading/caching audio.
Existing cached files use FFprobe/Mutagen with a stable local signature instead.

`local_files.py` owns path validation, downloads, local-first playback and file
jobs. Subsonic paths are relative to the server Music root despite a leading
slash. They map to `<XDG music folder, normally ~/Music>/<relative path>`, the
folder catalogue downloads and Movies' music imports also use. Traversal, symbolic links and
extension-changing moves are rejected. Account/rclone identities must agree.
Downloads write into a private temporary file in place (a cancelled rclone leaves
no partial file), verify stable server metadata, byte count and advertised
checksums, then publish atomically without replacing existing local files.

The private data database's `music_cache` table records account/path, synchronized
hashes, local signatures and server fingerprints, including DAV ETags.
`music_pending_index` records explicit uploads until the catalogue acknowledges
their paths. `music_pending_moves` records the old/new paths and song identity,
including intermediate paths for repeated moves. Inventory applies those moves
to the merged snapshot before joining local files, then drops associations once
the server catalogue acknowledges them. Song ids match moves; paths only identify
records without an id, because moves that swap names reuse paths. A catalogue
built over an hour after a move that has neither the song nor its new path drops
the association: the server no longer has that song. Metadata previews resolve pending paths
through the same association, avoiding duplicates and false upload indicators.

`remote_files.py` performs conditional DAV writes. Existing files are copied to a
unique `Music-history` destination with `If-Match`, then updated in place with the
same version precondition. New files use `If-None-Match: *`. The source remains in
place during backup so the final PUT can reject concurrent changes atomically.
Uploads stream from a private snapshot with byte progress and cooperative
cancellation, sending `OC-Checksum` so Nextcloud stores a SHA-1 for later checks. Once PUT is confirmed, verification finishes even if Cancel arrives;
a committed update wins over late cancellation. Stable metadata and hashes verify
the result. An identical server copy can be adopted after a lost upload response
without uploading twice. Conflicts retain local edits and never schedule retries.
Rclone provides downloads, file metadata and checksum reads; its remote must
identify the same account root as DAV. Missing local files never trigger remote
deletion or synchronization, and missing unuploaded files cannot adopt unrelated
server files with colliding names.

`tags.py` owns canonical ID3/MP4/Vorbis/APE/ASF field normalization and uses
FFprobe for local format details. MP3/FLAC/M4A/Ogg/Opus tag and cover edits use
Mutagen on a private copy, retaining custom frames, ratings, lyrics and audio
packets; a cover edit replaces only the front picture. JPEG/PNG covers embed
unchanged after a test decode; WebP becomes JPEG. Other formats use FFmpeg stream
copy. Every edit verifies the requested tags, the unchanged editable fields and
the source and image signatures, then atomically replaces the cache file.
Local signatures invalidate thumbnails after cover changes. Temporary files
are registered for cancellation/close cleanup. Saving a server copy captures its
baseline before editing. A failed upload returns a local-saved result to the
same dialog, allowing an explicit retry without losing the draft or file.
Local-only information, saves and moves can finish without network access.

Moves reject local/server destination collisions. DAV creates required parent
folders, obtains a source ETag, and uses `MOVE` with `Overwrite: F` and `If-Match`.
A committed `MOVE` reports success even if the follow-up metadata read fails.
A cached file changes its local name as part of the action; an uncached song moves
on the server without downloading. Baselines and pending catalogue associations
follow the move. Filesystem changes never infer remote moves or deletes.

## Browse and playback

The [registry](../../integrations/ARCHITECTURE.md#space-providers) supplies
the private `youtube` command package. Its capabilities are `catalogue`,
`playback` and `download.track`. The worker exposes only the catalogue
ID, name, download availability and configured `settings.catalogueFilters`
to QML. My Library opens independently of catalogue configuration.

Browse sends explicit searches and opaque cursors to `catalogue-search`.
Changing the query or filter invalidates pending pages. The request uses
the current text directly because derived QML bindings may still reflect
the previous query during textChanged. An empty query reuses a nonempty
release list for 15 minutes. Refresh bypasses that interval and keeps
the last successful list visible on failure. Results have
`source=catalogue:youtube`. Only `song:` followed by an 11-character
YouTube ID enters the queue. The command uses ytmusicapi for search and
yt-dlp for direct resolution by ID. Artist names, album and duration are
optional. Albums, artists and playlists use `catalogue-entity`. Desktop search also uses YouTube Music for ordinary text queries.

Apple Music is a metadata source. The optional `apple-music` registry entry
uses `env.CATALOG_TOKEN` (token or endpoint) and the US storefront. Desktop
search uses it for charts, genre constraints and song year filters. Opening
one of these cards searches YouTube Music so the listener can select a
recording. The Movies file matcher needs full release dates and uses the
same metadata source. Apple results never enter playback or downloads. A combined
desktop search runs its song, album and artist lookups concurrently, because each
starts a provider process.

`owned` on the cloud worker compares catalogue songs with the merged library:
equal folded titles and an overlapping artist credit. QML keeps the answers by
song ID until Browse is reopened and marks finished downloads itself.

`catalogue-radio` returns up to 50 songs. Catalogue songs seed it by ID; library
songs by title and artist. The seed starts or keeps playing at once and
`continueWith` replaces only what follows it. The reply is dropped if another song
is playing by then.

A validated official video ID on the song skips discovery. Otherwise,
180 ms of hover or keyboard focus after scrolling triggers `official-video`
on the enrichment pool. The page coalesces requests by song ID and retains
up to 256 matches and misses across delegate recreation. Failed requests
can be retried on the next hover. The adapter
requires a unique official music video with the same title and primary artist
channel, or a direct official watch-queue counterpart when credits are missing.
An absent or ambiguous match leaves the slot empty. Video opens a single-item
queue using Streaming's mpv window and resume options with Music's own IPC
socket and resume directory. mpv asks yt-dlp to check the selected video
and audio formats. Closing that window ends the queue even in repeat mode.
Music hides when mpv reports a playback position for the selected video, while
failed launches leave it open. A late result cannot hide a different Space.

The stream gateway tries alternate audio formats for the same recording
when the initial request returns HTTP 403, 404 or 410. A provider can announce
`availableAt`, because YouTube refuses some new URLs for a few seconds. Until one
second past that time a 403 is retried on the same URL, within 12 seconds in
total. Once a request succeeds, all seeks use that encoding and its headers.

Resolving takes seconds, so `preload` resolves the next song on the enrichment
pool once the current one has played for five seconds. Shuffle fixes its choice at
that point. `StreamCache` shares a running resolution with playback and keeps up
to 64 results until an hour before `expiresAt`. A reused stream that fails before
its first second is resolved afresh once, as is an explicit retry. Resolution
failures return `unavailable`: the queue skips that song and names it in the
player. The third in a row stops the queue, since it suggests a lost connection.

`download-formats` returns audio-only choices for the selected song, best first.
Reopening the menu with a failed job for that song requests availability
checks. The selected encoding stays fixed for the download. A job
passes its ID and the chosen format to yt-dlp. The command writes byte progress
and the file in a hidden temporary directory under Music. The worker copies the
audio packets into Ogg Opus or M4A, the containers Nextcloud Music indexes, then
writes and verifies tags and a 1000-pixel cover before publishing
`Title - Artist - Album (date)` without replacing existing files. The label's exact
release date takes precedence over the catalogue year. A missing or unusable cover
does not fail the song. Failure and cancellation clean up. Each song has a separate
30-minute timeout.

Albums and playlists are one `collection` job using the provider's `best` format.
The `music_saved` table maps each saved file to its recording ID and follows moves
made in Music. Songs whose file still exists are skipped. Individual failures do not stop the job, but three in a row do.
The error reports how many songs are in Music, and a retry resumes there.
Choosing a format for a single song always saves a new file.
Offline tests cover the menu, gateway, format selection and worker shutdown
in `tests/test_music*.py`.

`MusicPlayback.qml` owns one mpv process, the QML queue and its IPC socket. The
Music backend owns `org.mpris.MediaPlayer2.music` through Gio from the existing
`python-gobject` dependency. It exports the standard MPRIS Player interface and
routes transport, seek, volume, shuffle, repeat and OpenUri requests back to the
QML queue. Its next/previous capability flags reflect that queue; metadata and
art URLs come from the selected song and the shared artwork worker. It reports
no MPRIS TrackList. Music's mpv process does not load mpv-mpris; Radio still uses
that plugin.

The bottom player's Info action opens the same `MusicInfo.qml` view used by song
rows. MPRIS OpenUri accepts local files and HTTP(S) URLs; external URI tracks
have no Music library metadata editor.

Local Music is preferred. Uncached Nextcloud songs and YouTube Music audio use `cloud_stream.py`'s owned loopback gateway. Only temporary track
capabilities reach the audio player. Nextcloud uses authenticated POST/range
requests with redirects disabled. Provider headers and signed URLs remain in
Python; MPRIS OpenUri HTTP(S) URLs use the same gateway, while local files open
directly. HLS references and DASH bases/templates are rewritten into the same
revocable session, retaining authentication for media segments. Media suffixes
remain on opaque reference paths for demuxer compatibility. Only directory
references accept a path tail, which must stay inside that directory. Playlists
are bounded to 4 MiB and 16,384 references. Cleanup revokes every child reference
and closes upstream responses, including requests that were still opening when
revoked; those close before the gateway answers.

Shuffle and repeat preferences are stored by Qt Settings in the local
`$XDG_CONFIG_HOME/quickshell/desktop/music-playback.ini`. The bottom player uses
the same artwork worker as library rows, so embedded and provider covers follow
the existing cache and authentication paths.

A player that never starts reports a failure. Queue navigation always starts the
requested position (Previous at the first song restarts it); selecting the playing
row toggles pause. Pause toggles inside mpv, so MPRIS changes made while hidden
stay correct. Playback polls position while hidden to keep MPRIS state current;
position polls never move the seek handle under the pointer, and a drag or key
press seeks once when it ends. Process completion advances the queue while hidden.
File/transfer polling continues while hidden until active jobs finish so
completion notifications arrive on time.
Music sends completion/error notifications through `notify-send` to the shell’s
normal notification server. The Notifications bell opens even when empty and retains progress/cancel/retry
controls, with routine Info reads excluded from both the panel and delivery.
Page-level status omits outcomes already announced by desktop notifications and
cancellations; transfer-start errors appear in Notifications, while task-specific
errors stay with their recovery controls.
Generations discard stale play resolutions after Stop. Close cancels owned jobs
and keeps completed media files.

## Public audio

The Browse selector routes podcasts, live concerts and audiobooks through
`listening.py` independently of the YouTube package. Apple charts and searches
use the locale region with US fallback on empty results. Podcast lookup keeps
up to 200 audio episodes. The Internet Archive sources use the etree and
librivoxaudio collections. Public MP3s are grouped by original, preferring the
original MP3 over derivatives. Disc and track tags or natural filename order
determine the queue. Music caches public catalogue pages for 30 minutes and
shares six-hour Archive track lists with Books. Progress is applied after cache
lookup. Podcast enclosures come from a fresh lookup or a saved episode.

The retained Music player handles these tracks through its existing stream
gateway, mpv IPC and MPRIS controls. Normal shuffle and repeat preferences are
temporarily ignored. A single podcast selection plays just that episode.
Activating an audiobook in Books transfers its identity to Music. Generation
and visibility checks guard late autoplay responses.

`listening.sqlite` in Music’s private data directory holds recording favorites
and playback positions. Episode IDs are independent. Books and concerts keep
one position per collection using the Archive identifier and filename. Music
checkpoints every ten seconds of movement and on pause, seek, replacement or
stop. Successful completion clears the position. An abrupt close can lose
the last interval. A serialized connection per worker uses WAL with NORMAL
synchronization for progress and FULL for favorites. Power loss can discard
a recent checkpoint. Ordinary songs never write this history.

## Persistent state

Persistent state consists of
`providers.json`, `music-ui.json`, the local `music-playback.ini`, and the data
`library.sqlite` with local associations and cache baselines. Nextcloud credentials
and `rclone.conf` are shared integrations.
Private files use 0600 and leaf directories use 0700. Metadata
caches, runtime sockets, active playback and large audio payloads are excluded
from library state. New, unuploaded music needs a separate media backup.
