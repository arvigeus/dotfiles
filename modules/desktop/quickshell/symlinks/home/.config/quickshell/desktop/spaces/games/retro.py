"""Explicit ROM scans and cached No-Intro metadata. Only local files are launched."""

import hashlib
import re
import shutil
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

from integrations.providers import external_link
from spaces.movies.provider_http import open_provider

# Directory, Lurkle platform, core, unambiguous extensions, libretro database
SYSTEMS = {
    'nes': (
        'Nintendo Entertainment System',
        'nestopia',
        'nes',
        'Nintendo - Nintendo Entertainment System',
    ),
    'snes': (
        'Super Nintendo Entertainment System',
        'snes9x',
        'sfc smc',
        'Nintendo - Super Nintendo Entertainment System',
    ),
    'gb': ('Game Boy', 'gambatte', 'gb', 'Nintendo - Game Boy'),
    'gbc': ('Game Boy Color', 'gambatte', 'gbc', 'Nintendo - Game Boy Color'),
    'gba': ('Game Boy Advance', 'mgba', 'gba', 'Nintendo - Game Boy Advance'),
    'n64': ('Nintendo 64', 'mupen64plus_next', 'n64 z64 v64', 'Nintendo - Nintendo 64'),
    'nds': ('Nintendo DS', 'melonds', 'nds', 'Nintendo - Nintendo DS'),
    'md': (
        'Sega Mega Drive / Genesis',
        'genesis_plus_gx',
        'md gen smd',
        'Sega - Mega Drive - Genesis',
    ),
    'gg': ('Sega Game Gear', 'genesis_plus_gx', 'gg', 'Sega - Game Gear'),
    'sms': (
        'Sega Master System',
        'genesis_plus_gx',
        'sms',
        'Sega - Master System - Mark III',
    ),
    'psx': ('PlayStation', 'mednafen_psx', 'cue chd pbp m3u', ''),
    'amiga': ('Amiga', 'puae', 'adf adz dms hdf lha ipf', 'Commodore - Amiga'),
    'a2600': ('Atari 2600', 'stella', 'a26', 'Atari - 2600'),
    'a5200': ('Atari 5200', 'a5200', 'a52', 'Atari - 5200'),
    'a7800': ('Atari 7800', 'prosystem', 'a78', 'Atari - 7800'),
    'jaguar': ('Atari Jaguar', 'virtualjaguar', 'j64 jag abs', 'Atari - Jaguar'),
    'coleco': ('ColecoVision', 'bluemsx', 'col', 'Coleco - ColecoVision'),
    'c64': (
        'Commodore 64',
        'vice_x64',
        'd64 d81 t64 tap prg crt g64',
        'Commodore - 64',
    ),
    'pce': (
        'PC Engine / TurboGrafx-16',
        'mednafen_pce_fast',
        'pce',
        'NEC - PC Engine - TurboGrafx 16',
    ),
    'dos': ('DOS', 'dosbox_pure', 'dosz', ''),
    'mame': ('Arcade (MAME)', 'mame', '', ''),
    'fbneo': ('Arcade (FinalBurn Neo)', 'fbneo', '', ''),
    '32x': ('Sega 32X', 'picodrive', '32x', 'Sega - 32X'),
}
BASE = 'https://raw.githubusercontent.com/'
LIBRARY = 'retro:files'


def fingerprint(path, system):
    digest = hashlib.sha1()
    with path.open('rb') as stream:
        if system == 'nes' and stream.read(4) == b'NES\x1a':
            stream.seek(16)
        else:
            stream.seek(0)
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def parse_dat(text):
    records = {}
    payloads = dict(
        re.findall(r'rom \( name "(.+)\.unh" .*?sha1 ([a-f0-9]{40})', text, re.I)
    )
    for block in re.split(r'^game\s*\(', text, flags=re.M)[1:]:
        fields = dict(
            re.findall(r'^\s*(name|region|language|serial)\s+"([^"]+)"', block, re.M)
        )
        hashes = re.findall(r'\bsha1\s+([a-f0-9]{40})\b', block, re.I)
        if hashes and fields.get('name'):
            rom = re.search(r'rom [(] name "(.+)[.]nes"', block, re.I)
            sha = payloads.get(rom[1], hashes[0]) if rom else hashes[0]
            records[sha.lower()] = fields
    if not records:
        raise ValueError('No releases in catalogue.')
    return records


def scan(root, previous):
    result = {}
    skipped = 0
    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.is_symlink():
            continue
        ext = path.suffix[1:].lower()
        folder = path.relative_to(root).parts[0]
        system = next(
            (
                s
                for s, (_, _, extensions, _) in SYSTEMS.items()
                if ext in extensions.split()
            ),
            None,
        )
        if folder == 'pce' and ext == 'chd':
            system = folder
        if not system and ext in ('zip', 'bin', 'iso', 'rom'):
            if folder not in SYSTEMS:
                skipped += 1
                continue
            if folder == 'psx' and ext == 'bin' and any(path.parent.glob('*.cue')):
                continue
            system = folder
        if not system:
            continue
        try:
            stat = path.stat()
            stamp = [stat.st_size, stat.st_mtime_ns, system]
            old = previous.get(str(path), {})
            sha = old['sha'] if old.get('stamp') == stamp else fingerprint(path, system)
            result[str(path)] = dict(stamp=stamp, system=system, sha=sha)
        except OSError:
            skipped += 1
    return result, skipped


def catalog(db, system, refresh):
    if not SYSTEMS[system][3]:
        return {}, ''
    key = 'retro:dat:' + system
    rows = db._cache_get(key)[0] or {}
    if refresh:
        try:
            url = (
                BASE
                + 'libretro/libretro-database/master/metadat/no-intro/'
                + urllib.parse.quote(SYSTEMS[system][3])
                + '.dat'
            )
            with open_provider(
                urllib.request.Request(url), timeout=15, error_type=ValueError
            ) as response:
                rows = parse_dat(response.read(32 * 1024 * 1024).decode())
            db._cache_put(key, rows)
        except (OSError, ValueError):
            return rows, 'Catalogue unavailable. Showing cached and local games.'
    return rows, ''


def game(system, sha, fields, path):
    platform, _, _, database = SYSTEMS[system]
    title = fields.get('name') or Path(path).stem
    row = dict(
        catalogProvider='retro',
        catalogProviderId=system + ':' + sha,
        system=system,
        title=title,
        platforms=[platform],
        installedBy=['retro'] if path else [],
        summary=' · '.join(
            filter(
                None,
                [
                    platform,
                    fields.get('region'),
                    fields.get('language'),
                    fields.get('serial'),
                    Path(path).name if path else 'Catalogue only',
                ],
            )
        ),
    )
    if fields:
        filename = urllib.parse.quote(re.sub(r'[&*/:`<>?\\|"]', '_', title), safe='')
        base = (
            BASE
            + 'libretro-thumbnails/'
            + database.replace(' ', '_')
            + '/master/Named_'
        )
        row.update(
            cover=dict(url=base + 'Boxarts/' + filename + '.png'),
            screenshots=[dict(url=base + 'Snaps/' + filename + '.png')],
        )
    return row


def installed_games(db):
    files = db._cache_get(LIBRARY)[0] or {}
    systems = {}
    for path, entry in files.items():
        systems.setdefault(entry['system'], {})[entry['sha']] = path
    for system, paths in systems.items():
        records, _ = catalog(db, system, False)
        for sha, path in paths.items():
            yield game(system, sha, records.get(sha, {}), path)


def listing(db, r):
    config = db.config()
    system = r.get('system', 'nes')
    if system not in SYSTEMS:
        raise ValueError('Unknown system.')
    root = Path(config.get('rom_root', '~/Games/ROMs')).expanduser().resolve()
    files = db._cache_get(LIBRARY)[0] or {}
    warning = ''
    if r.get('refresh'):
        files, skipped = scan(root, files)
        db._cache_put(LIBRARY, files)
        if skipped:
            warning = f'{skipped} ambiguous or unreadable files skipped. '
    records, error = catalog(db, system, r.get('refresh'))
    paths = {v['sha']: k for k, v in files.items() if v['system'] == system}
    query = r.get('query', '').casefold()
    rows = []
    for sha in records.keys() | paths.keys():
        fields = records.get(sha, {})
        title = fields.get('name') or Path(paths[sha]).stem
        if query not in title.casefold():
            continue
        if any(r.get(k) and r[k] != fields.get(k) for k in ('region', 'language')):
            continue
        rows.append((sha not in paths, title.casefold(), sha))
    rows.sort()
    offset = int(r.get('offset') or 0)
    items = []
    with db._db() as conn:
        for _, _, sha in rows[offset : offset + 40]:
            row = game(system, sha, records.get(sha, {}), paths.get(sha, ''))
            items.append(db._save_game(sha, row, merge=False, connection=conn))
        favorites = {row[0] for row in conn.execute('SELECT game_id FROM favorites')}
    for row in items:
        row['favorite'] = row['id'] in favorites
    return dict(
        items=items,
        next=offset + 40 if len(rows) > offset + 40 else 0,
        warning=warning + error,
        systems=[dict(id=s, name=v[0]) for s, v in SYSTEMS.items()],
        regions=sorted({v['region'] for v in records.values() if v.get('region')}),
        languages=sorted(
            {v['language'] for v in records.values() if v.get('language')}
        ),
    )


def links(db, row):
    title = re.sub(r'(?:\s+(?:\([^()]*\)|\[[^\]]*\]))+$', '', row['title'])
    title = re.sub(r'^(.+?), (The|A|An)(?= - |$)', r'\2 \1', title)
    normalized = ''.join(
        c for c in unicodedata.normalize('NFKD', title) if not unicodedata.combining(c)
    )
    slug = re.sub(
        r'[\W_]+', '-', normalized.lower().replace("'", '').replace('’', '')
    ).strip('-')
    year = re.search(r'\((\d{4})\)', row['title'])
    result = []
    for p in db._providers.values():
        if p.get('adapter') != 'link':
            continue
        cfg = p['settings']
        if cfg.get('platforms') and row['platforms'][0] not in cfg['platforms']:
            continue
        url = external_link(
            cfg.get('url'),
            title=row['title'],
            slug=slug,
            igdbSlug=row.get('igdbSlug'),
            year=year[1] if year else (row.get('releaseDate') or '')[:4],
            sha1=row['catalogProviderId'].split(':')[-1],
            system=row['platforms'][0],
        )
        if url:
            result.append(dict(name=p['name'], url=url))
    return result


def selection(db, r):
    config = db.config()
    found = db._game_by_id(r.get('gameId'))
    if not found or found[1].get('catalogProvider') != 'retro':
        raise ValueError('Select a retro game.')
    row = found[1]
    system = row['system']
    sha = row['catalogProviderId'].split(':')[-1]
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('Invalid retro identity.')
    server = next(
        (p for p in db._providers.values() if p.get('adapter') == 'romm'), None
    )
    if r['op'] == 'romm':
        if not server:
            raise ValueError('Enable a RomM provider.')
        return romm(server, sha)
    extra = (
        enrich(db, row)
        if r['op'] == 'retro_metadata'
        else db._cache_get('retro:metadata:' + sha, 7 * 86400)[0] or {}
    )
    row = row | extra
    platform, core, extensions, _ = SYSTEMS[system]
    files = db._cache_get(LIBRARY)[0] or {}
    path = next(
        (
            Path(k)
            for k, v in files.items()
            if v['system'] + ':' + v['sha'] == row['catalogProviderId']
            and Path(k).is_file()
        ),
        None,
    )
    override = config.get('emulators', {}).get(system)
    executable = shutil.which(override or 'retroarch')
    library = Path('/usr/lib/libretro') / (core + '_libretro.so')
    problems = []
    if not executable:
        problems.append('Missing ' + (override or 'RetroArch'))
    if not override and not library.exists():
        problems.append('Missing core ' + core)
    if system == 'psx' and not override:
        folder = Path(config.get('bios_dir', '~/.config/retroarch/system')).expanduser()
        if not any((folder / f'scph550{i}.bin').is_file() for i in (0, 1, 2)):
            problems.append('Check regional BIOS scph5500/1/2.bin in ' + str(folder))
    if r['op'] == 'retro_play':
        if not path or not executable or (not override and not library.exists()):
            raise ValueError('Check Setup and refresh the library.')
        db._spawn_detached(
            [executable] + ([] if override else ['-L', str(library)]) + [str(path)],
            'Emulator failed to start.',
        )
        return dict(started=True)
    return dict(
        gameId=row['id'],
        links=links(db, row),
        metadata=extra,
        romm=bool(server),
        installed=bool(path),
        setup='\n'.join(
            [
                platform + ' · ' + (extensions or 'zip') + ' · ' + system + '/',
                override or str(library),
                str(path or 'No local copy'),
                *problems,
            ]
        ),
    )


def enrich(db, row):
    """Only an explicit lookup shares a hash with Hasheous."""
    from spaces.games import igdb

    sha = row['catalogProviderId'].split(':')[-1]
    key = 'retro:metadata:' + sha
    cached = db._cache_get(key, 7 * 86400)[0]
    if cached:
        return cached
    match = db._request('https://hasheous.org/api/v1/Lookup/ByHash/sha1/' + sha)
    if not isinstance(match, dict) or not match:
        raise ValueError('No matching Hasheous release.')
    mapping = next(
        (
            m
            for m in match.get('metadata') or []
            if m.get('source') == 'IGDB'
            and m.get('objectType') == 'Game'
            and m.get('status') == 'Mapped'
        ),
        {},
    )
    extra = {}
    link = re.fullmatch(
        r'https://www[.]igdb[.]com/games/([a-z0-9_-]+)', mapping.get('link') or ''
    )
    if link:
        extra['igdbSlug'] = link[1]
    year = str(((match.get('signature') or {}).get('game') or {}).get('year') or '')
    if re.fullmatch('[0-9]{4}', year):
        extra['releaseDate'] = year
    publisher = (match.get('publisher') or {}).get('name')
    if publisher:
        extra['summary'] = row['summary'] + ' · ' + str(publisher)
    identifier = str(mapping.get('immutableId') or '')
    if identifier.isdigit() and db.config_state()['configured']:
        try:
            game = igdb.normalize(db.catalogue.details(int(identifier)) or {})
            for field in (
                'summary',
                'genres',
                'rating',
                'ratingCount',
                'releaseDate',
                'developers',
                'cover',
                'screenshots',
                'artwork',
            ):
                if game.get(field):
                    extra[field] = game[field]
        except (ValueError, KeyError, RuntimeError):
            if not extra:
                raise ValueError('IGDB details unavailable.') from None
    if not extra:
        raise ValueError('No metadata for this release.')
    db._cache_put(key, extra)
    return extra


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def romm(provider, sha):
    import json

    base = provider['settings'].get('url', '').rstrip('/')
    parsed = urllib.parse.urlsplit(base)
    if not external_link(base) or parsed.query or parsed.fragment:
        raise ValueError('Configure an HTTPS RomM base URL.')
    request = urllib.request.Request(base + '/api/roms/by-hash?sha1_hash=' + sha)
    token = provider.get('env', {}).get('TOKEN')
    if token:
        request.add_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.build_opener(NoRedirect).open(
            request, timeout=12
        ) as response:
            identifier = json.loads(response.read(1024 * 1024)).get('id')
    except (OSError, ValueError, AttributeError):
        raise ValueError('RomM lookup failed. Check the library and token.') from None
    if type(identifier) is not int or identifier <= 0:
        raise ValueError('No RomM match.')
    return dict(url=f'{base}/rom/{identifier}/ejs')
