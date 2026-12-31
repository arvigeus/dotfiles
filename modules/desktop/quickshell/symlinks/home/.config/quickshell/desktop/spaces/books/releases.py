"""Public scans and English manga releases for the Books catalogue."""

import html
from http.client import HTTPException
import json
import re
import unicodedata
from urllib.parse import quote, urlencode
from urllib.request import Request

from integrations.command import safe_url
from spaces.movies.provider_http import open_provider

ARCHIVE = 'https://archive.org'
DEX = 'https://api.mangadex.org'
SHELVES = {'comics': 'comics', 'periodicals': 'magazine_rack'}
IDENTIFIER = re.compile(r'[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,249}')
UUID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', re.I)


class ReleaseError(Exception):
    pass


def serial(book):
    source = book.get('source')
    prefix, _, value = str(book.get('id', '')).partition(':')
    if source in ('appleaudio', 'audiobooks'):
        return prefix == source and bool(IDENTIFIER.fullmatch(value))
    if source == 'anilist':
        return prefix == 'manga' and bool(re.fullmatch('[0-9]{1,12}', value))
    return source in SHELVES and prefix == source and bool(IDENTIFIER.fullmatch(value))


def request(url, params):
    name = (
        'Apple'
        if url.startswith('https://itunes.apple.com/')
        else 'Internet Archive'
        if url.startswith(ARCHIVE)
        else 'MangaDex'
    )
    req = Request(
        url + '?' + urlencode(params, doseq=True),
        headers={
            'User-Agent': 'QuickshellDesktop/1.0 (Books)',
            'Accept': 'application/json',
        },
    )
    try:
        with open_provider(
            req, timeout=12, error_type=ReleaseError, name=name
        ) as response:
            body = response.read(8_000_001)
        if len(body) <= 8_000_000:
            result = json.loads(body)
            if isinstance(result, dict):
                return result
    except (ValueError, OSError, HTTPException):
        pass
    raise ReleaseError(f'{name} could not load this list.')


def plain(value):
    if isinstance(value, list):
        value = ', '.join(map(str, value))
    return html.unescape(re.sub('<[^>]*>', ' ', str(value or ''))).strip()


def quoted(value):
    return '"' + re.sub(r'[\\"]', ' ', value) + '"'


def search(terms, fields, page, size, order):
    params = dict(
        q=' AND '.join(['mediatype:texts', '-access-restricted-item:true', *terms]),
        output='json',
        rows=size,
        page=page,
    )
    params['fl[]'] = ['identifier', 'title', *fields]
    if order:
        params['sort[]'] = [order, 'identifier asc']
    data = request(ARCHIVE + '/advancedsearch.php', params).get('response') or {}
    if not isinstance(data.get('docs'), list):
        raise ReleaseError('Internet Archive returned an invalid search result.')
    docs = [
        row
        for row in data['docs']
        if isinstance(row, dict)
        and row.get('title')
        and IDENTIFIER.fullmatch(str(row.get('identifier') or ''))
    ]
    return docs, int(data.get('numFound') or 0)


def browse(query, filters, offset, size, years):
    source = filters['shelf']
    terms = ['collection:' + SHELVES[source]]
    if query:
        field = {'title': 'title:', 'author': 'creator:', 'subject': 'subject:'}.get(
            filters.get('searchBy'), ''
        )
        terms.append(field + quoted(query))
    for field in ('language', 'subject'):
        if filters.get(field):
            terms.append(field + ':' + quoted(filters[field]))
    low, high = years
    if low or high:
        terms.append(f'year:[{low or "*"} TO {high or "*"}]')
    order = {
        'oldest': 'date asc',
        'newest': 'date desc',
        'trending': 'downloads desc',
    }.get(filters.get('sort'), '' if query else 'downloads desc')
    docs, total = search(
        terms,
        ['creator', 'year', 'description', 'date'],
        offset // size + 1,
        size,
        order,
    )
    items = []
    for doc in docs:
        identifier = doc['identifier']
        creator = plain(doc.get('creator'))
        items.append(
            dict(
                id=source + ':' + identifier,
                source=source,
                scanId=identifier,
                title=plain(doc['title']),
                authors=[dict(name=creator)] if creator else [],
                firstPublishYear=doc.get('year') or str(doc.get('date') or '')[:4],
                description=plain(doc.get('description'))[:3000],
                coverSmall=ARCHIVE + '/services/img/' + identifier,
            )
        )
    return dict(
        items=items,
        total=total,
        next=str(offset + size) if offset + size < min(total, 10000) else '',
    )


def part(title):
    # Only a terminal number or date can identify a sibling scan.
    date = re.fullmatch(
        r'(.+?)[ _]+\(?(1[89]\d\d|20\d\d)[-_]?(0[1-9]|1[0-2])\)?(?:\s*\([^()]+\))*',
        title,
    )
    if date:
        return date[1], 'Date', date[2] + '-' + date[3]
    title = re.sub(r'\s+\((?:18|19|20)\d\d\)$', '', title)
    match = re.fullmatch(
        r'(.+?)[\s_-]+(?:(chapter|ch|issue|no|vol(?:ume)?|v)\.?\s*)?#?\s*(\d{1,4}(?:\.\d+)?)',
        title,
        re.I,
    )
    if not match or re.search(r'\d+\s*[-–]\s*\d+$', title):
        return None
    tag = (match[2] or '').lower()
    if not tag and 1800 <= float(match[3]) <= 2200:
        return None
    unit = (
        'Chapter'
        if tag.startswith('ch')
        else 'Volume'
        if tag.startswith('v')
        else 'Issue'
    )
    return match[1], unit, str(float(match[3])).removesuffix('.0')


def series(book):
    parsed = part(book['title']) if book['source'] in SHELVES else None
    return parsed[0] if parsed else book['title']


def normalize(title):
    return ' '.join(
        re.sub(r'[\W_]', ' ', unicodedata.normalize('NFKC', title).casefold()).split()
    )


def scan(identifier, title):
    parsed = part(title)
    unit, number = parsed[1:] if parsed else ('Scan', '')
    return dict(
        unit=unit,
        number=number,
        title=title,
        source='Internet Archive',
        url=ARCHIVE + '/details/' + identifier,
    )


def collection(book):
    identifier = book['id'].split(':')[1]
    data = request(ARCHIVE + '/metadata/' + identifier, {})
    if not isinstance(data.get('files'), list):
        raise ReleaseError('Internet Archive could not load the file list.')
    if (
        str((data.get('metadata') or {}).get('access-restricted-item')).lower()
        == 'true'
    ):
        return []
    scans = {}
    for file in data['files']:
        if not isinstance(file, dict) or not isinstance(file.get('name'), str):
            continue
        name = file['name']
        if (
            not name.endswith(('_jp2.zip', '.pdf'))
            or str(file.get('private')).lower() == 'true'
        ):
            continue
        if any(piece in ('', '.', '..') for piece in name.split('/')):
            continue
        reader = name.endswith('_jp2.zip')
        stem = name[:-8] if reader else name[:-4]
        if stem in scans and not reader:
            continue
        title = stem.replace('_', ' ').strip()
        row = scan(identifier, title)
        path = (
            '/details/' + identifier + '/' + quote(stem)
            if reader
            else '/download/' + identifier + '/' + quote(name)
        )
        scans[stem] = row | dict(url=ARCHIVE + path)
    if len(scans) < 2:
        return [scan(identifier, book['title'])]
    return list(scans.values())


def discover(book):
    names = {normalize(name) for name in (series(book), book.get('romaji')) if name}
    names = sorted(name for name in names if len(name) >= 3)
    if not names:
        return []
    terms = [
        'imagecount:[1 TO *]',
        '(' + ' OR '.join('title:' + quoted(name) for name in names) + ')',
    ]
    if book['source'] == 'anilist':
        terms.append('language:eng')
    rows = []
    for page in range(1, 6):
        docs, total = search(terms, [], page, 200, 'downloads desc')
        for doc in docs:
            title = plain(doc['title'])
            parsed = part(title)
            if parsed and normalize(parsed[0]) in names:
                rows.append(scan(doc['identifier'], title))
        if page * 200 >= total:
            break
    return rows


def dex_page(path, params):
    data = request(DEX + path, params)
    if not isinstance(data.get('data'), list) or not all(
        isinstance(row, dict)
        and isinstance(row.get('attributes'), dict)
        and isinstance(row.get('id'), str)
        for row in data['data']
    ):
        raise ReleaseError('MangaDex returned an invalid list.')
    return data


def manga(book):
    target = book['id'].split(':')[1]
    for title in dict.fromkeys([book['title'], book.get('romaji')]):
        if not title:
            continue
        hits = dex_page('/manga', dict(title=title, limit=30))['data']
        identifier = next(
            (
                hit['id']
                for hit in hits
                if UUID.fullmatch(hit.get('id', ''))
                and str((hit['attributes'].get('links') or {}).get('al')) == target
            ),
            None,
        )
        if identifier:
            break
    else:
        return []
    rows = {}
    for offset in range(0, 10000, 500):
        page = dex_page(
            '/manga/' + identifier + '/feed',
            {
                'limit': 500,
                'offset': offset,
                'translatedLanguage[]': 'en',
                'order[volume]': 'asc',
                'order[chapter]': 'asc',
                'includeExternalUrl': 1,
            },
        )
        for item in page['data']:
            attrs = item['attributes']
            chapter = item['id']
            if not UUID.fullmatch(chapter) or attrs.get('translatedLanguage') != 'en':
                continue
            external = safe_url(attrs.get('externalUrl'))
            if attrs.get('externalUrl') and not external.startswith('https://'):
                continue
            if not external and not attrs.get('pages'):
                continue
            volume = str(attrs.get('volume') or '')
            number = str(attrs.get('chapter') or '')
            key = (volume, number or chapter)
            if key in rows and (not rows[key]['external'] or external):
                continue
            rows[key] = dict(
                unit='Chapter',
                volume=volume,
                number=number,
                external=bool(external),
                title=attrs.get('title') or ('' if number else 'One-shot'),
                source='MangaDex',
                url=external or 'https://mangadex.org/chapter/' + chapter,
            )
        if offset + 500 >= page.get('total', 0):
            break
    return list(rows.values())


def merge(rows):
    """Keep volume restarts distinct, prefer catalogue entries and bound inferred gaps."""
    groups = {}
    chapters = set()
    for row in rows:
        unit = row['unit']
        number = row['number']
        group = groups.setdefault(unit, {})
        if unit == 'Chapter':
            if row['source'] == 'Internet Archive' and number in chapters:
                continue
            chapters.add(number)
        group.setdefault((row.get('volume', ''), number or row['url']), row)
    result = []
    for unit, group in groups.items():
        entries = list(group.values())
        numbers = [row['number'] for row in entries]
        numeric = all(re.fullmatch(r'\d{1,5}(?:\.\d+)?', n) for n in numbers)
        if unit == 'Date':
            entries.sort(key=lambda row: row['number'])
        elif numeric and len(set(numbers)) == len(numbers):
            known = {int(n) for n in numbers if n.isdecimal()}
            if len(known) > 1 and max(known) - min(known) <= 500:
                for n in range(min(known), max(known)):
                    if n not in known:
                        entries.append(
                            dict(
                                unit=unit,
                                number=str(n),
                                title='',
                                source='Search',
                                url='',
                            )
                        )
            entries.sort(key=lambda row: float(row['number']))
        elif unit != 'Chapter':
            entries.sort(key=lambda row: float(row['number'] or 0))
        for row in entries:
            number = row['number']
            label = number if unit == 'Date' else (unit + ' ' + number).strip()
            if row.get('volume'):
                label = 'Vol. ' + row['volume'] + ' · ' + label
            result.append(row | dict(label=label))
    return result


def listing(store, book, refresh):
    if not serial(book):
        raise ReleaseError('Choose a comic, periodical or manga.')
    rows = []
    warnings = []
    sources = (
        [manga, discover] if book['source'] == 'anilist' else [collection, discover]
    )
    for source in sources:
        key = 'releases:' + source.__name__ + ':' + book['id']
        items = None if refresh else store.get_cache(key, 21600)
        if items is None:
            try:
                items = store.put_cache(key, source(book))
            except ReleaseError as error:
                items = store.get_cache(key)
                warnings.append(
                    str(error) + (' Showing saved results.' if items else '')
                )
        if source is collection and items is None:
            items = [scan(book['id'].split(':')[1], book['title'])]
        rows.extend(items or [])
    return dict(items=merge(rows), series=series(book), warning=' '.join(warnings))
