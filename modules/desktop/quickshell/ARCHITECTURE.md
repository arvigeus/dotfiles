# Desktop shell implementation

Sources live under [desktop/](symlinks/home/.config/quickshell/desktop/).
See the [root architecture](../../../ARCHITECTURE.md) for provisioning and
[tests/ARCHITECTURE.md](../../../tests/ARCHITECTURE.md) for isolated checks.

## Ownership and lifetimes

`desktop-shell.service` belongs to `graphical-session.target` and uses
`UMask=0077`. The shell root starts notifications first (it is their D-Bus
activation target), calendar warming, display policy, clipboard control, power
utilities and capture clients. Other helpers run while observed or completing
an action. Hardware modules own device providers; this module owns the shell and
its Qt/Python, clipboard and capture dependencies.

`InteractionState` owns one interactive surface across outputs.
`InteractionWindow` handles focus, keyboard ownership, backdrop clicks and Escape.
`DrawerHost` owns the registry, shortcuts and one lazy `DrawerPage`. Dismissal
clears `active` immediately but retains the page for its exit animation. Entrance
waits for page creation to settle. The slide takes 150 ms in and 120 ms out,
scaled to the remaining distance when reversed. Bind observation and cancellable
work to `active`. Put work that must survive dismissal in a feature service.
Page popovers consume Escape before the host.

On a valid open request the shell can start the clipboard or power helper
alongside the page loader. The page still owns the query and telemetry
subscription. Assistant starts its read-only status check at the same point.
The open request and page observation share one check even if it finishes
before the page loads. None of these paths instantiates a drawer at login.

Installed QML files are individual symlinks into the checkout. Existing-file edits
reload automatically; adding a component requires regeneration and apply before
importers reload. Restart after publication if the engine cached a missing type.

`Apps.launch()` uses `uwsm app -t service`, giving applications independent units
and the user manager's ordinary umask. Helpers retain their parent's lifetime.
The launcher passes desktop entry IDs to UWSM for field-code/working-directory
handling. For IDs outside `[A-Za-z0-9_][A-Za-z0-9_.-]*`, `launcher/entry_path.py`
resolves the winning XDG entry and passes its path.

The launcher sorts by localized name and ID once per catalogue change. Each
query groups that order by exact name, accent-insensitive Latin name, prefix,
substring, full initials (two or more characters), then metadata. The catalogue
keeps NFC names for sorting and exact matches. Only combining accents on Latin
letters are folded for search, preserving distinctions such as и and й.
Favorites take priority only when browsing.
Keep favorite IDs typed as `list<string>` so Qt Settings can restore them across
processes. Enter, arrows, Ctrl+D and Tab flush the pending 16 ms debounce.
Catalogue and favorite changes preserve the selection.

## Shared UI

`PassiveToolTip` observes hover and keyboard focus without a window. After the
delay, a loader outside the layout creates the click-through popup and releases
it on dismissal. Bar buttons load badges, labels and secondary icons only when
needed. Reserved badge width stays stable when the count is empty.

`Icon.qml` tints the bundled SVGs through Qt Quick Controls' internal
`IconImage` type. This keeps the tint on the image itself and avoids a separate
effect per icon. Center the glyph in a square inside its slot. A rectangular
source size can stretch SVGs even with aspect-fit scaling. On Qt upgrades, check
that the type still loads and that color changes and high-DPI icons render correctly.

### Browser links

`Apps.openUrl(url, moduleId, override)` routes HTTP(S) links through
`ui/browser.py` in an independent UWSM application unit. The Movies `Browser`
singleton delegates to it for Movies, Series, Books, Games and Pictures;
Streaming, Assistant, Weather and Network call it directly. Music's download
backend uses the same `browser_argv()` resolver. Local files and non-web URI
handlers continue through `xdg-open`.

`$XDG_CONFIG_HOME/quickshell/desktop/browser.json` (default `~/.config`) is read
on every launch. It accepts a shared `command` and a `modules` object keyed by
`movies`, `series`, `books`, `games`, `pictures`, `streaming`, `assistant`,
`weather`, `network` or `music`. Commands can be nonempty argument arrays or
strings parsed with `shlex.split`; the URL is appended as one final argument.
No shell, variable, tilde or placeholder expansion occurs. Precedence is an
explicit call override, the feature's command, the shared command, then
`["xdg-open"]`. Missing configuration uses that fallback; invalid configuration
fails with a notification instead of silently opening a different browser.

The installed configuration selects `desktop-browser-kiosk`. Its Chromium
`--app=URL --kiosk` invocation opens a standalone fullscreen app window on each
launch. A dedicated persistent `--user-data-dir` at
`$XDG_CONFIG_HOME/quickshell/browser-profile` separates this browser instance
from ordinary Chromium windows. Logins, history and extension settings persist;
no profile copying or unpacked-extension flags are involved. The Chromium module
owns installation and extension policies, including uBlock Origin Lite. A new
profile needs an online launch to install those extensions. `--setup` uses the
same profile with ordinary controls at `chrome://extensions`; close all kiosk
windows before setup, and close setup before resuming kiosk launches, since
Chromium shares startup mode within an instance.

`test_browser.py` exercises command resolution, literal URL arguments, retained
profile ownership and a real QML-to-UWSM-helper launch with stub executables.
Native verification additionally requires two simultaneous app launches to
produce separate fullscreen windows and an online profile bootstrap to confirm
the managed ad blocker installs.

### Theme and controls

`Theme` reads the shared palette and user-owned `theme-mode` preference (dark by
default); production synchronization starts through `Theme.start()`. See
[appearance integration](../../look-and-feel/ARCHITECTURE.md).
`Card` and the `Shell*` controls centralize appearance. `HoldButton` cancels on
release, focus loss, disablement or dismissal; key repeat remains one hold.
`PassiveToolTip` never takes input; a passive hover handler keeps existing hints
available on disabled controls, including inside popovers.
Shared choices and text inputs use the same disabled opacity as buttons.
Scroll containers reveal keyboard/programmatic
focus after layout settles; pointer focus does not scroll.

`FocusNavigation.js` traverses Qt's focus chain inside the active surface, skipping
hidden, disabled and background Space controls. Native item views are treated as
one target rather than stepping through every instantiated delegate. Super+F9/F10 on
`InteractionWindow` select the previous/next target. The Steam Controller emits these
keys with Y plus horizontal stick motion. Drawer pages and the fullscreen Space
host use the same traversal only for unhandled arrow keys; text editing, sliders
and native catalogue navigation keep their own arrows. Programmatic initial
focus gives ordinary controls a keyboard focus reason so they are highlighted.
Native item views retain programmatic initial focus: giving them Tab focus can
make Qt reposition a retained catalogue while its paging is settling.
Catalogue arrows remain inside their native view at its edges; focus traversal
is explicit through Super+F9/F10 rather than an edge arrow escaping to a toolbar.

Spaces with primary tabs expose `navigationTabs` (the actual tab buttons) and
`catalogueFocus` (their current grid/list). `SpaceHost` cycles enabled, visible
tabs using the same clicked handlers as pointer input. Pointer clicks and
Ctrl+PageUp/PageDown also request catalogue focus. The request waits for a hidden
catalogue to reappear after asynchronous loading and is canceled when the Space
hides/changes or the user focuses another control before results arrive. Focus
uses the programmatic reason to preserve native paging/scroll behavior.

Super+F11/F12 enter through Hyprland's controller global shortcuts in `shell.qml`.
`SpaceHost.handleBumper()` routes them to tab switching in a Space, focus traversal
in another interactive shell surface, or native Hyprland column focus/centering
on the desktop. This keeps the service profile independent of window detection
and avoids changing desktop windows behind an open Space. Holding Y still invokes
the desktop workspace bindings directly. The controller and real Movies fixtures
cover contextual routing, tab focus, delayed-result cancellation and native
catalogue edge behavior.

Spaces initializes focus when its first delegate is created, rather than binding
to `Repeater.itemAt()` before delegates exist. Up/down select one Space per step;
left/right move between a running Space and its close control. Return/Enter opens
the selected entry once per press. The scrolling container reveals that focus.
`test_controller_navigation.py` exercises opening focus, selection/activation,
scroll reveal, focus traversal and preservation of native text/list arrows.

Native QObject lists use `ScriptModel`. Keyed snapshots use `KeyedModel` and
`ui/Models.js`, preserving delegates/focus while updating moved records.
Quickshell 0.3.2's `ScriptModel.objectProp` can leave moved `modelData` stale.
Drawer snapshots and Space catalogues share the same row placement functions.
They read each existing key once, remove contiguous gaps and search the remaining
keys in JavaScript. Dynamic roles compare plain values recursively to avoid
notifying delegates on unchanged snapshots. Native objects keep their identity.

## Spaces

`ui/SpaceState.entries` is the registry. `SpaceState` owns running IDs/current
Space. `SpaceHost` owns async loaders and effective activation. One loading ring
and error panel follow the current loader. Only a visible loader may request
initial focus on completion. The host uses the shared
interaction surface, anchored on all edges above the panel with ignored exclusion
zones. Qt handles output scale. Output loss or another interactive surface hides
the Space without unloading it; explicit close unloads it and drops pending open
payloads. Page `host.hide()` / `openModule(id, payload)` act only while shown,
preventing late callbacks from reopening or switching Spaces. Escape first calls
`dismissTransient()`; the host hide control stays above page popups.

Local clients open a search result with `qs ipc --path …/shell.qml call spaces
open '{"space": …, "payload": …, "play": true}'`; see the
[companion](#companion) for its sanitisation.

Spaces share cinematic controls, keyed catalogue updates and activity indication;
see the [presentation contract](symlinks/home/.config/quickshell/desktop/spaces/movies/ARCHITECTURE.md#presentation-contract).
Provider, persistence and worker details belong to each Space:

- [Movies](symlinks/home/.config/quickshell/desktop/spaces/movies/ARCHITECTURE.md)
  and [Series](symlinks/home/.config/quickshell/desktop/spaces/series/ARCHITECTURE.md)
- [Games](symlinks/home/.config/quickshell/desktop/spaces/games/ARCHITECTURE.md),
  [Books](symlinks/home/.config/quickshell/desktop/spaces/books/ARCHITECTURE.md)
  and [Pictures](symlinks/home/.config/quickshell/desktop/spaces/pictures/ARCHITECTURE.md)
- [Music](symlinks/home/.config/quickshell/desktop/spaces/music/ARCHITECTURE.md),
  [Radio](symlinks/home/.config/quickshell/desktop/spaces/radio/ARCHITECTURE.md),
  [Television](symlinks/home/.config/quickshell/desktop/spaces/television/ARCHITECTURE.md)
  and [Streaming](symlinks/home/.config/quickshell/desktop/spaces/streaming/ARCHITECTURE.md)

### Launcher and assistant discovery

`ui/SpaceQuery.js` recognizes explicit slash categories and aliases plus quoted
`field:value` constraints. `year:2000..2025`, open ranges, numeric rating/vote/
bitrate thresholds, duration suffixes and local/library/offline shortcuts become
typed fields. Completion replaces the category and retains the original
criteria, including quotes. Category-only input shows examples without starting a search.
Ordinary app queries never start Space discovery. `SpaceSearch.qml` debounces for 300 ms,
publishes saved results before online results, cancels on replacement/dismissal,
and discards responses by revision. No Space or player loads during search.
The shared `ui/space_search.py` helper validates category/query/limits, reads
existing SQLite/JSON snapshots, then uses the Spaces' provider implementations.
Movies and Series have separate data/config namespaces. Music uses only the
current Nextcloud account's merged inventory or catalogue, without starting an
index rebuild. Game search reads current Steam manifests, itch's cached purchases/installations and
saved Epic/GOG ownership; it never logs in to a store during the local phase. Television reads
the saved directory and favorites, leaving full-directory refresh to its Space.
Online episodes require a show and `S01E02` or `1x2`; plain queries include saved
episode names and local files. Provider failures retain saved results.

Each media or music query uses a single read-only SQLite transaction. For
relevance searches, sources already ordered by availability can stop after
enough distinct matches pass the filters. Explicit sorts consider later matches.
Music checks related songs before limiting artist and album results and verifies
local paths before assigning availability. Mixed music searches without text
share a connection-local temporary table of song and album IDs. A full local/saved shortlist skips
provider work because online cards cannot outrank it. Only a search that needs
an online phase publishes an intermediate result.

`ui/space_filters.py` owns supported fields per category, validation, aliases,
metadata predicates and sorting. Unsupported fields, unknown movie genres,
nonfinite numbers and invalid ranges fail before provider work. Missing metadata
never satisfies a constraint, except where the provider applied a verified
constraint (e.g. TMDB origin-country discovery). Genres normalize `sci-fi` to the
movie or TV taxonomy; game genres/platforms resolve names or IDs from IGDB's
options. IGDB retains those IDs alongside names and supports oldest-first
discovery. Ratings in requests always use 0–10; Games' stored 0–5 scores are
converted for comparison. Durations use seconds.

| Category | Discovery constraints beyond text and availability |
| --- | --- |
| Movies/Series/Episodes | Genre, year range, minimum rating/votes, origin country, favorites |
| Music/Songs/Albums/Artists | Genre; artist/year where meaningful; song album/duration |
| Radio | Genre tags, country, language, minimum bitrate, codec, favorites |
| Television | Country, language, category, favorites |
| Games | Genre, platform, years, minimum rating/votes, installed/owned, favorites |
| YouTube | Channel, duration, years, live status |

Availability/sort filters apply within each category's supported choices. Local
copies still precede saved/online matches; sorting acts within those groups.
`library` means local media, owned store games, account music or favorites, not
arbitrary cached provider metadata. `online=false` independently forbids provider
access while retaining cached discovery. Library-only/favorite/installed/owned
constraints skip online discovery. Local movie records merge current cached
metadata before filtering. Music filters stream the current account's records
before limiting; artists/albums inherit observed genres/local availability from
related songs. Games inspect up to ten library pages before taking the shortlist.
Online providers return bounded candidate pages; music genre discovery samples
genre charts, so post-filtering is not an exhaustive catalogue query. Exact
artist constraints use provider text search instead of unrelated chart results.
YouTube hydrates metadata only when the requested constraints need it; deadlines
retain candidates already found.

Results carry stable identity, category, availability, bounded metadata and an
entity payload. Local copies win deduplication, then saved results, then online
results; each request returns at most twelve cards (six by default for the assistant).
Music song metadata retains the Subsonic `playCount` when available, including
zero; a missing count remains unknown.
`SpaceResultCard` is shared by launcher rows and assistant tool activities. Cards
use provider posters/covers/thumbnails through the shared bounded artwork cache,
decode at twice the small display size and fall back to bundled icons. Availability
stays in the tooltip/accessibility description. Search does no artwork hydration.
Movie/series cards retain compact identity payloads; their Space hydrates details.
TMDB/IMDb aliases with a shared TMDB identity collapse to one result.
Only user actions call `SpaceState.open` with an explicit `play` boolean.
The registry copies the payload before opening can unload the caller's delegates.
`SpaceOpenRequest` defers payload delivery until the page is active/initialized
and drops undelivered requests on dismissal. Page handlers use their existing
selection/playback paths, retaining their normal ownership and error reporting.

The assistant's read-only `space_filters` tool exposes supported constraints and
static/saved provider choices, fetching current options only with `online=true`.
A query narrows long option lists. `search_spaces` accepts empty text for discovery
and typed filters, returning metadata plus opaque result refs. `display=false`
keeps candidate cards out of the conversation while the model chooses a shortlist.
`present_space_results` accepts up to eight returned refs with short reasons and
renders exactly those cards in the requested order. It resolves payloads from
tool results, never from model-authored actions. At most 96 refs survive in each
backend request; follow-ups restore refs from validated saved discovery tool
transcripts, excluding user/ordinary assistant text. Unknown refs require another
search. A successful nonempty presentation is a valid answer even when the model
finishes without extra prose; the drawer verifies that the cards exist before
accepting that completion. Other empty tool replies retain their error behavior.
Native tool models receive the current local date for relative year
requests. Models without native tools retain ordinary chat.

Inference prompts omit UI action payloads while saved tool transcripts retain them
for validated follow-up refs. Before each round, the backend reads the running
instance's window from `GET /props?model=…&autoload=false` (not the model's
trained capacity); that read never wakes a sleeping model. Before the first load
it uses the preset's `--ctx-size`, then the router's measured fit, then 8,192
tokens. A running instance provides the full chat template and tokenizer through
the router's `/apply-template` and `/tokenize`; otherwise a byte estimate applies. The
budget reserves reply space, removes whole older turns, then bounds
tool results without splitting call/result exchanges or truncating the current
user request. A server context rejection updates the estimate and retries that
inference once, without rerunning tools. `test_assistant_budget.py` covers runtime
limits, complete exchanges, follow-up payload retention and rejection recovery.

Search runs through the assistant's bounded process runner;
the helper has a thirty-second deadline and unwinds provider cleanup on signals,
including yt-dlp's separate process group. Tool output keeps the existing 16 KiB
budget; excess cards/options are dropped with `truncated=true`. Tests in
`test_space_search.py`, `test_space_discovery.py` and `test_launcher_navigation.py`
cover ordering, real provider-filter routing, invalid/unknown metadata, account
scope, offline boundaries, recommendation tool rounds, follow-up refs, stale
queries and explicit card actions.

`SessionService` reads logind capabilities and `ScheduledShutdown` on demand.
Systemd owns shutdown timers. Gaming and Reload session delegate to
`session-mode`. Reload desktop asks the current compositor to reload with
`hyprctl reload config-only`, which skips monitor reconfiguration. After
Hyprland accepts and the helper exits successfully, Quickshell reloads its
configuration in process and can reuse existing windows. Temporary sleep and
locking pauses follow the Hyprland session. See
[session ownership](../hyprland/ARCHITECTURE.md#session-ownership).

## System tray and bar badges

The native tray stays registered while closed. Attention combines item status
with unseen matching notifications, not inferred application unread state. See
[tray matching and menu lifecycle](symlinks/home/.config/quickshell/desktop/drawers/tray/ARCHITECTURE.md).

Window order follows client positions, refreshed 180 ms after the first event in
a burst so title-event streams cannot postpone it. Lua bindings emit
`desktop-layout-changed` for actions without native order/geometry events.
Each bar records `urgent` until `activewindowv2` or `closewindow`; Quickshell
0.3.2 clears native urgency too early when a workspace gains focus. Records are
session-local. Tab selection focuses and centers through one Lua callback;
workspace policy belongs to [Hyprland](../hyprland/ARCHITECTURE.md).

## Clipboard

`cliphist@text/image.service` run for the graphical session, independently of the
shell, with 50-item retention. `clipboard/backend.py` adapts history operations and
pauses both watchers. Pause survives shell reload but not the login session.
History stays in cliphist's database. Private preview files are removed when
entries disappear, capped at 32 and cleared at helper start/exit. Copy decodes
by ID into wl-copy's stdin. Dismissal drops queued previews. After 30 seconds
without a drawer or outstanding work the shell forgets rows, search and image
URLs and closes the helper's stdin. The helper removes private previews before
the next process starts. Collection continues independently.

## Assistant

`AssistantService` is created by the first drawer or external attachment request.
It retains conversation/draft and a streaming process across dismissal; shell
exit drops them. The model server is independent. Opening the drawer or the
model picker requests read-only Status; Send/Retry, Start, Download and Delete
connect on demand. Status polls only
while observed/online or awaiting a model download; generation and control work
suspend redundant polling. A helper that cannot start, or exits unanswered,
ends its request with an error; `Process` emits no `exited` for a failed start.

The server is the llama.cpp router owned by the
[llama.cpp module](../../ai/llama-cpp/ARCHITECTURE.md): the packaged user
`llama-server.service`, never enabled; its socket starts it on the first
connection and an idle watcher stops it. Status therefore checks the unit first:
while it is inactive and `llama-server-proxy.socket` listens, Status stays off
the port and lists the presets the router last offered, cached without runtime
state in `$XDG_CACHE_HOME/quickshell/desktop/assistant/catalogue.json`
(rewritten only when a listing changes). Without the socket it probes the port,
so a router started by hand works. Start awaits the HTTP listener, also for
a unit that is already starting (`Type=simple` reports started before
listening). Unload and cancel leave a stopped router alone; download and delete
start it. The client always uses `127.0.0.1`; the port is `LLAMA_ARG_PORT`
from the unit's optional EnvironmentFile,
`$XDG_CONFIG_HOME/llama/server/environment.conf` (default 9931). An optional
`LLAMA_API_KEY` comes from the shell's environment, then that file. HTTP
bypasses proxies/redirects. Stop refuses known active requests and downloads.
Drawer visibility never stops the server: idle instances release their memory
through the router's own sleep timer, and the router's idle watcher stops it
once they have.

Status reads `GET /models`, which never loads, wakes or downloads a model. The
Assistant lists the router's curated presets tagged `chat`; cached models
without a preset (for Pi) and the `speech` preset (for Pip) are not offered.
Tags supply capabilities: `tools` enables tool calling and `vision` image
context. A preset counts as downloaded once the router reports its
`context_length`, which it reads from complete local GGUF files only. The picker shows availability through its action icon,
active state during use and approximate download size before installation.
Hover or keyboard focus exposes model notes, capabilities, storage cost and
the configured context window (or router fit estimate). The router's weight
size is a fallback when an estimate is unavailable.

`drawers/assistant/model-cards.json` supplies local labels, publisher,
searchable advice and decimal GB estimates including automatic sidecars.
Keys must match the full `hf-repo` value so another quantization cannot
inherit stale estimates. IDs remain the preference and request keys. The
card test in `tests/test_assistant_drawer.py` checks coverage against the
public presets. Optional `replacedBy` names the current chat preset ID.
With both presets present the picker points owners to the successor and
hides the old entry after removal. This leaves installed files and saved
selections under user control. Update predecessor links when retiring
another generation. The underlying Pi catalogue is independent of this
picker filter.

The backend groups presets by case-insensitive repository
and quantization reference, including coding-only presets. It exposes their
other IDs in `sharedWith` and refuses deletion while any peer is loading,
loaded or sleeping. Instances report `loading`,
`loaded` or `sleeping`; a sleeping instance has released its memory and
reloads on its next request. Busy means `llamacpp:requests_processing` or
`requests_deferred` above zero in `GET /metrics?model=…&autoload=false`, read
only for loaded instances; the unit therefore runs with `--metrics`. No
independent memory-fit estimate is maintained: the router fits each load to
free memory and evicts the least recently used instance beyond two. The
protocol follows the [router API](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).

`ModelPicker` filters the presets locally. Downloaded models precede active
downloads, followed by the rest. Refresh requests `GET /models?reload=1`, so
files changed outside the Assistant are noticed. A preset's files download under
their Hugging Face reference through `POST /models`; that entry, not the
preset, reports `downloading`, and its byte progress exists only as
`download_progress` events on `GET /models/sse`. Status therefore reads that
stream for at most a second, and only while a download runs. Cancel unloads the
downloading entry and deletes the `incomplete` entry it leaves, with any
partial files. An interrupted download (router restart, network
failure) stays `incomplete` with its partial files and is listed as failed;
Retry requests it again, which resumes from those files. There is no pause.
Delete refuses busy, loading or downloading models, unloads an idle instance,
deletes the files by their Hugging Face reference (presets themselves are not
removable) and rescans with `reload=1`, because the router otherwise keeps
describing a deleted preset as downloaded. Deletion is a `HoldButton`, like the
shell's other destructive actions. Presets load with `offline = true`, so a load
never fetches files; downloads happen only through these explicit requests.

Tool calling is enabled only when the preset is tagged `tools`; other models
receive the existing ordinary chat request. The backend sends native OpenAI
`tools` and `tool_choice: auto` fields and reassembles streamed argument
fragments by call index. Argument fragments are bounded and calls execute only after
`finish_reason: tool_calls` and the SSE completion marker. Truncated calls never
execute. Missing/repeated call IDs are normalized before returning results. A
rejected, malformed, or unknown call becomes a tool result so the model can
continue without the operation; malformed stream structure ends the request.

Read-only tools cover fixed system inspections (machine, disks, memory, process
list, failed services, Bluetooth, a named service or its logs), bounded text-file
reads, directory listings, and `rg` filename/content searches. Fixed inspection
uses system binaries, validates unit names and disables pagers. Search ignores
ripgrep config, including executable preprocessors. Directory sorting retains at
most 201 entries in memory. General commands and file writes always wait for
approval over the running backend process's stdin. Each execution receives a
fresh approval ID independent of model call IDs; duplicate/stale UI decisions
cannot approve another operation. Command previews include the exact script,
working directory and deadline.

Writes are limited to 64 KiB user-owned regular files; symlinks and special files
are refused. The backend snapshots file identity, mode and content before
approval, rechecks before commit, and atomically replaces the file while retaining
its mode. The directory descriptor is pinned and checked against the snapshot,
so replacing a parent with a symlink cannot redirect an approved write. New-file
creation refuses an intervening file. These checks guard pending approvals; they
are not a filesystem transaction across concurrent writers. The backend never
adds privilege wrappers. An approved shell command has the current user's
ordinary access; this is an approval boundary, not an OS sandbox.

Tool activity is stored with the assistant message and rendered in the drawer as
compact disclosure rows shared with thinking: indicator, label and an adjacent
spinner that becomes a chevron when idle. The whole row toggles details; status
and batch position stay in the label rather than separate right-hand controls.
Spinners run only while the drawer is active. Inspection labels use regex
replacement because the installed QML JavaScript engine lacks `String.replaceAll`.
Approval previews start open while awaiting a choice and can be folded;
stdout, stderr, exit status and other details expand on demand. Calls returned in
one model batch are run in their original order, one approval at a time, with a
batch position shown in the row. Completed tool transcripts stay in the in-memory
conversation for follow-up turns, including after interruption, disconnect or
memory limits. Unexecuted calls receive explicit results; interrupted executions
warn of uncertain side effects. Switching to a model without tools retains the
transcript as untrusted text in an ordinary assistant message. Saved transcripts
must have matched call/result pairs and a terminal assistant message. Tool output
is wrapped as untrusted data before it returns to the model.

Inference has a ten-minute per-request deadline, which includes loading the
model; a first Send waits up to an hour for its download beforehand. An approval expires after
five minutes; tool argument preparation and file snapshots have a ten-second
deadline. Fixed inspection commands time out after ten seconds, searches after
eight seconds, and arbitrary shell commands after thirty seconds. Every tool also
has a 45-second wall-clock deadline covering filesystem work and grouped
inspections. Inference uses an alarm as well as a socket timeout, so heartbeats or
an unfinished SSE line cannot extend it indefinitely. Commands run without shell
profiles, startup environment scripts or exported functions, with stdin closed,
in their own process group. Cancellation/timeout terminates and reaps the group,
including descendants that inherit pipes after their leader exits. This does not
contain intentionally daemonized processes from an approved arbitrary script.
Captured stdout/stderr are capped at 16 KiB each, then each tool result is bounded
to 16 KiB combined. Tool transcript size is capped at 512 KiB, SSE events at
256 KiB, and generated text/reasoning across all rounds at 160,000/64,000
characters. Agent workflows continue until the model finishes, the context or
memory bounds are reached, or the user cancels; there is no fixed round or call
count. Conversation text is bounded at one million characters and 24 MiB of
serialized data to protect the shell and helper from unbounded input.

The download button selects the model and starts its download while the picker
stays open. Clicking the row selects the model for chat. A first Send on a
preset that is not downloaded starts the same download, then polls the router
until the preset is complete before its first request; the client shows progress
from Status meanwhile. Cancelling that reply leaves the download running.

SSE parsing handles Unicode, multiline events, errors and premature EOF; text
received before a failure is kept. Cancel terminates the request and retains
partial text; retry replaces the last answer. Completion marks an empty final
answer separately from earlier tool prefaces, so a preface cannot disguise a
missing answer. The UI reports the missing answer while retaining tool results;
retries remain explicit. A reply is cut at 160,000 characters to bound the UI's
memory use. Consecutive
turns of one role, left by a failed reply, are sent as one turn because many chat
templates require alternation. Reasoning is bounded separately to 64,000
characters and excluded from future context. Reply length changes the system
instruction, not token caps that would also consume the reasoning budget.
`thinking` sends `chat_template_kwargs.enable_thinking` only for explicit on/off;
templates without that switch ignore it. Style sets
temperature only for Precise/Creative. A reply that ends while no drawer observes
the service sends a notification.

`assistant.json` stores `model`, `length`, `style` and per-model `thinking`.
No model list is stored in this configuration.
Chat stays in memory, bounded to 80 messages. Offline Send freezes prompt/settings/
attachments; after connecting, that exact model must still exist. A missing model
or failed startup preserves the draft, including later typing.

New chat clears conversation context, draft and attachments while retaining the
loaded model. The independent header memory action unloads only the selected idle
model and keeps the conversation; a later Send loads it again.

History, requests, editing and Copy keep the raw Markdown; `Markdown.js` is
presentation only. Qt's Markdown renderer fetches images and raw-HTML
backgrounds (`background=`, CSS `background-image`) from any URL, so a reply
could otherwise make the shell contact a host of its choosing. Top-level fenced
blocks therefore become exact plain-text segments with sideways scrolling. The
rest is prose: image syntax becomes a link, every raw HTML tag is escaped
(`<br>` becomes a space), and only single-line code spans are left untouched.
That pass is per line and ignores block structure, because a block this file
read as code but the renderer read as HTML would load its URL. The cost is that
HTML inside multi-line spans and quoted or nested fences shows as `&lt;`.
`tests/test_assistant_drawer.py` renders the known vectors against a loopback
canary; extend `REMOTE_CONTENT` when changing the pass. Segment delegates are
keyed by text range/segment or activity ID, preserving earlier code blocks,
thinking/tool expansion and focus as replies grow. Text, thinking and tool
activity interleave at their original body offsets; a shared insertion order
resolves ties when several activities precede the next text. Thinking metadata
stores ranges into the existing bounded reasoning string, not duplicate traces.
The backend batches adjacent tokens of one kind while preserving reasoning/text
transitions, including transitions inside a single provider chunk. Display hard
breaks are added outside code. Links open
only on activation.

The compact composer holds model selection and options; their popups open upward.
Assistant messages use a small identity row and flat body, while user messages
retain the accent surface. User messages share the account photo from the read-only
`spaces/profile.py` helper, refreshed on drawer open with a generic-icon fallback
for missing or unreadable images. The photo is presentation only, outside the
conversation sent to the model. Reasoning and tool output are collapsed by default.
Each thinking phase has its own expandable row at its position in the reply. Text
or a tool call finishes the phase; further reasoning creates a new phase without
restarting or modifying earlier ones. Completion, cancellation and disconnect
close any remaining phase. Progress stays in that row without a duplicate footer
spinner. These patterns draw on T3 Code's
[work log](https://github.com/pingdotgg/t3code/blob/main/apps/web/src/components/chat/WorkLog.tsx),
[activity rows](https://github.com/pingdotgg/t3code/blob/main/apps/web/src/components/chat/TimelineWorkEntryRow.tsx)
and [follow behavior](https://github.com/pingdotgg/t3code/blob/main/apps/web/src/components/chat/useTimelineFollow.ts),
using the shell's existing controls, palette and type scale.

`test_assistant_drawer.py` runs the backend against a loopback fake router:
preset filtering, busy and sleeping instances, SSE progress, cancel, delete and
first-send downloads. `test_assistant_agent.py` covers adversarial streams, ID reuse, approval expiry,
context closure, output/loop/deadline bounds, startup/config execution injection,
file/directory replacement and real process-group cancellation. Native drawer
fixtures cover approval decisions, stable expansion, interleaving, cancellation
context, code copying, scroll following, model controls and attachment regressions.
Run the assistant suite with the isolated environment from
[tests/ARCHITECTURE.md](../../../tests/ARCHITECTURE.md) and
`python3 -B -m unittest discover -s tests -p 'test_assistant*.py' -v`. Real-model
smoke checks should use an already-downloaded tool model, read-only inspection,
exact approved commands, and disposable files for modifications.

### Web and lyrics research

Four read-only native tools run in `drawers/assistant/research.py` through the
bounded process runner (28-second worker deadline, 32-second parent deadline):
`web_search`, `read_web_page`, `search_lyrics`, and `get_song_lyrics`. The model
receives explicit instructions to verify web leads, cite their URLs and resolve
identified titles/artists through `search_spaces` before presenting cards.
Web search returns evidence rather than model-authored Space action payloads.
Source buttons launch the browser only on a user click. Both web text and lyrics
remain untrusted tool results in native transcripts.

`web.py` searches DuckDuckGo's Lite endpoint with HTML fallback, recognizing
verification challenges separately from no matches. These public endpoints may
rate-limit or change markup. Optional private
`$XDG_CONFIG_HOME/quickshell/desktop/assistant-web.json` selects a public SearXNG
JSON search endpoint instead:

```json
{"provider": "searxng", "url": "https://search.example/search"}
```

Omit the file, or set `provider` to `auto`/`duckduckgo`, for the default. No browser
cookies, session state, proxy environment, external scripts or subresources are
used. HTTP(S) URLs must have no credentials; local names, private addresses and
mixed public/private DNS answers are refused on every redirect. Connections pin
the validated IP while preserving Host and TLS certificate/hostname validation.
Responses are limited to 2 MiB with identity encoding, four redirect hops and
ten-second socket timeouts. The reader extracts visible HTML text and safe source
links, or plain text/JSON; it does not extract PDFs or render JavaScript. Text is
bounded to 160,000 characters. Page and lyrics chunks include character offsets,
`next_offset`, `total_chars` and `has_more`; UTF-8 byte truncation adjusts the
continuation offset so multibyte text is not skipped.

`search_lyrics` reads the current account's Music caches. It scans up to 10,000
rows of `local.sqlite`, using embedded lyrics only when an ordinary file under
the Music directory still has the recorded inode, size and modification time.
Saved Nextcloud lyrics in `lyrics.sqlite` must match the current account, song
ID and catalogue path. A verified local file with pending edits takes precedence.
`match=phrase` looks for a contiguous phrase and `match=keywords` requires all
words in any order. Both ignore case, accents, punctuation and LRC timestamps.
Results carry a song ref and a bounded excerpt. Indexed matches suppress web
transmission. When the cache has no match and `online=true`, the tool searches
for the quoted phrase or keywords and returns leads to verify. Music owns cache
refresh and only indexed lyrics are searchable here.

`get_song_lyrics` accepts only a returned song ref, never a model-authored song
object or filesystem path. The parent resolves the entity, and the worker seeks
an exact title/artist match in the current account's library, preferring the same
identity and album. It reads validated inventory or saved Nextcloud lyric text
in full from the cache. Fallback uses Music's embedded-tag reader, Nextcloud
lyrics API, configured audio-tools providers and lyrics cache. The
`online=false` option preserves local/cache access while skipping cloud/provider
requests. No audio is downloaded, no tags are changed, and provider configuration
is shared with Music and Audio Tools. `search_lyrics` refs participate in the same
96-ref registry and validated follow-up restoration as Space discovery results.
Both agent prompts direct topic searches to keyword candidates, then read their
lyrics to check the theme before making a recommendation.

`test_assistant_research.py` covers public-address and redirect validation, pinned
TLS connections, page/search parsing, challenge fallback, Unicode continuation,
library-first lyrics, stale signatures/account switches, the actual worker,
native tool/card rounds and offscreen source/provenance/card rendering.
`test_music_enrichment.py` also covers offline cache reuse without network calls.

### Attachments and Dolphin sharing

`attachments.py` prepares immutable in-memory snapshots in a separate process.
The embedded file dialog, DropArea and clipboard all use this importer. Clipboard
requests freeze the selection and preserve later typing; preparations queue and
survive dismissal. Pasted text above 64,000 characters is refused, not inserted. Send/retry/edit use frozen snapshots rather than rereading paths.
New chat/shell exit drops them; there is no disk attachment cache.

Inputs must be regular local files: six per message, 16 MiB each. Nonblocking
open/fstat rejects special files. QImageReader bounds source images to 40 MP /
128 MiB allocation, auto-orients, scales to 2048 pixels and re-encodes within
4 MiB. Text accepts UTF-8/BOM UTF-16. PDF uses bounded, timed `pdftotext` via stdin;
DOCX/ODT use bounded UTF-8 XML extraction without DTD/entities. Extraction refuses more
than 64,000 characters/document; context caps are one million text characters and
24 MiB encoded. Oversize input fails visibly. Generation revalidates snapshots
and vision support; it never reads paths or fetches attachment URLs.

The KDE Purpose scripted Export provider and `desktop-assistant-context` helper
belong to this module. Purpose discovers metadata per process; Dolphin may need
restarting. `--server` reads bounded length-prefixed CBOR with PySide6 and replies
using Purpose's JSON protocol. Direct invocation accepts local paths. Both routes
reject remote URLs/folders/special files and call the exact shell configuration's
`assistant.addFiles` IPC with an object containing `files` (a bare array would
expand into CLI arguments). Requests cap at six paths/96 KiB. `AssistantInbox`
exists while the drawer is closed; accepted preparation preserves the draft and
never connects to the model server. Completion notifications describe actual additions
and partial errors. See [Purpose's protocol](https://github.com/KDE/purpose/blob/v6.31.0/README.md#separate-process).

### Native desktop tools

`AssistantInbox.desktop` routes typed operations to `DesktopActions`. It uses
the shell's reminder and calendar services and the Launcher's desktop-entry
search. Results distinguish missing or ambiguous matches. Window actions
dispatch to a validated Hyprland address and wait for focus or monitor
readback. The drawer captures its source window before `DrawerHost` takes
input ownership. Pip captures it before its menu or composer opens, or when a
voice turn starts. A saved address must still match its process and app.

The lid query reads logind's exposed configuration, docking/power state and
sleep/lid inhibitors over the system bus. Agenda uses the Calendar service's
current snapshot and reports whether it is stale.

Both chat surfaces offer the backend's `microphone` tool. Its `status`,
`select`, and `open` requests go to the shell's `AssistantInbox` IPC. The
shared `AudioService` reads live PipeWire input nodes, default, mute and input
gain without starting the device inventory watcher or recording audio. A
selection uses a PipeWire object serial from a status response. The shell
resolves the serial against its current inputs and requests the same default
change as the Microphone drawer. The backend polls the actual default for
confirmation. A disconnected input or missing readback is reported as an
error. Opening settings uses the shell's normal drawer routing.

## Companion

The companion is its own Quickshell instance, started from `desktop/companion.qml`
by `~/.local/bin/desktop-companion` through its desktop entry, so it runs in its
own UWSM unit and never with the session. The entry sits in the desktop root
because Quickshell resolves imports only inside the config root: from a
`companion/shell.qml` root, `import "../ui"` registers no types. The script uses
the `companion` IPC target (`status`, `behavior`, `quit`, `say`, `ask`, `listen`,
`type`) to switch a running instance's behaviour or say goodbye; otherwise it
execs `qs --no-duplicate` with `COMPANION_BEHAVIOR` for the first behaviour.
Paths to helpers resolve next to `Companion.qml`, independent of the entry point.

`Companion.qml` owns preferences (`companion.json`, merged on write so hand-edited
keys survive), behaviour, the screen, conversation state, timers, cursor tracking
and the companion-specific actions. Its `LazyLoader` creates `CompanionWindow`
only while shown: a screen exists, its monitor's active workspace has no
fullscreen window and no `screencast` has lasted 1.5 s; hiding cancels requests.
Screenshots, including the companion's own `look_at_screen`, report a screencast
for milliseconds; hiding on those would cancel the very request that took them. Without
a pinned `output`, it moves to the focused monitor after four seconds there.
History (12 messages, with the Assistant's saved tool context) is memory-only and
is dropped 15 minutes after the last reply. The completed reply keeps its own
spoken sentences for **Repeat**. The `repeat` IPC call replays the most recent
spoken or paced-text output, including standalone speech.

### Window and input

The window is a 460×640 transparent Top-layer surface with the character at its
bottom centre. Home margins keep the character's centre 80 px inside the screen.
Cards and the bubble are placed inside the visible part of the window. The input
region is the character, plus the bubble while it offers **View reply** or a
pending approval, and the card column while a card shows. While the menu or
message box is open, the whole window takes input with `OnDemand` keyboard focus
and a `HyprlandFocusGrab`. Clicking elsewhere clears the grab and closes them.

Pending command and file-change approvals expand the speech bubble to show the
operation preview, command directory and deadline, with explicit deny and
approve buttons. Only the buttons decide command and file-change requests.

Wayland gives clients no pointer position outside their surfaces. While the
pointer is in use, the companion asks Hyprland's request socket for `j/cursorpos`:
10 Hz while it moves, 3 Hz when still, 60 Hz while dragging, and not at all after
1.5 s without input (`IdleMonitor`, ignoring inhibitors). It closes the socket
itself as soon as a reply arrives; otherwise Quickshell logs a `PeerClosedError`
warning for every poll. Dragging places the window from the compositor's cursor
and the press offset, because pointer deltas compound with configure latency as
the surface moves under the pointer.

Left clicks poke (the zone decides the reaction: face, head, side or belly),
a 0.35 s left press listens until release, and right-click opens the menu.
A left press interrupts playback or ends a hands-free conversation. A press at
rest uses the curious pose until the recorder reports its first samples and
Pip switches to the listening pose. Tapping `companion:talk` (Win+Space)
starts or ends a hands-free conversation. Holding it for 450 ms switches a new
recording to hold-to-talk.
Middle-click and `companion:type` (Win+Shift+Space) open the message box. A drop
of local files asks about them through the Assistant's attachment handling.

### Rendering

`Character.qml` draws a vector puppet from parameters and makes no decisions;
parts that are off are invisible and cost nothing. Parameter names follow Live2D's
standard set (angle X/Y/Z, eye open/smile/ball, brow, mouth open/form, cheek,
breath), plus eye styles, tongue, tears, sweat, mouth rounding, side squeeze,
steps, sprout perk and an outfit (hats, sunglasses, scarf, umbrella). A different
renderer could replace this file without changing behaviour code. `Puppet.qml`
eases parameters toward the expression and gaze, blinks, breathes, plays gestures
(waves, wiggles, hops, yawns, sneezes, winks), dances to the default sink's peak
level, walks, perks to the microphone level and mouths speech. `Emotes.qml` draws
floating symbols from the puppet's frame clock.

Each frame costs roughly 1.5 ms of CPU, mostly Qt Quick's fixed per-frame work:
a single animated rectangle costs over half of it. One `Timer` therefore sets the
frame rate instead of Qt animations, which would run at the display refresh rate:
about 30 fps while anything visibly moves, 6 fps for breathing, single wake-ups
for blinks and glances after 30 s without input (`calm`), and none after three
idle minutes (asleep) or while hidden. Convergence thresholds are about 0.15 px so
easing tails stop drawing. Measured in a headless KWin on the Radeon: about 5% of
one core while moving, 2% resting, 0.6% calm and nothing asleep. The separate
process adds about 200 MB resident memory (Qt and the QML engine).

Live2D import was rejected: Cubism Core is proprietary and downloaded by hand, it
would need a native QML plugin rebuilt with Qt and Quickshell updates, and the
sample model licences forbid competing runtimes. Inochi2D runtimes and Ayatsuri2D
(created 2026-09, one maintainer) leave rendering to the host and are not yet
dependable. A separate renderer would pay the same per-frame cost.

### Behaviours

`companion/behaviors.json` is read by both the app and the helper. Each behaviour
sets `voice`, `playful` (silent reactions to waking, music starting, monitor
changes and focus transitions), `followUp` (resume listening after a hands-free reply),
`speak` (`all`, or
`summary`: the first paragraph of each tool round), the tool groups offered and a
persona. Friend offers `desktop`, `research` and `library`; Playful, Assistant and Quiet
add `inspect` and `changes`. The helper refuses any call outside the offered set,
so a hallucinated or injected `run_command` never reaches an approval in Friend.
The main shell publishes DND, active external microphone use and the timer
list in `desktop-companion-state.json` under the runtime directory. Pip
observes this projection. Focus folds its leaves while idle.
Playback and spontaneous reactions pause during DND, other apps' microphone
use or screen sharing.

### Helper

`companion.py` runs once per request under `timeout 0 setpriv --pdeathsig TERM`,
like Space workers, so shell exit and cancellation reach its children. It reads
one request line; a router thread then reads `stop`, `hold`, approval and intent
replies from stdin. Starting Pip, and opening its menu, leave the model server
alone: the menu's `models` request reads Status without starting it and, while
it is stopped, lists the Assistant's cached catalogue. The boolean `prewarm`
preference in `companion.json` opts into a startup `warm` request. It starts the [llama.cpp router](../../ai/llama-cpp/ARCHITECTURE.md),
asks it to load the selected chat model and, when downloaded, `kokoro`
(`POST /models/load` answers at once), wakes the transcriber with half a second
of silence, then polls `/models` until each load is `loaded` or reports
`failed`, for at most 300 s. Failures become `notice` events. Loaded and loading
instances are left alone, and so is a sleeping one: its next request reloads it.
`say` and `read` use speech on demand. Pip captures up to 24,000 bytes of
Wayland primary selection text before the composer takes keyboard focus.
The composer holds the snapshot until it closes. The read action takes the
field contents, or the snapshot when the field is empty. Text-only playback
stays local to the companion helper.

A turn records raw 16 kHz audio from `pw-record`. The noise floor learns from
quiet frames, and hands-free recordings end after 0.8 s below the speech
threshold. Silence without speech ends the session after 8 s on the first turn
or 10 s on a follow-up. Held recordings end on `stop`. Controls sent while a
helper starts are buffered until its request is written. After each hands-free
reply, a 300 ms delay follows completed playback before capture resumes when
the behaviour allows it. Ending a conversation terminates the active helper and
cancels scheduled capture. Opening the composer also ends the session.
The composer starts hands-free capture using the desktop context it collected
before taking focus. The right-click menu offers **End conversation** during
active sessions.
Do Not Disturb, other microphone use, and screen sharing stop automatic
follow-ups. Speech goes to the [transcriber](#transcription) while a thread
starts the router for the answer. Typed turns can carry files or a screenshot of
the focused output. The composer's file chooser runs in a screen-sized overlay
and stages local URLs until Send. Selected and dropped files go through the same
Assistant attachment preparation in the helper.

Opening the Chat model submenu starts the router if needed and reads its
`GET /models` list, which never wakes a model, through a `models` request. Pip
offers the backend's `chat_models()` whose files are downloaded: curated presets
tagged `chat`, never other cached models or the speech preset. It never
downloads one. Tool use follows `supportsTools`, and screen questions require
the `vision` tag before the screen is captured. The saved companion preference
takes priority, followed by the Assistant's choice when downloaded, a downloaded
tool model, and then any downloaded chat model. Both the picker and inference use
this list; `chat()` checks download status again before sending. The `models`
event also reports `voice` (`kokoro` downloaded) and `transcriber` (the Whisper
checkpoint name, empty without one), which the `status` IPC returns as
capabilities.

Conversation runs the Assistant backend's `chat()` in-process. It accepts
`instructions`, `tools`, `delegate` and `approve`, so the companion supplies the
persona, its tool selection, its own desktop tools and approval replies without
changing the drawer's behaviour. Its minute clock goes in `system_tail`, the
end of the system message after the shared date line: anything that changes
earlier makes the router reprocess the whole prompt
([prompt reuse](../../ai/llama-cpp/ARCHITECTURE.md#prompt-reuse)). It also
replaces `backend.emit` to observe the stream. Discovery, credentials, budget fitting, tool context, research, limits
and approval semantics stay the Assistant's.

The shared backend handles native desktop operations. Media, behaviour and
goodbye are `intent` events the companion app carries out and answers.
`play_space_result` resolves a Space or lyric search ref (results from earlier turns
are restored from the saved tool context) and hands its card payload to the
shell's `spaces.open` IPC, which `ui/SpaceInbox.qml` passes to
`SpaceState.open()` on the focused output, as a card's Open or Play does. Like
cards, the inbox strips `command` and `actions` keys, so a client cannot supply
a provider command; the Space resolves its own. The companion's instructions
tell the model to play results directly, since it cannot show cards.
Weather (the weather drawer's backend), screen descriptions (a one-shot vision
request with `chat_template_kwargs.enable_thinking` off), notifications (the
shell's `notifications.recent` IPC), volume (`wpctl`), reading the selection and
memory run in the helper. Memory is a plain
Markdown list of at most 60 facts, included in the instructions.

Sentences are synthesized by the router's `kokoro` preset (`/v1/audio/speech`,
`response_format: pcm`) while earlier ones play through `pw-play`. The sample
rate comes from the reply's `Content-Type`
(`audio/pcm;rate=24000;encoding=signed-int;bits=16`); another format fails the
voice. Voices are Kokoro's names (`af_heart` by default, or `voice` and `speed`
from `companion.json`). The GGUF's phonemizer handles English only. A warm
sentence takes 0.30–0.35 s on the RX 6800S; the first one after a load waits
for it. A per-turn worker takes sentences
from the chat stream and renders them in order, so speech synthesis and paced
text can run alongside tool calls and model output. The reply completes after
its queued output. Missing or failing voice turns the rest into `line` events
paced for reading.
The mouth envelope is loudness per 1/30 s against the 99th percentile with a
1.5 power curve, narrowed
by zero-crossing rate; lip rounding spreads the sentence's o/u/w letters over the
audio, since spectral features did not separate vowels reliably. Unspoken detail
(structure, or more than 60 extra characters) is sent as `details` for the card,
rendered with the Assistant's safe Markdown segments.

The companion retains its latest completed exchange for handoff. The
`assistant.continueFromPip` IPC appends the question, answer, and supported native
and search results to the drawer's conversation and opens that
drawer on Pip's monitor when available. It preserves the draft and existing
messages and deduplicates by reply ID. A busy or full conversation can be
retried once the pending request finishes or space is available. The handoff
is capped at 32,768 UTF-16 code units for the IPC argument. Imported results
are completed records. The importer strips provider commands and actions.

Events: `listening`, `level`, `transcribing`, `heard`, `thinking`, `tool`
(Assistant activity, including `pending_approval`), `action`, `intent`, `speech`
or `line`, `reply`, `details`, `nothing` (`short`, `silent`, `selection`),
`error` (`offline`, `model`, `microphone`, `speech`, `screen`, `voice`, `other`),
`notice`, `warming`, `ready`, `done` and `cancelled`. The helper starts
`llama-server.service` on demand and never stops it.

### Transcription

llama.cpp does not serve Whisper, so this module runs a warm whisper.cpp
`whisper-server` on demand through three user units:

- `desktop-transcriber.socket` listens on `%t/desktop-transcriber.sock` (mode
  0600) and is enabled with the graphical session.
- A connection starts `desktop-transcriber.service`:
  `systemd-socket-proxyd --exit-idle-time=10min 127.0.0.1:9932`. It is ordered
  after the server and `BindsTo=` it, so it forwards nothing before the model has
  loaded and stops if the server dies; the next connection starts both again.
- `desktop-transcriber-server.service` (`StopWhenUnneeded=yes`) runs
  `companion/transcriber.py serve 9932`. It execs `whisper-server --host
  127.0.0.1 --port 9932` with Pip's Whisper model and at most eight threads.
  Flash attention and the first Vulkan device are whisper.cpp 1.9.5 defaults. Its
  `ExecStartPost=` (`transcriber.py wait 9932`) returns once the port accepts
  connections, and fails after 30 s or when the main process exits.

Ten minutes after the last connection the proxy exits and the server stops with
it. To start it by hand, start `desktop-transcriber.service`; `StopWhenUnneeded=`
stops the server unit whenever nothing needs it. The backend port is
loopback-only and unauthenticated. On the Zephyrus, a
[hardware drop-in](../../hardware/devices/zephyrus/ARCHITECTURE.md) pins it to the
RX 6800S, as for the router; otherwise ggml takes the 680M. The router's 1 GiB
memory margin covers the small model's weights next to a chat model; a large
checkpoint would not fit there.

`transcriber.model()` serves both the unit and the helper: Pip's `speechModel`,
else the dictation model from `speech.json`, then the first downloaded of small,
base, tiny, medium, large-v3-turbo and large-v3 in
`$XDG_DATA_HOME/voxtype/models`. The server keeps the model it started with
until it idles out. Without a model the helper fails with `speech` before
touching the socket. Otherwise it posts the WAV to `/inference` as multipart
(`response_format=json`, `language` from Pip's or dictation's setting, else
`auto`) with `http.client` over `AF_UNIX`. The 120 s timeout covers activation.
A missing socket, connection, HTTP or payload failure emits a `notice` and runs
`whisper-cli` on the same model. Activation that keeps failing should trip the
socket's trigger limit; Pip then falls back at once until the socket restarts
with the next session. Bracketed, parenthesized and starred noise annotations
such as `[BLANK_AUDIO]` are dropped. The helper resolves the socket
from `XDG_RUNTIME_DIR`, as systemd resolves `%t`, which also lets tests serve it.

Measured on the Zephyrus with `ggml-small.bin` and a 2.1 s English utterance:

| Path | Result |
| --- | --- |
| Server start until listening, wrapper included | 0.6–1.7 s |
| First request after start | 0.72 s with a cold Mesa shader cache, else 0.19 s |
| Warm request on the RX 6800S, `en` / `auto` | 0.18–0.20 s / 0.31–0.34 s |
| Warm request on the 680M, `en` / `auto` | 0.35 s / 0.57 s |
| `whisper-cli` per call: RX 6800S / 680M / CPU | 0.69 s / 0.87 s / 1.7 s |
| Warm server | 115–135 MB resident, 487 MB of weights in VRAM |

### Verification

`tests/test_companion.py` covers text cleaning, the envelope and rounding,
spoken summaries, memory, instructions, the speech format check and the
transcriber's model choice, launch arguments and readiness wait. A loopback fake
router serves presets with load progress, SSE chat, PCM speech at a non-default
rate, `/props` and `/metrics`; a fake `whisper-server` listens on the runtime
socket. With stub `systemctl`, `llama-server`, `whisper-cli`, recorder and
player, it runs a hands-free turn transcribed by the server with a desktop
intent, the `whisper-cli` fallback without a socket and on a server error, a
refused file write, a refused unoffered tool, memory writes, cancellation while
recording, held and silent recordings, model listing, warm loads (chat model,
`kokoro` and the transcriber; skipped and failed loads), the voiceless fallback
and an offline start of `llama-server.service`. The app test drives gaze,
speech, interruption, hold-to-talk, intents, the approval card, behaviour
persistence, dragging and screencast hiding with a stub helper. Native checks
remain manual: audible playback, microphone capture, global shortcut release
events, drag and drop onto the layer surface, frame cost on Hyprland, and the
transcriber units' activation, idle stop and GPU selection after apply
(`systemctl --user status desktop-transcriber.service`).

### Desktop guidance and input

Design credit goes to Saad Kamal’s [OpenSky at
`20b21ac1b82d2a05b92a70ff3d1d26b76f81ac3a`](https://github.com/saadkamal/opensky/tree/20b21ac1b82d2a05b92a70ff3d1d26b76f81ac3a).
For later ports, compare changes in `app/pointing.js`, `app/pointer.js`,
`app/linux.js` and `test/keyboard-approval.test.js` against that revision.
Pip implements these ideas independently in Python and QML, so upstream
commits need manual adaptation.

`point_at` uses the local vision request from `look_at_screen`. The helper
validates both coordinates on a 0–1000 scale and passes the captured output
name to the shell. A temporary input-transparent panel maps the point to
logical screen dimensions. Coordinates never trigger pointer input.

The changes group enables literal English commands in `input_command`
after transcription or text entry for turns without attachments or screen
context. They bypass chat generation. The model can request only single-line
text and page keys through `send_input`. Other keys and clicks require a direct
command. Keys use fixed `wtype` arguments and text travels over stdin.

Only direct auto-listening requests offer a second recording for the random
confirmation phrase shown in the card. This checks intent without verifying
the speaker. A button decision takes precedence. The confirmation transcript
never becomes another turn. Held, composed and model-initiated requests use
the existing approval channel. Both paths recheck the Hyprland window address,
class and title. Focus may still change during delivery.

For direct label requests, `targeting.py` captures the focused window’s visible
rectangle on the focused output at logical scale with `grim`. English Tesseract
runs once per request. One matching phrase on a single OCR line with all
word confidences at least 55 produces a marker. Clicks compare a 24 × 16 pixel
patch inside the ring after approval, move with `hl.dsp.cursor.move`, check
cursor position and focus, then run `wlrctl pointer click left`. Popups,
occlusion and hover effects can change what receives the click. Dispatch
success does not establish the application outcome.

Run `python3 -B tests/test_companion.py` for mocked controls and the offscreen
app. For live verification use a disposable Hyprland session with a pointer
device and two fields. Focus the first, name the second by its placeholder,
then dictate a line and check the actual contents of both fields.

## Capture

Screenshots use `desktop-screenshot`; see [Hyprland capture integration](../hyprland/ARCHITECTURE.md#desktop-integration).
`CaptureService` freezes options and dismisses surfaces before the countdown ends.
`screenshot-editor` / `screenshot-save` are user-owned preferences shared with
shortcuts. Slurp processes must have stdin closed: it reads non-terminal stdin
for suggested boxes and otherwise waits indefinitely on Qt's unused pipe.

Socket-activated `desktop-capture.service` owns recording and speech independently
of shell reloads. Its private runtime socket uses newline JSON; command replies
carry `reply`, state changes do not. Clients count only replies, allow Stop ahead
of pending replies and retain the connection while busy. Slow-client updates
coalesce without partial lines. Upgrade this protocol service-first. The service
exits after 30 seconds without clients/jobs, except while owning the clipboard.

`capture/recorder.py` owns GPU Screen Recorder; `KillMode=mixed` permits MP4
finalization before teardown. No first frame within 20 seconds stops capture;
failure to exit within 15 seconds of SIGINT kills it, retains the file and reports
the log tail. Preferences are in `recording.json`; output is XDG Videos/Recordings.

`capture/speech.py` freezes each job's model/language/output/paste target and
publishes the `speech` snapshot through `speech-*` commands. Whisper CLI performs
local inference; Voxtype acquires selected weights into `$XDG_DATA_HOME/voxtype/models`
without its daemon. `speech.json` stores preferences. Languages come from the
installed libwhisper C API, limited by the selected checkpoint's vocabulary.
Setup downloads then stops at ready, without opening a microphone. Downloads use
one replaceable progress notification; final notices contain no transcript text.

Microphone input is 16 kHz mono WAV, limited to two minutes for dictation or
30 minutes for saved audio. Muted/unavailable inputs wait for explicit approval.
Approval expires after ten seconds and cannot follow a default-device change.
The job snapshots source/Pulse/PipeWire/device identity, records that exact source
and restores only a mute it changed, before inference and on failure/cancellation.
A replacement device never inherits that restoration; restoration failure remains
an actionable warning. `pw-record` may finalize on SIGINT with exit 1: accept it
only without diagnostics and after WAV/sample-length validation.

File requests use `speech-file` with an absolute path, `output` (`clipboard` or
`srt`), `jobId` and optional frozen model/language overrides. FFmpeg decodes at most
six hours plus one second and rejects overlong media. Decode/inference deadlines
are 24 hours/file phase, fifteen minutes/microphone inference and thirty minutes/
download. Cancellation kills owned process groups and removes private job files.
SRT stages private adjacent output, checks source identity and publishes without
replacement; existing/concurrent sidecars are refused. Stale job cancellation is
ignored. Rejections use per-reply `requestError`/`requestJobId`, preserving an active
job's result. `FileSpeech.qml` adapts this for Movies/Series; the
[native transcription client](../../media/tools/transcription/ARCHITECTURE.md)
serves Audio/Video tools.

Successful text delivery owns a `wl-copy --foreground` provider; service idle exit
must not kill it. Failure/empty results preserve the prior clipboard. Text never
enters socket snapshots, notifications or journal. Auto-paste requires the original
Hyprland window, no shell input surface and an acknowledged focus context; it
uses native `send_shortcut`, never activation or Return. Imported text only copies.
Session shutdown saves audio-only capture and discards unfinished transcription.

`WebcamService` uses V4L2 and revalidates device/control identity before writing.
A device change discards queued controls and ignores the outgoing readback.
The replacement refreshes as soon as the old helper stops.
Preview stops on dismissal/device loss. Qt 6.12's FFmpeg camera enumeration opens
X11 on the GUI thread and can block startup. The service sets both
`QT_FFMPEG_DECODING_HW_DEVICE_TYPES` and `QT_FFMPEG_ENCODING_HW_DEVICE_TYPES` empty;
webcam video decodes in software. `FfmpegX11ProbeTests` detects when upstream no
longer needs this workaround; then remove the variables, test and this note.

After an update to the Qt Multimedia FFmpeg backend, run from the repository root:

```sh
python3 -B -m unittest discover -s tests -p 'test_capture_drawer.py' -k FfmpegX11ProbeTests -v
```

For suspected first-open delays, use the [desktop benchmark](../../../tests/ARCHITECTURE.md#desktop-performance)
with `--drawer capture`.

## System

`system/backend.py` reads only the requested section, unprivileged, in C locale,
with bounded commands. Failed reads remain errors. Interactive actions use the
user's locale in independent UWSM terminals. Update delegates to
[Topgrade](../../system/package/topgrade/ARCHITECTURE.md); signing repair preserves
custom keyring data. Root commands require explicit confirmation.

Package health distinguishes missing files from unreadable root-only paths;
`pacman -Qkq` reports both, so paths need a second check. Opt-in privileged checks
resolve unreadable entries. Reinstall offers only affected repository packages
through a full `pacman -Syu`, avoiding partial upgrades. Missing running-kernel
modules indicate that an installed kernel needs rebooting.

## Networking

Native Quickshell Networking supplies radio, connectivity, saved networks and
Ethernet. Scanning belongs to the open drawer. `NetworkService` adds VPN/WARP,
IP details and user-scoped Wi-Fi joins via `network/backend.py`, polling only while
observed. Mutations outrank reads and finish after dismissal; request children
run in independent sessions so shell SIGKILL cannot abandon a started change.
Passwords travel through stdin/D-Bus. Failed joins delete only their newly created
profile. WARP registration/start/cleanup belongs to the
[Cloudflare lifecycle](../../internet/cloudflare/ARCHITECTURE.md).
WireGuard import launches Zenity/editor in an application unit and passes only the
filename; cancellation creates nothing, saving does not activate a tunnel.

Public IP lookup is lazy, caches ten minutes and invalidates on route changes.
Speed tests cancel on dismissal. Ports controls do not poll: opening/context
changes read runtime firewalld state, mutations return full state and concurrent
refresh requests coalesce. See [firewall ownership](../../system/security/firewall/ARCHITECTURE.md).

`network/discovery.py` scans only the selected connected private IPv4 network,
limited to its local /24, using unprivileged Nmap host discovery without ports or
reverse DNS. It is demand-driven; dismissal/context changes cancel it, and a
parent-death signal handles shell SIGKILL. Results survive dismissal until refreshed
or context changes. Late results cannot reopen a collapsed/dismissed section.

## Bluetooth

Native BlueZ controls manage power/connect/disconnect/forget. Only explicit
Connect/pair trusts devices. `BluetoothService` owns its discovery, ending it on
pairing, dismissal or after 30 seconds; it cannot stop another client's search.
A stop requested before BlueZ reports a pending start is deferred until reported.
Native failures provide no reason text, so operations watch for settled state.

Only pairing uses `bluetooth/backend.py`: a private Agent1 connection verifies
sender/device and validates PIN/passkeys. Pairing cancels on timeout, dismissal
or stdin closure. Once Pair succeeds, trust/connect finish despite late cancel.
A forked session child lets a paired device finish after shell SIGKILL while
unfinished pairing cancels on pipe closure. The Blueman agent is masked; no
default agent authorizes incoming services from untrusted devices.

## Playback

`AudioService` uses native PipeWire nodes/link groups. Detailed trackers run only
while observed. Levels use the loudest channel, not `PwNodeAudio.volume`'s average;
changes preserve balance. Sink-monitor captures are not microphone use. MPRIS
controls attach only to uniquely matching streams/application identities. The
Playback section reads artwork only from MPRIS `mpris:artUrl`; transport buttons
follow the player's `CanGoPrevious` and `CanGoNext` capabilities. Music exports
its QML-owned queue through an MPRIS Player interface because it runs one mpv
process per track.

`audio/backend.py watch` debounces Pulse card/sink/source events and publishes
changed inventory. Watchers stop on dismissal and restart if observation resumes
during exit. One-shot mutations run in forked session children to finish after
shell SIGKILL. Cards match nodes by `device.name`, not incompatible Pulse indices
and PipeWire IDs.

`audio.ini` stores per-device `boostDevices`. Disabling boost caps the device and
streams; routing to an unboosted device caps the stream while preserving mute.
Changing defaults does not move existing streams. Hardware input disablement
mutes before profile changes; newly exposed captures mute before playback-route
restoration. Recheck mute while WirePlumber asynchronously restores route state.

## Audio configuration

Hardware modules publish JSON drop-ins in `$XDG_CONFIG_HOME/devices/audio/` with
`rules` and optional native-ID-to-label `profiles`. Rules require `label` plus
exact `match` or substring `contains` properties (combined with AND). Endpoint
properties include node/port name/description. Optional fields: `deviceLabel`,
`maxVolume` (1–150; default 150), `priority` (default 0). Descending priority then
file/rule order determines the first match; `{port}` expands the connection name.
Malformed drop-ins/conflicting profile labels warn without disabling valid files.
`AudioTestService` owns bounded channel/microphone probes; release stops recording
before playback and cancel discards it. Probe streams never enter the app mixer.

## Displays

`DisplayService` serializes display/brightness helpers, debounces compositor
events and reads brightness only while observed. Snapshot tokens and hardware
identities reject stale edits. Validate the whole layout, including overlap and
an independent enabled output; verify replacements before disabling old screens
and attempt rollback on failure. `display-tools` uses the same helper asynchronously,
subscribes to events and accepts only coordinate edits against the complete token.

`~/.config/hypr/display-profiles.json` version 1 stores exact connected-hardware
sets, including disabled outputs. Hardware keys use serial/make/model, then unique
descriptions, otherwise connectors. Mirrors reference hardware keys. Only explicit
edits save preferences: hotplug/wake/Powersave must not learn transient layouts.
`displays.lua` is the generated active set, loaded after host defaults; selectors
use descriptions only when uniquely matched by Hyprland. Atomic writers share a
session flock, including reads; persistence failure restores source/cache/layout.
Replacing Lua triggers a complete config reload, so Powersave reapplies its cap.

Unknown sets start side by side without being saved. Wake retries dark outputs.
Emergency undock recovery enables one output, preferring the panel; invalid saved
modes retain their source and report errors. Hyprland applies live rule changes on
the next rendered frame, so after a start whose layout disabled every connected
output, recovery replaces `displays.lua` with host defaults to force a reload. Powersave caps only enabled internal
panels to an available mode at/below 60 Hz in live rules, retaining the uncapped
preference. Explicit refresh changes override it until the next mode change.
Brightness is independent. Identify/test windows are bounded session-owned work.

### Night light and Keep awake

`ComfortService` enables/disables packaged `hyprsunset.service` with `--now`.
The first request starts the helper. Its startup snapshot answers a leading
status request. It exits after 30 seconds without observers, work or leases.
Keep awake uses flock and atomic JSON for shell-owned display leases. Hardware
identity checks exclude disconnected or replaced displays. Independent sleep and
locking pauses live in an atomically replaced JSON file under the Hyprland
instance runtime directory. The helper and idle checks read the same state
across shell reloads. A new compositor instance starts with neither pause.
`desktop-idle` respects application inhibitors, blanks only unprotected outputs
and defers automatic locking/suspend. Exit 1 plus `defer` means a valid deferral;
other failures, including unreadable live leases or a missing session identity,
allow locking but block suspend and blanking. Manual/before-sleep locks are
unconditional. Without a live display lease, blanking is one global DPMS dispatch.

## Keyboard

`InputLanguage` invokes the controller declared by `input-method` in
`$XDG_CONFIG_HOME/quickshell/input-language.json`; that module owns persistence.
Requests serialize and retain the last confirmed state on failure. Native events
update the bar; Vietnamese additionally polls because Fcitx mode changes emit none.
Hardware modules install providers in `$XDG_CONFIG_HOME/devices/keyboard/backends/`.
`BacklightService` validates identity and serializes writes, discarding snapshots
older than queued slider changes. Logitech owns its mode transitions/rollback.
Shortcut reference reads native compositor binds while visible; portal-assigned
Quickshell shortcuts are separate. Lua dispatcher arguments can be opaque handles,
so undescribed actions display their dispatcher name rather than the handle.

## Disks and system cleanup

`DisksService` uses UDisks2 with fresh device/media identity tokens. Secrets use
stdin/D-Bus. It never powers off/ejects drives or unmounts system mounts. Unmount
also locks LUKS unless crypttab owns it; a failed lock reports the partial result.
Health checks preserve sleeping ATA drives. Reads run while observed; queued actions
survive dismissal. UDisks operations may finish after helper death/timeout, so lost
replies say to refresh and never trigger automatic retries. Failed helper startup
must settle on `running=false`, since no `exited` signal is guaranteed.

`CleanupService` accepts category IDs, never request-supplied paths/commands.
Availability and deletion use the same no-follow walk. Targets are re-resolved
under owner locks; categories run in catalogue order and fail independently.
There is no rollback/cancel. Shell death can leave partial caches and lose that
run's notification; launched native tools finish independently.

Path cleanup rejects HOME, XDG roots and ancestors. AUR cleanup deletes only
built archives directly in Paru clone directories, preserving sources and makepkg
trees. Development caches come from Git's ignored/untracked directories restricted
to cache names, never tracked data or payloads. Backup cleanup keeps thirty days
and the newest batch; `dotfiles-backup-cleanup` derives the caller from PKEXEC_UID,
accepts no path/UID and holds apply's lock. Only UUID backup batches are eligible.
Private backups use their own operation lock and the same retention window.

Deletion tests use temporary HOME/XDG trees, including tests for root and
path refusal.

## Battery and performance

Native UPower/PowerProfiles own battery and mode state. Detailed telemetry runs
only in Performance and must not wake sleeping GPUs. See the
[power drawer](symlinks/home/.config/quickshell/desktop/drawers/power/ARCHITECTURE.md)
and [hardware policy](../../hardware/power/ARCHITECTURE.md).

## Time and weather

`weather.json` is user-owned, with `locations` and optional `islandLocation`:

```json
{"islandLocation":"saigon","locations":[{"id":"saigon","name":"Ho Chi Minh City","detail":"Vietnam","latitude":10.82,"longitude":106.63,"timezone":"Asia/Ho_Chi_Minh"}]}
```

IDs are unique; coordinates are finite/in range and timezone names are validated.
`detail` is optional. Browsing does not change system time; Pin uses the timezone
polkit rule and saves the current place only after confirmed timezone change.
Failures attempt rollback and preserve private configuration.

Forecasts cache per place for thirty minutes. The bar refreshes on expiry/config
change/current-place drawer fetch and retries failed refreshes after five minutes.
Minute wall-clock checks catch up after suspend without restarting active reads.
The drawer fetches only selected stale places. Failed reads retain data/timestamps;
expired data becomes visible with age after the refresh fails.

`ReminderService` saves validated state atomically in
`$XDG_RUNTIME_DIR/desktop-shell/reminders.json`. Startup restores it without opening
a drawer; shell reload/crash retains it and logout clears it. Overdue alarms fire
once; overdue focus cycles send one prompt then advance. Countdown timers
share the same persistence and list. Chat and Pip start one focus/break pair by
default, while the existing clock controls start a repeating cycle. Explicit
`repeat: true` can make a chat-started cycle repeat. Alarms and countdowns are critical,
focus/break prompts normal. Local dates/times are re-resolved on timezone/offset
changes, including DST, rather than treating a saved UTC deadline as permanent.
The one-second tick updates countdown labels and checks deadlines and timezone
offsets. Only due or rescheduled entries require rebuilding and saving the list.
Timers cannot wake a sleeping machine.

## Events, tasks and notification history

Calendar parsing/recurrence use icalendar, recurring-ical-events and dateutil.
ETags and scoped DAV transport protect writes; cached views work offline.
See [calendar architecture](symlinks/home/.config/quickshell/desktop/drawers/events/ARCHITECTURE.md)
and [shared account ownership](symlinks/home/.config/quickshell/desktop/integrations/ARCHITECTURE.md).
`NotificationCenter` loads private bounded history before accepting notifications,
batches atomic writes and strips live images/actions from saved state. See
[notification lifecycle](symlinks/home/.config/quickshell/desktop/drawers/notifications/ARCHITECTURE.md).

## Account editor

`account-tools` is a separate PySide6 app. `account_core.py` targets only the caller's
UID through NSS/AccountsService; groups use `getgrouplist`, not stale process groups.
Only name/email/location/photo are writable, through native methods and interactive
PolicyKit. QProcess keeps requests off the UI thread. Writes serialize and report
partial success per field; failed edits remain drafts. NSS inspection still works
without AccountsService.

Photos normalize to bounded 512×512 PNGs. Drafts stay alive until close; SetIconFile
copies them as the caller before replying (at most 1 MiB). The packaged daemon's
`PrivateTmp=false` makes `/tmp` drafts visible. Saving prevents close until the
request settles; refresh/close guard unsaved edits. `spaces/profile.py` uses public
account fields and standard photo fallbacks, with mtime URL suffixes for refresh.
