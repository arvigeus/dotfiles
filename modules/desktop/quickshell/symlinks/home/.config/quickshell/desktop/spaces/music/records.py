"""Catalogue record normalization, identity validation.

These functions do not fetch data, start players, or read configuration.
"""

import html
import math
import re
import unicodedata


class MusicError(Exception):
    pass


def clean_artist_biography(value):
    text = html.unescape(str(value or ''))
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</(?:p|div|h[1-6]|li)\s*>', '\n\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]*>', '', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n[ \t]*\n(?:[ \t]*\n)+', '\n\n', text)
    return text.strip()


def safe_catalog_id(value):
    value = str(value or '').strip()
    if not re.fullmatch(r'[0-9]{1,32}', value):
        raise MusicError('The selected catalog item has an invalid ID.')
    return value


def normalized(value):
    value = unicodedata.normalize('NFKD', str(value or ''))
    value = ''.join(char for char in value if not unicodedata.combining(char))
    value = value.casefold()
    value = re.sub(r'\b(feat|featuring|ft)\.?\s+.*$', '', value)
    value = ''.join(char if char.isalnum() else ' ' for char in value)
    return ' '.join(value.split())


def clean_duration(value, *, milliseconds=False):
    try:
        duration = float(value or 0)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(duration):
        return 0
    if milliseconds:
        duration /= 1000
    return max(0, int(round(duration)))


def apple_cover(attributes):
    url = (attributes.get('artwork') or {}).get('url') or ''
    return str(url).replace('{w}', '640').replace('{h}', '640').replace('{f}', 'jpg')


def normalize_apple(item, kind):
    """Convert one Apple catalog resource of the requested type to a record."""
    if (
        not isinstance(item, dict)
        or kind not in ('songs', 'albums', 'artists')
        or item.get('type', kind) != kind
    ):
        return None
    attributes = item.get('attributes') or {}
    relationships = item.get('relationships') or {}

    def related(name):
        data = (relationships.get(name) or {}).get('data') or []
        return [
            str(value['id'])
            for value in data
            if isinstance(value, dict) and value.get('id')
        ]

    record = {
        'id': str(item.get('id') or ''),
        'source': 'apple',
        'cover': apple_cover(attributes),
    }
    if kind == 'artists':
        notes = attributes.get('editorialNotes')
        notes = notes if isinstance(notes, dict) else {}
        return record | {
            'kind': 'artist',
            'name': str(attributes.get('name') or 'Unknown Artist'),
            'genres': [
                str(name) for name in attributes.get('genreNames') or [] if name
            ],
            'biography': '',
            'editorialNotes': {
                field: text
                for field in ('name', 'tagline', 'short', 'standard')
                if (text := clean_artist_biography(notes.get(field)))
            },
            'url': str(attributes.get('url') or ''),
        }
    artist = str(attributes.get('artistName') or '').strip()
    record |= {
        'artist': artist or 'Unknown Artist',
        'artists': [artist] if artist else [],
        'artistIds': related('artists'),
        'releaseDate': str(attributes.get('releaseDate') or ''),
        'genreNames': [
            str(name) for name in attributes.get('genreNames') or [] if name
        ],
    }
    if kind == 'albums':
        return record | {
            'kind': 'album',
            'title': str(attributes.get('name') or 'Unknown Album'),
        }
    albums = related('albums')
    return record | {
        'kind': 'song',
        'title': str(attributes.get('name') or 'Unknown Title'),
        'album': str(attributes.get('albumName') or 'Unknown Album'),
        'albumId': albums[0] if albums else '',
        'duration': clean_duration(
            attributes.get('durationInMillis'), milliseconds=True
        ),
        'isrc': str(attributes.get('isrc') or ''),
    }
