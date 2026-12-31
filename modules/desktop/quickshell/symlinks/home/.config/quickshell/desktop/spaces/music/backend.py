"""Music library metadata, YouTube Music catalogue and player IPC."""

import base64
import http.client
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from concurrent.futures import Future
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path

sys.path.append('/usr/local/lib/audio-tools')
import audio_lyrics

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from spaces.movies.provider_http import open_provider
from integrations.subsonic import MusicError as CloudError
from spaces.books.jobs import Jobs, check_cancelled, progress
from spaces.movies.local import fit, place, safe_name, xdg_dir
from spaces.music.cache import JsonCache
from spaces.music.cloud_stream import StreamBroker
from spaces.music.mpris import MprisService
from spaces.music.records import (
    MusicError,
    clean_artist_biography,
    normalize_apple,
    normalized,
    safe_catalog_id,
)
from spaces.music.storage import CONFIG, DATA, atomic_write, read_json
from spaces.music.storage import MusicIpc as MpvIpc
from integrations.command import CommandRunner, safe_url
from integrations.providers import invoke, ProviderError, native, registry
from ui.browser import browser_argv

APPLE_API = 'https://api.music.apple.com/v1/catalog'
USER_AGENT = (
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
)
MAX_RESPONSE_BYTES = 12 * 1024 * 1024
SEARCH_PAGE_SIZE = 25
_apple_token = ''
_apple_token_expires = 0.0
_apple_token_lock = threading.Lock()
_music_config = None
_artist_artwork_cache = {}
_artist_biography_cache = {}
_artist_biography_lock = threading.Lock()
JOBS = Jobs(errors=(MusicError, ValueError))
STREAMS = StreamBroker()
COMMANDS = CommandRunner(label='Music')


def music_config():
    global _music_config
    if _music_config is not None:
        return _music_config
    try:
        entries = registry(
            CONFIG,
            {'apple-music': native('Apple Music', 'metadata')},
            packages=('catalogue', 'playback', 'download.track'),
        )
    except ProviderError as error:
        raise MusicError(str(error)) from None
    provider = entries.get('youtube')
    if provider and 'catalogue' in provider['capabilities']:
        filters = provider['settings'].get('catalogueFilters', [])
        if (
            not isinstance(filters, list)
            or len(filters) > 12
            or not all(
                isinstance(label, str)
                and label.strip()
                and label.isprintable()
                and len(label) <= 32
                for label in filters
            )
            or len(set(filters)) != len(filters)
        ):
            raise MusicError('Invalid catalogue filters.')
        if filters:
            provider['filters'] = filters
        catalogues = {'youtube': provider}
    else:
        catalogues = {}
    apple = entries.get('apple-music')
    _music_config = dict(
        catalogues=catalogues,
        catalog_token=apple['env'].get('CATALOG_TOKEN', '').strip() if apple else None,
        storefront='us',
    )
    return _music_config


def youtube(capability, provider_id='youtube'):
    provider = music_config()['catalogues'].get('youtube')
    if (
        provider_id != 'youtube'
        or not provider
        or capability not in provider['capabilities']
    ):
        raise MusicError('YouTube Music is unavailable. Check providers.json.')
    return provider


def song_id(item):
    if (
        isinstance(item, dict)
        and item.get('kind') == 'song'
        and item.get('source') == 'catalogue:youtube'
    ):
        match = re.fullmatch(r'song:([A-Za-z0-9_-]{11})', str(item.get('id')))
        if match:
            return match.group(1)
    raise MusicError('Choose a YouTube Music song.')


def clean_headers(values):
    headers = {}
    for name, value in values.items() if isinstance(values, dict) else ():
        name = str(name).strip()
        value = str(value).strip()
        if name and value and not any(char in name + value for char in '\r\n\0'):
            headers[name] = value
    return headers


def request_body(url, headers=None, timeout=24):
    request_headers = {'Accept': 'application/json', 'User-Agent': USER_AGENT}
    request_headers.update(clean_headers(headers))
    request = urllib.request.Request(url, headers=request_headers)
    try:
        with open_provider(request, timeout=timeout, error_type=MusicError) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise MusicError(
                    'A configured music endpoint returned an oversized response.'
                )
            return body
    except urllib.error.HTTPError as error:
        error.close()
        failure = MusicError(
            'A configured music endpoint is temporarily unavailable.'
            if error.code in (502, 503, 504)
            else 'A configured music endpoint returned HTTP ' + str(error.code) + '.'
        )
        failure.status = error.code
        raise failure from error
    except urllib.error.URLError as error:
        raise MusicError('Could not connect to a configured music endpoint.') from error
    except TimeoutError as error:
        raise MusicError('A configured music endpoint timed out.') from error
    except (OSError, http.client.HTTPException) as error:
        raise MusicError(
            'A configured music endpoint dropped the connection.'
        ) from error


def request_json(url, headers=None, timeout=24):
    try:
        return json.loads(request_body(url, headers, timeout).decode('utf-8'))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise MusicError(
            'A configured music endpoint returned unreadable JSON.'
        ) from error


class AppleArtistPageParser(HTMLParser):
    """Read Apple's serialized artist page payload without parsing the full DOM."""

    def __init__(self):
        super().__init__()
        self.capturing = False
        self.payload = []

    def handle_starttag(self, tag, attrs):
        if (
            tag.lower() == 'script'
            and dict(attrs).get('id') == 'serialized-server-data'
        ):
            self.capturing = True

    def handle_endtag(self, tag):
        if tag.lower() == 'script' and self.capturing:
            self.capturing = False

    def handle_data(self, data):
        if self.capturing:
            self.payload.append(data)


def apple_artist_page_biography(artist_id, artist_url):
    """Fetch the artist's public Apple Music page bio when catalog data omits it."""
    try:
        parsed = urllib.parse.urlsplit(str(artist_url or ''))
    except ValueError:
        return ''
    path_parts = [part for part in parsed.path.split('/') if part]
    if (
        parsed.scheme != 'https'
        or parsed.hostname != 'music.apple.com'
        or 'artist' not in path_parts
        or str(artist_id) not in path_parts
    ):
        return ''

    cache_key = str(artist_id)
    with _artist_biography_lock:
        cached = _artist_biography_cache.get(cache_key)
    if cached:
        return cached

    try:
        page = request_body(
            urllib.parse.urlunsplit(parsed),
            {'Accept': 'text/html,application/xhtml+xml'},
            timeout=12,
        ).decode('utf-8', errors='replace')
        parser = AppleArtistPageParser()
        parser.feed(page)
        payload = json.loads(''.join(parser.payload))
    except (MusicError, json.JSONDecodeError, ValueError):
        return ''

    biographies = []

    def collect_bios(value):
        if isinstance(value, dict):
            bio = value.get('bio')
            if isinstance(bio, str):
                cleaned = clean_artist_biography(bio)
                if cleaned:
                    biographies.append(cleaned)
            for nested in value.values():
                collect_bios(nested)
        elif isinstance(value, list):
            for nested in value:
                collect_bios(nested)

    collect_bios(payload)
    biography = max(biographies, key=len, default='')
    if biography:
        with _artist_biography_lock:
            if len(_artist_biography_cache) >= 512:
                _artist_biography_cache.clear()
            _artist_biography_cache[cache_key] = biography
    return biography


def decode_expiration(token):
    try:
        payload = token.split('.')[1]
        payload += '=' * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode('ascii')))
        return float(data.get('exp') or 0)
    except (IndexError, ValueError, TypeError, UnicodeEncodeError):
        return 0.0


def apple_token():
    global _apple_token, _apple_token_expires
    with _apple_token_lock:
        now = time.time()
        if _apple_token and now < _apple_token_expires:
            return _apple_token
        configured = music_config()['catalog_token']
        if configured is None:
            raise MusicError('Apple Music catalogue is disabled.')
        if not configured:
            raise MusicError(
                'Set CATALOG_TOKEN for apple-music in providers.json to browse the Apple Music catalog.'
            )
        if configured.lower().startswith(('https://', 'http://')):
            body = request_body(configured).decode('utf-8').strip()
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                data = body
            if isinstance(data, dict):
                token = str(data.get('dev_token') or data.get('token') or '').strip()
                try:
                    endpoint_ttl = int(data.get('cache_ttl_seconds') or 300)
                except (TypeError, ValueError):
                    endpoint_ttl = 300
            else:
                token = str(data or '').strip()
                endpoint_ttl = 300
        else:
            token = configured.removeprefix('Bearer ').strip()
            endpoint_ttl = 21600
        if not token:
            raise MusicError('The configured catalog token source returned no token.')
        expiration = decode_expiration(token)
        if not expiration:
            ttl = max(60, endpoint_ttl)
            expiration = now + min(ttl, 21600)
        _apple_token = token
        _apple_token_expires = max(now + 30, expiration - 60)
        return token


@lru_cache(maxsize=1)
def catalog_cache():
    return JsonCache('music-catalogue')


def apple_get(url):
    def fetch():
        try:
            return request_json(url, {'Authorization': 'Bearer ' + apple_token()})
        except MusicError as error:
            if getattr(error, 'status', None) != 401:
                raise
        # A rotated token: fetch a fresh one once instead of failing until restart.
        global _apple_token_expires
        with _apple_token_lock:
            _apple_token_expires = 0.0
        return request_json(url, {'Authorization': 'Bearer ' + apple_token()})

    return catalog_cache().load(url, 900, fetch)


def apple_url(path, params=None):
    url = APPLE_API + '/' + music_config()['storefront'] + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    return apple_get(url)


def add_artist_artwork(artists):
    missing = []
    for artist in artists:
        artist_id = str(artist.get('id') or '')
        if artist.get('cover') or not re.fullmatch(r'[0-9]{1,32}', artist_id):
            continue
        if artist_id in _artist_artwork_cache:
            artist['cover'] = _artist_artwork_cache[artist_id]
        else:
            missing.append(artist_id)

    if missing:
        ids = list(dict.fromkeys(missing))[:25]
        try:
            raw_artists = (
                apple_url('/artists', {'ids': ','.join(ids)}).get('data') or []
            )
        except MusicError:
            return artists
        covers = {}
        for raw in raw_artists:
            record = normalize_apple(raw, 'artists')
            if record:
                covers[record['id']] = record.get('cover') or ''
        if len(_artist_artwork_cache) + len(ids) > 4096:
            _artist_artwork_cache.clear()
        for artist_id in ids:
            _artist_artwork_cache[artist_id] = covers.get(artist_id, '')
        for artist in artists:
            artist_id = str(artist.get('id') or '')
            if not artist.get('cover') and artist_id in covers:
                artist['cover'] = covers[artist_id]
    return artists


def genre_matches(resource, genre_name):
    names = resource.get('genreNames') or resource.get('genres') or []
    wanted = normalized(genre_name)
    return any(normalized(name) == wanted for name in names)


def apple_search_page(query, category, offset=0):
    params = {
        'term': query,
        'types': category,
        'limit': SEARCH_PAGE_SIZE,
        'offset': max(0, int(offset)),
    }
    data = apple_url('/search', params).get('results') or {}
    result = data.get(category) or {}
    raw_items = result.get('data') or []
    items = [item for raw in raw_items if (item := normalize_apple(raw, category))]
    return items, len(raw_items), bool(result.get('next'))


def load_genres():
    data = apple_url('/genres', {'limit': 100})
    options = []
    seen = set()
    for item in data.get('data', []):
        attributes = item.get('attributes') or {}
        genre_id = str(item.get('id') or '')
        name = str(attributes.get('name') or '').strip()
        if not genre_id or not name or normalized(name) == 'music' or genre_id in seen:
            continue
        seen.add(genre_id)
        options.append({'id': genre_id, 'name': name})
    options.sort(key=lambda item: item['name'].casefold())
    return options


def chart_items(results, category):
    items, raw_count, has_more = [], 0, False
    for chart in results.get(category) or []:
        raw_items = chart.get('data') or []
        raw_count += len(raw_items)
        items.extend(
            item for raw in raw_items if (item := normalize_apple(raw, category))
        )
        has_more = has_more or bool(chart.get('next'))
    return items, raw_count, has_more


def charts(types, genre_id='', offset=0):
    params = {'types': types, 'chart': 'most-played', 'limit': SEARCH_PAGE_SIZE}
    if genre_id:
        params['genre'] = safe_catalog_id(genre_id)
    if offset:
        params['offset'] = max(0, int(offset))
    return apple_url('/charts', params).get('results') or {}


def find_apple_artists(name):
    data = (
        apple_url(
            '/search',
            {'term': name, 'types': 'artists', 'limit': 25},
        ).get('results')
        or {}
    )
    candidates = (data.get('artists') or {}).get('data') or []
    wanted = normalized(name)
    exact = [
        item
        for item in candidates
        if normalized((item.get('attributes') or {}).get('name')) == wanted
    ]
    if exact:
        candidates = exact[:1]
    else:
        matches = []
        for item in candidates:
            attributes = item.get('attributes') or {}
            candidate_name = normalized(attributes.get('name'))
            if len(candidate_name) < 3:
                continue
            pattern = r'(?<![a-z0-9])' + re.escape(candidate_name) + r'(?![a-z0-9])'
            match = re.search(pattern, wanted)
            if match:
                matches.append((match.start(), item))
        candidates = [item for _, item in sorted(matches, key=lambda pair: pair[0])]

    records = []
    seen = set()
    for item in candidates:
        artist = normalize_apple(item, 'artists')
        if artist and artist['id'] not in seen:
            records.append(artist)
            seen.add(artist['id'])
    return add_artist_artwork(records)


def catalog_artist_records(artist_ids, artist_names=None):
    ids = []
    for value in artist_ids or []:
        value = str(value or '').strip()
        if re.fullmatch(r'[0-9]{1,32}', value) and value not in ids:
            ids.append(value)
    if ids:
        try:
            data = apple_url('/artists', {'ids': ','.join(ids[:25])}).get('data') or []
            records = [
                item for raw in data if (item := normalize_apple(raw, 'artists'))
            ]
            if records:
                return records
        except MusicError:
            pass
    records = []
    seen = set()
    for name in artist_names or []:
        for artist in find_apple_artists(str(name or '')):
            if artist['id'] not in seen:
                records.append(artist)
                seen.add(artist['id'])
    return records


def catalog_artist_id(item):
    """Apple ID of an artist record, searching by name for rows without one."""
    artist_id = str(item.get('id') or '')
    if item.get('source') == 'apple' and re.fullmatch(r'[0-9]{1,32}', artist_id):
        return artist_id
    matches = find_apple_artists(str(item.get('name') or ''))
    return str(matches[0].get('id') or '') if matches else ''


def artist_info(item):
    if not isinstance(item, dict):
        raise MusicError('Invalid artist for information lookup.')
    artist_id = catalog_artist_id(item)
    if not artist_id:
        return {'artist': item, 'available': False}
    data = (
        apple_url('/artists/' + artist_id, {'extend': 'editorialNotes'}).get('data')
        or []
    )
    artist = normalize_apple(data[0], 'artists') if data else None
    if not artist:
        return {'artist': item, 'available': False}
    artist['biography'] = apple_artist_page_biography(artist_id, artist['url'])
    has_info = bool(
        artist.get('genres')
        or artist.get('cover')
        or artist.get('url')
        or artist.get('biography')
        or artist.get('editorialNotes')
    )
    return {'artist': artist, 'available': has_info}


@lru_cache(maxsize=256)
def official_video(identity, title, artist, channel):
    response = invoke(
        COMMANDS,
        youtube('playback'),
        dict(
            op='official-video',
            videoId=identity,
            title=title,
            artist=artist,
            artistId=channel,
        ),
    )
    video = response.get('videoId')
    return (
        video
        if isinstance(video, str) and re.fullmatch(r'[A-Za-z0-9_-]{11}', video)
        else ''
    )


def thumbnail(value):
    url = safe_url(value)
    if (
        url.startswith('https://')
        and len(url) <= 2048
        and urllib.parse.urlsplit(url).hostname.endswith(
            ('.googleusercontent.com', '.ytimg.com', '.ggpht.com')
        )
    ):
        return url
    return ''


def field(value, limit, optional=False):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or re.search(r'[\x00-\x1f\x7f-\x9f]', value)
        or (not optional and not value.strip())
    ):
        raise MusicError('Invalid catalogue field.')
    return value


def catalogue_request(args):
    provider = youtube('catalogue', args.get('providerId'))
    if args['op'] == 'official-video':
        item = args.get('item')
        identity = song_id(item)
        return dict(
            videoId=official_video(
                identity,
                item.get('title', ''),
                (item.get('artistNames') or [''])[0],
                item.get('artistId', ''),
            )
        )

    if args['op'] == 'catalogue-open':
        result = invoke(
            COMMANDS, provider, dict(op=args['op'], id=field(args.get('itemId'), 256))
        )
        url = safe_url(result.get('url'))
        if not url.startswith('https://'):
            raise MusicError('Invalid catalogue link.')
        return open_browser(url)

    if args['op'] == 'download-formats':
        provider = youtube('download.track')
        identity = song_id(args.get('item'))
        request = dict(op=args['op'], videoId=identity)
        if args.get('verify') is True:
            request['verify'] = True
        try:
            response = invoke(COMMANDS, provider, request)
        except ProviderError:
            raise MusicError('YouTube Music could not list audio formats.') from None
        formats = response.get('formats')
        if not isinstance(formats, list) or len(formats) > 100:
            raise MusicError('YouTube Music returned invalid audio formats.')
        normalized = []
        seen = set()
        for item in formats:
            if not isinstance(item, dict):
                continue
            identifier = item.get('id')
            name = item.get('name')
            extension = item.get('ext')
            size = item.get('size', 0)
            if (
                not isinstance(identifier, str)
                or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', identifier)
                or identifier in seen
                or not isinstance(name, str)
                or not name.strip()
                or len(name) > 128
                or not isinstance(extension, str)
                or not re.fullmatch(r'[a-z0-9]{2,8}', extension)
                or type(size) is not int
                or not 0 <= size <= 2**53 - 1
            ):
                continue
            seen.add(identifier)
            normalized.append(
                dict(id=identifier, name=name.strip(), ext=extension, size=size)
            )
        if not normalized:
            raise MusicError('No downloadable audio formats are available.')
        return {'formats': normalized}

    operation = args['op']
    request = dict(op=operation)
    cursor = ''
    if operation == 'catalogue-entity':
        identity = field(args.get('itemId'), 256)
        if not re.fullmatch(r'(artist|album|playlist):[A-Za-z0-9_-]{1,240}', identity):
            raise MusicError('Choose a YouTube Music artist, album or playlist.')
        request['id'] = identity
    elif operation == 'catalogue-radio':
        item = args.get('item') or {}
        if item.get('source') == 'catalogue:youtube':
            request['videoId'] = song_id(item)
        else:
            # A library song is only known to the catalogue by its tags.
            request.update(
                title=field(item.get('title'), 512),
                artist=field(item.get('artist'), 512),
            )
    elif operation == 'catalogue-search':
        cursor = field(args.get('cursor', ''), 2048, True)
        request.update(query=field(args.get('query'), 256), cursor=cursor)
        selected = args.get('filter', '')
        if selected:
            if selected not in provider.get('filters', []):
                raise MusicError('Choose an available catalogue filter.')
            request['filter'] = selected
    response = invoke(COMMANDS, provider, request)
    rows = response.get('items')
    if (
        not isinstance(rows, list)
        or len(rows) > (1000 if operation == 'catalogue-entity' else 50)
        or not all(isinstance(row, dict) for row in rows)
    ):
        raise MusicError('Invalid catalogue results.')
    items = [
        dict(
            source='catalogue:' + provider['id'],
            kind='external',
            id=field(row.get('id'), 256),
            title=field(row.get('title'), 512),
            subtitle=field(row.get('subtitle', ''), 512, True),
        )
        for row in rows
    ]
    for item, row in zip(items, rows):
        if cover := thumbnail(row.get('cover')):
            item['cover'] = cover
        channel = row.get('artistId')
        if isinstance(channel, str) and re.fullmatch(r'UC[A-Za-z0-9_-]{22}', channel):
            item['artistId'] = channel
            item['artistName'] = field(row.get('artistName', ''), 256, True)
        if re.fullmatch(r'artist:[A-Za-z0-9_-]{1,240}', item['id']):
            item['kind'] = 'artist'
            item['name'] = item['title']
        if re.fullmatch(r'playlist:[A-Za-z0-9_-]{1,240}', item['id']):
            item['kind'] = 'playlist'
        if re.fullmatch(r'album:[A-Za-z0-9_-]{1,240}', item['id']):
            item['kind'] = 'album'
            item['artist'] = field(row.get('artist', ''), 512, True)
            year = row.get('year')
            if isinstance(year, str) and re.fullmatch('[0-9]{4}', year):
                item['year'] = int(year)
        if not re.fullmatch(r'song:[A-Za-z0-9_-]{11}', item['id']):
            continue
        item['kind'] = 'song'
        video = row.get('officialVideo')
        if isinstance(video, str) and re.fullmatch(r'[A-Za-z0-9_-]{11}', video):
            item['officialVideo'] = video
        album_id = row.get('albumId')
        if isinstance(album_id, str) and re.fullmatch(
            r'[A-Za-z0-9_-]{1,240}', album_id
        ):
            item['albumId'] = 'album:' + album_id
        recording = row.get('recording')
        if not isinstance(recording, dict):
            continue
        names = recording.get('artistNames')
        if (
            isinstance(names, list)
            and 1 <= len(names) <= 24
            and all(
                isinstance(name, str) and name.strip() and len(name) <= 256
                for name in names
            )
        ):
            item['artistNames'] = names
            item['artist'] = ', '.join(names)
        album = recording.get('album')
        if isinstance(album, str) and len(album) <= 512:
            item['album'] = album
        duration = recording.get('duration')
        if type(duration) is int and 0 <= duration <= 86400:
            item['duration'] = duration
        for key in ('trackNumber', 'trackTotal'):
            if type(recording.get(key)) is int and 0 < recording[key] <= 9999:
                item[key] = recording[key]
        album_artist = recording.get('albumArtist')
        if isinstance(album_artist, str) and 0 < len(album_artist) <= 512:
            item['albumArtist'] = album_artist
        year = recording.get('year')
        if isinstance(year, str) and re.fullmatch('[0-9]{4}', year):
            item['releaseDate'] = year
    if operation == 'catalogue-radio':
        return dict(items=[item for item in items if item['kind'] == 'song'])
    if operation == 'catalogue-entity':
        return dict(
            songs=[item for item in items if item['kind'] == 'song'],
            albums=[item for item in items if item['kind'] == 'album'],
            cover=thumbnail(response.get('cover')),
            biography=field(response.get('biography', ''), 8192, True),
        )
    next_cursor = field(response.get('cursor', ''), 2048, True)
    if next_cursor and next_cursor == cursor:
        raise MusicError('The catalogue repeated a page.')
    return dict(items=items, cursor=next_cursor, hasMore=bool(items and next_cursor))


def search_page(args):
    """Use Apple metadata for constraints absent from YouTube Music search."""
    category = args['category']
    if (
        args.get('genreName')
        or args.get('requireReleaseDate')
        or args.get('requireYear')
    ):
        items, _, _ = apple_search_page(args['query'], category)
        if args.get('genreName'):
            items = [item for item in items if genre_matches(item, args['genreName'])]
        return dict(items=items)
    try:
        page = catalogue_request(
            dict(
                op='catalogue-search',
                providerId='youtube',
                query=args['query'],
                filter=category.title(),
            )
        )
    except ProviderError as error:
        raise MusicError(str(error)) from None
    page['items'] = [
        item for item in page['items'] if item['id'].startswith(category[:-1] + ':')
    ]
    return page


def stop_downloads(*_):
    JOBS.stop()
    COMMANDS.close()
    JOBS.executor.shutdown(wait=True, cancel_futures=True)
    STREAMS.close()
    for path in player_ipc.directory().glob('mpv-*.sock'):
        player_ipc.cleanup(path)


# Containers the library and Nextcloud Music index, by codec.
CONTAINERS = {'opus': '.opus', 'aac': '.m4a'}


def repackage(source, codec):
    """Audio packets stay unchanged; only the container around them is replaced."""
    from spaces.music import local_files

    suffix = CONTAINERS.get(codec)
    if not suffix:
        raise MusicError('Music cannot store this audio format.')
    if source.suffix.lower() == suffix:
        return source
    target = source.with_name('song' + suffix)
    command = ['ffmpeg', '-v', 'error', '-nostdin', '-n', '-i', str(source)]
    command += ['-map', '0:a:0', '-map_metadata', '-1', '-c', 'copy', str(target)]
    if local_files.run(command, 300)[0] or not target.is_file():
        raise MusicError('The downloaded audio could not be saved.')
    return target


def download_cover(item, directory):
    """Embed-sized artwork. A song is still worth keeping without it."""
    url = re.sub(r'=w\d+-h\d+', '=w1000-h1000', thumbnail(item.get('cover')))
    if not url:
        return None
    try:
        data = request_body(url, {'Accept': 'image/*'})
        path = directory / 'cover'
        path.write_bytes(data)
    except (MusicError, OSError):
        return None
    return path


def download_tags(item, response):
    """Catalogue names, with the exact release date its label published."""
    album = ''.join(filter(str.isprintable, str(response.get('album') or '')))
    date = re.fullmatch(
        r'(\d{4})(\d{2})(\d{2})', str(response.get('releaseDate') or '')
    )
    track = str(item.get('trackNumber') or '')
    if track and item.get('trackTotal'):
        track += '/' + str(item['trackTotal'])
    values = dict(
        title=item.get('title'),
        artist=item.get('artist'),
        album=item.get('album') or album[:512],
        album_artist=item.get('albumArtist'),
        date='-'.join(date.groups()) if date else item.get('releaseDate'),
        track=track,
    )
    return {key: str(value) for key, value in values.items() if value}


def youtube_download(item, provider, format_id, position=None):
    """Save one song in Music; position is its (index, count) in a collection."""
    identity = song_id(item)
    if not isinstance(format_id, str) or not re.fullmatch(
        r'[A-Za-z0-9._-]{1,64}', format_id
    ):
        raise MusicError('Choose an available YouTube Music audio format.')
    from spaces.music import local_files, tags

    directory = xdg_dir('XDG_MUSIC_DIR', 'Music')
    title = item['title']

    def report(detail, done=0, total=0):
        if position:
            index, count = position
            progress(
                detail=detail,
                done=index + (min(1, done / total) if total else 0),
                total=count,
                unit='tracks',
            )
        else:
            progress(detail=detail, done=done, total=total, unit='bytes')

    try:
        directory.mkdir(parents=True, exist_ok=True)
        report('Preparing ' + title)
        with tempfile.TemporaryDirectory(
            prefix='.music-download-', dir=directory
        ) as work:
            workdir = Path(work)
            progress_path = workdir / 'progress.json'

            def update_progress():
                try:
                    value = json.loads(progress_path.read_text(encoding='utf-8'))
                    done, total = value.get('downloaded'), value.get('total')
                except (OSError, ValueError, AttributeError):
                    return
                if type(done) is int and done >= 0:
                    report(
                        'Downloading ' + title,
                        done,
                        total if type(total) is int and total > 0 else 0,
                    )

            try:
                response = COMMANDS.call(
                    provider,
                    {
                        'op': 'download',
                        'videoId': identity,
                        'formatId': format_id,
                        'outputTemplate': str(workdir / 'audio.%(ext)s'),
                        'progressPath': str(progress_path),
                    },
                    timeout=1800,
                    cancelled=check_cancelled,
                    on_poll=update_progress,
                )
            except ProviderError:
                check_cancelled()
                raise MusicError(
                    'Download failed. Reopen the download menu to check available formats.'
                ) from None
            check_cancelled()
            try:
                source = Path(response.get('filename'))
                if (
                    source.parent != workdir
                    or source.stem != 'audio'
                    or source.is_symlink()
                    or not source.is_file()
                    or not source.stat().st_size
                ):
                    raise ValueError
            except (OSError, TypeError, ValueError):
                raise MusicError(
                    'YouTube Music did not create a valid audio file.'
                ) from None
            source = repackage(source, tags.read(source, local_files.run)['codec'])
            metadata = download_tags(item, response)
            cover = download_cover(item, workdir)

            def tag(artwork):
                tags.write(
                    source,
                    metadata,
                    local_files.run,
                    local_files.signature,
                    local_files.register,
                    local_files.unregister,
                    artwork,
                )

            try:
                tag(cover and str(cover))
            except MusicError:
                if not cover:
                    raise
                tag(None)
            check_cancelled()
            stem = ' - '.join(
                safe_name(metadata[key])
                for key in ('title', 'artist', 'album')
                if key in metadata
            )
            if metadata.get('date'):
                stem += f' ({metadata["date"]})'
            for number in range(1, 1001):
                suffix = '' if number == 1 else f' ({number})'
                target = directory / fit(stem, suffix + source.suffix)
                try:
                    place(source, target)
                except FileExistsError:
                    continue
                local_files.remember_saved(item['id'], target)
                if not position:
                    progress(total=1, done=1, unit='tracks', detail='Saved ' + title)
                return {'saved': 1, 'failed': 0, 'path': str(target)}
            raise MusicError('Too many copies of this song already exist in Music.')
    except OSError as error:
        raise MusicError('Could not write the music download.') from error


def youtube_download_all(songs, provider):
    """Save a collection in the best format, reusing songs saved before."""
    if not isinstance(songs, list) or not 1 <= len(songs) <= 500:
        raise MusicError('There are no songs to download.')
    from spaces.music import local_files

    for item in songs:
        song_id(item)
    saved = failed = consecutive = 0
    for index, item in enumerate(songs):
        check_cancelled()
        progress(
            done=index,
            total=len(songs),
            unit='tracks',
            detail='Saving ' + item['title'],
        )
        if local_files.is_saved(item['id']):
            saved += 1
            continue
        try:
            youtube_download(item, provider, 'best', (index, len(songs)))
            saved += 1
            consecutive = 0
        except MusicError:
            failed += 1
            consecutive += 1
            # A run of failures means no connection rather than missing songs.
            if consecutive == 3:
                break
    if saved < len(songs):
        raise MusicError(
            f'{saved} of {len(songs)} songs are in Music. Retry to fetch the rest.'
        )
    progress(done=len(songs), total=len(songs), unit='tracks', detail='Saved')
    return {'saved': saved, 'failed': failed, 'path': ''}


def open_download(args):
    provider = youtube('download.track', args.get('providerId'))
    if args.get('kind') == 'collection':
        return youtube_download_all(args.get('items'), provider)
    if args.get('kind') != 'track':
        raise MusicError('Choose a song to download.')
    return youtube_download(args.get('item'), provider, args.get('formatId'))


def open_browser(url):
    try:
        subprocess.Popen(
            ['uwsm', 'app', '-t', 'service', '--', *browser_argv('music', url)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (OSError, ValueError) as error:
        raise MusicError('Could not open the browser.') from error
    return {'started': True}


def lyrics_cache():
    return JsonCache('lyrics')


def fetch_lyrics(args):
    song = args.get('song') or {}
    online = args.get('online', True)
    if type(online) is not bool:
        raise MusicError('online must be boolean.')
    if not isinstance(song, dict):
        raise MusicError('Invalid song for lyrics lookup.')
    if str(song.get('lyrics') or '').strip():
        return dict(
            available=True, lyrics=song['lyrics'], provider='Song tags', saved=True
        )
    if (
        not str(song.get('title') or '').strip()
        or not str(song.get('artist') or '').strip()
    ):
        return dict(available=False, lyrics='', provider='')
    source = song.get('source')
    if source in ('nextcloud', 'music-local') and (
        song.get('local') or song.get('localPath')
    ):
        from spaces.music import local_files, tags

        try:
            local = local_files.cached(song)
            if local:
                details = tags.read(local, local_files.run)
                if details['tags']['lyrics'].strip():
                    return dict(
                        available=True,
                        lyrics=details['tags']['lyrics'],
                        provider='Song tags',
                        saved=True,
                        fileInfo=details.get('fileInfo', ''),
                    )
        except (MusicError, ValueError, OSError):
            pass
    if online and source == 'nextcloud':
        from spaces.music.cloud import CloudLibrary

        try:
            saved = CloudLibrary().lyrics(song)
            if saved['available']:
                return saved
        except (CloudError, ValueError, OSError):
            pass
    try:
        providers = audio_lyrics.read_config()
    except audio_lyrics.LyricsError as error:
        raise MusicError(str(error)) from None
    if not providers and online:
        raise MusicError('No lyrics provider is configured.')
    identity = json.dumps(
        [
            [
                str(song.get(key) or '').strip().casefold()
                for key in ('title', 'artist', 'album', 'duration')
            ],
            providers,
        ],
        sort_keys=True,
    )
    cache = lyrics_cache()
    if not args.get('refresh'):
        import hashlib

        saved = cache.get(hashlib.sha256(identity.encode()).hexdigest(), 90 * 86400)
        if saved and saved.get('available'):
            return saved
    if not online:
        return dict(available=False, lyrics='', provider='')
    return cache.load(
        identity,
        0 if args.get('refresh') else 86400,
        lambda: lookup_lyrics(song, providers),
    )


def lookup_lyrics(song, providers):
    try:
        return audio_lyrics.lookup(song, providers)
    except audio_lyrics.LyricsError as error:
        raise MusicError(str(error)) from None


class TrackUnavailable(MusicError):
    """The catalogue could not supply this recording; others may still play."""


class StreamCache:
    """Resolved recordings, shared by preloading and playback until they expire."""

    # Enough for the song itself and a long pause.
    MARGIN = 3600
    LIMIT = 64

    def __init__(self):
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    def get(self, identity, resolve, fresh=False):
        """(stream, reused). Concurrent callers share one resolution."""
        with self.lock:
            entry = self.entries.get(identity)
            if entry and entry.done():
                expires = entry.result().get('expiresAt', 0)
                if fresh or expires - self.MARGIN <= time.time():
                    entry = None
            if entry is None:
                owned = self.entries[identity] = Future()
                self.entries.move_to_end(identity)
                while len(self.entries) > self.LIMIT:
                    self.entries.popitem(last=False)
        if entry:
            return entry.result(), True
        try:
            owned.set_result(resolve())
        except BaseException as error:
            # Failures are never remembered, only passed to whoever waits.
            with self.lock:
                if self.entries.get(identity) is owned:
                    del self.entries[identity]
            owned.set_exception(error)
            raise
        return owned.result(), False


RESOLVED = StreamCache()


def provider_time(value):
    return value if type(value) is int and value > 0 else 0


def resolve_track(track, fresh=False):
    """(stream, reused) for a catalogue song."""
    identity = song_id(track)
    provider = youtube('playback')

    def resolve():
        try:
            response = invoke(COMMANDS, provider, dict(op='resolve', ref=identity))
        except ProviderError:
            raise TrackUnavailable('YouTube Music could not play this song.') from None
        url = safe_url(response.get('url'))
        if not url:
            raise TrackUnavailable('YouTube Music returned an invalid stream.')
        alternatives = response.get('alternatives')
        return dict(
            url=url,
            headers=clean_headers(response.get('headers')),
            availableAt=provider_time(response.get('availableAt')),
            expiresAt=provider_time(response.get('expiresAt')),
            alternatives=[
                (
                    candidate,
                    clean_headers(row.get('headers')),
                    provider_time(row.get('availableAt')),
                )
                for row in (alternatives[:10] if isinstance(alternatives, list) else [])
                if isinstance(row, dict)
                and (candidate := safe_url(row.get('url'))).startswith('https://')
            ],
        )

    return RESOLVED.get(identity, resolve, fresh)


player_ipc = MpvIpc('music')
MPRIS = MprisService()


def player_socket():
    return str(player_ipc.directory() / ('mpv-' + uuid.uuid4().hex[:16] + '.sock'))


def start_player(args):
    track = args.get('track')
    if not isinstance(track, dict) or track.get('kind') != 'song':
        raise MusicError('No song was selected.')
    mpv = shutil.which('mpv')
    if not mpv:
        raise MusicError('Install mpv to play music.')
    reused = False
    start = 0
    if track.get('source') in ('audiobooks', 'podcasts', 'concerts'):
        from spaces.music import listening

        uri = safe_url(track.get('uri'))
        if not uri or not track.get('collection'):
            raise MusicError('Invalid recording URL.')
        start = listening.position(track)
        resolved = {'url': uri, 'headers': {}}
        ipc_path = player_socket()
    elif track.get('source') == 'mpris-uri':
        uri = str(track.get('uri') or '')
        parsed = urllib.parse.urlsplit(uri)
        if parsed.scheme == 'file' and parsed.netloc in ('', 'localhost'):
            path = Path(urllib.request.url2pathname(parsed.path)).resolve()
            if not path.is_file():
                raise MusicError('The requested local song is unavailable.')
            resolved = {'url': str(path), 'headers': {}}
        elif parsed.scheme in ('http', 'https') and safe_url(uri):
            resolved = {'url': uri, 'headers': {}}
        else:
            raise MusicError('Music cannot open that URI.')
        ipc_path = player_socket()
    elif track.get('source') in ('nextcloud', 'music-local'):
        from spaces.music.local_files import cached

        try:
            path = cached(track) if track.get('serverPath') else None
        except (MusicError, ValueError):
            if track.get('source') == 'music-local':
                raise
            path = None
        if track.get('source') == 'music-local' and path is None:
            raise MusicError('The local song is no longer available.')
        ipc_path = player_socket()
        resolved = {'url': str(path) if path else STREAMS.url(track), 'headers': {}}
    elif track.get('source') == 'local' and Path(track.get('localPath', '')).is_file():
        resolved = {'url': track['localPath'], 'headers': {}}
        ipc_path = player_socket()
    elif track.get('videoId'):
        from spaces.streaming.player import player_command as video_command
        from spaces.streaming.youtube import watch_url

        song_id(track)
        youtube('playback')
        video = track['videoId']
        if not isinstance(video, str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video):
            raise MusicError('Invalid music video.')
        path = player_socket()
        command = video_command(mpv, DATA, path, track['title'], False, 'Music')
        command.extend(
            [
                '--ytdl-format=bestvideo+bestaudio/best',
                '--ytdl-raw-options-append=check-formats=',
            ]
        )
        return dict(command=[*command, '--', watch_url(video)], ipcPath=path)
    else:
        try:
            resolved, reused = resolve_track(track, args.get('fresh') is True)
        except TrackUnavailable as error:
            return {'unavailable': str(error)}
        ipc_path = player_socket()
    stream_url = resolved['url']
    if track.get('source') == 'nextcloud':
        STREAMS.bind(ipc_path, stream_url)
    elif urllib.parse.urlsplit(stream_url).scheme in ('https', 'http'):
        stream_url = STREAMS.provider_url(
            stream_url,
            {'User-Agent': USER_AGENT, **clean_headers(resolved.get('headers'))},
            resolved.get('alternatives', ()),
            resolved.get('availableAt', 0),
        )
        STREAMS.bind(ipc_path, stream_url)
    title = str(track.get('title') or 'Music').replace('\n', ' ').strip()
    command = [
        mpv,
        '--no-config',
        '--no-video',
        '--audio-client-name=Music',
        '--idle=no',
        '--keep-open=no',
        '--network-timeout=15',
        '--really-quiet',
        '--no-terminal',
        '--input-ipc-server=' + ipc_path,
        '--force-media-title=' + title,
    ]
    if start > 0:
        command.append(f'--start={start:.3f}')
    volume = args.get('volume')
    if isinstance(volume, (int, float)) and not isinstance(volume, bool):
        # Each track is a new mpv process; carry the listener's volume over.
        command.append(f'--volume={min(100, max(0, round(volume)))}')
    user_agent = USER_AGENT
    command.extend(('--user-agent=' + user_agent, '--', stream_url))
    return {'command': command, 'ipcPath': ipc_path, 'reused': reused, 'start': start}


def player_state(args):
    path = player_ipc.validate(args.get('ipcPath'))
    paused = player_ipc.property(path, 'pause') if path else None
    if paused is None:
        return {'ready': False}  # mpv has not opened its socket yet, or has exited.
    volume = player_ipc.property(path, 'volume')
    position = player_ipc.property(path, 'time-pos')
    return {
        'ready': True,
        'mediaReady': position is not None,
        'position': float(position or 0),
        'duration': float(player_ipc.property(path, 'duration') or 0),
        'paused': bool(paused),
        'volume': float(volume) if volume is not None else None,
    }


def player_command(args):
    path = player_ipc.validate(args.get('ipcPath'))
    if not path:
        return {'sent': False}
    action = str(args.get('action') or '')
    if action == 'toggle-pause':
        command = ['cycle', 'pause']
    elif action == 'seek':
        command = ['seek', max(0, float(args.get('value') or 0)), 'absolute+exact']
    elif action == 'volume':
        command = [
            'set_property',
            'volume',
            min(100, max(0, float(args.get('value') or 0))),
        ]
    else:
        raise MusicError('Unknown player command.')
    return {'sent': player_ipc.send(path, command)}


def cleanup_player(args):
    STREAMS.release(args.get('ipcPath'))
    return {'cleaned': player_ipc.cleanup(args.get('ipcPath'))}


def settings_save(settings):
    if (
        not isinstance(settings, dict)
        or settings.get('section', 'library') not in ('library', 'discover')
        or not isinstance(settings.get('compactRows', False), bool)
        or not isinstance(settings.get('includeLyrics', True), bool)
    ):
        raise MusicError(
            'Music preferences are invalid; existing records were preserved.'
        )
    views = settings.get('views', {})
    if not isinstance(views, dict):
        raise MusicError('Invalid Music views.')
    cleaned = {
        'section': settings.get('section', 'library'),
        'compactRows': settings.get('compactRows', False),
        'includeLyrics': settings.get('includeLyrics', True),
        'views': {},
    }
    for section in ('library', 'discover'):
        view = views.get(section, {})
        if (
            not isinstance(view, dict)
            or view.get('category', 'songs')
            not in ('songs', 'albums', 'artists', 'playlists')
            or any(
                not isinstance(view.get(key, ''), str)
                for key in ('genreId', 'genreName')
            )
            or not isinstance(view.get('pending', False), bool)
        ):
            raise MusicError(
                'Music preferences are invalid; existing records were preserved.'
            )
        cleaned['views'][section] = {
            key: view.get(key, default)
            for key, default in {
                'category': 'songs',
                'genreId': '',
                'genreName': '',
                'pending': False,
            }.items()
        }
    atomic_write(CONFIG / 'music-ui.json', json.dumps(cleaned))
    return cleaned


def song_information(args):
    from spaces.music import local_files, tags

    song = args.get('song') or {}
    preview = dict(
        title=song.get('title', ''),
        artist=song.get('artist', ''),
        album=song.get('album', ''),
        date=song.get('releaseDate', ''),
        genre='; '.join(song.get('genreNames') or []),
        track=str(song.get('trackNumber') or ''),
        disc=str(song.get('discNumber') or ''),
        lyrics=song.get('lyrics', ''),
    )
    result = dict(
        song=song,
        tags=preview,
        knownFields=[key for key, value in preview.items() if value],
        relativePath=str(song.get('serverPath') or '').lstrip('/'),
        fileInfo=song.get('fileInfo', ''),
    )
    if song.get('source') in ('nextcloud', 'music-local'):
        try:
            path = local_files.cached(song) if song.get('serverPath') else None
        except (MusicError, ValueError, OSError):
            path = None
        if song.get('source') == 'nextcloud':
            from spaces.music.cloud import CloudLibrary

            try:
                result |= CloudLibrary().song_info(song)
            except (MusicError, CloudError):
                # Local information never depends on reaching the server.
                if not path:
                    raise
        if path:
            before = local_files.signature(path)
            result |= tags.read(path, local_files.run)
            if local_files.signature(path) != before:
                raise MusicError('The local song changed while reading its tags.')
            result['knownFields'] = list(result['tags'])
            result['signature'] = local_files.token(before)
    return result


def dispatch(args):
    operation = args.get('op')
    if operation in ('listening', 'checkpoint', 'audio-favorite'):
        from spaces.music import listening

        if operation == 'checkpoint':
            return listening.checkpoint(
                args['track'], args['seconds'], args.get('finished', False)
            )
        if operation == 'audio-favorite':
            return listening.favorite(args['item'], args['enabled'])
        return listening.browse(args)
    if operation == 'init':
        settings = read_json(CONFIG / 'music-ui.json', {})
        # Validate before publishing a normalized snapshot.
        settings = settings_save(settings)
        try:
            catalogues = [
                {key: p[key] for key in ('id', 'name', 'filters') if key in p}
                | {'downloadTrack': 'download.track' in p['capabilities']}
                for p in music_config()['catalogues'].values()
            ]
        except MusicError as error:
            # A broken registry must not prevent My Library from opening.
            return dict(settings=settings, catalogues=[], catalogueError=str(error))
        return dict(settings=settings, catalogues=catalogues)
    if operation in (
        'catalogue-search',
        'catalogue-releases',
        'catalogue-entity',
        'catalogue-radio',
        'catalogue-open',
        'download-formats',
        'official-video',
    ):
        return catalogue_request(args)
    if operation == 'settings-save':
        return settings_save(args.get('settings'))
    if operation == 'jobs':
        return JOBS.snapshots()
    if operation == 'cancel_job':
        return JOBS.cancel(args.get('job_id'))
    if operation == 'download_start':
        return JOBS.start(
            str(args.get('title') or 'Save music'), lambda: open_download(args)
        )
    if operation == 'artist-info':
        return artist_info(args.get('artist') or {})
    if operation == 'lyrics':
        return fetch_lyrics(args)
    if operation == 'stored-lyrics':
        from spaces.music.cloud import CloudLibrary

        return CloudLibrary().lyrics(args['song'])
    if operation == 'song-info':
        return song_information(args)
    if operation == 'file-tags':
        from spaces.music.file_tags import read

        return read(args.get('song') or {})
    if operation == 'play':
        return start_player(args)
    if operation == 'preload':
        resolve_track(args.get('track'))
        return {'ready': True}
    if operation == 'mpris-state':
        MPRIS.update(args.get('state') or {})
        return {'updated': True}
    if operation == 'player-state':
        return player_state(args)
    if operation == 'player-command':
        return player_command(args)
    if operation == 'player-cleanup':
        return cleanup_player(args)
    raise MusicError('Unknown Music operation.')


def request_scope(request):
    """Newer requests supersede older ones only from the same view lane."""
    return (request['op'], request.get('category', ''), request.get('lane', ''))


def main():
    from spaces.movies.worker import own_process_group, serve

    own_process_group(stop_downloads)
    serve(
        dispatch,
        # ValueError: Subsonic and Nextcloud account errors and the job queue.
        errors=(MusicError, ValueError),
        latest=(
            'listening',
            'catalogue-search',
            'catalogue-releases',
            'catalogue-entity',
            'catalogue-radio',
            'official-video',
            'preload',
            'artist-info',
            'lyrics',
            'stored-lyrics',
            'song-info',
            'file-tags',
            'play',
        ),
        controls=(
            'checkpoint',
            'audio-favorite',
            'init',
            'settings-save',
            'download_start',
            'cancel_job',
            'player-command',
            'player-state',
            'player-cleanup',
            'mpris-state',
        ),
        enrichment=('file-tags', 'stored-lyrics', 'official-video', 'preload'),
        scope=request_scope,
        on_started=MPRIS.start,
    )


if __name__ == '__main__':
    main()
