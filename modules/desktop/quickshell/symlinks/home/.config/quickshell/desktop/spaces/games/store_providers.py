"""Native store adapters. The store ID survives a change of launcher."""

from pathlib import Path
import re
import unicodedata

from spaces.games import gog, itch, launch, launcher_setup
from integrations.providers import native, registry, ProviderError


class GamesError(RuntimeError):
    pass


def _safe_text(value, limit=200):
    if not isinstance(value, str):
        value = str(value or '')
    return ''.join(char for char in value[:limit] if char >= ' ' and char not in '\x7f')


def _steam_id(value):
    text = str(value or '').strip()
    return text if re.fullmatch(r'[1-9][0-9]{0,9}', text) else ''


def _epic_id(value):
    text = _safe_text(value, 160).strip()
    return text if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}', text) else ''


def _title_key(title):
    """Compare titles while retaining edition words and sequel numbers."""
    normalized = unicodedata.normalize('NFKC', str(title or ''))
    # Catalogue and launcher names sometimes spell sequels differently (Alan
    # Wake II / Alan Wake 2). Only standalone Roman numerals II–X qualify;
    # edition and DLC words still have to match, and ambiguous matches fail.
    roman_numbers = {
        'II': '2',
        'III': '3',
        'IV': '4',
        'V': '5',
        'VI': '6',
        'VII': '7',
        'VIII': '8',
        'IX': '9',
        'X': '10',
    }
    normalized = re.sub(
        r'\b(?:VIII|VII|III|VI|IV|II|IX|V|X)\b',
        lambda match: roman_numbers[match[0].upper()],
        normalized,
        flags=re.IGNORECASE,
    ).casefold()
    return ' '.join(re.findall(r'[\w]+', normalized, flags=re.UNICODE))


def match_library_item(game, store, library_items, override='', index=None):
    """Match by an intentional override, an exact store ID, then unique exact title."""
    references = [
        str(reference.get('externalId', ''))
        for reference in (game.get('storeReferences') or [])
        if reference.get('store') == store and reference.get('externalId')
    ]
    by_id = (
        index['ids']
        if index is not None
        else {
            str(item.get('externalId', '')): item
            for item in library_items
            if item.get('externalId')
        }
    )
    if override:
        if store == 'itch' and itch.store_url(override):
            matches = [item for item in library_items if item.get('slug') == override]
            return (matches[0], 'override') if len(matches) == 1 else (None, '')
        return (by_id[override], 'override') if override in by_id else (None, '')
    for external_id in references:
        if external_id in by_id:
            return by_id[external_id], 'store-id'
        if store in {'gog', 'itch'}:
            matching = (
                index['slugs'].get(external_id, [])
                if index is not None
                else [item for item in library_items if item.get('slug') == external_id]
            )
            if len(matching) == 1:
                return matching[0], 'store-id'
    # A Steam AppID is the same identity used by local manifests; falling back
    # from a failed explicit ID risks selecting another edition. Epic catalog
    # product IDs may differ from Legendary's app names, so an exact title can
    # still help unless the user supplied a deliberate override.
    # Library records carry launcher IDs, so they need no catalogue fallback.
    # In particular, an ambiguous title split into separate rows must not gain
    # another store's game just because that store has one title match.
    if (
        (store == 'steam' and references)
        or (store == 'gog' and any(gog.product_id(value) for value in references))
        or (store == 'itch' and any(itch.game_id(value) for value in references))
        or game.get('catalogProvider') == 'library'
    ):
        return None, ''

    key = _title_key(game.get('title', ''))
    if not key:
        return None, ''
    matching = (
        index['titles'].get(key, [])
        if index is not None
        else [
            item for item in library_items if _title_key(item.get('title', '')) == key
        ]
    )
    # Edition names are intentionally not stripped; duplicate exact-title entries are ambiguous.
    if len(matching) == 1:
        return matching[0], 'exact-title'
    return None, ''


class Store:
    manager = ''

    def __init__(self, host):
        self.host = host

    def command(self):
        """Optional desktop launcher for the store settings page."""
        return []

    def library(self, refresh=False):
        raise NotImplementedError

    def execute(self, game, game_id, kind, external_id, state):
        raise NotImplementedError


class Steam(Store):
    label = 'Steam'
    validate_reference = staticmethod(_steam_id)

    def library(self, refresh=False):
        return self.host._steam_state()

    def command(self):
        executable = self.host._which('steam')
        return [executable] if executable else []

    def execute(self, game, game_id, kind, external_id, state):
        app_id = _steam_id(external_id)
        executable = state.get('executable') or self.host._which('steam')
        if not app_id or not executable:
            raise GamesError('Steam is not available for this game.')
        if kind == 'play':
            installation = next(
                (item for item in state['items'] if item.get('externalId') == app_id),
                None,
            )
            if not installation or not installation.get('launchable'):
                raise GamesError(
                    'Steam no longer reports this game as installed and launchable.'
                )
            preferences = self.host._effective_launch('steam', app_id)
            if (
                preferences['overlay'] != 'off' or preferences['fpsLimit']
            ) and not self.host._steam_ready(app_id):
                raise GamesError(
                    'Enable performance controls in Games settings → Steam before launching with an overlay or frame limit.'
                )
            self.host._spawn_detached(
                [executable, '-applaunch', app_id],
                'Steam could not launch this game.',
            )
            return {'started': True, 'message': 'Steam launch started.'}
        self.host._spawn_detached(
            [executable, f'steam://{kind}/{app_id}'],
            f'Steam could not start the {kind}.',
        )
        return {'started': True, 'message': f'Steam {kind} prompt opened.'}


class Epic(Store):
    label = 'Epic Games Store'
    validate_reference = staticmethod(_epic_id)

    def library(self, refresh=False):
        return self.host._epic_state(refresh=refresh)

    def execute(self, game, game_id, kind, external_id, state):
        if kind == 'play':
            match, _ = match_library_item(
                game,
                'epic',
                state.get('items', []),
                self.host._store_overrides(game_id).get('epic', ''),
            )
            if (
                not match
                or match.get('externalId') != external_id
                or not match.get('installed')
            ):
                raise GamesError('Legendary no longer reports this game as installed.')
            return self.host._launch_epic(game_id, game, external_id)
        if not _epic_id(external_id):
            raise GamesError('Legendary returned an invalid Epic app name.')
        if kind == 'install' and (
            not state.get('ownershipKnown')
            or external_id not in state.get('ownedIds', [])
        ):
            raise GamesError(
                'Sign in with Legendary and refresh Epic ownership before installing.'
            )
        executable = self.host._which('legendary')
        if not executable:
            raise GamesError('Legendary is not installed.')
        if kind == 'install':
            return self.host._install_epic(game, executable, external_id)
        self.host._spawn_detached(
            [executable, '--yes', kind, external_id],
            f'Legendary could not start the {kind}.',
        )
        return {'started': True, 'message': f'Epic {kind} started in Legendary.'}


class Gog(Store):
    label = 'GOG'
    manager = 'Heroic'
    validate_reference = staticmethod(gog.product_id)

    def library(self, refresh=False):
        return gog.read(self.host.env, self.host._which, self.host._runner)

    def command(self):
        return self.library().get('command', [])

    def execute(self, game, game_id, kind, external_id, state):
        current = self.library()
        command = current.get('command')
        if not command:
            raise GamesError('Heroic Games Launcher is not available.')
        if kind == 'manage':
            self.host._spawn_detached(command, 'Heroic could not be opened.')
        else:
            identifier = gog.product_id(external_id)
            match, _ = match_library_item(
                game,
                'gog',
                current.get('items', []),
                self.host._store_overrides(game_id).get('gog', ''),
            )
            if not identifier or not match or match.get('externalId') != identifier:
                raise GamesError("GOG's library changed. Refresh Games and try again.")
            if kind == 'play' and not match.get('launchable'):
                raise GamesError(
                    'Heroic no longer reports this GOG game as installed and launchable.'
                )
            if kind == 'play':
                preferences = self.host._effective_launch('gog', identifier)
                root = current.get('configRoot')
                if root and (
                    preferences['overlay'] != 'off'
                    or preferences['fpsLimit']
                    or launcher_setup.heroic_managed(root, identifier)
                    or any(
                        value != 'inherit'
                        for key, value in self.host._launch_settings(
                            'gog:' + identifier
                        ).items()
                        if key in launch.PERFORMANCE_KEYS
                    )
                ):
                    if not self.host._heroic_hud(current)[0]:
                        raise GamesError(
                            'Install MangoHud for Heroic from Games settings → GOG before using performance controls.'
                        )
                    launcher_setup.heroic_performance(
                        root,
                        identifier,
                        preferences,
                        configure=not launcher_setup.running(
                            {'heroic', 'Heroic', 'heroic-run'}
                        ),
                    )
            if kind == 'install' and (
                not current.get('ownershipKnown')
                or identifier not in current.get('ownedIds', [])
                or not current.get('installationKnown')
                or match.get('installed')
            ):
                raise GamesError(
                    'Refresh GOG ownership and installations in Heroic before installing.'
                )
            self.host._spawn_detached(
                [*command, f'heroic://launch/gog/{identifier}'],
                f'Heroic could not start the {kind}.',
            )
        return {
            'started': True,
            'handoff': True,
            'message': 'Opened GOG in Heroic.',
        }


class Itch(Store):
    label = 'itch.io'
    manager = 'itch'
    validate_reference = staticmethod(
        lambda value: itch.game_id(value) or itch.store_url(value)
    )

    def library(self, refresh=False):
        return itch.read(self.host.env, self.host._which)

    install_url = 'https://itch.io/app'

    def command(self):
        return itch.command(self.host.env, self.host._which)

    def direct(self):
        command = self.command()
        try:
            version = (
                (command[0], Path(command[0]).stat().st_mtime_ns) if command else None
            )
        except OSError:
            version = None
        cached = getattr(self, '_direct_cache', None)
        if cached is None or cached[0] != version:
            cached = (
                version,
                itch.direct_command(self.host.env, self.host._which, self.host._runner),
            )
            self._direct_cache = cached
        return cached[1]

    def execute(self, game, game_id, kind, external_id, state):
        current = self.library()
        command = current.get('command')
        if not command:
            raise GamesError('The itch desktop app is not installed.')
        if kind == 'manage':
            url = 'itch://library/installed'
        elif kind == 'install':
            identifier = itch.game_id(external_id)
            if identifier not in current['ownedIds'] or any(
                item['externalId'] == identifier and item['installed']
                for item in current['items']
            ):
                raise GamesError(
                    'Refresh your itch library before installing this game.'
                )
            url = f'itch://install?game_id={identifier}'
        else:
            identifier = itch.game_id(external_id)
            item = next(
                (
                    item
                    for item in current['items']
                    if item['externalId'] == identifier and item['launchable']
                ),
                None,
            )
            if kind != 'play' or not item:
                raise GamesError(
                    'itch no longer reports this game as installed. Refresh Games.'
                )
            preferences = self.host._effective_launch('itch', identifier)
            direct = self.direct()
            if direct:
                env = dict(self.host.env)
                args = [*direct, identifier]
                if launch.performance_environment(env, preferences):
                    mangohud = self.host._which('mangohud')
                    if not mangohud:
                        raise GamesError('MangoHud is not installed.')
                    args.insert(0, mangohud)
                self.host._spawn_detached(
                    args, 'itch could not launch this game.', env=env
                )
                return {'started': True, 'message': 'itch launch started.'}
            if preferences['overlay'] != 'off' or preferences['fpsLimit']:
                raise GamesError(
                    'Update itch to a version with direct game launches to use performance controls.'
                )
            url = f'itch://install?game_id={identifier}&launch'
        self.host._spawn_detached([*command, url], 'itch could not be opened.')
        return {'started': True, 'handoff': True, 'message': 'Opened itch.'}


STORES = {'steam': Steam, 'epic': Epic, 'gog': Gog, 'itch': Itch}
STORE_LABELS = {key: adapter.label for key, adapter in STORES.items()}
MANIFESTS = {
    key: native(adapter.label, 'library', 'install', 'launch')
    for key, adapter in STORES.items()
}
MANIFESTS['igdb'] = native('IGDB', 'catalogue')


def configured(directory):
    entries = registry(
        directory, MANIFESTS, adapters={'link': ('link',), 'romm': ('romm',)}
    )
    for key in entries.keys() & STORES.keys():
        if 'library' not in entries[key]['capabilities']:
            raise ProviderError('Store actions require library access.')
    return entries
