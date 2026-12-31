# Shared provider accounts

Runtime files live outside the checkout in
`$XDG_CONFIG_HOME/quickshell/desktop/integrations/`. `private.py` locates that
directory and reads credential files: only regular files of at most 64 KiB, opened
non-blocking (a FIFO cannot stall a worker) and checked through the opened
descriptor. Credentials require owner-only access by the current user, for
example mode 0600.
Callers choose whether a symlink is accepted; when it is, the link target is
checked. Movies and TV Series read their per-Space `media.json` through the same
reader (see [Movies](../spaces/movies/ARCHITECTURE.md#private-configuration-and-provisioning)).
Do not put real credentials in public module assets.

## Space providers

Most Spaces read `desktop/spaces/<space>/providers.json`. Movies and Series
share [`desktop/spaces/video/providers.json`](../spaces/movies/ARCHITECTURE.md#private-configuration-and-provisioning).
An absent file enables
the Space's built-ins. A broken registry link is a configuration error. Duplicate
JSON fields are rejected in registries, manifests and shared credentials.
An explicit list replaces the defaults, including when empty. Order is preference order. The space decides when to combine results,
select a source or retry. Stable IDs identify providers independently of labels.

For example, a Music registry can contain

```json
{
    "providers": [
        {"id": "apple-music", "env": {"CATALOG_TOKEN": "private-token-or-endpoint"}},
        {"id": "youtube", "settings": {
            "catalogueFilters": ["Songs", "Albums", "Artists", "Playlists"]
        }}
    ]
}
```

`desktop/providers/credentials.json` is a flat object of string values.
Only explicit references are resolved. Both JSON files must be owner-only
(mode 0600). The bounded reader checks the opened file, including through
a symlink. Credential changes take effect on worker restart at the latest.
Never put secrets in settings, command arguments, labels or public manifests.

`integrations/providers.py` validates each entry and returns an ordered map by ID.
Native implementations declare their capabilities in Python with `native()`.
A space can also register named adapter types for multiple instances such as
playback URL templates. Python package code requires explicit trust in both registry and manifest.
Space workers keep native credentials in memory without changing the process
environment. Only safe presentation data crosses the worker boundary.

A command package lives at `<space>/providers/<id>/`. For example, a matching
`manifest.json` for the Music entry above would contain

```json
{
    "api_version": 1,
    "id": "youtube",
    "name": "YouTube Music",
    "capabilities": ["catalogue", "playback", "download.track"],
    "command": ["python3", "{plugin_dir}/provider.py"]
}
```

The ID must match the directory. Capability restrictions can only remove
advertised capabilities. The registry reads only listed packages and never
executes them during discovery. Plugins are trusted code. Each provider package
has its own owner and the shared parent directory is real. Public modules
install files from the public checkout. Private modules link package directories
and registry files independently.

A trusted package may declare `"runtime": "python"` in both the registry
entry and its manifest, omitting `command`. The worker loads its private
`provider.py` on first use and caches its `handle(request, *, settings, env, timeout)`
callable. It returns a result dictionary or raises an exception. Native code
must enforce its own I/O deadline, support concurrent calls and avoid process
environment changes. Use a command for process isolation and enforced timeouts.

`integrations/command.py` runs literal argv with a child-specific environment,
one JSON object on stdin (including nonempty `settings`), and a single JSON
object on stdout with boolean `success` and a space-specific result or `error`.
The runner enforces timeouts, terminates owned process groups and redacts
configured environment values and URLs in diagnostics. Each space validates its
own request and response fields. Test registry behavior with
`PYTHONPATH=tests python3 -B -m unittest test_space_providers`.

## Nextcloud

`nextcloud.py` owns the Nextcloud account, its app password and the authenticated
DAV transport. Consumers import it from the desktop root; feature configuration
never holds account URLs or passwords. Files:

- `nextcloud.json`: `{"url": …, "username": …}`. `url` is the HTTPS instance root,
  including any installation subdirectory. Other keys are ignored.
- `nextcloud-app-password`: one line holding a Nextcloud app password.
- `nextcloud-music-api-key`: one line holding the API key generated in Nextcloud
  Music settings for Subsonic access. Music uses this key rather than the DAV app
  password, with the same account URL and username.

Create both with private permissions, for example:

```sh
install -Dm600 /dev/stdin ~/.config/quickshell/desktop/integrations/nextcloud.json <<'EOF'
{"url": "https://cloud.example.com/", "username": "alice"}
EOF
install -Dm600 /dev/stdin ~/.config/quickshell/desktop/integrations/nextcloud-app-password
```

The second command reads the app password from standard input; end it with
Ctrl+D. Both secrets must be owner-only regular files, not symlinks, holding one
nonempty line.

`DAVClient` accepts an explicit consumer scope: a collection path ending in `/`,
because `allowed()` is a prefix test. Authenticated requests, redirects and
`Destination` headers (COPY/MOVE) must remain within that path on the configured
HTTPS origin, without traversal, URL credentials, queries or fragments. CalDAV
scopes to the current user's calendar home. Responses are bounded to 16 MiB.
Error messages exclude response bodies and secrets; HTTP 412 raises
`PreconditionFailed`, so callers can tell a refused `If-Match`/`If-None-Match`
guard from other failures. DAV requests default to an 18-second network timeout;
streaming Music PUTs use a 300-second timeout. Credentials stay in Python,
never in QML, process arguments, snapshots or logs.

The calendar backend reads its collection selections from `calendar.json`
separately; feature configuration cannot override account identity or the password.

`subsonic.py` owns the shared Music transport. Radio's station adapter and
Music's library/stream clients use `load_account()` and `music_api_key()` from
this integration. No per-Space credential copy is used.
The client scopes requests to `index.php/apps/music/subsonic/rest/` beneath the
HTTPS instance root, sends credentials only in POST form bodies, rejects redirects
and redacts provider errors. Refused redirects and oversized replies keep their own
messages; malformed HTTP is reported as an unreadable response. See
[Radio sync](../spaces/radio/ARCHITECTURE.md) and
[Music library/streaming](../spaces/music/ARCHITECTURE.md).

References: [Nextcloud app passwords](https://docs.nextcloud.com/server/latest/user_manual/en/session_management.html)
and [CalDAV](https://docs.nextcloud.com/server/latest/user_manual/en/groupware/sync_kde.html).

## qBittorrent

Movies, TV Series, Games and Books read one connection configuration from
`torrents.json`. There are no per-Space copies or compatibility fallbacks. Each
Space still owns its torrent worker, jobs, import records, tags and library database.

The shared backend remains in `spaces/movies/torrent_backend.py`. Its
`QUICKSHELL_MEDIA_SPACE` environment selects data and job identity, never account
configuration. The JSON keys are `url`, optional `username`/`password`, and
optional `api_key`; see [the secret-free example](torrents.example.json).
`torrents.json` may be a symlink. A file holding a `password` or `api_key` must
be owner-only; a credential-free connection file has no mode requirement. Keys
remain in Python and are not exposed to QML.

Requests never follow redirects: urllib would copy the `Authorization` header to
any redirect target. Set `url` to the final Web UI origin. A non-HTTP listener on
that origin reports the Web UI as unreachable.

Submitting a search starts the local client if the Web UI is unreachable and
the client is stopped. The search waits for the Web UI and then submits the
original query. Opening Find and polling download jobs only check connectivity.

The managed loopback client needs only `{"url":"http://127.0.0.1:8080"}`.
The qBittorrent module enables localhost authentication bypass. Leave credentials
empty for that connection: a nonempty `api_key` selects Bearer authentication,
so a stale key fails even with localhost bypass. Remote clients need credentials
valid for that server and matching local download mounts.

## Gemini

`gemini-api-key` belongs to [Streaming](../spaces/streaming/ARCHITECTURE.md). It
uses the same reader, may be a symlink, and must hold one owner-only line.

### External link transfer

From the repository root, run `python scripts/space-links.py import video FILE`
or `python scripts/space-links.py export games FILE`. Categories are `video`,
`books` and `games`. Import reads Lurkle providers v1 or backups v2 into an
existing owner-only registry, appending missing external links by Space and URL.
Export creates a new private file. Keep it outside public repositories because
URLs may contain private parameters. Commands and environment bindings are
excluded. Close and reopen affected Spaces after import.

## Library interchange

`scripts/space-library.py` accepts Lurkle backup v2 and provider list v1 JSON
up to 1 MB. It writes a private, exclusive v2 file with favorites, links and
games. The command uses local Space stores. Preview may initialize empty
databases. Applying a transfer adds records incrementally and is repeatable.

Supported records include Movies and Series titles (IMDb, TMDB, TVmaze and MAL),
one HTTPS link per title, Open Library works, manga, archive shelves, Apple
audiobooks with storefront links, web games, podcasts, HTTPS episodes, Archive
concerts, radio and TV streams, and [ambient mixes](../spaces/radio/ARCHITECTURE.md#ambient-playback).
Station matches include stream URL overlap. Web games match by URL. Named mixes
match by name or by levels and recording IDs. Existing entries retain local metadata and progress.

Provider settings, playback history, private request headers, ROMs, local media,
streaming service tracks and cached audio files stay outside this
transfer. TV streams needing headers are omitted. Export uses catalogue
identifiers and saved URLs without fetching media.
