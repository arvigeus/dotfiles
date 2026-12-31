"""Public audio catalogues and per-recording checkpoints shared by Books and Music."""

import atexit
from contextlib import contextmanager
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import quote

from integrations.command import safe_url
from spaces.books import releases
from spaces.music.cache import JsonCache
from spaces.music.records import MusicError

SOURCES = ('audiobooks', 'podcasts', 'concerts')
APPLE = 'https://itunes.apple.com'
ROOT = (
    Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    / 'quickshell/desktop/spaces/music'
)


# One lazy connection per worker process. Short local transactions only.
_lock = threading.Lock()
_connection = None
_location = None


@atexit.register
def close():
    global _connection
    if _connection is not None:
        _connection.close()
        _connection = None


def connect():
    global _connection, _location
    path = ROOT / 'listening.sqlite'
    if _connection is not None and path == _location:
        return _connection
    close()
    ROOT.mkdir(parents=True, mode=0o700, exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    try:
        path.chmod(0o600)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute(
            'CREATE TABLE IF NOT EXISTS progress (collection TEXT, track TEXT PRIMARY KEY, seconds REAL, updated REAL)'
        )
        db.execute(
            'CREATE TABLE IF NOT EXISTS favorites (id TEXT PRIMARY KEY, source TEXT, value TEXT)'
        )
        db.execute('CREATE INDEX IF NOT EXISTS by_collection ON progress(collection)')
    except Exception:
        db.close()
        raise
    _location = path
    _connection = db
    return db


@contextmanager
def database(*, progress=False):
    try:
        with _lock:
            db = connect()
            # A power loss can discard a recent position. Keep favorites durable.
            db.execute(
                'PRAGMA synchronous=NORMAL' if progress else 'PRAGMA synchronous=FULL'
            )
            with db:
                yield db
    except (OSError, sqlite3.Error) as exc:
        raise MusicError('Listening history could not be opened.') from exc


def checkpoint(track, seconds, finished=False):
    if track.get('source') not in SOURCES or not track.get('collection'):
        raise MusicError('Invalid recording.')
    with database(progress=True) as db:
        if finished:
            db.execute('DELETE FROM progress WHERE track=?', (track['id'],))
        elif math.isfinite(seconds) and seconds >= 0:
            if track['source'] != 'podcasts':
                db.execute(
                    'DELETE FROM progress WHERE collection=?', (track['collection'],)
                )
            db.execute(
                'INSERT OR REPLACE INTO progress VALUES (?,?,?,?)',
                (track['collection'], track['id'], seconds, time.time()),
            )
    return {}


def position(track):
    with database() as db:
        row = db.execute(
            'SELECT seconds FROM progress WHERE track=?', (track['id'],)
        ).fetchone()
    return row[0] if row else 0


def favorite(item, enabled):
    if item.get('source') not in SOURCES or not item.get('id'):
        raise MusicError('Invalid recording.')
    with database() as db:
        if enabled:
            saved = {
                k: v
                for k, v in item.items()
                if k not in ('resume', 'favorite', 'updated')
            }
            db.execute(
                'INSERT OR REPLACE INTO favorites VALUES (?,?,?)',
                (item['id'], item['source'], json.dumps(saved)),
            )
        else:
            db.execute('DELETE FROM favorites WHERE id=?', (item['id'],))
    return {}


def annotate(rows):
    if not rows:
        return rows
    with database() as db:
        favorites = {r[0] for r in db.execute('SELECT id FROM favorites')}
        marks = {}
        for collection, track, seconds, updated in db.execute(
            'SELECT * FROM progress ORDER BY updated'
        ):
            marks[track] = (seconds, updated)
            marks[collection] = (seconds, updated)
    return [
        row
        | dict(
            favorite=row['id'] in favorites,
            resume=marks.get(row['id'], (0, 0))[0],
            updated=marks.get(row['id'], (0, 0))[1],
        )
        for row in rows
    ]


def country():
    lang = (
        os.environ.get('LC_ALL')
        or os.environ.get('LC_MESSAGES')
        or os.environ.get('LANG', '')
    )
    match = re.search(r'_([A-Z]{2})\b', lang)
    return match[1] if match else 'US'


def apple(kind, query='', show=''):
    region = country()
    for code in dict.fromkeys((region, 'US')):
        if show:
            if not re.fullmatch(r'[1-9]\d{0,15}', show):
                raise MusicError('Invalid podcast.')
            data = releases.request(
                APPLE + '/lookup',
                dict(id=show, country=code, entity='podcastEpisode', limit=200),
            )
        elif query:
            data = releases.request(
                APPLE + '/search',
                dict(term=query[:200], country=code, entity=kind, media=kind, limit=50),
            )
        else:
            data = releases.request(
                f'{APPLE}/{code.lower()}/rss/top{kind}s/limit=50/json', {}
            )
        rows = data.get('results') or data.get('feed', {}).get('entry') or []
        if rows:
            return rows
    return []


def directory(kind, query):
    result = []
    for row in apple(kind, query):
        key = str(
            row.get('collectionId')
            or row.get('id', {}).get('attributes', {}).get('im:id', '')
        )
        title = row.get('collectionName') or row.get('im:name', {}).get('label')
        if not re.fullmatch('[1-9][0-9]{0,15}', key) or not title:
            continue
        artist = row.get('artistName') or row.get('im:artist', {}).get('label', '')
        art = safe_url(
            row.get('artworkUrl100') or (row.get('im:image') or [{}])[-1].get('label')
        )
        if kind == 'audiobook':
            link = safe_url(
                row.get('collectionViewUrl') or row.get('id', {}).get('label')
            )
            if link:
                result.append(
                    dict(
                        source='appleaudio',
                        id='appleaudio:' + key,
                        title=title,
                        authors=[dict(name=artist)],
                        coverSmall=art,
                        storeUrl=link,
                        description=releases.plain(
                            row.get('description')
                            or row.get('summary', {}).get('label')
                        )[:3000],
                    )
                )
        else:
            result.append(
                dict(
                    source='podcasts',
                    id='podcasts:' + key,
                    title=title,
                    artist=artist,
                    subtitle=artist,
                    cover=art,
                    kind='album',
                )
            )
    return result


def archive(source, query, offset, filters, years):
    books = source == 'audiobooks'
    terms = (
        ['collection:librivoxaudio', 'mediatype:audio']
        if books
        else ['collection:etree', 'mediatype:etree']
    )
    if query:
        fields = {
            'author': ['creator'],
            'title': ['title'],
            'subject': ['subject'],
        }.get(filters.get('searchBy'))
        if not fields:
            fields = (
                ['title', 'creator']
                if books
                else [
                    'title',
                    'creator',
                    'venue',
                    'coverage',
                    'description',
                    'subject',
                    'filename',
                ]
            )
        for word in query.split()[:12]:
            terms.append(
                '('
                + ' OR '.join(field + ':' + releases.quoted(word) for field in fields)
                + ')'
            )
    for field in ('language', 'subject'):
        if filters.get(field):
            terms.append(field + ':' + releases.quoted(filters[field]))
    low, high = years
    if low or high:
        terms.append(f'year:[{low or "*"} TO {high or "*"}]')
    order = {'oldest': 'date asc', 'newest': 'date desc'}.get(
        filters.get('sort'), 'downloads desc' if books else 'date desc'
    )
    fields = ['title', 'identifier', 'creator', 'date', 'year', 'venue', 'coverage']
    if books:
        fields.append('description')
    data = releases.request(
        releases.ARCHIVE + '/advancedsearch.php',
        {
            'q': ' AND '.join([*terms, '-access-restricted-item:true']),
            'fl[]': fields,
            'sort[]': [order, 'identifier asc'],
            'output': 'json',
            'page': offset // 40 + 1,
            'rows': 40,
        },
    ).get('response')
    if not data or not isinstance(data.get('docs'), list):
        raise releases.ReleaseError('Internet Archive could not load these recordings.')
    rows = []
    for doc in data['docs']:
        key = doc.get('identifier', '')
        if not releases.IDENTIFIER.fullmatch(key) or not doc.get('title'):
            continue
        title = releases.plain(doc['title'])
        artist = releases.plain(doc.get('creator'))
        cover = releases.ARCHIVE + '/services/img/' + key
        item = dict(id=source + ':' + key, source=source, title=title)
        if books:
            item.update(
                coverSmall=cover,
                authors=[dict(name=artist)] if artist else [],
                firstPublishYear=doc.get('year'),
                description=releases.plain(doc.get('description'))[:2500],
            )
        else:
            info = [
                artist,
                str(doc.get('date') or '')[:10],
                releases.plain(doc.get('venue')),
                releases.plain(doc.get('coverage')),
            ]
            item.update(
                cover=cover,
                artist=artist,
                kind='album',
                subtitle=' · '.join(dict.fromkeys(filter(None, info))),
            )
        rows.append(item)
    total = int(data.get('numFound', 0))
    return dict(
        items=rows,
        total=total,
        next=str(offset + 40) if offset + 40 < min(total, 10000) else '',
    )


def books(query, filters, offset, years):
    if filters.get('scans'):
        return archive('audiobooks', query, offset, filters, years)
    items = directory('audiobook', query)
    return dict(items=items, next='', total=len(items))


def duration(value):
    try:
        seconds = 0
        for part in str(value).split(':'):
            seconds = 60 * seconds + float(part)
        return round(seconds) if 0 < seconds < 864000 else 0
    except ValueError:
        return 0


def recordings(item):
    source = item['source']
    prefix, _, key = item['id'].partition(':')
    if (
        prefix != source
        or source not in SOURCES
        or not releases.IDENTIFIER.fullmatch(key)
    ):
        raise MusicError('Invalid audio collection.')
    common = dict(
        source=source,
        kind='song',
        collection=item['id'],
        cover=item.get('cover') or item.get('coverSmall', ''),
        artist=item['title'],
    )
    tracks = []
    if source == 'podcasts':
        for row in apple('podcast', show=key):
            url = safe_url(row.get('episodeUrl'))
            if (
                row.get('episodeContentType') != 'audio'
                or not url
                or not row.get('trackId')
            ):
                continue
            tracks.append(
                dict(
                    common,
                    id='episode:' + str(row['trackId']),
                    title=row.get('trackName') or item['title'],
                    subtitle=(row.get('releaseDate') or '')[:10],
                    duration=round((row.get('trackTimeMillis') or 0) / 1000),
                    uri=url,
                )
            )
        return tracks
    data = releases.request(releases.ARCHIVE + '/metadata/' + key + '/files', {})
    files = {}
    for row in data.get('result', []):
        name = row.get('name', '')
        if (
            not name.lower().endswith('.mp3')
            or str(row.get('private')).lower() == 'true'
            or any(v in ('', '.', '..') for v in name.split('/'))
        ):
            continue
        original = row.get('original') or name
        prev = files.get(original)
        if (
            not prev
            or row.get('source') == 'original'
            or (prev.get('source') != 'original' and prev['name'].endswith('_64kb.mp3'))
        ):
            files[original] = row

    def number(value):
        match = re.match(r'\d+', str(value))
        return int(match[0]) if match else 0

    numbered = all(number(f.get('track')) for f in files.values())

    def order(f):
        natural = [
            int(v) if v.isdecimal() else v.casefold()
            for v in re.split(r'(\d+)', f['name'])
        ]
        return number(f.get('disc')), number(f.get('track')) if numbered else 0, natural

    for index, row in enumerate(sorted(files.values(), key=order), 1):
        name = row['name']
        title = row.get('title') or (
            f'Chapter {index}' if source == 'audiobooks' else name[:-4]
        )
        tracks.append(
            dict(
                common,
                id=item['id'] + ':' + name,
                title=title,
                subtitle=f'{index} · ' + item['title'],
                duration=duration(row.get('length')),
                uri=releases.ARCHIVE + '/download/' + key + '/' + quote(name),
            )
        )
    return tracks


@lru_cache(maxsize=1)
def cache():
    return JsonCache('listening', limit=120)


def browse(args):
    source = args['source']
    query = args.get('query', '').strip()
    offset = args.get('offset', 0)
    if source not in SOURCES:
        raise MusicError('Unknown audio source.')
    try:
        if args.get('item'):
            item = args['item']
            if source != item.get('source'):
                raise MusicError('Invalid catalogue selection.')
            if source == 'podcasts':
                rows = recordings(item)
            else:
                # Cache only normalized public Archive tracks, never podcast enclosures.
                rows = cache().load(
                    'recordings:' + item['id'],
                    0 if args.get('refresh') else 21600,
                    lambda: recordings(item),
                )
            return dict(songs=annotate(rows))
        if args.get('favorites'):
            with database() as db:
                rows = [
                    json.loads(row[0])
                    for row in db.execute(
                        'SELECT value FROM favorites WHERE source=? ORDER BY rowid DESC',
                        (source,),
                    )
                ]
            result = dict(
                items=[
                    row
                    for row in rows
                    if query.casefold()
                    in (row['title'] + ' ' + row.get('artist', '')).casefold()
                ]
            )
        else:

            def fetch():
                if source == 'podcasts':
                    return dict(items=directory('podcast', query))
                page = archive(source, query, offset, {}, ('', ''))
                if source == 'audiobooks':
                    page['items'] = [
                        dict(
                            id=b['id'],
                            source=source,
                            kind='album',
                            title=b['title'],
                            cover=b['coverSmall'],
                            subtitle=', '.join(a['name'] for a in b['authors']),
                        )
                        for b in page['items']
                    ]
                return page

            result = cache().load(
                json.dumps([country(), source, query, offset]),
                0 if args.get('refresh') else 1800,
                fetch,
            )
        return result | dict(items=annotate(result['items']))
    except releases.ReleaseError as error:
        raise MusicError(str(error)) from None
