#!/usr/bin/env python3
"""Books metadata, generic command offers, and persistence boundary."""

import hashlib
import json
import math
import os
import re
import signal
import shutil
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from spaces.movies.provider_http import open_provider
from integrations import private
from spaces.books import releases
from spaces.books.providers import CommandProviders, normalize_result
from spaces.movies.local import (
    BOOK_EXTENSIONS,
    LocalLibrary,
    cleanup_transfers,
    destination,
)
from spaces.books.jobs import Jobs, check_cancelled, progress
from integrations.providers import ProviderError, native, registry, external_link
from spaces.movies.worker import serve

ROOT = (
    Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    / 'quickshell/desktop/spaces/books'
)
CONFIG = ROOT / 'books.json'
DATA = (
    Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    / 'quickshell/desktop/spaces/books'
)
CACHE = (
    Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
    / 'quickshell/desktop/spaces/books'
)
BASE = 'https://openlibrary.org'
PAGE_SIZE = 40
EDITION_PAGE_SIZE = 24
CATALOGUE_TTL = 6 * 60 * 60
SEARCH_TTL = 24 * 60 * 60
DETAIL_TTL = 30 * 24 * 60 * 60
CACHE_RETENTION = 90 * 24 * 60 * 60
TRANSFER_DEADLINE = 30 * 60
# Directories older than any live transfer were left by a killed worker.
STAGING_GRACE = 10 * 60
EDITION_MATCH_PAGES = 3
ANONYMOUS_INTERVAL = 1.02
IDENTIFIED_INTERVAL = 0.36
FIELDS = ','.join(
    (
        'key',
        'title',
        'author_name',
        'author_key',
        'first_publish_year',
        'cover_i',
        'cover_edition_key',
        'edition_count',
        'subject',
        'ratings_average',
        'ratings_count',
        'language',
        'ebook_access',
        'has_fulltext',
        'ia',
        'isbn',
    )
)
WORK_ID = re.compile(r'^(?:/works/)?(OL\d+W)$')
AUTHOR_ID = re.compile(r'^(?:/authors/)?(OL\d+A)$')
# Pacing is per process: the torrent worker builds a backend for each scan lookup.
_pace_lock = threading.Lock()
_last_request = 0.0


class BooksError(Exception):
    """A concise, safe error suitable for display in the UI."""


def _text(value):
    if isinstance(value, dict):
        value = value.get('value') or value.get('name') or ''
    if isinstance(value, list):
        return ' '.join(filter(None, (_text(part) for part in value))).strip()
    return str(value).strip() if value is not None else ''


def _items(value):
    return value if isinstance(value, list) else []


def _image_id(*values):
    """The first real Open Library image ID; the API marks removed images -1."""
    for value in values:
        if isinstance(value, bool):
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return str(number)
    return ''


def _pace(interval):
    global _last_request
    with _pace_lock:
        wait = _last_request + interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _merge_authors(*groups):
    """Merge sparse Work author references without losing their stable IDs."""
    authors = []
    for group in groups:
        for author in _items(group):
            if not isinstance(author, dict):
                continue
            raw_id = author.get('id') or author.get('key') or ''
            match = AUTHOR_ID.fullmatch(str(raw_id))
            identifier = match.group(1) if match else ''
            name = _text(author.get('name'))
            if not identifier and not name:
                continue
            normalized_name = ' '.join(name.casefold().split())
            existing = next(
                (
                    candidate
                    for candidate in authors
                    if (
                        (identifier and candidate['id'] == identifier)
                        or (
                            normalized_name
                            and ' '.join(candidate['name'].casefold().split())
                            == normalized_name
                            and (
                                not identifier
                                or not candidate['id']
                                or candidate['id'] == identifier
                            )
                        )
                    )
                ),
                None,
            )
            if existing is None:
                authors.append({'id': identifier, 'name': name})
                continue
            if identifier and not existing['id']:
                existing['id'] = identifier
            if name and not existing['name']:
                existing['name'] = name
    return authors


def escape_search_term(value):
    """Keep free-text input literal within Open Library's Lucene query syntax."""
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r'\\\1', str(value or ''))


def work_id(value):
    match = WORK_ID.fullmatch(str(value or ''))
    if not match:
        raise BooksError('This selection does not have a valid Open Library Work ID.')
    return match.group(1)


def author_id(value):
    match = AUTHOR_ID.fullmatch(str(value or ''))
    if not match:
        raise BooksError('This author does not have a valid Open Library ID.')
    return match.group(1)


def cover_urls(cover_id='', edition_id=''):
    if cover_id:
        key, value = 'id', str(cover_id)
    elif edition_id:
        key, value = 'olid', str(edition_id)
    else:
        return '', ''
    encoded = urllib.parse.quote(value, safe='')
    base = f'https://covers.openlibrary.org/b/{key}/{encoded}'
    return base + '-M.jpg?default=false', base + '-L.jpg?default=false'


def normalize_work(doc):
    """Return the small, stable Work record used by catalogue delegates."""
    doc = doc if isinstance(doc, dict) else {}
    if doc.get('source') == 'provider':
        return None
    key = doc.get('key') or doc.get('id') or ''
    match = WORK_ID.fullmatch(str(key))
    if not match:
        return None

    raw_names = _items(doc.get('author_name'))
    raw_keys = _items(doc.get('author_key'))
    authors = []
    for index, value in enumerate(raw_names):
        name = _text(value)
        key_value = raw_keys[index] if index < len(raw_keys) else ''
        key_match = AUTHOR_ID.fullmatch(str(key_value or ''))
        authors = _merge_authors(
            authors, [{'id': key_match.group(1) if key_match else '', 'name': name}]
        )
    for item in _items(doc.get('authors')):
        author = item.get('author', item) if isinstance(item, dict) else {}
        if isinstance(author, dict):
            authors = _merge_authors(authors, [author])

    cover_id = _image_id(
        doc.get('cover_i'), doc.get('coverId'), *_items(doc.get('covers'))
    )
    cover_edition = doc.get('cover_edition_key') or doc.get('coverEditionKey') or ''
    small, large = cover_urls(cover_id, cover_edition)
    subjects = [
        name
        for name in (
            _text(value)
            for value in _items(doc.get('subject', doc.get('subjects')))
            if _text(value)
        )
    ]
    languages = []
    for value in _items(doc.get('language', doc.get('languages'))):
        language = str(value or '').rsplit('/', 1)[-1].lower()
        if language and language not in languages:
            languages.append(language)
    average = doc.get('ratings_average', doc.get('ratingAverage'))
    try:
        average = round(float(average), 1) if average not in (None, '') else None
        if average is not None and (
            not math.isfinite(average) or not 0 <= average <= 5
        ):
            average = None
    except (TypeError, ValueError):
        average = None
    count = doc.get('ratings_count', doc.get('ratingCount'))
    try:
        count = int(count) if count not in (None, '') else 0
        count = max(0, count)
    except (TypeError, ValueError):
        count = 0
    first_year = doc.get('first_publish_year') or doc.get('firstPublishYear')
    try:
        first_year = int(first_year) if first_year not in (None, '') else None
    except (TypeError, ValueError):
        first_year = None
    try:
        editions = int(doc.get('edition_count') or doc.get('editionCount') or 0)
    except (TypeError, ValueError):
        editions = 0

    record = {
        'id': match.group(1),
        'title': _text(doc.get('title')) or 'Untitled work',
        'authors': authors[:12],
        'firstPublishYear': first_year,
        'coverId': cover_id,
        'coverEditionKey': str(cover_edition),
        'coverSmall': small or str(doc.get('coverSmall') or ''),
        'coverLarge': large or str(doc.get('coverLarge') or ''),
        'subjects': subjects[:12],
        'subjectCount': len(subjects),
        'editionCount': editions,
        'languages': languages[:8],
        'ratingAverage': average,
        'ratingCount': count,
        'ebookAccess': _text(doc.get('ebook_access') or doc.get('ebookAccess')),
        'scanId': _text(doc.get('scanId')),
        'linkIsbn': _text(doc.get('linkIsbn')),
        'hasFulltext': bool(doc.get('has_fulltext', doc.get('hasFulltext', False))),
        'description': _text(doc.get('description')),
        'openLibraryUrl': f'https://openlibrary.org/works/{match.group(1)}',
    }
    return record


def normalize_edition(doc):
    if not isinstance(doc, dict):
        return None
    key = str(doc.get('key') or '')
    match = re.fullmatch(r'(?:/books/)?(OL\d+M)', key)
    if not match:
        return None
    cover, _ = cover_urls(_image_id(*_items(doc.get('covers'))))
    languages = []
    for language in _items(doc.get('languages')):
        code = language.get('key', '') if isinstance(language, dict) else language
        normalized = str(code or '').rsplit('/', 1)[-1].lower()
        if normalized:
            languages.append(normalized)
    publishers = [
        name for name in (_text(item) for item in _items(doc.get('publishers'))) if name
    ]
    isbn = [
        str(value)
        for field in ('isbn_13', 'isbn_10')
        for value in _items(doc.get(field))
        if value
    ]
    publish_date = _text(doc.get('publish_date'))
    year_match = re.search(r'\b(?:1[0-9]{3}|20[0-9]{2}|21[0-9]{2})\b', publish_date)
    pages = doc.get('number_of_pages')
    try:
        pages = int(pages) if pages not in (None, '') else None
    except (TypeError, ValueError):
        pages = None
    return {
        'id': match.group(1),
        'title': _text(doc.get('title')) or 'Untitled edition',
        'year': int(year_match.group(0)) if year_match else None,
        'publishDate': publish_date,
        'languages': list(dict.fromkeys(languages))[:5],
        'publishers': publishers[:3],
        'isbn': list(dict.fromkeys(isbn))[:4],
        'format': _text(doc.get('physical_format') or doc.get('format')),
        'pages': pages,
        'cover': cover,
        'ebookAccess': _text(doc.get('ebook_access')),
    }


def normalize_author(doc, requested_id):
    doc = doc if isinstance(doc, dict) else {}
    identifier = author_id(requested_id)
    photo = _image_id(*_items(doc.get('photos')))
    image = (
        f'https://covers.openlibrary.org/a/id/{photo}-M.jpg?default=false'
        if photo
        else ''
    )
    return {
        'id': identifier,
        'name': _text(doc.get('name')) or 'Unknown author',
        'biography': _text(doc.get('bio')),
        'birthDate': _text(doc.get('birth_date')),
        'deathDate': _text(doc.get('death_date')),
        'image': image,
        'openLibraryUrl': f'https://openlibrary.org/authors/{identifier}',
    }


MANGA_FIELDS = """id format isAdult title { english romaji } coverImage { large }
startDate { year } description(asHtml:false)
staff(perPage:5,sort:RELEVANCE) { edges { role node { id name { full } } } }"""


def manga_book(node):
    authors = []
    for edge in node['staff']['edges']:
        if re.search('story|art|author|illustrat', edge['role'], re.I):
            person = edge['node']
            authors.append(
                dict(
                    id=f'anilist:staff:{person["id"]}',
                    name=person['name']['full'],
                    source='anilist',
                )
            )
    return dict(
        id=f'manga:{node["id"]}',
        title=node['title'].get('english') or node['title']['romaji'],
        source='anilist',
        romaji=node['title'].get('romaji') or '',
        authors=authors,
        coverSmall=(node.get('coverImage') or {}).get('large') or '',
        description=node.get('description') or '',
        firstPublishYear=(node.get('startDate') or {}).get('year'),
    )


def profile_card(person):
    return dict(
        id='profile:' + person['id'],
        title=person['name'],
        coverSmall=person.get('image') or '',
        profile=person,
    )


def publication_years(filters):
    low = str(filters.get('minYear') or '').strip()
    high = str(filters.get('maxYear') or '').strip()
    if any(value and not re.fullmatch(r'[0-9]{4}', value) for value in (low, high)):
        raise BooksError('Publication years must be four digits.')
    if low and high and low > high:
        raise BooksError('The start year must not exceed the end year.')
    return low, high


def manga_search(mode, query, offset, filters):
    from spaces.movies.backend import anilist, anilist_people, MediaError

    page = offset // 25 + 1
    try:
        if mode == 'manga':
            sort = {
                'popular': 'POPULARITY_DESC',
                'rating': 'SCORE_DESC',
                'newest': 'START_DATE_DESC',
                'oldest': 'START_DATE',
            }.get(filters.get('sort'), 'SEARCH_MATCH' if query else 'POPULARITY_DESC')
            low, high = publication_years(filters)
            data = anilist(
                """query($q:String, $page:Int!, $sort:[MediaSort], $genre:String,
                         $after:FuzzyDateInt, $before:FuzzyDateInt) {
              Page(page:$page,perPage:25) {pageInfo {hasNextPage}
              media(type:MANGA,format:MANGA,isAdult:false,search:$q,sort:$sort,
                    genre:$genre,startDate_greater:$after,startDate_lesser:$before) {"""
                + MANGA_FIELDS
                + """}}}""",
                dict(
                    q=query or None,
                    page=page,
                    sort=[sort],
                    genre=filters.get('genre') or None,
                    after=(int(low) - 1) * 10000 + 1231 if low else None,
                    before=(int(high) + 1) * 10000 + 101 if high else None,
                ),
            )['Page']
            items = [manga_book(node) for node in data['media']]
            more = data['pageInfo']['hasNextPage']
        else:
            people, more = anilist_people(mode, query, page)
            items = [profile_card(person | dict(source='anilist')) for person in people]
    except MediaError as exc:
        raise BooksError(str(exc)) from exc
    return dict(items=items, next=str(offset + 25) if more else '')


def manga_credits(person, offset):
    from spaces.movies.backend import anilist, MediaError

    match = re.fullmatch(r'anilist:(staff|character):([0-9]+)', person.get('id', ''))
    if not match:
        raise BooksError('Invalid AniList profile.')
    staff = match[1] == 'staff'
    query = """query($id:Int!, $page:Int!) {
      person:%s(id:$id){name {full} image {large} description(asHtml:false)
      works:%s(type:MANGA,page:$page,perPage:25,sort:[START_DATE_DESC]){
      pageInfo {hasNextPage} edges { %s node {%s} } } }
    }""" % (
        'Staff' if staff else 'Character',
        'staffMedia' if staff else 'media',
        'staffRole' if staff else 'characterRole',
        MANGA_FIELDS,
    )
    try:
        profile = anilist(query, dict(id=int(match[2]), page=offset // 25 + 1)).get(
            'person'
        )
    except MediaError as exc:
        raise BooksError(str(exc)) from exc
    if not profile:
        raise BooksError('AniList profile unavailable.')
    works = profile['works']
    items = []
    for edge in works['edges']:
        node = edge.get('node')
        if node and not node.get('isAdult') and node.get('format') == 'MANGA':
            items.append(
                manga_book(node)
                | dict(
                    role=edge.get('staffRole')
                    or (edge.get('characterRole') or '').title()
                )
            )
    return dict(
        items=items,
        next=str(offset + 25) if works['pageInfo']['hasNextPage'] else '',
        profile=dict(
            name=profile['name']['full'],
            image=(profile.get('image') or {}).get('large') or '',
            biography=profile.get('description') or '',
        ),
    )


class BooksBackend:
    def __init__(self, config=CONFIG, data=DATA, cache=CACHE, request=None):
        self.config_path = Path(config)
        self.data = Path(data)
        self.cache = Path(cache)
        self.data.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.data_db = self.data / 'library.sqlite'
        self.cache_db = self.cache / 'cache.sqlite'
        self._staging_lock = threading.Lock()
        self._staging = set()
        self._write_lock = threading.RLock()
        self._request_override = request
        self.commands = CommandProviders()
        self.downloads = Jobs(errors=(BooksError, ValueError, OSError))
        with self.db(self.data_db) as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS favorites (work_id TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL)'
            )
        with self.db(self.cache_db) as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL)'
            )
            # Stale entries are still served offline; drop only long-unused ones.
            db.execute(
                'DELETE FROM cache WHERE updated < ?', (time.time() - CACHE_RETENTION,)
            )

    @contextmanager
    def db(self, path):
        connection = sqlite3.connect(path, timeout=20)
        Path(path).chmod(0o600)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _settings(self):
        """books.json and the stat of the opened file; it may link elsewhere."""
        try:
            text, info = private.read(self.config_path, follow_symlinks=True)
        except FileNotFoundError:
            return {}, None
        except private.UnreadableFile as error:
            raise BooksError(str(error)) from None
        try:
            config = json.loads(text)
        except ValueError:
            raise BooksError('Cannot read books.json. Check the JSON syntax.') from None
        if not isinstance(config, dict):
            raise BooksError('books.json must contain a JSON object.')
        return config, info

    def config(self):
        return self._settings()[0]

    def registry(self):
        try:
            return registry(
                self.config_path.parent,
                {'open-library': native('Open Library', 'catalogue')},
                packages=('offers', 'download'),
                adapters={'link': ('link',)},
            )
        except ProviderError as error:
            raise BooksError(str(error)) from None

    def providers(self, capability):
        return [p for p in self.registry().values() if capability in p['capabilities']]

    def provider_for(self, key, capability):
        provider = self.registry().get(key) if isinstance(key, str) else None
        if not provider:
            raise BooksError('This Books provider is no longer configured.')
        if capability not in provider['capabilities']:
            raise BooksError('This provider does not support the requested action.')
        return provider

    def contact(self):
        config = self.config()
        contact = config.get('contact', '')
        if not isinstance(contact, str) or '\n' in contact or '\r' in contact:
            raise BooksError(
                'The optional contact in books.json must be a single line of text.'
            )
        return contact.strip()

    def _request_interval(self, contact=None):
        contact = self.contact() if contact is None else contact
        return IDENTIFIED_INTERVAL if contact else ANONYMOUS_INTERVAL

    def request(self, path, params=None):
        if self._request_override:
            return self._request_override(path, params or {})
        if 'open-library' not in self.registry():
            raise BooksError('Open Library is disabled in providers.json.')
        contact = self.contact()
        _pace(self._request_interval(contact))
        url = BASE + path
        if params:
            url += '?' + urllib.parse.urlencode(
                {key: value for key, value in params.items() if value is not None},
                doseq=True,
            )
        user_agent = 'Desktop Books/1.0' + (f' ({contact})' if contact else '')
        request = urllib.request.Request(
            url,
            headers={
                'User-Agent': user_agent,
                'Accept': 'application/json',
                **({'email': contact} if contact else {}),
            },
        )
        try:
            with open_provider(request, timeout=18, error_type=BooksError) as response:
                payload = json.load(response)
                if not isinstance(payload, dict):
                    raise BooksError('Open Library returned an unexpected response.')
                return payload
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            if code == 404:
                raise BooksError('Open Library does not have this record.') from None
            if code == 422:
                raise BooksError(
                    'Open Library could not interpret this search. Adjust the query or filters.'
                ) from None
            raise BooksError(
                f'Open Library returned HTTP {code}. Try again later.'
            ) from None
        except (OSError, ValueError):
            raise BooksError(
                'Cannot reach Open Library. Check your connection and retry.'
            ) from None

    def get_cache(self, key, ttl=None):
        with self.db(self.cache_db) as db:
            row = db.execute(
                'SELECT value, updated FROM cache WHERE key=?', (key,)
            ).fetchone()
        if not row or (ttl is not None and time.time() - row[1] >= ttl):
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def put_cache(self, key, value):
        with self._write_lock, self.db(self.cache_db) as db:
            db.execute(
                'INSERT OR REPLACE INTO cache VALUES (?,?,?)',
                (key, json.dumps(value, ensure_ascii=False), time.time()),
            )
        return value

    def _stored_favorites(self):
        # updated is when a Work was added; hydration keeps it and the row.
        with self.db(self.data_db) as db:
            rows = db.execute(
                'SELECT value FROM favorites ORDER BY updated, rowid'
            ).fetchall()
        records = []
        for (payload,) in rows:
            try:
                book = json.loads(payload)
            except ValueError:
                continue
            if not releases.serial(book):
                book = merge_book(book, {})
            book['favorite'] = True
            records.append(book)
        return records

    def _is_favorite(self, identifier):
        with self.db(self.data_db) as db:
            row = db.execute(
                'SELECT 1 FROM favorites WHERE work_id=?', (work_id(identifier),)
            ).fetchone()
        return bool(row)

    def _favorite_ids(self):
        with self.db(self.data_db) as db:
            return {row[0] for row in db.execute('SELECT work_id FROM favorites')}

    def _mark_favorites(self, items):
        """Markers follow saved favorites, never cached pages or imported copies."""
        favorites = self._favorite_ids()
        return [
            book | {'favorite': book.get('id') in favorites}
            for book in items
            if isinstance(book, dict)
        ]

    def _marked(self, result):
        return result | {'items': self._mark_favorites(result.get('items', []))}

    def _save_favorite(self, book, favorite, *, refresh=False):
        """Save or remove a favorite; refresh updates only one that still exists."""
        serialized = releases.serial(book)
        if serialized:
            normalized = {
                key: book[key]
                for key in (
                    'id',
                    'title',
                    'source',
                    'authors',
                    'romaji',
                    'coverSmall',
                    'description',
                    'firstPublishYear',
                    'scanId',
                    'storeUrl',
                )
                if key in book
            }
        else:
            normalized = normalize_work(book)
        if not normalized:
            raise BooksError(
                'This selection does not have a valid Open Library Work ID.'
            )
        identifier = normalized['id']
        cached = None if serialized else self.get_cache('work:' + identifier)
        if isinstance(cached, dict):
            normalized = merge_book(normalized, cached)
        with self._write_lock, self.db(self.data_db) as db:
            row = db.execute(
                'SELECT value FROM favorites WHERE work_id=?', (identifier,)
            ).fetchone()
            if refresh and not row:
                return {'favorite': False}
            if row and not serialized:
                try:
                    normalized = merge_book(json.loads(row[0]), normalized)
                except ValueError:
                    pass
            if favorite:
                normalized['favorite'] = True
                db.execute(
                    'INSERT INTO favorites VALUES (?,?,?) '
                    'ON CONFLICT(work_id) DO UPDATE SET value=excluded.value',
                    (
                        identifier,
                        json.dumps(normalized, ensure_ascii=False),
                        time.time(),
                    ),
                )
            else:
                db.execute('DELETE FROM favorites WHERE work_id=?', (identifier,))
        return {'favorite': bool(favorite)}

    def browse(self, request):
        query = str(request.get('query') or '').strip()
        filters = (
            request.get('filters') if isinstance(request.get('filters'), dict) else {}
        )
        offset = max(0, int(request.get('offset') or 0))
        if request.get('favorites'):
            terms = query.casefold()
            items = self._stored_favorites()
            if terms:
                items = [
                    book
                    for book in items
                    if terms
                    in ' '.join(
                        [
                            book.get('title', ''),
                            *[a.get('name', '') for a in book.get('authors', [])],
                        ]
                    ).casefold()
                ]
            return {'items': items, 'next': '', 'total': len(items)}

        key = browse_cache_key(query, filters, offset)
        # Sort orders alone are still the changing discovery catalogue.
        searching = query or any(
            value for name, value in filters.items() if name != 'sort'
        )
        cached = self.get_cache(key, SEARCH_TTL if searching else CATALOGUE_TTL)
        if cached and not request.get('refresh'):
            return self._marked(cached)
        stale = self.get_cache(key)
        try:
            result = self._fetch_browse(query, filters, offset)
            return self._marked(self.put_cache(key, result))
        except BooksError:
            if stale:
                return self._marked(stale) | {
                    'warning': 'Catalogue unavailable. Showing saved results.'
                }
            raise

    def _fetch_browse(self, query, filters, offset, *, author_key=None):
        mode = filters.get('searchBy')
        if filters.get('shelf') == 'audiobooks':
            from spaces.music import listening

            try:
                return listening.books(
                    query, filters, offset, publication_years(filters)
                )
            except releases.ReleaseError as error:
                raise BooksError(str(error)) from None
        if filters.get('shelf') in releases.SHELVES:
            try:
                return releases.browse(
                    query, filters, offset, PAGE_SIZE, publication_years(filters)
                )
            except releases.ReleaseError as error:
                raise BooksError(str(error)) from None
        if mode == 'manga' or (query and mode in ('staff', 'characters')):
            return manga_search(mode, query, offset, filters)
        if query and mode == 'author' and not filters.get('scans'):
            data = self.request(
                '/search/authors.json', dict(q=query, limit=PAGE_SIZE, offset=offset)
            )
            items = []
            for row in data.get('docs', []):
                match = AUTHOR_ID.fullmatch(str(row.get('key')))
                if match and row.get('name'):
                    identifier = match[1]
                    items.append(
                        profile_card(
                            dict(
                                id=identifier,
                                name=row['name'],
                                role=row.get('top_work') or row.get('birth_date') or '',
                                image=f'https://covers.openlibrary.org/a/olid/{identifier}-M.jpg?default=false',
                            )
                        )
                    )
            following = offset + PAGE_SIZE
            return dict(
                items=items,
                next=str(following) if following < data.get('numFound', 0) else '',
            )
        clauses = []
        if filters.get('scans'):
            clauses.append('ebook_access:public')
        if author_key:
            clauses.append('author_key:' + author_key)
        elif query and mode in ('title', 'author', 'subject', 'isbn'):
            clauses.append(f'{mode}:"{escape_search_term(query)}"')
        elif query.startswith(('http://', 'https://')):
            url = urllib.parse.urlsplit(query)
            host = (url.hostname or '').removeprefix('www.')
            path = url.path
            if host == 'openlibrary.org' and (
                m := re.match(r'/works/(OL[0-9]+W)\b', path)
            ):
                clauses.append('key:/works/' + m[1])
            elif host == 'openlibrary.org' and (
                m := re.match(r'/books/(OL[0-9]+M)\b', path)
            ):
                clauses.append('edition_key:' + m[1])
            elif host == 'goodreads.com' and (
                m := re.match(r'/book/show/([0-9]+)', path)
            ):
                clauses.append('id_goodreads:' + m[1])
            elif host in ('worldcat.org', 'search.worldcat.org') and (
                m := re.search(r'/([0-9]+)/?$', path)
            ):
                clauses.append('oclc:' + m[1])
            else:
                raise BooksError('Unsupported book address.')
        elif query:
            clauses.append(f'({escape_search_term(query)})')
        elif not clauses:
            clauses.append('*:*')
        subject = str(filters.get('subject') or '').strip()
        if subject:
            quoted = subject.replace('\\', '\\\\').replace('"', '\\"')
            clauses.append(f'subject:"{quoted}"')
        language = str(filters.get('language') or '').strip().lower()
        if language:
            if not re.fullmatch(r'[a-z]{3}', language):
                raise BooksError(
                    'Use a three-letter ISO 639-2 code for language, such as eng or spa.'
                )
            clauses.append(f'language:{language}')
        low, high = publication_years(filters)
        if low or high:
            clauses.append(f'first_publish_year:[{low or "*"} TO {high or "*"}]')
        sort = str(filters.get('sort') or ('relevance' if query else 'trending'))
        sort_value = {
            'trending': 'trending',
            'newest': 'new',
            'oldest': 'old',
            'relevance': '',
        }.get(sort)
        if sort_value is None:
            sort, sort_value = 'trending', 'trending'
        params = {
            'q': ' AND '.join(clauses),
            'fields': FIELDS
            + (
                ',editions,editions.language,editions.isbn,editions.ia,editions.ebook_access'
                if language
                else ''
            ),
            'limit': PAGE_SIZE,
            'offset': offset,
        }
        if sort_value:
            params['sort'] = sort_value
        payload = self.request('/search.json', params)
        docs = payload.get('docs') if isinstance(payload, dict) else []
        items = []
        for doc in docs if isinstance(docs, list) else []:
            book = normalize_work(doc)
            if book:
                editions = (doc.get('editions') or {}).get('docs') or []
                matches = [
                    e
                    for e in editions
                    if not language or language in (e.get('language') or [])
                ]
                if not language:
                    matches.append(doc)
                book['linkIsbn'] = next(
                    (
                        i
                        for e in matches
                        for i in e.get('isbn') or []
                        if isinstance(i, str) and re.fullmatch(r'[0-9Xx-]{10,17}', i)
                    ),
                    '',
                )
                book['scanId'] = next(
                    (
                        i
                        for e in matches
                        if e.get('ebook_access') == 'public'
                        for i in e.get('ia') or []
                        if isinstance(i, str) and re.fullmatch(r'[a-zA-Z0-9_.-]+', i)
                    ),
                    '',
                )
                if not filters.get('scans') or book['scanId']:
                    items.append(book)
        try:
            total = int(payload.get('num_found', payload.get('numFound', 0)))
        except (TypeError, ValueError):
            total = 0
        next_offset = (
            offset + PAGE_SIZE
            if len(docs or []) >= PAGE_SIZE and offset + len(docs or []) < total
            else None
        )
        return {
            'items': items,
            'next': str(next_offset) if next_offset is not None else '',
            'total': total,
        }

    def snapshot(self, request):
        query = str(request.get('query') or '').strip()
        filters = (
            request.get('filters') if isinstance(request.get('filters'), dict) else {}
        )
        offset = max(0, int(request.get('offset') or 0))
        cached = self.get_cache(browse_cache_key(query, filters, offset))
        return self._marked(cached) if isinstance(cached, dict) else None

    def details(self, request):
        selected = request.get('book') or {}
        identifier = selected_work_id(request)
        # Edition choices belong to the current language-filtered selection.
        key = (
            'work:'
            + identifier
            + ':'
            + str(selected.get('linkIsbn') or '')
            + ':'
            + str(selected.get('scanId') or '')
            if selected.get('linkIsbn') or selected.get('scanId')
            else 'work:' + identifier
        )
        cached = self.get_cache(key, DETAIL_TTL)
        if cached and not request.get('refresh'):
            return merge_book(normalize_work(selected) or {}, cached)
        stale = self.get_cache(key)
        try:
            payload = self.request(f'/works/{identifier}.json')
            details = normalize_work(payload | {'key': identifier}) or {}
            details['description'] = _text(payload.get('description'))
            details['first_sentence'] = _text(payload.get('first_sentence'))
            details = merge_book(normalize_work(selected) or {}, details)
            result = self.put_cache(key, details)
            self._save_favorite(result, True, refresh=True)
            return result
        except BooksError:
            if stale:
                return merge_book(normalize_work(selected) or {}, stale) | {
                    'warning': 'Showing saved book details.'
                }
            raise

    def author_details(self, request):
        person = request.get('author') or {}
        if not isinstance(person, dict) or person.get('source') == 'provider':
            raise BooksError('Provider offers cannot be used as Open Library authors.')
        identifier = author_id(person.get('id'))
        key = 'author:' + identifier
        cached = self.get_cache(key, DETAIL_TTL)
        if cached and not request.get('refresh'):
            return cached
        stale = self.get_cache(key)
        try:
            result = normalize_author(
                self.request(f'/authors/{identifier}.json'), identifier
            )
            return self.put_cache(key, result)
        except BooksError:
            if stale:
                return stale | {'warning': 'Showing saved author details.'}
            raise

    def author_works(self, request):
        if (request.get('author') or {}).get('source') == 'anilist':
            return manga_credits(
                request['author'], max(0, int(request.get('offset') or 0))
            )
        person = request.get('author') or {}
        if not isinstance(person, dict) or person.get('source') == 'provider':
            raise BooksError('Provider offers cannot be used as Open Library authors.')
        identifier = author_id(person.get('id'))
        offset = max(0, int(request.get('offset') or 0))

        def with_author(result):
            known = self.get_cache('author:' + identifier) or person
            name = _text(known.get('name')) or _text(person.get('name'))
            context = [{'id': identifier, 'name': name}]
            return result | {
                'items': self._mark_favorites(
                    [
                        book | {'authors': _merge_authors(book.get('authors'), context)}
                        for book in result.get('items', [])
                    ]
                )
            }

        filters = request.get('filters') or {}
        if filters:
            return with_author(
                self._fetch_browse(
                    '', {'sort': 'relevance'} | filters, offset, author_key=identifier
                )
            )
        key = f'author-works:{identifier}:{offset}'
        cached = self.get_cache(key, SEARCH_TTL)
        if cached and not request.get('refresh'):
            return with_author(cached)
        stale = self.get_cache(key)
        try:
            payload = self.request(
                f'/authors/{identifier}/works.json',
                {'limit': PAGE_SIZE, 'offset': offset},
            )
            rows = payload.get('entries', payload.get('docs', []))
            rows = rows if isinstance(rows, list) else []
            items = [book for book in (normalize_work(row) for row in rows) if book]
            size = payload.get(
                'size', payload.get('numFound', payload.get('num_found', 0))
            )
            try:
                size = int(size)
            except (TypeError, ValueError):
                size = 0
            count = len(rows) if isinstance(rows, list) else 0
            has_more = offset + count < size if size else count >= PAGE_SIZE
            next_offset = offset + count if count and has_more else None
            return with_author(
                self.put_cache(
                    key,
                    {
                        'items': items,
                        'next': str(next_offset) if next_offset is not None else '',
                        'total': size,
                    },
                )
            )
        except BooksError:
            if stale:
                return with_author(stale) | {'warning': 'Showing saved author works.'}
            raise

    def editions(self, request):
        identifier = selected_work_id(request)
        offset = max(0, int(request.get('offset') or 0))
        key = f'editions:{identifier}:{offset}'
        cached = self.get_cache(key, DETAIL_TTL)
        if cached and not request.get('refresh'):
            return cached
        stale = self.get_cache(key)
        try:
            payload = self.request(
                f'/works/{identifier}/editions.json',
                {'limit': EDITION_PAGE_SIZE, 'offset': offset},
            )
            rows = payload.get('entries', payload.get('docs', []))
            rows = rows if isinstance(rows, list) else []
            items = [
                edition
                for edition in (normalize_edition(row) for row in rows)
                if edition
            ]
            size = payload.get(
                'size', payload.get('numFound', payload.get('num_found', 0))
            )
            try:
                size = int(size)
            except (TypeError, ValueError):
                size = 0
            count = len(rows) if isinstance(rows, list) else 0
            has_more = offset + count < size if size else count >= EDITION_PAGE_SIZE
            next_offset = offset + count if count and has_more else None
            return self.put_cache(
                key,
                {
                    'items': items,
                    'next': str(next_offset) if next_offset is not None else '',
                    'total': size,
                },
            )
        except BooksError:
            if stale:
                return stale | {'warning': 'Showing saved editions.'}
            raise

    def personal(self, request):
        identifier = selected_work_id(request)
        return {'favorite': self._is_favorite(identifier)}

    def provider_search(self, request):
        query = _text(request.get('query'))
        if not query:
            raise BooksError('Enter a Books provider search query.')
        page = max(0, int(request.get('page') or 0))
        limit = min(100, max(1, int(request.get('limit') or 10)))
        return self._search_providers(self.providers('download'), [query], page, limit)

    def _search_providers(self, providers, queries, page=0, limit=10, matches=None):
        def search(provider):
            items, errors, seen = [], [], set()
            for query in queries:
                try:
                    rows = self.commands.search(provider, query, page, limit)
                    for row in rows:
                        match = matches(row) if matches else ''
                        if matches and not match:
                            continue
                        # Repeated queries may return the same offer; formats remain distinct.
                        key = json.dumps(
                            [
                                row.get('id'),
                                row['ref'],
                                row.get('format'),
                                row.get('language'),
                                row.get('size_bytes'),
                            ],
                            sort_keys=True,
                        )
                        if key not in seen:
                            seen.add(key)
                            items.append(row | ({'match': match} if match else {}))
                except ProviderError as error:
                    errors.append(f'{provider["name"]}: {error}')
                    break
            return items, errors

        if not providers:
            return {'items': [], 'warning': ''}
        with ThreadPoolExecutor(max_workers=min(4, len(providers))) as executor:
            results = list(executor.map(search, providers))
        return {
            'items': [row for rows, _ in results for row in rows],
            'warning': ' '.join(error for _, errors in results for error in errors),
        }

    def _offer_matcher(self, selected):
        """The selected Work's details and a strict matcher for provider offers.

        Edition ISBNs decide whenever any are known; otherwise an offer needs the
        exact normalized title and a shared author. Read online and downloads use
        the same check. Lookup reads a bounded number of edition pages so Works
        with thousands of editions stay interactive.
        """
        identifier = selected_work_id({'book': selected})
        book = self.details({'book': selected})
        isbns, warnings = set(), []
        offset = 0
        for _ in range(EDITION_MATCH_PAGES):
            editions = self.editions({'book': {'id': identifier}, 'offset': offset})
            for edition in editions['items']:
                isbns.update(normalized_isbns(edition.get('isbn')))
            if editions.get('warning'):
                warnings.append(editions['warning'])
            next_offset = editions.get('next')
            if not next_offset or int(next_offset) <= offset:
                break
            offset = int(next_offset)
        else:
            warnings.append(
                'Matching is limited to the first '
                f'{EDITION_MATCH_PAGES * EDITION_PAGE_SIZE} editions.'
            )

        title = normalized_name(book.get('title'))
        authors = {
            normalized_name(author.get('name'))
            for author in book.get('authors', [])
            if author.get('name')
        }

        def match(row):
            if isbns:
                return (
                    'isbn'
                    if isbns.intersection(normalized_isbns(row.get('identifiers')))
                    else ''
                )
            if title and authors and normalized_name(row.get('title')) == title:
                names = {normalized_name(author) for author in row['authors']}
                return 'title-author' if authors.intersection(names) else ''
            return ''

        return book, isbns, match, warnings

    def provider_offers(self, request):
        """Match only the selected Work, never discovery pages or provider IDs."""
        selected_work_id(request)
        providers = self.providers('offers')
        if not providers:
            return {'items': [], 'warning': ''}
        book, isbns, match, warnings = self._offer_matcher(request['book'])
        query = ' '.join(
            [
                book['title'],
                *[
                    author['name']
                    for author in book.get('authors', [])
                    if author.get('name')
                ],
            ]
        )
        # ISBN queries have priority; the title query can find further formats with matching ISBNs.
        queries = sorted(isbns)[:3] + [query] if isbns else [query]
        result = self._search_providers(providers, queries, matches=match)
        result['warning'] = ' '.join(filter(None, [*warnings, result['warning']]))
        return result

    def provider_resolve(self, request):
        purpose = request.get('purpose')
        provider = self.provider_for(
            request.get('providerId'), 'download' if purpose == 'download' else 'offers'
        )
        if 'ref' not in request:
            raise BooksError('This offer has no provider reference.')
        if purpose not in (None, 'read', 'download'):
            raise BooksError('Choose read or download for the provider offer.')
        try:
            # Resolved URLs stay only in this response, never in persistent metadata.
            return self.commands.resolve(provider, request['ref'], purpose)
        except ProviderError as error:
            raise BooksError(f'{provider["name"]}: {error}') from None

    def download_title(self, offer, selected):
        """Only an offer matching the selected Work inherits its identity and path."""
        work = normalize_work(selected) if isinstance(selected, dict) else None
        if work:
            try:
                match = self._offer_matcher(work)[2]
            except BooksError:
                # Without catalogue evidence the offer keeps its own identity.
                match = None
            if match and match(offer):
                return work | {
                    'kind': 'book',
                    'year': work.get('firstPublishYear'),
                    'author': next(
                        (a['name'] for a in work['authors'] if a.get('name')), ''
                    ),
                }

        # Store a separate local identity, never an external ID in the Work namespace.
        key = json.dumps(
            [offer['providerId'], offer.get('id') or offer['ref']], sort_keys=True
        )
        return {
            'kind': 'book',
            'source': 'provider',
            'provider': offer['provider'],
            'id': 'book-command:' + hashlib.sha256(key.encode()).hexdigest(),
            'title': offer['title'],
            'authors': [{'id': '', 'name': a} for a in offer['authors']],
            'author': next(iter(offer['authors']), ''),
            'year': offer.get('year'),
            'firstPublishYear': offer.get('year'),
            'description': offer.get('description', ''),
            'coverSmall': offer.get('cover_url', ''),
            'coverLarge': offer.get('cover_url', ''),
            'format': offer.get('format', ''),
            'languages': [offer['language']] if offer.get('language') else [],
        }

    def queue_provider_download(self, request):
        row = request.get('offer')
        if not isinstance(row, dict) or row.get('source') != 'provider':
            raise BooksError('Select a Books provider offer to download.')
        provider = self.provider_for(row.get('providerId'), 'download')
        try:
            offer = normalize_result(row, provider)
        except ProviderError as error:
            raise BooksError(str(error)) from None
        selected = request.get('book')
        # Matching may read Open Library, so it runs in the transfer, not the control lane.
        return self.downloads.start(
            offer['title'],
            lambda: self.download_provider_book(provider, offer, selected),
        )

    @contextmanager
    def staging_directory(self):
        directory = self.data / 'downloads'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._staging_lock:
            temporary = Path(tempfile.mkdtemp(dir=directory))
            self._staging.add(temporary)
        try:
            yield temporary
        finally:
            with self._staging_lock:
                self._staging.discard(temporary)
                shutil.rmtree(temporary, ignore_errors=True)

    def close(self):
        """Release this instance's transfers, provider commands and staging."""
        self.downloads.stop()
        self.commands.close()
        with self._staging_lock:
            for temporary in self._staging:
                shutil.rmtree(temporary, ignore_errors=True)

    def download_provider_book(self, provider, offer, selected):
        check_cancelled()
        progress(detail='Matching the catalogue…')
        title = self.download_title(offer, selected)
        check_cancelled()
        progress(detail='Resolving book download…')
        try:
            url = self.commands.resolve(provider, offer['ref'], 'download')['url']
        except ProviderError as error:
            raise BooksError(f'{provider["name"]}: {error}') from None
        check_cancelled()
        try:
            with self.staging_directory() as temporary:
                request = urllib.request.Request(
                    url, headers={'User-Agent': 'Desktop Books/1.0'}
                )
                with open_provider(
                    request, timeout=15, error_type=BooksError
                ) as response:
                    content_type = response.headers.get_content_type()
                    if content_type in (
                        'text/html',
                        'application/xhtml+xml',
                        'application/json',
                    ):
                        raise BooksError(
                            'Provider returned a web page instead of a book file.'
                        )
                    suffix = '.' + _text(offer.get('format')).lower().lstrip('.')
                    if suffix not in BOOK_EXTENSIONS:
                        filename = (
                            response.headers.get_filename()
                            or urllib.parse.urlsplit(response.geturl()).path
                        )
                        suffix = Path(filename).suffix.lower()
                    if suffix not in BOOK_EXTENSIONS:
                        raise BooksError(
                            'Provider download has an unsupported book format.'
                        )
                    source = Path(temporary) / ('book' + suffix)
                    target = destination(title, source)
                    if target.exists():
                        raise BooksError(
                            'A different file already exists at the library destination.'
                        )
                    try:
                        total = max(0, int(response.headers.get('Content-Length', 0)))
                    except ValueError:
                        total = 0
                    done = 0
                    deadline = time.monotonic() + TRANSFER_DEADLINE
                    progress(total=total, detail='Downloading to ' + str(target))
                    with source.open('xb') as output:
                        while True:
                            check_cancelled()
                            if time.monotonic() > deadline:
                                raise BooksError('Book download timed out. Try again.')
                            chunk = getattr(response, 'read1', response.read)(
                                128 * 1024
                            )
                            if not chunk:
                                break
                            if done == 0 and chunk.lstrip().lower().startswith(
                                (b'<!doctype html', b'<html')
                            ):
                                raise BooksError(
                                    'Provider returned a web page instead of a book file.'
                                )
                            output.write(chunk)
                            done += len(chunk)
                            progress(done=done)
                    if not done or (total and done != total):
                        raise BooksError('The book download was incomplete. Try again.')
                check_cancelled()
                progress(detail='Importing book…')
                # The shared importer commits without overwriting another format or existing file.
                path = self.local.add(title, source)
                return {'path': path, 'titleId': title['id']}
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            raise BooksError(
                f'Book download returned HTTP {code}. Resolve a fresh link and retry.'
            ) from None
        except (OSError, urllib.error.URLError):
            raise BooksError(
                'Cannot download the book. Check your connection and retry.'
            ) from None

    @cached_property
    def local(self):
        return LocalLibrary(self.data)

    def handle(self, request):
        op = request.get('op', '')
        if op == 'jobs':
            return self.downloads.snapshots()
        if op == 'cancel_job':
            return self.downloads.cancel(request['job_id'])
        if op == 'providerDownload':
            return self.queue_provider_download(request)
        if op == 'local_list':
            return self._mark_favorites(self.local.list('book'))
        if op == 'finished_downloads':
            return self.local.finished_downloads(request.get('kind'))
        if op == 'local_files':
            return self.local.files(request['title'])
        if op == 'link':
            source = self.provider_for(request['providerId'], 'link')
            url = external_link(
                source['settings'].get('url'),
                title=request.get('title'),
                isbn=request.get('isbn'),
            )
            if not url:
                raise BooksError('This link is unavailable for the selection.')
            return dict(url=url)
        if op == 'init':
            contact = self.contact()
            sources = self.registry().values()
            return {
                'pageSize': PAGE_SIZE,
                'links': [
                    dict(
                        id=p['id'],
                        name=p['name'],
                        needsIsbn=not bool(
                            external_link(
                                p['settings'].get('url'), title='search', isbn=''
                            )
                        ),
                    )
                    for p in sources
                    if 'link' in p['capabilities']
                    and external_link(
                        p['settings'].get('url'), title='search', isbn='123'
                    )
                ],
                'contactConfigured': bool(contact),
                'providers': [
                    row['name'] for row in sources if 'offers' in row['capabilities']
                ],
                'canDownload': any(
                    'download' in row['capabilities'] for row in sources
                ),
            }
        if op == 'providerSearch':
            return self.provider_search(request)
        if op == 'providerOffers':
            return self.provider_offers(request)
        if op == 'providerResolve':
            return self.provider_resolve(request)
        if op == 'chapters':
            from spaces.music import listening

            try:
                return listening.browse(
                    dict(
                        item=request['book'],
                        source='audiobooks',
                        refresh=request.get('refresh', False),
                    )
                )
            except listening.MusicError as error:
                raise BooksError(str(error)) from None
        if op == 'releases':
            return releases.listing(
                self, request['book'], request.get('refresh', False)
            )
        if op == 'snapshot':
            return self.snapshot(request)
        if op == 'browse':
            return self.browse(request)
        if op == 'details':
            return self.details(request)
        if op == 'authorDetails':
            return self.author_details(request)
        if op == 'authorWorks':
            return self.author_works(request)
        if op == 'editions':
            return self.editions(request)
        if op == 'personal':
            return self.personal(request)
        if op == 'save':
            return self._save_favorite(
                request.get('book') or {}, bool(request.get('favorite'))
            )
        raise BooksError('Unknown Books request.')


def selected_work_id(request):
    selected = request.get('book') or {}
    if not isinstance(selected, dict) or selected.get('source') == 'provider':
        raise BooksError('Provider offers cannot be used as Open Library Works.')
    return work_id(selected.get('id'))


def normalized_name(value):
    value = unicodedata.normalize('NFKC', _text(value)).casefold()
    return ' '.join(''.join(char if char.isalnum() else ' ' for char in value).split())


def normalized_isbns(value):
    if isinstance(value, dict):
        value = [
            item
            for key, values in value.items()
            if re.sub(r'[^a-z0-9]', '', key.casefold()) in ('isbn', 'isbn10', 'isbn13')
            for item in (values if isinstance(values, list) else [values])
        ]
    if isinstance(value, str):
        value = [value]
    result = set()
    for item in _items(value):
        text = re.sub(r'^isbn(?:[- ]?(?:10|13))?\s*:?\s*', '', str(item), flags=re.I)
        isbn = re.sub(r'[-\s]', '', text).upper()
        if not re.fullmatch(r'\d{13}|\d{9}[\dX]', isbn):
            continue
        if len(isbn) == 10:
            digits = [10 if char == 'X' else int(char) for char in isbn]
            if (
                sum((10 - index) * digit for index, digit in enumerate(digits)) % 11
                == 0
            ):
                prefix = '978' + isbn[:9]
                isbn = prefix + str(
                    (
                        -sum(
                            int(char) * (1 if index % 2 == 0 else 3)
                            for index, char in enumerate(prefix)
                        )
                    )
                    % 10
                )
        result.add(isbn)
    return result


def merge_book(base, update):
    """Merge hydrated Work fields without erasing useful catalogue metadata."""
    result = dict(base or {})
    result['authors'] = _merge_authors(result.get('authors'))
    for key, value in (update or {}).items():
        if key == 'authors' and isinstance(value, list):
            result['authors'] = _merge_authors(result.get('authors'), value)[:12]
            continue
        if (
            key in ('editionCount', 'ratingCount')
            and value == 0
            and result.get(key, 0) > 0
        ):
            continue
        if key == 'hasFulltext' and value is False and result.get(key) is True:
            continue
        if value not in (None, '', [], {}):
            result[key] = value
    if result.get('id'):
        result['id'] = work_id(result['id'])
        result['openLibraryUrl'] = f'https://openlibrary.org/works/{result["id"]}'
    return result


def browse_cache_key(query, filters, offset):
    query_text = str(query or '').strip()
    safe_filters = {
        key: str(value)
        for key, value in sorted((filters or {}).items())
        if value not in (None, '')
    }
    if not safe_filters.get('sort'):
        safe_filters['sort'] = 'relevance' if query_text else 'trending'
    return 'browse:' + json.dumps(
        [query_text, safe_filters, int(offset)], sort_keys=True, ensure_ascii=False
    )


def sweep_staging(data):
    """Remove download staging that a killed worker could not clean up."""
    directory = Path(data) / 'downloads'
    cutoff = time.time() - TRANSFER_DEADLINE - STAGING_GRACE
    # Best effort: an unreadable staging area must not stop the worker starting.
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            info = entry.lstat()
        except OSError:
            continue
        # Only mkdtemp directories; live ones are younger than any transfer.
        if (
            entry.name.startswith('tmp')
            and stat.S_ISDIR(info.st_mode)
            and info.st_mtime < cutoff
        ):
            shutil.rmtree(entry, ignore_errors=True)


def main():
    backend = BooksBackend()
    sweep_staging(backend.data)

    def release():
        backend.close()
        # Process-wide: import copies in progress beside library destinations.
        cleanup_transfers()

    def stop(_signal, _frame):
        # A blocked network read must not retain a closed Space indefinitely.
        signal.signal(signal.SIGALRM, lambda *_: os._exit(0))
        signal.alarm(2)
        release()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        serve(
            backend.handle,
            errors=(BooksError, releases.ReleaseError, ValueError, OSError),
            latest=(
                'browse',
                'details',
                'authorDetails',
                'authorWorks',
                'editions',
                'releases',
                'chapters',
                'personal',
                'providerSearch',
                'providerOffers',
            ),
            controls=('save', 'providerDownload', 'cancel_job'),
        )
    finally:
        release()


if __name__ == '__main__':
    main()
