"""Exchange selected public library records with Lurkle. Imports preview by default."""

import argparse
import json
import os
from pathlib import Path
import sys
import re
import uuid
from collections import Counter
from urllib.parse import urlsplit

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / 'modules/desktop/quickshell/symlinks/home/.config/quickshell/desktop'
    ),
)
from integrations.command import safe_url
from spaces.radio import ambient, favorites
from spaces.radio.storage import atomic_json
from spaces.television.backend import TelevisionBackend, clean_channel
from spaces.movies.backend import Backend
from spaces.books.backend import BooksBackend
from spaces.games.backend import GamesBackend
from spaces.music import listening

ROOT = (
    Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    / 'quickshell/desktop/spaces'
)
SPACES = ('movies', 'series', 'books', 'games', 'radio', 'television', 'music')
SECTIONS = ('favorites', 'links', 'games')
BOOK = r'OL[0-9]+W|manga-[1-9][0-9]{0,11}|(?:comics|periodicals|audiobooks)-[\w-][\w.-]*|appleaudio-[A-Z]{2}-[1-9][0-9]{0,15}'


def require(condition):
    if not condition:
        raise ValueError('Unsupported library entry')


def https(url):
    return safe_url(url) if str(url).startswith('https://') else ''


def field(row, key):
    value = row.get(key, '')
    require(isinstance(value, str))
    return value.strip()


def ref_for(slug):
    if re.fullmatch('tt[0-9]+', slug):
        return dict(source='imdb', id=slug)
    match = re.fullmatch('(?:(anime|tmdb)-)?([1-9][0-9]{0,14})', slug)
    require(match)
    return dict(source=match[1] or 'tvmaze', id=int(match[2]))


def slug_for(ref):
    source = ref['source']
    prefix = {'imdb': '', 'tvmaze': '', 'anime': 'anime-', 'tmdb': 'tmdb-'}[source]
    slug = prefix + str(ref['id'])
    require(ref_for(slug) == ref)
    return slug


def video_rows(space, db):
    with db.db() as con:
        rows = con.execute('SELECT id,value FROM personal').fetchall()
    for key, value in rows:
        personal = json.loads(value)
        t = db.get('title:' + key)
        if not t:
            continue
        slug = (
            key.replace('mal:', 'anime-')
            .replace('tvmaze:', '')
            .replace('tmdb:movie:', 'tmdb-')
            .replace('tmdb:tv:', 'tmdb-')
        )
        try:
            ref = ref_for(slug)
        except ValueError:
            continue
        ids = {
            k: t[k]
            for k in ('tmdbId', 'malId', 'anilistId')
            if type(t.get(k)) is int and t[k] > 0
        }
        if re.fullmatch('tt[0-9]+', t.get('imdbId') or ''):
            ids['imdbId'] = t['imdbId']
        if personal.get('favorite'):
            yield (
                'favorites',
                dict(
                    kind='title',
                    space=space,
                    ref=ref,
                    name=t['title'],
                    year=str(t.get('year') or ''),
                    art=t.get('poster') or '',
                    overview=t.get('overview') or '',
                    **ids,
                ),
            )
        if https(personal.get('url')):
            yield (
                'links',
                dict(
                    space=space,
                    key=space + '/' + slug,
                    title=t['title'],
                    name='Web link',
                    url=personal['url'],
                    **ids,
                ),
            )


def book_row(b):
    key = b['id'].replace(':', '-', 1)
    link = https(b.get('storeUrl'))
    if key.startswith('appleaudio-'):
        region = urlsplit(link).path.split('/')[1:2]
        if not region or not re.fullmatch('[a-zA-Z]{2}', region[0]):
            return
        key = 'appleaudio-' + region[0].upper() + '-' + key[11:]
    if not re.fullmatch(BOOK, key, re.ASCII):
        return
    row = dict(
        kind='book',
        space='books',
        id=key,
        name=b['title'],
        author=', '.join(a['name'] for a in b.get('authors', [])),
        art=b.get('coverSmall') or '',
        year=str(b.get('firstPublishYear') or ''),
        romaji=b.get('romaji') or '',
    )
    if link:
        row['link'] = link
    return row


def broadcast(space, b):
    radio = space == 'radio'
    streams = []
    for s in favorites.variants(b) if radio else b['streams']:
        url = safe_url(s.get('url_resolved') or s.get('url'))
        if url and not s.get('user_agent') and not s.get('referrer'):
            streams.append(
                dict(
                    url=url,
                    label=s.get('codec') or s.get('quality') or 'Stream',
                    feed=s.get('feed', ''),
                )
            )
    if not streams:
        return
    country = b.get('countrycode') or b.get('country', '')
    if radio:
        host = urlsplit(
            safe_url(b.get('homepage'))
            or safe_url(b.get('favicon'))
            or streams[0]['url']
        ).hostname
        name = re.sub(
            r'[^\w]+',
            ' ',
            re.sub('[’‘\'"\x60]', '', b['name'].lower()).replace('&', ' and '),
        ).strip()
        key = '|'.join([country, name, host.removeprefix('www.')])
    else:
        key = b['id']
    row = dict(
        kind='broadcast',
        space=space,
        id=key,
        name=b['name'],
        country=country,
        details=b.get('tags') or country or space.title(),
        streams=streams,
        art=safe_url(b.get('favicon') or b.get('logo')),
    )
    link = safe_url(b.get('homepage') or b.get('website'))
    if link:
        row['link'] = link
    return row


def audio_rows():
    with listening.database() as db:
        rows = db.execute('SELECT value FROM favorites').fetchall()
    for (value,) in rows:
        item = json.loads(value)
        source, _, key = item['id'].partition(':')
        row = dict(
            space='music',
            id=key,
            name=item['title'],
            art=item.get('cover', ''),
            artist=item.get('artist', ''),
        )
        if source == 'podcasts' and re.fullmatch('[1-9][0-9]{0,15}', key):
            yield dict(row, kind='podcast')
        elif source == 'concerts' and re.fullmatch(r'[\w-][\w.-]*', key, re.ASCII):
            yield dict(
                row,
                kind='concert',
                id='archive-' + key,
                parts=[dict(name='', url='https://archive.org/details/' + key)],
            )
        elif (
            source == 'episode'
            and key.isascii()
            and key.isdigit()
            and https(item.get('uri'))
        ):
            yield dict(
                row,
                kind='episode',
                url=item['uri'],
                durationMs=int(item.get('duration') or 0) * 1000,
            )


def export(space):
    if space in ('movies', 'series'):
        yield from video_rows(space, Backend(data=ROOT / space))
    elif space == 'games':
        for game in GamesBackend().handle(dict(op='web_games'))['items']:
            url = https(game['webUrl'])
            if url:
                yield (
                    'games',
                    dict(
                        system='Web',
                        id=str(uuid.uuid5(uuid.NAMESPACE_URL, url)),
                        title=game['title'],
                        url=url,
                        favorite=game['favorite'],
                    ),
                )
    elif space == 'books':
        for book in BooksBackend()._stored_favorites():
            if row := book_row(book):
                yield 'favorites', row
    elif space == 'music':
        for row in audio_rows():
            yield 'favorites', row
    else:
        if space == 'radio':
            for mix in ambient.mixes(ROOT / space)['items']:
                yield (
                    'favorites',
                    dict(
                        space='radio',
                        kind='mix',
                        name=mix['name'],
                        levels=mix['levels'],
                        online=mix['online'],
                    ),
                )
            records = favorites.FavoritesStore().read()
        else:
            records = TelevisionBackend().favorites()
        for b in records:
            if row := broadcast(space, b):
                yield 'favorites', row


def video_change(db, space, row, section, name):
    kind = 'movie' if space == 'movies' else 'tv'
    if section == 'links':
        prefix, slug = row['key'].split('/', 1)
        require(prefix == space and https(row['url']))
        ref = ref_for(slug)
        values = dict(url=row['url'])
    else:
        require(row['kind'] == 'title')
        ref = row['ref']
        slug_for(ref)
        values = dict(favorite=True)
    source = ref['source']
    key = str(ref['id'])
    identifier = {
        'imdb': key,
        'tmdb': f'tmdb:{kind}:{key}',
        'anime': 'mal:' + key,
        'tvmaze': 'tvmaze:' + key,
    }[source]
    title = dict(
        id=identifier,
        kind=kind,
        title=name,
        poster=safe_url(row.get('art')),
        overview=field(row, 'overview'),
        year=field(row, 'year'),
    )
    for k in ('tmdbId', 'malId', 'anilistId'):
        if type(row.get(k)) is int and 0 < row[k] < 10**15:
            title[k] = row[k]
    if source == 'anime':
        title['malId'] = int(key)
    if source == 'tmdb':
        title['tmdbId'] = int(key)
    if source == 'imdb':
        title['imdbId'] = key
    elif source != 'anime' and re.fullmatch('tt[0-9]+', field(row, 'imdbId')):
        title['imdbId'] = row['imdbId']
    canonical = db.canonical(title.get('imdbId', identifier))
    existing = db.get('title:' + canonical)
    if existing:
        title = existing
    return (
        (section, canonical),
        bool(db.personal(canonical).get(next(iter(values)))),
        lambda: db.save(dict(title=title, values=values)),
    )


def book_record(row, name):
    key = row['id']
    require(re.fullmatch(BOOK, key, re.ASCII))
    source, _, value = key.partition('-')
    book = dict(
        id=key,
        title=name,
        authors=[dict(name=field(row, 'author'))] if field(row, 'author') else [],
        coverSmall=safe_url(row.get('art')),
        romaji=field(row, 'romaji'),
        firstPublishYear=field(row, 'year'),
    )
    if source == 'appleaudio':
        value = value[3:]
        book['storeUrl'] = https(row.get('link'))
        require(book['storeUrl'])
    if value:
        book.update(
            id=source + ':' + value, source='anilist' if source == 'manga' else source
        )
    return book


def audio_record(row, name):
    item = dict(title=name, artist=field(row, 'artist'), cover=safe_url(row.get('art')))
    key = row['id']
    if row['kind'] == 'concert':
        require(re.fullmatch(r'archive-[\w-][\w.-]*', key, re.ASCII))
        return dict(
            item,
            id='concerts:' + key[8:],
            source='concerts',
            kind='album',
            subtitle=item['artist'],
        )
    if row['kind'] == 'episode':
        require(re.fullmatch('[0-9]+', key) and https(row['url']))
        return dict(
            item,
            id='episode:' + key,
            source='podcasts',
            kind='song',
            uri=row['url'],
            duration=round(row.get('durationMs', 0) / 1000),
            subtitle=field(row, 'album'),
        )
    require(row['kind'] == 'podcast' and re.fullmatch('[1-9][0-9]{0,15}', key))
    return dict(
        item,
        id='podcasts:' + key,
        source='podcasts',
        kind='album',
        subtitle=item['artist'],
    )


def channel(row, name):
    require(row['kind'] == 'broadcast' and field(row, 'id'))
    streams = row['streams']
    require(isinstance(streams, list) and 0 < len(streams) <= 512)
    items = []
    for s in streams:
        url = safe_url(s['url'])
        require(url)
        items.append(dict(url=url, quality=field(s, 'label'), feed=field(s, 'feed')))
    link = safe_url(row.get('link'))
    art = safe_url(row.get('art'))
    country = field(row, 'country')
    if row['space'] == 'television':
        return clean_channel(
            dict(
                id=row['id'],
                name=name,
                streams=items,
                country=country,
                website=link,
                logo=art,
            )
        )
    require(len(items) <= 100)
    variants = [
        dict(
            name=name,
            stationuuid=str(uuid.uuid5(uuid.NAMESPACE_URL, s['url'])),
            url=s['url'],
            url_resolved=s['url'],
            codec=s['quality'],
            source='library',
            homepage=link,
            favicon=art,
            country=country,
        )
        for s in items
    ]
    return dict(variants[0], variants=variants)


def importer(space, rows, apply):
    seen = set()
    urls = set()
    counts = Counter()
    if space in ('movies', 'series'):
        db = Backend(data=ROOT / space)
    elif space == 'books':
        db = BooksBackend()
        seen.update(db._favorite_ids())
    elif space == 'games':
        db = GamesBackend()
        seen.update(g['webUrl'] for g in db.handle(dict(op='web_games'))['items'])
    elif space == 'music':
        with listening.database() as con:
            seen.update(k for (k,) in con.execute('SELECT id FROM favorites'))
    else:
        if space == 'radio':
            db = favorites.FavoritesStore()
            records = db.read()
            for m in ambient.mixes(ROOT / space)['items']:
                seen.update([m['name'], ambient.identity(m)])
            for b in records:
                urls.update(favorites.urls(b))
        else:
            records = TelevisionBackend().favorites()
            seen.update(b['id'] for b in records)
        original = len(records)
    for section, row in rows:
        try:
            name = field(
                row, 'name' if section in ('favorites', 'concerts') else 'title'
            )
            require(name)
            if space in ('movies', 'series'):
                key, duplicate, save = video_change(db, space, row, section, name)
                if duplicate:
                    seen.add(key)
            elif space == 'games':
                require(
                    section == 'games' and row['system'] == 'Web' and len(name) <= 180
                )
                key = https(row['url'])
                require(key)

                def save():
                    game = db.handle(dict(op='web_save', url=key, title=name))
                    if row.get('favorite') is True:
                        db.set_favorite(dict(gameId=game['id'], favorite=True))
            elif space == 'books':
                require(row['kind'] == 'book')
                item = book_record(row, name)
                key = item['id']

                def save():
                    db._save_favorite(item, True)
            elif space == 'music':
                item = audio_record(row, name)
                key = item['id']

                def save():
                    listening.favorite(item, True)
            elif space == 'radio' and row['kind'] == 'mix':
                mix = ambient.normalize(row)
                identity = ambient.identity(mix)
                key = identity if identity in seen else name
                if key not in seen:
                    seen.add(identity)

                def save():
                    ambient.mixes(ROOT / space, mix)
            else:
                item = channel(row, name)
                key = row['id']
                if space == 'radio':
                    streams = favorites.urls(item)
                    if streams & urls:
                        seen.add(key)
                    elif key not in seen:
                        urls.update(streams)
                if key not in seen:
                    require(len(records) < 1000)
                    records.append(item)
                save = None
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            counts['unsupported'] += 1
            continue
        if key in seen:
            counts['duplicates'] += 1
            continue
        seen.add(key)
        if apply and save:
            save()
        counts['added' if apply else 'new'] += 1
    if apply and space in ('radio', 'television') and len(records) > original:
        if space == 'radio':
            db.save(records)
        else:
            atomic_json(ROOT / space / 'favorites.json', records)
    print(space, dict(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['import', 'export'])
    parser.add_argument('file', type=Path)
    parser.add_argument('--only', choices=SPACES, nargs='+')
    parser.add_argument(
        '--apply',
        action='store_true',
        help='Add new entries. Existing records take priority.',
    )
    args = parser.parse_args()
    spaces = list(dict.fromkeys(args.only or SPACES))
    if args.action == 'export':
        if args.apply:
            parser.error('--apply is for import only')
        doc = dict(format='lurkle.backup', version=2, favorites=[], links=[], games=[])
        for space in spaces:
            for section, row in export(space):
                doc[section].append(row)
        data = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode()
        if len(data) > 1000000:
            parser.error('Over 1 MB. Export fewer Spaces with --only.')
        with open(args.file, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as out:
            out.write(data)
        print({k: len(doc[k]) for k in SECTIONS})
        return
    with args.file.open('rb') as f:
        data = f.read(1000001)
    if len(data) > 1000000:
        parser.error('File exceeds 1 MB.')
    doc = json.loads(data)
    if not isinstance(doc, dict) or (doc.get('format'), doc.get('version')) not in [
        ('lurkle.backup', 2),
        ('lurkle.providers', 1),
    ]:
        parser.error('Expected a Lurkle backup v2 or provider list v1.')
    groups = {s: [] for s in spaces}
    for section in (*SECTIONS, 'concerts'):
        rows = doc.get(section, [])
        if not isinstance(rows, list):
            parser.error('Invalid library section.')
        for row in rows:
            if not isinstance(row, dict):
                parser.error('Invalid library row.')
            if section == 'concerts' and row.get('kind') != 'concert':
                parser.error('Invalid concert entry.')
            space = 'games' if section == 'games' else row.get('space')
            if (
                isinstance(space, str)
                and space in groups
                and (section != 'links' or space in ('movies', 'series'))
            ):
                groups[space].append((section, row))
    if not args.apply:
        print('Preview only. Use --apply to add new records.')
    for space, rows in groups.items():
        if rows:
            importer(space, rows, args.apply)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
