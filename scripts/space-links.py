"""Transfer only external links between private desktop registries and Lurkle."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / 'modules/desktop/quickshell/symlinks/home/.config/quickshell/desktop'
    ),
)
from integrations import private
from integrations.providers import external_link

SPACES = {
    'video': ('Movies', 'Series', 'Anime movies', 'Anime series'),
    'books': ('Books',),
    'games': ('Games',),
}


def exported(category, rows):
    for p in rows:
        adapter = p.get('adapter')
        settings = p.get('settings', {})
        if adapter not in ('link', 'anime', 'playback'):
            continue
        common = dict(mode='External link', name=p['name'])
        if category == 'video':
            for space, key in [('movies', 'movie_url'), ('series', 'series_url')]:
                if p.get('space', space) != space:
                    continue
                if adapter == 'playback' and settings.get(key):
                    yield dict(**common, space=space.title(), url=settings[key])
                elif (
                    adapter == 'anime'
                    and settings.get('strategy') == 'web'
                    and settings.get('url')
                ):
                    yield dict(**common, space='Anime ' + space, url=settings['url'])
        elif adapter == 'link':
            item = dict(**common, space=category.title(), url=settings['url'])
            if settings.get('platforms'):
                item['platforms'] = settings['platforms']
            yield item


def merge(category, rows, incoming, reserved=()):
    known = {(p['space'], p['url']) for p in exported(category, rows)}
    ids = {p['id'] for p in rows}
    names = set(reserved) | {p.get('name') for p in rows}
    for p in incoming:
        space = p.get('space')
        if space not in SPACES[category] or p.get('mode') != 'External link':
            continue
        url = p['url']
        if (space, url) in known:
            continue
        key = 'web-' + hashlib.sha256((space + url).encode()).hexdigest()[:16]
        name = p['name'].strip()
        if not name or not name.isprintable() or key in ids:
            raise ValueError('Invalid or duplicate link.')
        if name in names:
            name += ' · ' + space
        if name in names:
            name += ' ' + key[-6:]
        settings = dict(url=url)
        entry = dict(id=key, adapter='link', name=name, settings=settings)
        fields = 'title isbn'
        if category == 'games':
            platforms = p.get('platforms', [])
            if not isinstance(platforms, list) or not all(
                isinstance(s, str) for s in platforms
            ):
                raise ValueError('Invalid platforms.')
            settings['platforms'] = platforms
            fields = 'slug igdbSlug title year sha1 system'
        elif category == 'video':
            entry['space'] = space.lower().split()[-1]
            if space.startswith('Anime'):
                fields = 'title malId anilistId episode mode'
                entry['adapter'] = 'anime'
                settings['strategy'] = 'web'
            else:
                fields = 'tmdbId imdbId anilistId season episode'
                entry['adapter'] = 'playback'
                entry['settings'] = {
                    'movie_url' if space == 'Movies' else 'series_url': url
                }
            if '|' in url or '{' not in url:
                raise ValueError('Unsupported video template.')
        if not external_link(url, **dict.fromkeys(fields.split(), 'test')):
            raise ValueError('Unsupported link template.')
        rows.append(entry)
        known.add((space, url))
        names.add(name)
        ids.add(key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('import', 'export'))
    parser.add_argument('category', choices=SPACES)
    parser.add_argument('file', type=Path)
    args = parser.parse_args()
    path = (
        private.config_root().parent / 'spaces' / args.category / 'providers.json'
    ).resolve(strict=True)
    original, info = private.read(path, follow_symlinks=False)
    if not private.owner_only(info):
        raise ValueError('Registry must be owner-only.')
    document = json.loads(original)
    rows = document['providers']
    if args.operation == 'export':
        data = dict(
            format='lurkle.providers',
            version=1,
            providers=list(exported(args.category, rows)),
        )
        with args.file.open('x', encoding='utf-8') as out:
            json.dump(data, out, indent=2)
        print('Exported', len(data['providers']))
        return
    data = json.loads(args.file.read_text())
    if (data.get('format'), data.get('version')) not in [
        ('lurkle.backup', 2),
        ('lurkle.providers', 1),
    ]:
        raise ValueError('Expected Lurkle providers or backup.')
    count = len(rows)
    # Package names live in manifests, not in the registry rows.
    reserved = []
    if args.category == 'books':
        from integrations.providers import registry, native

        sources = registry(
            path.parent,
            {'open-library': native('Open Library', 'catalogue')},
            packages=('offers', 'download'),
            adapters={'link': ('link',)},
        )
        reserved = [p['name'] for p in sources.values()]
    elif args.category == 'games':
        from spaces.games.store_providers import MANIFESTS

        reserved = [p['name'] for p in MANIFESTS.values()]
    else:
        from spaces.movies.paths import SOURCES

        reserved = [p['name'] for p in SOURCES.values()]
    merge(args.category, rows, data['providers'], reserved)
    if len(rows) > count:
        text = json.dumps(document, ensure_ascii=False, indent=4) + '\n'
        if len(text.encode()) > private.LIMIT:
            raise ValueError('Registry too large.')
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            output = Path(folder) / 'providers.json'
            output.write_text(text, encoding='utf-8')
            if path.read_text() != original:
                raise ValueError('Registry changed.')
            os.replace(output, path)
    print('Imported', len(rows) - count)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        sys.exit(
            'Cannot transfer links. Check registry permissions, templates and file format.'
        )
