"""Storage namespace and private configuration of each owned media worker."""

import json
import os
from pathlib import Path

from integrations import private
from integrations.providers import native, registry, ProviderError

SPACE = os.environ.get('QUICKSHELL_MEDIA_SPACE', 'movies')
if SPACE not in ('movies', 'series', 'games', 'books', 'music'):
    raise ValueError('Unknown media Space.')
ROOT = 'quickshell/desktop/spaces/' + SPACE
CONFIG_DIR = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / ROOT
DATA = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share')) / ROOT
CONFIG = CONFIG_DIR / 'media.json'
CREDENTIALS = ('tmdb_key', 'omdb_key', 'mdblist_key', 'watchmode_key', 'mal_client_id')


class ConfigError(ValueError):
    """media.json cannot be used; the message is meant for the user."""


SOURCES = {
    'tmdb': native('TMDB', 'catalogue'),
    'omdb': native('OMDb', 'metadata'),
    'mdblist': native('MDBList', 'metadata'),
    'watchmode': native('Watchmode', 'availability'),
    'mal': native('MyAnimeList', 'catalogue'),
    'opensubtitles': native('OpenSubtitles', 'subtitles'),
}


def video_registry(path):
    return Path(path).parent.parent / 'video' / 'providers.json'


def media_config(path):
    """Join space preferences and enabled native service bindings for this worker."""
    try:
        text, info = private.read(path, follow_symlinks=True)
    except FileNotFoundError:
        config = {}
    except private.UnreadableFile as error:
        raise ConfigError(str(error)) from None
    else:
        try:
            config = json.loads(text)
        except ValueError:
            raise ConfigError(
                'Cannot read media.json. Check its JSON syntax.'
            ) from None
        if not isinstance(config, dict):
            raise ConfigError('media.json must contain a JSON object.')
        if config.get('player') and not private.owner_only(info):
            raise ConfigError(
                'media.json holds a player command: it must be owned by you with mode 0600.'
            )
        if config.keys() & {
            *CREDENTIALS,
            'anime_sources',
            'providers',
            'opensubtitles',
        }:
            raise ConfigError('Configure media providers in providers.json.')
    try:
        entries = registry(
            video_registry(path).parent,
            SOURCES,
            space=Path(path).parent.name,
            shared_spaces=('movies', 'series'),
            adapters={'playback': ('playback',), 'anime': ('anime',)},
        )
    except ProviderError as error:
        raise ConfigError(str(error)) from None
    for key, p in entries.items():
        env = p['env']
        if key == 'opensubtitles':
            config[key] = {
                **p['settings'],
                **{
                    k.lower(): v
                    for k, v in env.items()
                    if k in ('API_KEY', 'USERNAME', 'PASSWORD')
                },
            }
        elif key == 'mal':
            config['mal_client_id'] = env.get('CLIENT_ID', '')
        elif key in SOURCES:
            config[key + '_key'] = env.get('API_KEY', '')
        else:
            anime = p['adapter'] == 'anime'
            source = dict(p['settings'], name=p['name'])
            if anime:
                source['env'] = env
            config.setdefault('anime_sources' if anime else 'providers', []).append(
                source
            )
    return config


def extra_library_roots(kind):
    """User-owned library locations; provisioning copies only the example."""
    key = {'movie': 'movies', 'tv': 'series'}.get(kind)
    if not key:
        return []
    config = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / (
        'quickshell/desktop/integrations/media-library.json'
    )
    try:
        text, _ = private.read(config, follow_symlinks=False)
        settings = json.loads(text)
    except FileNotFoundError:
        return []
    except (private.UnreadableFile, ValueError) as error:
        raise ValueError(f'Cannot read {config}: {error}') from None
    if not isinstance(settings, dict):
        raise ValueError(f'{config} must contain a JSON object.')
    values = settings.get(key, [])
    if not isinstance(values, list) or any(
        not isinstance(p, str) or not p.strip() for p in values
    ):
        raise ValueError(f'{config}: {key} must be a list of directory paths.')
    roots = []
    for value in values:
        root = Path(value.replace('$HOME', str(Path.home()))).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise ValueError(
                f'Library directory does not exist or is not absolute: {value}'
            )
        root = root.resolve()
        if root not in roots:
            roots.append(root)
    return roots
