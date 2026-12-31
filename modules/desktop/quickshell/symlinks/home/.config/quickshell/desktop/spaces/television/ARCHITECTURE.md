# Television implementation

## Programme schedules

Once the channel list is visible, a background worker checks both XMLTV
indexes and returns the last programme end time for each channel and feed.
A fixed-width slot keeps rows aligned while listings load or are unavailable.
The visible browser checks expiry once a minute. Opening the calendar reads
the matching rows from Broadcast Atlas then Kanya, preferring the selected IPTV-org
channel@feed over a channel-wide listing within each source. The stream keeps
the feed ID separately from its display label. Times are Unix seconds until
the popup formats them locally. It shows up to 100 current and future entries.
Closing the popup invalidates pending replies and stops the progress timer.

Each source has a six-hour SQLite index. Refresh serializes downloads, parses
gzip incrementally with a 100 MB expanded limit and atomically replaces the
index only after a complete, nonempty import. On failure, unexpired programmes
in the old index remain usable. Channel refresh and playback do not require
a guide.

## Presentation and hosting

Television is a new `television` entry in the existing `SpaceState`/`SpaceHost`
contract, independent of TV Series and Radio. Spaces uses Lucide's `antenna.svg`,
covered by the existing icons license. The browser shares Movies' immersive
palette, typography, controls and scrolling, and Radio's filter popup component.
It has a black background, the Channels label/count and search/filters in the
shared top row, and a virtualized vertical channel list. There is no Radio-style
large now-playing heading and no Nextcloud integration. Channel rows show country, feed languages, categories,
numbered alternate streams/qualities, optional website and favorite actions.
The list reuses channel rows. Entering the pool closes any open stream menu
and releases the logo loader. Without favorites or filters, paging slices the
directory directly. Text matching runs only when a query is present.

Missing websites reserve the same space so stream selectors stay aligned.
The default layout stacks channel names over metadata and reserves a fixed slot
for each logo. A TV icon fills the slot until a logo is ready, keeping titles
aligned. The single-line layout places metadata and actions beside the name and
skips artwork loads.

Open lazily creates one retained instance and worker. Hide preserves list position,
filter/search drafts, chosen streams, favorites and playback. Search debounce,
pagination, status polling, spinners and menus stop while hidden; an in-flight
catalogue refresh may finish into the cache. Restore reads current player state
and applies deferred browsing. Close destroys the worker and its owned player
group without disturbing other Spaces. The host X always hides. Escape dismisses
menus, filters, search text and search mode before hiding. Enter watches the
selected channel; Space pauses/resumes an active player or starts the selection.

## Catalogue and availability

`catalogue.py` reads the fixed HTTPS [IPTV-org API](https://github.com/iptv-org/api):
channels, streams, feeds, countries, languages, categories and blocklist. Four
bounded reader threads fetch these lists, each with a 12-second timeout and a
24 MiB response limit. A successful refresh atomically replaces one normalized
snapshot; partial failures and empty results retain the prior snapshot. Initial
open uses cached data immediately and refreshes when older than a day. Restore checks the same deadline with a 15-minute retry delay after failure.
Manual Refresh bypasses the deadline. Hidden spaces do no periodic refresh.

Provider channel IDs remain stable. Streams are grouped beneath their channel;
feed names/languages and resolution/availability labels come from the provider.
Unidentified streams use a stable URL/header hash and their supplied title,
with unknown metadata left blank. Unsupported protocols, closed/adult channels
and the provider blocklist are excluded from discovery. Only public HTTP/HTTPS
stream addresses are accepted. Header values reject control characters. Stream
IDs include the URL, User-Agent and Referer so entries requiring different headers
are distinct. Non-geoblocked streams sort before restricted variants, then by
resolution. Labels are informational; no background probing of thousands of
channels is performed and a listed stream is not a playback guarantee.

Search covers names/aliases, countries, languages and categories. Country,
language and category filters combine; results use finite 100-channel pages.
One discovery list pins local favorites without separate browse tabs. Favorites
use current provider data when present and retain their last complete stream
snapshot for use when no directory is available. Missing favorites stay saved
but hidden until they return. Streams referencing missing, closed or replaced channels are excluded. Private records
are validated before replacement;
invalid records are reported without erasing their file. Anonymous public streams
may lack a country, language or category and consequently do not match those
specific filters.

Refresh also reads IPTV-org's optional logos dataset. It prefers current
channel-wide logos, then current logos for the main feed. If the logo feed is
unavailable, a successful directory refresh carries forward cached logo URLs.
Two-line rows use the shared artwork worker and Television's own bounded cache.
EPG data is not fetched.

## Desktop mpv playback

`backend.py` uses the existing JSON-lines Worker with separate read and ordered
control lanes. Catalogue refresh cannot block local favorites, Pause or Stop.
UI request generations reject stale browsing/status/launch callbacks. Playback
selects an existing channel/stream ID from the cached catalogue or a saved
favorite, rather than accepting arbitrary command lines from QML. A stale stream
selection fails explicitly.

`player.py` owns a standalone mpv window. Successful playback hides the browser
only if the same visit is still active when mpv replies. The drawer restores
the retained browser state. The player uses the user's existing mpv config,
uosc, hardware decoding, shader and power-profile setup where installed. The
quickshell module already provisions mpv and mpv-mpris; a fresh setup without the
optional mpv module still uses mpv's standard controls. MPRIS uses the normal
installed mpv plugin with identity `Television`, so Sound can control it.

No global streaming profile is installed. Per-launch settings enable network
caching, cap forward/back cache at 64/16 MiB, prefetch up to 20 seconds, wait for
one second of initial/rebuffer data and use a 15-second network timeout. These
are buffering settings, not a promise of low broadcast latency. The stream's
required User-Agent/Referer are passed as validated argv options. Renderer,
decoding and audio-device choices stay with the existing mpv configuration.
See [mpv caching](https://mpv.io/manual/master/#cache).

Each player starts in an owned process group. Replacement, Stop, natural exit
and explicit Space close terminate/reap the player and release script-owned
thumbnail helpers, with bounded TERM/KILL teardown. The instance-private mpv
socket is removed. IPC transport is reused from Pictures without starting its
runtime, under Television's own owner-only runtime directory. Status polling runs
every two seconds only while the browser is visible and the player is running.
Closing mpv directly does not reopen or focus the browser unexpectedly; restore
observes its exit and any generic stream failure. Closing the shell ends playback.

## Portable state and fresh install

Explicit playback carries a validated channel/stream snapshot from the selected
row. Assistant search can discover channels after a retained Television worker
loaded its directory; playing that card does not require a directory refresh.
The backend checks that channel and stream IDs match the supplied snapshot.

User configuration and state:

- `~/.config/quickshell/desktop/spaces/television/television-ui.json`: country,
  language/category choices, row layout and selected stream IDs by channel ID.
- `~/.local/share/quickshell/desktop/spaces/television/favorites.json`: complete
  favorite channel/stream snapshots, including public provider headers.

Files use atomic 0600 replacement and their leaf directories use 0700. Search
text and active playback remain in the retained instance. The
regenerable catalogue is under `$XDG_CACHE_HOME/quickshell/desktop/spaces/television/`;
mpv sockets are under the owner-only `quickshell-television-UID` runtime directory.
Caches and sockets are regenerable; streamed video is not stored. Television
has no account, secret or machine-bound credential to recover.

## Provider selection

The [registry](../../integrations/ARCHITECTURE.md#space-providers) selects one native source per operation. `iptv-org` supplies `channels` on refresh. Existing snapshots and favorites can still be read offline.
