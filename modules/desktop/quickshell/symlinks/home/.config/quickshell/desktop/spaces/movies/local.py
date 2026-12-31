"""Identity-based local library shared by catalogue and torrent workers."""

import ctypes
import errno
import functools
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path


from spaces.movies.paths import SPACE, extra_library_roots

_transfers = set()
_transfer_lock = threading.Lock()


def cleanup_transfers():
    with _transfer_lock:
        for path in tuple(_transfers):
            path.unlink(missing_ok=True)


@contextmanager
def transfer(directory, prefix, suffix=''):
    """A hidden in-flight file that worker close removes (see cleanup_transfers)."""
    descriptor, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=directory)
    os.close(descriptor)
    temporary = Path(name)
    with _transfer_lock:
        _transfers.add(temporary)
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)
        with _transfer_lock:
            _transfers.discard(temporary)


# link() publishes without replacing anything. These errors usually mean the
# filesystem (vfat, exFAT, some FUSE mounts) has no hard links; renameat2 with
# RENAME_NOREPLACE gives the same guarantee for a file that may be moved.
NO_LINKS = frozenset((errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK))
EXISTS = 'A different file already exists at the library destination.'


@functools.cache
def _renameat2():
    function = ctypes.CDLL(None, use_errno=True).renameat2
    function.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    )
    return function


def rename_noreplace(source, target):
    """rename(2) that raises FileExistsError rather than replace the target."""
    at_cwd, noreplace = -100, 1
    if _renameat2()(
        at_cwd, os.fsencode(source), at_cwd, os.fsencode(target), noreplace
    ):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(source), None, str(target))


def place(temporary, target):
    """Publish a private temporary at target without replacing anything.

    Without hard links it is renamed instead, so it is gone afterwards.
    """
    try:
        os.link(temporary, target)
    except OSError as error:
        if error.errno not in NO_LINKS:
            raise
        rename_noreplace(temporary, target)


def publish(source, target, *, move=False):
    """Make a complete source appear at target without replacing anything.

    move=True removes the source once the target is complete.
    """
    source, target = Path(source), Path(target)
    try:
        try:
            os.link(source, target)
        except OSError as error:
            if not move or error.errno not in NO_LINKS:
                raise
            # Same filesystem without hard links: one rename moves it.
            rename_noreplace(source, target)
            return
    except FileExistsError:
        raise ValueError(EXISTS) from None
    except OSError:
        # Another filesystem: copy beside the target, then publish it.
        with transfer(target.parent, '.' + SPACE + '-import-') as temporary:
            shutil.copy2(source, temporary)
            with temporary.open('rb') as stream:
                os.fsync(stream.fileno())
            try:
                place(temporary, target)
            except FileExistsError:
                raise ValueError(EXISTS) from None
    if move:
        source.unlink()


def move_file(source, target):
    """Publish a complete file without overwriting; keep the source until then."""
    publish(source, target, move=True)


VIDEO_EXTENSIONS = {'.mkv', '.mp4', '.webm', '.avi', '.mov', '.m4v'}
SUBTITLE_EXTENSIONS = {'.srt', '.ass', '.ssa', '.vtt', '.sub', '.idx'}
AUDIO_EXTENSIONS = {'.mka', '.flac', '.mp3', '.m4a', '.ogg', '.opus', '.wav'}
BOOK_EXTENSIONS = {'.epub', '.pdf', '.mobi', '.azw3', '.cbz', '.cbr'}
GAME_EXTENSIONS = {
    '.zip',
    '.7z',
    '.tar',
    '.gz',
    '.xz',
    '.bz2',
    '.iso',
    '.bin',
    '.cue',
    '.appimage',
    '.exe',
    '.sh',
    '.deb',
    '.rpm',
    '.dmg',
}
EXTENSIONS = {
    'movie': VIDEO_EXTENSIONS,
    'tv': VIDEO_EXTENSIONS,
    'music': AUDIO_EXTENSIONS,
    'book': BOOK_EXTENSIONS,
    'game': GAME_EXTENSIONS,
}


def xdg_dir(name, fallback):
    """Resolve the XDG user directory, including user-dirs.dirs on desktops."""
    value = os.environ.get(name)
    if not value:
        config = (
            Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
            / 'user-dirs.dirs'
        )
        try:
            match = re.search(
                r'^' + re.escape(name) + r'="([^"]*)"\s*$', config.read_text(), re.M
            )
            value = match.group(1) if match else None
        except OSError:
            pass
    value = (value or str(Path.home() / fallback)).replace('$HOME', str(Path.home()))
    return Path(value).expanduser()


def library_root(kind):
    if kind in ('movie', 'tv'):
        return xdg_dir('XDG_VIDEOS_DIR', 'Videos') / (
            'Movies' if kind == 'movie' else 'Series'
        )
    if kind == 'music':
        return xdg_dir('XDG_MUSIC_DIR', 'Music')
    if kind == 'book':
        return xdg_dir('XDG_DOCUMENTS_DIR', 'Documents') / 'Books'
    if kind == 'game':
        return (
            Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
            / 'quickshell/desktop/spaces/games'
        )
    raise ValueError('Unsupported local library type.')


def safe_name(value):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', ' ', str(value or '')).strip(' .')
    return re.sub(r'\s+', ' ', name)[:160] or 'Untitled'


def fit(stem, suffix=''):
    """Trim a path component to the 255-byte filesystem limit, keeping its suffix."""
    room = 255 - len(suffix.encode())
    if len(stem.encode()) > room:
        stem = stem.encode()[:room].decode('utf-8', 'ignore').rstrip(' .-')
    return stem + suffix


def media_sidecar_path(path):
    path = Path(path)
    return path.with_suffix(path.suffix + '.' + SPACE + '.json')


def media_sidecar_paths(path):
    path = Path(path)
    current = media_sidecar_path(path)
    candidates = [current]
    try:
        candidates.extend(
            item
            for item in sorted(path.parent.iterdir())
            if item != current
            and item.is_file()
            and not item.is_symlink()
            and item.name.startswith(path.name + '.')
            and item.name.endswith('.json')
        )
    except OSError:
        pass
    return candidates


def identity(title):
    kind = title.get('kind')
    identifier = title.get('imdbId') or title.get('id') or ''
    if kind in ('movie', 'tv') and title.get('tmdbId') and not title.get('imdbId'):
        identifier = f'tmdb:{kind}:{title["tmdbId"]}'
    if not kind or not identifier:
        raise ValueError('A catalogue identity is required before importing.')
    return str(identifier)


def label(title):
    year = str(title.get('year') or '')[:4]
    return fit(safe_name(title.get('title')), f' ({year})' if year.isdigit() else '')


def episode_numbers(name):
    match = re.search(r'(?i)\bS(\d{1,2})[ ._-]*E(\d{1,3})\b', name)
    return (int(match[1]), int(match[2])) if match else None


def subtitle_associations(videos, subtitles):
    """Assign source-folder subtitles to videos before their filenames change.

    Exact video stems win over episode numbers. An otherwise unmatched lone
    subtitle follows the lone video in its folder when it has no episode ID.
    Ambiguous subtitles stay untouched.
    """
    videos = [Path(path) for path in videos]
    subtitles = [Path(path) for path in subtitles]
    result = {video: [] for video in videos}
    for subtitle in subtitles:
        if (
            subtitle.suffix.lower() not in SUBTITLE_EXTENSIONS
            or not subtitle.is_file()
            or subtitle.is_symlink()
        ):
            continue
        siblings = [video for video in videos if video.parent == subtitle.parent]
        sibling_subtitles = [
            path
            for path in subtitles
            if path.parent == subtitle.parent
            and path.suffix.lower() in SUBTITLE_EXTENSIONS
        ]
        number = episode_numbers(subtitle.stem)
        matches = []
        for video in siblings:
            video_number = episode_numbers(video.stem)
            if number and video_number and number != video_number:
                continue
            stem = video.stem
            prefix = subtitle.stem[: len(stem)].casefold() == stem.casefold()
            if prefix and (
                len(subtitle.stem) == len(stem) or subtitle.stem[len(stem)] in '._- '
            ):
                matches.append((3, video, subtitle.stem[len(stem) :]))
            elif number and number == video_number:
                marker = re.search(r'(?i)\bS\d{1,2}[ ._-]*E\d{1,3}\b', subtitle.stem)
                assert marker is not None
                matches.append((2, video, subtitle.stem[marker.end() :]))
            elif len(siblings) == len(sibling_subtitles) == 1 and not number:
                matches.append((1, video, ''))
        if matches:
            matches.sort(key=lambda row: row[0], reverse=True)
            if len(matches) == 1 or matches[0][0] > matches[1][0]:
                _, video, suffix = matches[0]
                result[video].append((subtitle, suffix))
    return result


def in_extra_library(source, kind):
    return any(
        Path(source).resolve().is_relative_to(root)
        for root in extra_library_roots(kind)
    )


def destination(title, source, season=None, episode=None, preserve_name=False):
    kind = title['kind']
    suffix = source.suffix.lower()
    if kind == 'game' and source.name.lower().endswith(
        ('.tar.gz', '.tar.xz', '.tar.bz2')
    ):
        suffix = ''.join(source.suffixes[-2:]).lower()
    if suffix not in EXTENSIONS[kind] and not (
        kind == 'game' and suffix in ('.tar.gz', '.tar.xz', '.tar.bz2')
    ):
        raise ValueError('This file type is not supported in the selected library.')
    root = library_root(kind)
    name = label(title)
    if kind == 'movie':
        return (
            source
            if in_extra_library(source, kind)
            else root / name / fit(name, suffix)
        )
    if kind == 'tv':
        numbers = (
            (season, episode)
            if season is not None and episode is not None
            else episode_numbers(source.name)
        )
        if numbers is None:
            raise ValueError(
                'A TV file needs an S01E01 episode number before it can be imported.'
            )
        s, e = map(int, numbers)
        if not (0 <= s <= 99 and 1 <= e <= 999):
            raise ValueError('Season must be 0–99 and episode must be 1–999.')
        end = int(title.get('episodeEnd') or e)
        if not e <= end <= 999:
            raise ValueError(
                'The last episode must be between the first episode and 999.'
            )
        episode_title = str(title.get('episodeTitle') or '').strip()
        episode_name = f' - {safe_name(episode_title)}' if episode_title else ''
        code = f'S{s:02d}E{e:02d}' + (f'E{end:02d}' if end != e else '')
        filename = fit(f'{code}{episode_name}', suffix)
        if in_extra_library(source, kind):
            return source.with_name(filename)
        return root / name / f'Season {s:02d}' / filename
    if kind == 'music':
        artist = safe_name(title.get('artist'))
        album = safe_name(title.get('album'))
        release = str(title.get('releaseDate') or title.get('release_date') or '')[:10]
        if not (
            title.get('artist')
            and title.get('album')
            and re.fullmatch(r'\d{4}-\d{2}-\d{2}', release)
        ):
            raise ValueError(
                'Music needs artist, album, and full release date for the flat filename.'
            )
        return root / fit(
            f'{safe_name(title.get("title"))} - {artist} - {album} ({release})', suffix
        )
    if kind == 'book':
        author = fit(safe_name(title.get('author') or 'Unknown author'))
        return root / author / name / fit(name, suffix)
    return (
        root
        / name
        / (fit(safe_name(source.name)) if preserve_name else fit(name, suffix))
    )


def write_nfo(path, title, *, original_name='', release_name='', source=''):
    kind = title['kind']
    if kind not in ('movie', 'tv'):
        sidecar = media_sidecar_path(path)
        if not sidecar.exists():
            sidecar.write_text(
                json.dumps(
                    {
                        key: title.get(key)
                        for key in (
                            'kind',
                            'id',
                            'title',
                            'year',
                            'artist',
                            'album',
                            'releaseDate',
                            'author',
                        )
                        if title.get(key)
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + '\n'
            )
        return
    target = (path.parent if kind == 'movie' else path.parent.parent) / (
        'movie.nfo' if kind == 'movie' else 'tvshow.nfo'
    )
    if in_extra_library(path, kind):
        target = (
            path.with_suffix('.nfo')
            if kind == 'movie'
            else (
                path.parent.parent
                if re.fullmatch(r'(?i)Season[ ._-]*\d+', path.parent.name)
                else path.parent
            )
            / 'tvshow.nfo'
        )
    created = not target.exists()
    if created:
        root = ET.Element('movie' if kind == 'movie' else 'tvshow')
        ET.SubElement(root, 'title').text = str(title.get('title') or '')
        if title.get('year'):
            ET.SubElement(root, 'year').text = str(title['year'])[:4]
        identifier = str(title.get('id') or '')
        imdb = title.get('imdbId') or (
            identifier if re.fullmatch(r'tt\d+', identifier) else ''
        )
        tmdb_alias = re.fullmatch(r'tmdb:(?:movie|tv):(\d+)', identifier)
        tmdb = title.get('tmdbId') or (tmdb_alias[1] if tmdb_alias else '')
        ids = [('imdb', imdb), ('tmdb', tmdb)]
        default = 'imdb' if imdb else 'tmdb'
        for provider, value in ids:
            if value:
                ET.SubElement(
                    root,
                    'uniqueid',
                    type=provider,
                    default='true' if provider == default else 'false',
                ).text = str(value)
        target.write_bytes(ET.tostring(root, encoding='utf-8', xml_declaration=True))
    if not original_name:
        return
    release_target = (
        target if kind == 'movie' and created else path.with_suffix('.release.nfo')
    )
    try:
        root = (
            ET.parse(release_target).getroot()
            if release_target.exists()
            else ET.Element('episodedetails')
        )
    except ET.ParseError:
        return
    if kind == 'tv':
        numbers = episode_numbers(path.name)
        if numbers:
            for key, value in zip(('season', 'episode'), numbers, strict=True):
                if root.find(key) is None:
                    ET.SubElement(root, key).text = str(value)
    release = next(
        (item for item in root if item.tag.lower().endswith('release')), None
    )
    if release is None or release.tag != SPACE + 'release':
        if release is not None:
            root.remove(release)
        release = ET.SubElement(root, SPACE + 'release')
    for key, value in (
        ('name', release_name or original_name),
        ('originalfilename', original_name),
        ('source', source),
    ):
        element = release.find(key)
        if element is None:
            element = ET.SubElement(release, key)
        element.text = str(value)
    release_target.write_bytes(
        ET.tostring(root, encoding='utf-8', xml_declaration=True)
    )


def download_snapshot(
    job_id, title, save_path, status, message, progress, torrent=None
):
    return {
        'id': job_id,
        'titleId': identity(title),
        'kind': title['kind'],
        'savePath': torrent['save_path'] if torrent else save_path,
        'active': status not in ('imported', 'review')
        and (bool(torrent) or not message),
        'title': title.get('title') or '',
        'status': status
        if status in ('imported', 'review')
        else (torrent.get('state') if torrent else status),
        'progress': progress,
        'total': int(torrent.get('size') or 0) if torrent else 0,
        'downloaded': int(torrent.get('downloaded') or 0) if torrent else 0,
        'speed': int(torrent.get('dlspeed') or 0) if torrent else 0,
        'eta': int(torrent.get('eta') or 0)
        if torrent and torrent.get('eta') not in (None, 8640000)
        else None,
        'record': title,
        'message': message,
    }


class LocalLibrary:
    def __init__(self, data):
        self.data = Path(data)
        self.data.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS local_files ('
                'kind TEXT NOT NULL, title_id TEXT NOT NULL, season INTEGER NOT NULL DEFAULT 0, '
                'episode INTEGER NOT NULL DEFAULT 0, path TEXT NOT NULL UNIQUE, '
                'title_json TEXT NOT NULL, PRIMARY KEY(kind,title_id,season,episode,path))'
            )
            db.execute(
                'CREATE TABLE IF NOT EXISTS local_sources ('
                "path TEXT PRIMARY KEY, torrent_hash TEXT NOT NULL DEFAULT '', "
                "source_path TEXT NOT NULL DEFAULT '')"
            )

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.data / 'library.sqlite', timeout=20)
        try:
            with db:
                yield db
        finally:
            db.close()

    def download_rows(self, kind):
        with self.db() as db:
            # The torrent worker creates its own tables on first use.
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='torrent_downloads'"
            ).fetchone():
                return []
            rows = db.execute(
                'SELECT id,save_path,title_json,status,message,torrent_hash,created_at '
                'FROM torrent_downloads ORDER BY rowid DESC'
            ).fetchall()
        saved = []
        for job_id, path, payload, status, message, torrent_hash, created_at in rows:
            title = json.loads(payload)
            if not kind or title['kind'] == kind:
                saved.append(
                    (job_id, path, title, status, message, torrent_hash, created_at)
                )
        return saved

    def finished_downloads(self, kind):
        """Return None when live progress or import work needs qBittorrent."""
        rows = self.download_rows(kind)
        if any(row[3] not in ('imported', 'review') for row in rows):
            return None
        return [
            download_snapshot(job_id, title, path, status, message, 1.0)
            for job_id, path, title, status, message, _, _ in rows
        ]

    def add(
        self,
        title,
        source,
        *,
        season=None,
        episode=None,
        preserve_name=False,
        torrent_hash='',
        move=False,
        source_path=None,
        release_name='',
        association_videos=None,
    ):
        source = Path(source)
        if not source.is_file() or source.is_symlink():
            raise ValueError('The completed file is unavailable or is a symbolic link.')
        target = destination(title, source, season, episode, preserve_name)
        subtitle_moves = []
        if title['kind'] in ('movie', 'tv') and move and source != target:
            siblings = list(source.parent.iterdir())
            videos = {
                path
                for path in siblings
                if path.is_file()
                and not path.is_symlink()
                and path.suffix.lower() in VIDEO_EXTENSIONS
            }
            videos.update(
                Path(path)
                for path in association_videos or []
                if Path(path).parent == source.parent
            )
            subtitles = [
                path for path in siblings if path.suffix.lower() in SUBTITLE_EXTENSIONS
            ]
            for subtitle, remainder in subtitle_associations(videos, subtitles).get(
                source, []
            ):
                renamed = target.with_name(
                    target.stem + remainder + subtitle.suffix.lower()
                )
                if renamed.exists() and renamed != subtitle:
                    raise ValueError(
                        f'A subtitle already exists at the library destination: {renamed.name}'
                    )
                if any(previous == renamed for _, previous in subtitle_moves):
                    raise ValueError(
                        f'Several subtitles would have the same library name: {renamed.name}'
                    )
                subtitle_moves.append((subtitle, renamed))
        target.parent.mkdir(parents=True, exist_ok=True)
        created = False
        moved = False
        moved_subtitles = []
        if target.exists():
            if not target.samefile(source):
                raise ValueError(
                    'A different file already exists at the library destination.'
                )
        elif move:
            move_file(source, target)
            created = moved = True
        else:
            publish(source, target)
            created = True
        try:
            for subtitle, renamed in subtitle_moves:
                if subtitle != renamed:
                    move_file(subtitle, renamed)
                    moved_subtitles.append((subtitle, renamed))
            write_nfo(
                target,
                title,
                original_name=Path(source_path or source).name,
                release_name=release_name,
                source='qBittorrent' if torrent_hash else 'Local',
            )
            numbers = (
                (season, episode)
                if season is not None and episode is not None
                else episode_numbers(target.name)
            )
            s, e = numbers if title['kind'] == 'tv' else (0, 0)
            with self.db() as db:
                db.execute(
                    'INSERT OR REPLACE INTO local_files VALUES (?,?,?,?,?,?)',
                    (
                        title['kind'],
                        identity(title),
                        s,
                        e,
                        str(target),
                        json.dumps(title),
                    ),
                )
                db.execute(
                    'INSERT OR REPLACE INTO local_sources VALUES (?,?,?)',
                    (str(target), torrent_hash, str(source_path or source)),
                )
        except Exception:
            for subtitle, renamed in reversed(moved_subtitles):
                move_file(renamed, subtitle)
            if moved:
                move_file(target, source)
            elif created:
                target.unlink(missing_ok=True)
            raise
        if move and not moved and source.resolve() != target.resolve():
            source.unlink()
        return str(target)

    def source(self, path):
        with self.db() as db:
            row = db.execute(
                'SELECT torrent_hash,source_path FROM local_sources WHERE path=?',
                (str(path),),
            ).fetchone()
        return (
            {'torrent_hash': row[0], 'source_path': row[1]}
            if row
            else {'torrent_hash': '', 'source_path': ''}
        )

    def replace_registered_path(self, source, target):
        """Retire a renamed file's old index entry and follow its managed subtitles."""
        source, target = Path(source), Path(target)
        if source == target:
            return
        with self.db() as db:
            if not db.execute(
                'SELECT 1 FROM local_files WHERE path=?', (str(source),)
            ).fetchone():
                return
            old_release, new_release = (
                source.with_suffix('.release.nfo'),
                target.with_suffix('.release.nfo'),
            )
            if (
                old_release.is_file()
                and not old_release.is_symlink()
                and not new_release.is_symlink()
            ):
                try:
                    old_root = ET.parse(old_release).getroot()
                    new_root = ET.parse(new_release).getroot()
                    for element in old_root:
                        current = new_root.find(element.tag)
                        if element.tag.lower().endswith('release'):
                            current_release = next(
                                (
                                    item
                                    for item in new_root
                                    if item.tag.lower().endswith('release')
                                ),
                                None,
                            )
                            if current_release is not None:
                                new_root.remove(current_release)
                            current = None
                        if current is None:
                            new_root.append(element)
                    new_release.write_bytes(
                        ET.tostring(new_root, encoding='utf-8', xml_declaration=True)
                    )
                    old_release.unlink()
                except (OSError, ET.ParseError):
                    pass
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='subtitle_managed'"
            ).fetchone():
                subtitles = db.execute(
                    'SELECT path FROM subtitle_managed WHERE video_path=?',
                    (str(source),),
                ).fetchall()
                for (path,) in subtitles:
                    old = Path(path)
                    remainder = old.stem[len(source.stem) :]
                    renamed = target.with_name(target.stem + remainder + old.suffix)
                    if (
                        old.parent == source.parent
                        and old.stem.startswith(source.stem)
                        and renamed.is_file()
                    ):
                        db.execute(
                            'UPDATE OR REPLACE subtitle_managed SET path=?,video_path=? WHERE path=?',
                            (str(renamed), str(target), path),
                        )
            db.execute('DELETE FROM local_files WHERE path=?', (str(source),))
            db.execute('DELETE FROM local_sources WHERE path=?', (str(source),))

    def remove(self, paths):
        """Remove registered files; movie and season folders include their extra files."""
        paths = [str(path) for path in paths]
        with self.db() as db:
            rows = db.execute('SELECT kind,path FROM local_files').fetchall()
            registered = {path for _, path in rows}
            if any(path not in registered for path in paths):
                raise ValueError('The selected file is no longer in the local library.')
            folders = set()
            for path in paths:
                kind = next(kind for kind, saved in rows if saved == path)
                if kind in ('movie', 'tv'):
                    target = Path(path)
                    folder = target.parent
                    # Extra roots can be flat collections containing many titles.
                    # Only their selected file and matching sidecars are owned.
                    if in_extra_library(target, kind):
                        continue
                    root = library_root(kind).resolve()
                    # Compare resolved paths: a linked Videos directory must not
                    # let a row in the root itself select the whole library.
                    resolved = folder.resolve()
                    if (
                        folder.is_symlink()
                        or resolved == root
                        or not resolved.is_relative_to(root)
                    ):
                        raise ValueError('The library folder is unsafe to remove.')
                    folders.add(folder)
            paths = sorted(
                set(paths)
                | {
                    saved
                    for _, saved in rows
                    if any(Path(saved).is_relative_to(folder) for folder in folders)
                }
            )
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='subtitle_managed'"
            ).fetchone():
                db.executemany(
                    'DELETE FROM subtitle_managed WHERE video_path=?',
                    ((path,) for path in paths),
                )
            for folder in sorted(
                folders, key=lambda value: len(value.parts), reverse=True
            ):
                if folder.exists():
                    shutil.rmtree(folder)
            for path in paths:
                target = Path(path)
                kind = db.execute(
                    'SELECT kind FROM local_files WHERE path=?', (path,)
                ).fetchone()[0]
                if not any(target.is_relative_to(folder) for folder in folders):
                    target.unlink(missing_ok=True)
                    if kind in ('movie', 'tv'):
                        for sidecar in target.parent.glob('*'):
                            if sidecar.is_symlink() or not sidecar.is_file():
                                continue
                            if (
                                sidecar == target.with_suffix('.nfo')
                                or sidecar == target.with_suffix('.release.nfo')
                                or (
                                    sidecar.suffix.lower() in SUBTITLE_EXTENSIONS
                                    and (
                                        sidecar.stem == target.stem
                                        or sidecar.stem.startswith(target.stem + '.')
                                    )
                                )
                            ):
                                sidecar.unlink()
                    for sidecar in media_sidecar_paths(target):
                        try:
                            value = json.loads(sidecar.read_text())
                        except (OSError, ValueError):
                            continue
                        if (
                            isinstance(value, dict)
                            and value.get('kind')
                            and value.get('id')
                        ):
                            sidecar.unlink(missing_ok=True)
                db.execute('DELETE FROM local_sources WHERE path=?', (path,))
                db.execute('DELETE FROM local_files WHERE path=?', (path,))
                folder = (
                    target.parent
                    if kind == 'movie'
                    else target.parent.parent
                    if kind == 'tv'
                    else None
                )
                if kind in ('movie', 'tv') and in_extra_library(target, kind):
                    folder = None
                if (
                    folder
                    and not db.execute(
                        'SELECT 1 FROM local_files WHERE kind=? AND path LIKE ? LIMIT 1',
                        (kind, str(folder) + '/%'),
                    ).fetchone()
                ):
                    (
                        folder / ('movie.nfo' if kind == 'movie' else 'tvshow.nfo')
                    ).unlink(missing_ok=True)
                parent = (
                    target.parent if target.parent.exists() else target.parent.parent
                )
                root = library_root(kind)
                while (
                    parent != root and parent.is_relative_to(root) and parent.is_dir()
                ):
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent

    def list(self, kind):
        with self.db() as db:
            rows = db.execute(
                "SELECT f.title_id,f.path,f.title_json,COALESCE(s.torrent_hash,'') "
                'FROM local_files f LEFT JOIN local_sources s ON s.path=f.path '
                'WHERE f.kind=? ORDER BY f.title_id',
                (kind,),
            ).fetchall()
        titles = {}
        for identifier, path, payload, torrent_hash in rows:
            if Path(path).is_file():
                title = json.loads(payload)
                title = {
                    key: value
                    for key, value in title.items()
                    if key not in ('season', 'episode', 'episodeTitle')
                }
                titles[identifier] = title | {
                    'local': True,
                    'localPath': path,
                    'torrent': bool(torrent_hash),
                }
        return sorted(
            titles.values(), key=lambda item: str(item.get('title') or '').casefold()
        )

    def files(self, title):
        aliases = {
            str(value) for value in (title.get('id'), title.get('imdbId')) if value
        }
        if title.get('tmdbId'):
            aliases.add(f'tmdb:{title["kind"]}:{title["tmdbId"]}')
        if not aliases:
            return []
        with self.db() as db:
            rows = db.execute(
                'SELECT f.title_id,f.season,f.episode,f.path,f.title_json,'
                "COALESCE(s.torrent_hash,'') "
                'FROM local_files f LEFT JOIN local_sources s ON s.path=f.path WHERE f.kind=? '
                'ORDER BY f.season,f.episode,f.path',
                (title['kind'],),
            ).fetchall()
        files = []
        for identifier, season, episode, path, payload, torrent_hash in rows:
            stored = json.loads(payload)
            ids = {identifier} | {
                str(value)
                for value in (stored.get('imdbId'), stored.get('id'))
                if value
            }
            if stored.get('tmdbId'):
                ids.add(f'tmdb:{stored["kind"]}:{stored["tmdbId"]}')
            if not aliases.isdisjoint(ids) and Path(path).is_file():
                files.extend(
                    {
                        'season': season,
                        'episode': number,
                        'episodeTitle': stored.get('episodeTitle') or '',
                        'path': path,
                        'torrent': bool(torrent_hash),
                    }
                    for number in range(
                        episode, int(stored.get('episodeEnd') or episode) + 1
                    )
                )
        return sorted(
            files, key=lambda row: (row['season'], row['episode'], row['path'])
        )
