#!/usr/bin/env python3
"""Owned JSON-lines media worker. Metadata API keys stay in this process."""

import concurrent.futures
import hashlib
import html
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from spaces.movies import anime_sources
from spaces.movies.local import LocalLibrary
from spaces.movies.provider_http import open_provider
from spaces.movies.records import (
    TMDB_GENRES,
    MediaError,
    anilist_title,
    anime_cast,
    anime_kind,
    anime_related,
    clean_spoiler,
    credit_role,
    image_url,
    merge_ratings,
    official_anime_title,
    omdb_title,
    tmdb_credits,
    tmdb_release_dates,
    tmdb_title,
    tmdb_trailers,
)

from spaces.movies.paths import DATA, ROOT, ConfigError, media_config, video_registry
from integrations.command import CommandRunner

CINEMETA = 'https://v3-cinemeta.strem.io'
TVMAZE = 'https://api.tvmaze.com'


def public_title(d, maze=False, kind='movie'):
    imdb = (
        (d.get('externals') or {}).get('imdb')
        if maze
        else d.get('imdb_id') or d.get('id')
    )
    if not re.fullmatch(r'tt[0-9]+', str(imdb)):
        imdb = ''
    if not imdb and not maze:
        raise MediaError('Missing IMDb identifier.')
    date = d.get('premiered') if maze else d.get('releaseInfo')
    rating = (d.get('rating') or {}).get('average') if maze else d.get('imdbRating')
    return dict(
        id=imdb or f'tvmaze:{d["id"]}',
        imdbId=imdb,
        mazeId=d.get('id') if maze else None,
        kind='tv' if maze else kind,
        title=d.get('name') or '',
        year=str(date or '')[:4] if str(date or '')[:4].isdigit() else '',
        poster=(d.get('image') or {}).get('medium') if maze else d.get('poster'),
        backdrop=d.get('background') or '',
        genres=d.get('genres') or [],
        plot=html.unescape(
            re.sub('<[^>]*>', '', d.get('summary') or d.get('description') or '')
        ),
        rating=float(rating)
        if re.fullmatch(r'[0-9]+(?:[.][0-9]+)?', str(rating))
        else None,
    )


def browse_public(kind, q, f, token, cache=None):
    page = int(token.split(':')[1]) if token else 0
    if kind == 'movie':
        params = (
            {'search': q}
            if q
            else {
                k: v for k, v in [('genre', f.get('genre')), ('skip', 50 * page)] if v
            }
        )
        extra = (
            '/' + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
            if params
            else ''
        )
        data = (
            http(CINEMETA + '/catalog/movie/top' + extra + '.json').get('metas') or []
        )
        rows = [
            public_title(d)
            for d in data
            if re.fullmatch(r'tt[0-9]+', str(d.get('imdb_id') or d.get('id')))
        ]
    else:
        if q:
            data = [d['show'] for d in http(TVMAZE + '/search/shows', dict(q=q))]
        else:
            batch, offset = divmod(page, 10)
            key = f'tvmaze:index:{batch}'
            shows = cache.get(key, 900) if cache else None
            if shows is None:
                shows = http(TVMAZE + '/shows', dict(page=batch))
                if cache:
                    cache.put(key, shows)
            data = shows[offset * 25 : (offset + 1) * 25]
            following = page + 1 if len(shows) > (offset + 1) * 25 else (batch + 1) * 10
            return [
                public_title(d, True) for d in data
            ], f'public:{following}' if data else ''
        rows = [public_title(d, True) for d in data]
    return rows, f'public:{page + 1}' if data and not q else ''


def public_episode_info(t, e):
    if t.get('mazeId'):
        return dict(
            rating=(e.get('rating') or {}).get('average'),
            ratingSource='TVmaze',
            catalogUrl=e.get('url') or '',
        )
    imdb = e.get('imdb_id') or ''
    tvdb = str(e.get('tvdb_id'))
    url = ''
    if imdb != t.get('imdbId') and re.fullmatch(r'tt[0-9]+', imdb):
        url = f'https://www.imdb.com/title/{imdb}/'
    elif re.fullmatch('[1-9][0-9]*', tvdb):
        url = f'https://thetvdb.com/dereferrer/episode/{tvdb}'
    return dict(rating=e.get('rating'), ratingSource='Cinemeta', catalogUrl=url)


def public_episodes(t, season):
    if t.get('mazeId'):
        data = http(f'{TVMAZE}/shows/{int(t["mazeId"])}/episodes')
    elif re.fullmatch(r'tt[0-9]+', t.get('imdbId') or ''):
        data = (
            http(f'{CINEMETA}/meta/series/{t["imdbId"]}.json').get('meta') or {}
        ).get('videos') or []
    else:
        raise MediaError('No public episode identifier.')
    if season is None:
        return dict(
            seasons=[
                str(n)
                for n in sorted(
                    {e['season'] for e in data if isinstance(e.get('season'), int)}
                )
            ]
        )
    return dict(
        items=[
            dict(
                season=str(season),
                **public_episode_info(t, e),
                number=e.get('number') or e.get('episode'),
                title=e.get('name') or e.get('title') or '',
                plot=re.sub('<[^>]*>', '', e.get('summary') or e.get('overview') or ''),
                date=(e.get('airdate') or e.get('released') or '')[:10],
                image=(e.get('image') or {}).get('medium') or e.get('thumbnail') or '',
            )
            for e in data
            if str(e.get('season')) == str(season)
            and (e.get('number') or e.get('episode'))
        ],
        next='',
    )


TMDB = 'https://api.themoviedb.org/3'
OMDB = 'https://www.omdbapi.com/'
MAL = 'https://api.myanimelist.net/v2'
ANILIST = 'https://graphql.anilist.co'
ANIMAP = 'https://animap.id'
MAL_FIELDS = (
    'id,title,main_picture,alternative_titles,start_date,synopsis,mean,'
    'num_scoring_users,nsfw,media_type,status,genres,num_episodes,average_episode_duration,studios'
)
MAL_DETAIL_FIELDS = MAL_FIELDS + ',start_season,source,rating,background'
ANILIST_FIELDS = """id idMal title { romaji english native } synonyms format status
    description(asHtml:false) startDate { year } coverImage { extraLarge large }
    bannerImage genres episodes duration nextAiringEpisode { episode }
    studios(isMain:true) { nodes { name } } trailer { id site }"""
ANILIST_BROWSE = (
    """query ($page:Int!, $format:MediaFormat!, $search:String, $genre:String,
    $after:FuzzyDateInt, $before:FuzzyDateInt, $minScore:Int, $sort:[MediaSort]) {
    Page(page:$page, perPage:24) { pageInfo { hasNextPage }
      media(type:ANIME, format:$format, isAdult:false, search:$search, genre:$genre,
        startDate_greater:$after, startDate_lesser:$before,
        averageScore_greater:$minScore, sort:$sort) { """
    + ANILIST_FIELDS
    + """ }
    }
}"""
)
ANILIST_DETAILS = (
    """query ($malId:Int!) {
    Media(idMal:$malId, type:ANIME) { """
    + ANILIST_FIELDS
    + """
      season seasonYear source
      characters(sort:ROLE, perPage:12) { edges {
        role node { id name { full } }
        voiceActors(language:JAPANESE) { id name { full } image { medium } }
      } }
      staff(sort:RELEVANCE, perPage:25) { edges {
        role node { id name { full } image { medium } }
      } }
    }
}"""
)
ANILIST_COLLECTIONS = """query ($malId:Int!) {
    Media(idMal:$malId, type:ANIME) {
      relations { edges { relationType node {
        id idMal format title { english romaji native } coverImage { large } startDate { year }
      } } }
      recommendations(sort:RATING_DESC, perPage:10) { nodes {
        mediaRecommendation {
          id idMal format title { english romaji native } coverImage { large } startDate { year }
        }
      } }
    }
}"""
ANILIST_ENTRY = (
    """query ($malId:Int!) {
    Media(idMal:$malId, type:ANIME) { """
    + ANILIST_FIELDS
    + """ }
}"""
)
# Provider pages and credit lists stay far below this; a larger body is an error.
MAX_RESPONSE = 16 * 1024 * 1024
# Provider responses older than this are dropped at worker start (see prune_cache).
CACHE_RETENTION = 30 * 86400
SORTS = {
    'popular': 'popularity.desc',
    'rating': 'vote_average.desc',
    'votes': 'vote_count.desc',
    'newest': 'primary_release_date.desc',
    'oldest': 'primary_release_date.asc',
}


def read_json(response, name):
    body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise MediaError(f'{name} returned too much data. Try again later.')
    return json.loads(body)


def http(url, params=None, *, timeout=15):
    if params:
        url += '?' + urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None and v != ''}, doseq=True
        )
    host = urllib.parse.urlparse(url).hostname
    try:
        req = urllib.request.Request(
            url, headers={'User-Agent': 'MoviesSpace/1.0', 'Accept': 'application/json'}
        )
        with open_provider(req, timeout=timeout, error_type=MediaError) as response:
            return read_json(response, host)
    except urllib.error.HTTPError as e:
        e.close()
        raise MediaError(f'{host} returned HTTP {e.code}. Try again later.') from None
    except (OSError, ValueError, HTTPException):
        # HTTPException covers truncated or malformed replies (IncompleteRead).
        raise MediaError(
            f'Cannot reach {host}. Check your connection and configuration.'
        ) from None


def official_anime(url, client_id, params=None):
    if params:
        url += '?' + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={
            'User-Agent': 'MoviesSpace/1.0',
            'Accept': 'application/json',
            'X-MAL-CLIENT-ID': client_id,
        },
    )
    try:
        with open_provider(
            request, timeout=15, error_type=MediaError, name='MAL'
        ) as response:
            return read_json(response, 'MAL')
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        raise MediaError(
            f'MAL returned HTTP {status}. Check mal_client_id or try again later.'
        ) from None
    except (OSError, ValueError, HTTPException):
        raise MediaError(
            'Cannot reach the official MAL catalogue. Try again later.'
        ) from None


def anilist(query, variables=None):
    payload = json.dumps(
        dict(
            query=query,
            variables={
                key: value
                for key, value in (variables or {}).items()
                if value is not None
            },
        )
    ).encode()
    request = urllib.request.Request(
        ANILIST,
        data=payload,
        headers={
            'User-Agent': 'MoviesSpace/1.0',
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        },
    )
    try:
        with open_provider(
            request, timeout=15, error_type=MediaError, name='AniList'
        ) as response:
            result = read_json(response, 'AniList')
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        raise MediaError(f'AniList returned HTTP {status}. Try again later.') from None
    except (OSError, ValueError, HTTPException):
        raise MediaError(
            'Cannot reach the anime catalogue. Check your connection.'
        ) from None
    if (
        not isinstance(result, dict)
        or result.get('errors')
        or not isinstance(result.get('data'), dict)
    ):
        raise MediaError('AniList returned an unreadable catalogue response.')
    return result['data']


STAFF_QUERY = """query($id:Int!, $page:Int!) {
 Staff(id:$id) {
  name { full native alternative } image { large } description(asHtml:false)
  homeTown age primaryOccupations yearsActive dateOfBirth { year month day }
  characterMedia(page:$page,perPage:25,sort:[START_DATE_DESC]) {
   pageInfo { hasNextPage } edges { characters { name { full } } node { ...Work } }
  }
  staffMedia(type:ANIME,page:$page,perPage:25,sort:[START_DATE_DESC]) {
   pageInfo { hasNextPage } edges { staffRole node { ...Work } }
  }
 }
}
fragment Work on Media { id idMal isAdult type title { english romaji native }
 format startDate { year } coverImage { large } }"""


def anilist_people(mode, query, page):
    field = {'characters': 'characters', 'staff': 'staff'}[mode]
    occupations = 'primaryOccupations' if mode == 'staff' else ''
    data = anilist(
        f"""query($q:String!, $page:Int!) {{
        Page(page:$page,perPage:25) {{
          pageInfo {{hasNextPage}}
          results:{field}(search:$q) {{id name {{full native}} image {{medium}} {occupations}}}
        }}
    }}""",
        dict(q=query, page=page),
    )['Page']
    rows = []
    for person in data['results']:
        name = person['name']
        identifier = str(person['id'])
        category = 'staff' if mode == 'staff' else 'character'
        rows.append(
            dict(
                id=f'anilist:{category}:{identifier}',
                name=name.get('full') or name.get('native') or 'Unknown',
                image=(person.get('image') or {}).get('medium') or '',
                role=', '.join(person.get('primaryOccupations') or [])
                or name.get('native')
                or '',
                url=f'https://anilist.co/{category}/{identifier}',
            )
        )
    return rows, data['pageInfo']['hasNextPage']


CHARACTER_QUERY = """query($id:Int!, $page:Int!) {
 Character(id:$id) {
  name { full native alternative } image { large } description(asHtml:false)
  characterMedia:media(type:ANIME,page:$page,perPage:25,sort:[START_DATE_DESC]) {
   pageInfo { hasNextPage } edges { characterRole node { id idMal isAdult type
   title { english romaji native } format startDate { year } coverImage { large } } }
  }
 }
}"""


def maze_profile(identifier):
    data = http(f'{TVMAZE}/people/{identifier}')
    credits = []
    for section in ('cast', 'crew'):
        rows = http(
            f'{TVMAZE}/people/{identifier}/{section}credits', dict(embed='show')
        )
        for row in rows:
            show = (row.get('_embedded') or {}).get('show')
            if show:
                credits.append(
                    public_title(show, True) | dict(roles=[row.get('type') or 'Actor'])
                )
    return dict(
        name=data['name'],
        image=(data.get('image') or {}).get('medium') or '',
        biography=' · '.join(
            filter(
                None, [data.get('birthday'), (data.get('country') or {}).get('name')]
            )
        ),
        credits=credits,
    )


def staff_profile(staff_id, page, character=False):
    category = 'character' if character else 'staff'
    data = anilist(
        CHARACTER_QUERY if character else STAFF_QUERY, dict(id=staff_id, page=page)
    ).get(category.title())
    if not data:
        raise MediaError('AniList profile unavailable.')
    name = data.get('name') or {}
    birth = data.get('dateOfBirth') or {}
    facts = [
        name.get('native'),
        ', '.join(name.get('alternative') or []),
        ', '.join(data.get('primaryOccupations') or []),
        data.get('homeTown'),
        '-'.join(str(birth[k]) for k in ('year', 'month', 'day') if birth.get(k)),
        f'Age {data["age"]}' if data.get('age') else '',
        ' – '.join(map(str, data.get('yearsActive') or [])),
    ]
    credits = {}
    more = False
    for key in ('characterMedia', 'staffMedia'):
        section = data.get(key) or {}
        more |= bool((section.get('pageInfo') or {}).get('hasNextPage'))
        for edge in section.get('edges') or []:
            node = edge.get('node') or {}
            if (
                node.get('type') != 'ANIME'
                or node.get('isAdult')
                or not node.get('idMal')
            ):
                continue
            row = credits.setdefault(
                node['idMal'],
                anilist_title(node, anime_kind(node.get('format')))
                | dict(roles=[], characters=[]),
            )
            row['roles'].append(
                edge.get('staffRole') or (edge.get('characterRole') or 'Voice').title()
            )
            row['characters'].extend(
                c['name']['full']
                for c in edge.get('characters') or []
                if (c.get('name') or {}).get('full')
            )
    return dict(
        name=name.get('full'),
        image=(data.get('image') or {}).get('large'),
        biography=' · '.join(filter(None, facts))
        + '\n\n'
        + (data.get('description') or ''),
        url=f'https://anilist.co/{category}/{staff_id}',
        credits=list(credits.values()),
        nextPage=page + 1 if more else 0,
    )


def template_url(template, title, season=None, episode=None):
    if not template.strip():
        raise MediaError(
            'Add a playback provider to providers.json or save a custom URL for this title.'
        )
    url = template.strip()
    if '{' not in url:
        url = url.rstrip('/') + '/title/{imdbId}/'
    url = re.sub(
        r'\{kind:([^|{}]*)\|([^{}]*)\}',
        lambda m: m[2] if title['kind'] == 'tv' else m[1],
        url,
    )
    for key, value in dict(
        imdbId=title.get('imdbId'),
        tmdbId=title.get('tmdbId'),
        anilistId=title.get('anilistId'),
        season=season,
        episode=episode,
    ).items():
        if '{' + key + '}' in url:
            if value is None or value == '':
                raise MediaError(f'{key} is unavailable for this selection.')
            url = url.replace('{' + key + '}', urllib.parse.quote(str(value), safe=''))
    if re.search(r'\{.*?\}', url):
        raise MediaError('Unknown playback template placeholder.')
    if urllib.parse.urlparse(url).scheme not in ('http', 'https'):
        raise MediaError('Playback URLs must use http or https.')
    return url


class Backend:
    def __init__(self, config=None, data=None, cache=None):
        # Resolved per instance: catalogue lookups from other workers follow
        # the caller's environment, not the one seen at import time.
        config = (
            config
            or Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
            / ROOT
            / 'media.json'
        )
        data = data or DATA
        self.config_path, self.data = config, data
        self.write_lock = threading.RLock()
        self.anime_commands = CommandRunner(timeout=40, label='Anime')
        config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for p in (data,):
            p.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.db() as db:
            db.executescript(
                'CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, updated REAL); CREATE TABLE IF NOT EXISTS personal (id TEXT PRIMARY KEY, value TEXT); CREATE TABLE IF NOT EXISTS aliases (alias TEXT PRIMARY KEY, id TEXT);'
            )
        self.local = LocalLibrary(data)

    @contextmanager
    def db(self, timeout=20):
        db = sqlite3.connect(self.data / 'library.sqlite', timeout=timeout)
        try:
            with db:
                yield db
        finally:
            db.close()

    def prune_cache(self):
        """Bound provider responses kept beside personal records.

        Title records stay while a personal row or a local file uses them:
        favorites and the Local view are built from them.
        """
        try:
            with self.db(timeout=1) as db:
                db.execute(
                    'DELETE FROM cache WHERE updated < ? AND NOT ('
                    "key LIKE 'title:%' AND substr(key, 7) IN ("
                    'SELECT id FROM personal UNION '
                    'SELECT COALESCE(a.id, f.title_id) FROM local_files f '
                    'LEFT JOIN aliases a ON a.alias = f.title_id))',
                    (time.time() - CACHE_RETENTION,),
                )
        except sqlite3.OperationalError:
            pass  # Busy with another worker's write; the next start prunes.

    def config(self):
        try:
            config = media_config(self.config_path)
        except ConfigError as error:
            raise MediaError(str(error)) from None
        if not isinstance(config.get('mal_client_id', ''), str):
            raise MediaError('mal_client_id must be a string.')
        providers = config.get('providers', [])
        if not isinstance(providers, list):
            raise MediaError('providers must be a JSON array.')
        for provider in providers:
            if (
                not isinstance(provider, dict)
                or not isinstance(provider.get('name'), str)
                or not provider['name'].strip()
                or not any(
                    isinstance(provider.get(key), str) and provider[key].strip()
                    for key in ('movie_url', 'series_url')
                )
                or any(
                    key in provider and not isinstance(provider[key], str)
                    for key in ('movie_url', 'series_url')
                )
            ):
                raise MediaError(
                    'Each playback provider needs a name and movie_url and/or series_url strings.'
                )
        anime = config.get('anime_sources', [])
        if not isinstance(anime, list):
            raise MediaError('anime_sources must be a JSON array.')
        for source in anime:
            if (
                not isinstance(source, dict)
                or not isinstance(source.get('name'), str)
                or not source['name'].strip()
                or source.get('strategy')
                not in ('mal_embed', 'search_embed', 'command', 'web')
            ):
                raise MediaError(
                    'Each anime source needs a name and supported strategy.'
                )
            if source.get('audio_mode', 'sub') not in ('sub', 'dub'):
                raise MediaError('Anime source audio_mode must be sub or dub.')
            if source['strategy'] == 'web':
                if ('url' in source) == ('command' in source):
                    raise MediaError(
                        'Anime web source needs a URL template or command.'
                    )
                if 'url' in source and (
                    not isinstance(source['url'], str) or not source['url'].strip()
                ):
                    raise MediaError('Anime web source needs a URL template.')
            if source['strategy'] == 'command' or (
                source['strategy'] == 'web' and 'command' in source
            ):
                command = source.get('command')
                if (
                    not isinstance(command, list)
                    or not command
                    or not all(
                        isinstance(arg, str) and arg and '\0' not in arg
                        for arg in command
                    )
                ):
                    raise MediaError(
                        'Anime source command must be a nonempty argument array.'
                    )
        return config

    def mal_client_id(self):
        return self.config().get('mal_client_id', '').strip()

    @staticmethod
    def client_tag(client_id):
        """A cache-key fragment that separates official MAL data without storing the ID."""
        return hashlib.sha256(client_id.encode()).hexdigest()[:16]

    def player(self, *, mpv=False):
        player = self.config().get('player', ['mpv'])
        if (
            not isinstance(player, list)
            or not player
            or not all(isinstance(x, str) for x in player)
        ):
            raise MediaError(
                'player must be a nonempty JSON array of command arguments.'
            )
        if mpv and Path(player[0]).name != 'mpv':
            raise MediaError('Anime streams require mpv in the player setting.')
        if not shutil.which(player[0]):
            raise MediaError('Configured media player is not installed: ' + player[0])
        return player

    def playback_providers(self, kind):
        key = 'series_url' if kind == 'tv' else 'movie_url'
        return [
            (p['name'], p.get(key, ''))
            for p in self.config().get('providers', [])
            if p.get(key, '').strip()
        ]

    def omdb(self, **params):
        key = self.config().get('omdb_key')
        if not key:
            raise MediaError('OMDb key is not configured.')
        result = http(OMDB, dict(apikey=key, **params))
        if result.get('Response') == 'False':
            # Never echo an upstream message that may include the request/key.
            message = str(result.get('Error', '')).lower()
            if 'not found' in message:
                return {}
            if 'limit' in message:
                raise MediaError('OMDb request limit reached. Try again later.')
            if 'key' in message:
                raise MediaError(
                    'OMDb rejected the API key. Check env.API_KEY for omdb in providers.json.'
                )
            raise MediaError('OMDb could not complete this request.')
        return result

    def get(self, key, ttl=None):
        with self.db() as db:
            row = db.execute(
                'SELECT value,updated FROM cache WHERE key=?', (key,)
            ).fetchone()
        return (
            json.loads(row[0])
            if row and (ttl is None or time.time() - row[1] < ttl)
            else None
        )

    def put(self, key, value):
        with self.db() as db:
            db.execute(
                'INSERT OR REPLACE INTO cache VALUES (?,?,?)',
                (key, json.dumps(value), time.time()),
            )
        return value

    def canonical(self, id):
        with self.db() as db:
            row = db.execute('SELECT id FROM aliases WHERE alias=?', (id,)).fetchone()
        return row[0] if row else id

    def personal(self, id):
        with self.db() as db:
            row = db.execute(
                'SELECT value FROM personal WHERE id=?', (self.canonical(id),)
            ).fetchone()
        return json.loads(row[0]) if row else dict(favorite=False, note='', url='')

    def save_title(self, t):
        with self.write_lock:
            return self._save_title(t)

    def _save_title(self, t):
        old = self.get('title:' + self.canonical(t['id'])) or {}
        updates = {k: v for k, v in t.items() if v is not None and v != '' and v != []}
        if str(t['id']).startswith('mal:'):
            updates.update(
                {key: t[key] for key in ('rating', 'votes', 'ratings') if key in t}
            )
        merged = old | updates
        if merged.get('imdbId'):
            canonical = merged['imdbId']
            merged['id'] = canonical
            aliases = [t['id']]
            if merged.get('tmdbId'):
                aliases.append(f'tmdb:{merged["kind"]}:{merged["tmdbId"]}')
            with self.db() as db:
                for alias in aliases:
                    db.execute(
                        'INSERT OR REPLACE INTO aliases VALUES (?,?)',
                        (alias, canonical),
                    )
                    if alias != canonical:
                        self._merge_personal(db, alias, canonical)
        self.put('title:' + merged['id'], merged)
        return merged

    @staticmethod
    def _merge_personal(db, alias, canonical):
        """Move an alias's favorite/note/URL onto the canonical ID without losing either side."""
        rows = dict(
            db.execute(
                'SELECT id,value FROM personal WHERE id IN (?,?)', (alias, canonical)
            )
        )
        if alias not in rows:
            return
        moved = json.loads(rows[alias])
        kept = json.loads(rows.get(canonical, '{}'))
        merged = moved | {key: value for key, value in kept.items() if value}
        for scope, links in moved.get('watchLinks', {}).items():
            current = merged.setdefault('watchLinks', {})
            current[scope] = links | current.get(scope, {})
        merged['favorite'] = bool(moved.get('favorite') or kept.get('favorite'))
        db.execute(
            'INSERT OR REPLACE INTO personal VALUES (?,?)',
            (canonical, json.dumps(merged)),
        )
        db.execute('DELETE FROM personal WHERE id=?', (alias,))

    def tmdb(self, path, **params):
        key = self.config().get('tmdb_key', '')
        if not key:
            raise MediaError('TMDB key is not configured.')
        return http(TMDB + '/' + path, dict(api_key=key, **params))

    def identity(self, t):
        if t.get('tmdbId'):
            return t
        if not t.get('imdbId'):
            raise MediaError('Missing IMDb identifier.')
        data = self.tmdb('find/' + t['imdbId'], external_source='imdb_id')
        rows = data.get('tv_results' if t['kind'] == 'tv' else 'movie_results', [])
        if not rows:
            raise MediaError('No matching TMDB title found.')
        return t | {'tmdbId': rows[0]['id']}

    def browse_key(self, kind, query, filters, page):
        fields = [kind, query, filters, page]
        if filters.get('searchBy') == 'people':
            fields.append('tmdb' if self.config().get('tmdb_key') else 'tvmaze')
        elif filters.get('genre') == 'Anime':
            client_id = self.mal_client_id()
            fields.append(
                'anime:v2:' + (self.client_tag(client_id) if client_id else 'anilist')
            )
        return 'browse:' + json.dumps(fields, sort_keys=True)

    def pasted_title(self, q, kind):
        address = urllib.parse.urlsplit(q)
        host = (address.hostname or '').removeprefix('www.')
        parts = address.path.strip('/').split('/')
        if len(parts) < 2:
            return None
        section, value = parts[:2]
        if (
            host == 'imdb.com'
            and section == 'title'
            and re.fullmatch(r'tt[0-9]+', value)
        ):
            if self.config().get('tmdb_key'):
                try:
                    found = self.tmdb('find/' + value, external_source='imdb_id')
                    for k in ('movie', 'tv'):
                        if found.get(k + '_results'):
                            return tmdb_title(found[k + '_results'][0], k) | dict(
                                id=value, imdbId=value
                            )
                except MediaError:
                    pass
            for k in (kind, 'tv' if kind == 'movie' else 'movie'):
                try:
                    media = 'movie' if k == 'movie' else 'series'
                    meta = http(f'{CINEMETA}/meta/{media}/{value}.json').get('meta')
                    if meta:
                        return public_title(meta, kind=k)
                except MediaError:
                    pass
            raise MediaError('IMDb title unavailable.')
        value = value.split('-')[0]
        if not re.fullmatch('[0-9]+', value):
            return None
        if host == 'themoviedb.org' and section in ('movie', 'tv'):
            return tmdb_title(self.tmdb(section + '/' + value), section)
        if host == 'myanimelist.net' and section == 'anime':
            return self.anime_entry(dict(malId=value))
        if host == 'tvmaze.com' and section == 'shows':
            return public_title(http(TVMAZE + '/shows/' + value), True)
        return None

    def people_page(self, kind, mode, q, token):
        page = max(1, int(token or 1))
        more = False
        if mode in ('staff', 'characters'):
            people, more = anilist_people(mode, q, page)
        elif self.config().get('tmdb_key'):
            data = self.tmdb('search/person', query=q, page=page, include_adult='false')
            more = page < min(data.get('total_pages', 1), 500)
            people = [
                dict(
                    id=f'tmdb:{p["id"]}',
                    name=p['name'],
                    image=image_url(p.get('profile_path'), 'w185'),
                    role=p.get('known_for_department', ''),
                )
                for p in data['results']
            ]
        elif kind == 'tv':
            rows = http(TVMAZE + '/search/people', dict(q=q))
            people = [
                dict(
                    id=f'maze-person:{p["id"]}',
                    name=p['name'],
                    image=(p.get('image') or {}).get('medium') or '',
                    role=p.get('birthday') or '',
                )
                for p in (row['person'] for row in rows)
            ]
        else:
            raise MediaError('Movie people search requires TMDB.')
        return dict(
            items=[
                dict(
                    id='profile:' + p['id'],
                    title=p['name'],
                    poster=p['image'],
                    profile=p,
                )
                for p in people
            ],
            next=str(page + 1) if more else '',
        )

    def browse(self, r):
        kind = r.get('kind', 'movie')
        q = r.get('query', '').strip()
        f = r.get('filters', {})
        token = r.get('page', '')
        anime = f.get('genre') == 'Anime'
        mode = f.get('searchBy')
        if (
            q
            and not r.get('favorites')
            and mode in (('characters', 'staff') if anime else ('people',))
        ):
            key = self.browse_key(kind, q, f, token)
            cached = self.get(key, 900)
            if cached and not r.get('refresh'):
                return cached
            return self.put(key, self.people_page(kind, mode, q, token))
        if (
            q.startswith(('https://', 'http://'))
            and not token
            and not r.get('favorites')
        ):
            linked = self.pasted_title(q, kind)
            if not linked:
                raise MediaError('Unsupported catalogue address.')
            return dict(linked=self.save_title(linked), items=[], next='')
        if r.get('favorites'):
            with self.db() as db:
                rows = db.execute('SELECT id,value FROM personal').fetchall()
            titles = [
                self.get('title:' + id)
                for id, p in rows
                if json.loads(p).get('favorite')
            ]
            return dict(
                items=[
                    t
                    for t in titles
                    if t
                    and t['kind'] == kind
                    and t['id'].startswith('mal:') == anime
                    and q.lower() in t['title'].lower()
                ],
                next='',
            )
        key = self.browse_key(kind, q, f, token)
        cached = self.get(key, 900)
        if cached and not r.get('refresh'):
            return cached
        errors = []
        candidates = []
        if anime:
            candidates.append(('anilist', self.browse_anime))
        else:
            candidates.append(('tmdb', self.browse_tmdb))
        if anime and self.mal_client_id() and self.official_anime_supported(kind, q, f):
            candidates.insert(0, ('malapi', self.browse_anime_official))
        if q and not anime:
            candidates.append(('omdb', self.browse_omdb))
        if not anime:
            candidates.append(
                ('public', lambda *args: browse_public(*args, cache=self))
            )
        current = (
            str(token).split(':')[0]
            if str(token).startswith(
                ('tmdb:', 'omdb:', 'anilist:', 'malapi:', 'public:')
            )
            else ''
        )
        if current:
            candidates = [
                candidate for candidate in candidates if candidate[0] == current
            ]
        for name, provider in candidates:
            if name not in ('anilist', 'malapi', 'public') and not self.config().get(
                name + '_key'
            ):
                continue
            try:
                items, next_token = provider(kind, q, f, token)
                break
            except MediaError as error:
                errors.append(str(error))
        else:
            stale = self.get(key)
            if stale:
                return stale | {
                    'warning': 'Offline: showing the saved catalogue; configured providers are unavailable.'
                }
            if anime and errors:
                raise MediaError('Anime catalogue unavailable. ' + ' '.join(errors))
            if (
                not q
                and self.config().get('omdb_key')
                and not self.config().get('tmdb_key')
            ):
                raise MediaError(
                    'Public discovery is unavailable. Search with OMDb or configure TMDB.'
                )
            raise MediaError('No catalogue provider is available. ' + ' '.join(errors))
        items = [t for t in items if t['kind'] == kind]
        if not anime and not q and not f.get('maxYear'):
            items = [
                t for t in items if int(t.get('year') or 0) <= time.localtime().tm_year
            ]
        if q and f.get('country') and not anime:
            items = [
                t
                for t in items
                if f['country'].upper()
                in [
                    c.upper()
                    if isinstance(c, str)
                    else (c.get('code') or c.get('iso_3166_1') or '').upper()
                    for c in t.get('countries', [])
                ]
            ]
        if (q or name == 'public') and not anime:
            items = [
                t
                for t in items
                if (not f.get('genre') or f['genre'] in t.get('genres', []))
                and (
                    not f.get('minYear') or int(t.get('year') or 0) >= int(f['minYear'])
                )
                and (
                    not f.get('maxYear')
                    or int(t.get('year') or 9999) <= int(f['maxYear'])
                )
                and (
                    not f.get('rating')
                    or float(t.get('rating') or 0) >= float(f['rating'])
                )
                and (not f.get('votes') or int(t.get('votes') or 0) >= int(f['votes']))
            ]
            sort = f.get('sort')
            field = {
                'rating': 'rating',
                'votes': 'votes',
                'newest': 'year',
                'oldest': 'year',
            }.get(sort)
            if field:
                items.sort(
                    key=lambda t: float(t.get(field) or 0), reverse=sort != 'oldest'
                )
        return self.put(
            key, dict(items=[self.save_title(t) for t in items], next=next_token)
        )

    def official_anime_supported(self, kind, query, filters):
        if any(
            filters.get(name) for name in ('animeGenre', 'minYear', 'maxYear', 'rating')
        ):
            return False
        sort = filters.get('sort') or ''
        if query:
            return sort == ''
        if kind == 'movie':
            return sort == 'rating'
        return sort in ('', 'popular', 'rating')

    def browse_anime_official(self, kind, query, filters, token):
        offset = (
            int(str(token).split(':')[-1]) if str(token).startswith('malapi:') else 0
        )
        client_id = self.mal_client_id()
        path = '/anime' if query else '/anime/ranking'
        params = dict(limit=100, offset=offset, fields=MAL_FIELDS)
        if query:
            params['q'] = query
        else:
            params['ranking_type'] = (
                'movie'
                if kind == 'movie' and filters.get('sort') == 'rating'
                else ('tv' if filters.get('sort') == 'rating' else 'bypopularity')
            )
        data = official_anime(MAL + path, client_id, params)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise MediaError('MAL returned an unreadable catalogue page.')
        rows = [row.get('node') for row in data['data'] if isinstance(row, dict)]
        media_type = 'movie' if kind == 'movie' else 'tv'
        items = [
            official_anime_title(row, kind)
            for row in rows
            if isinstance(row, dict)
            and row.get('media_type') == media_type
            and row.get('nsfw') != 'black'
        ]
        next_url = (data.get('paging') or {}).get('next')
        next_offset = urllib.parse.parse_qs(
            urllib.parse.urlparse(next_url or '').query
        ).get('offset', [])
        next_page = (
            f'malapi:{int(next_offset[0])}'
            if next_offset and str(next_offset[0]).isdigit()
            else ''
        )
        return items, next_page

    def anime_genres(self):
        cached = self.get('anime:genres:anilist', 86400 * 7)
        if cached:
            return cached
        try:
            rows = anilist('{ GenreCollection }').get('GenreCollection') or []
            result = [
                dict(id=name, name=name)
                for name in rows
                if isinstance(name, str) and name != 'Hentai'
            ]
            return self.put(
                'anime:genres:anilist', sorted(result, key=lambda row: row['name'])
            )
        except MediaError:
            return self.get('anime:genres:anilist') or []

    def browse_anime(self, kind, q, f, token):
        page = (
            int(str(token).split(':')[-1]) if str(token).startswith('anilist:') else 1
        )
        sort = {
            'popular': 'POPULARITY_DESC',
            'rating': 'SCORE_DESC',
            'votes': 'POPULARITY_DESC',
            'newest': 'START_DATE_DESC',
            'oldest': 'START_DATE',
        }.get(f.get('sort'))
        if not sort:
            sort = 'SEARCH_MATCH' if q else 'POPULARITY_DESC'
        try:
            minimum = float(f.get('rating') or 0)
        except (ValueError, TypeError):
            minimum = 0
        variables = dict(
            page=page,
            format='MOVIE' if kind == 'movie' else 'TV',
            search=q or None,
            genre=f.get('animeGenre') or None,
            after=(int(f['minYear']) - 1) * 10000 + 1231 if f.get('minYear') else None,
            before=(int(f['maxYear']) + 1) * 10000 + 101 if f.get('maxYear') else None,
            minScore=max(0, min(99, math.ceil(minimum * 10) - 1))
            if minimum > 0
            else None,
            sort=[sort],
        )
        data = anilist(ANILIST_BROWSE, variables).get('Page') or {}
        items = []
        for row in data.get('media') or []:
            if (
                isinstance(row, dict)
                and isinstance(row.get('idMal'), int)
                and row['idMal'] > 0
            ):
                items.append(anilist_title(row, kind))
        return items, f'anilist:{page + 1}' if (data.get('pageInfo') or {}).get(
            'hasNextPage'
        ) else ''

    def anime_entry(self, r):
        try:
            mal_id = int(r.get('malId'))
        except (TypeError, ValueError):
            raise MediaError('Choose a valid related anime.') from None
        if mal_id <= 0:
            raise MediaError('Choose a valid related anime.')
        cached = self.get('title:mal:' + str(mal_id))
        if cached and cached.get('kind') in ('movie', 'tv'):
            return cached
        client_id = self.mal_client_id()
        if client_id:
            try:
                data = official_anime(
                    f'{MAL}/anime/{mal_id}', client_id, dict(fields=MAL_FIELDS)
                )
                if isinstance(data, dict) and data.get('id') == mal_id:
                    return self.save_title(
                        official_anime_title(data, anime_kind(data.get('media_type')))
                    )
            except MediaError:
                pass
        data = anilist(ANILIST_ENTRY, {'malId': mal_id}).get('Media') or {}
        if data.get('idMal') != mal_id:
            raise MediaError('This related anime is unavailable in the catalogue.')
        return self.save_title(anilist_title(data, anime_kind(data.get('format'))))

    def anime_details(self, r):
        title = r['title']
        mal_id = title.get('malId') or title['id'].split(':')[-1]
        client_id = self.mal_client_id()
        key = f'detail:mal:v3:{mal_id}' + (
            f':official:{self.client_tag(client_id)}' if client_id else ''
        )
        cached = self.get(key, 86400)
        if cached and not r.get('refresh'):
            return cached
        result = title.copy()
        official_ok = False
        if client_id:
            try:
                data = official_anime(
                    f'{MAL}/anime/{int(mal_id)}',
                    client_id,
                    dict(fields=MAL_DETAIL_FIELDS),
                )
                if not isinstance(data, dict):
                    raise MediaError('MAL returned unreadable title details.')
                result.update(official_anime_title(data, title['kind']))
                official_ok = True
            except MediaError:
                pass
        try:
            data = anilist(ANILIST_DETAILS, {'malId': int(mal_id)}).get('Media') or {}
            enriched = anilist_title(data, title['kind'])
            if not official_ok:
                result.update(enriched)
            else:
                for field in (
                    'anilistId',
                    'backdrop',
                    'trailers',
                    'episodesCount',
                    'poster',
                    'plot',
                    'studios',
                    'year',
                    'status',
                ):
                    if not result.get(field) and enriched.get(field):
                        result[field] = enriched[field]
            cast = anime_cast(data)
            if cast:
                result['cast'] = cast
            if (
                not result.get('premiere')
                and data.get('season')
                and data.get('seasonYear')
            ):
                result['premiere'] = (
                    str(data['season']).title() + ' ' + str(data['seasonYear'])
                )
            if not result.get('sourceMaterial') and data.get('source'):
                result['sourceMaterial'] = str(data['source']).replace('_', ' ').title()
        except MediaError:
            pass
        return self.put(key, self.save_title(result))

    def collections(self, r):
        title = r['title']
        anime = str(title['id']).startswith('mal:')
        client_id = self.mal_client_id() if anime else ''
        suffix = self.client_tag(client_id) if client_id else 'public'
        key = (
            'collections:mal:v1:'
            + str(title.get('malId') or title['id'].split(':')[-1])
            + ':'
            + suffix
            if anime
            else 'collections:tmdb:v1:'
            + title['kind']
            + ':'
            + str(self.canonical(title['id']))
        )
        cached = self.get(key, 86400)
        if cached and not r.get('refresh'):
            return cached
        try:
            result = (
                self.anime_collections(title, client_id)
                if anime
                else self.tmdb_collections(title)
            )
            return self.put(key, result)
        except MediaError:
            stale = self.get(key)
            if stale:
                return stale
            raise

    def anime_collections(self, title, client_id):
        mal_id = int(title.get('malId') or title['id'].split(':')[-1])
        official = {}
        anilist_data = {}
        errors = []
        if client_id:
            try:
                official = official_anime(
                    f'{MAL}/anime/{mal_id}',
                    client_id,
                    dict(fields='related_anime,recommendations'),
                )
            except MediaError as error:
                errors.append(str(error))
        try:
            anilist_data = (
                anilist(ANILIST_COLLECTIONS, {'malId': mal_id}).get('Media') or {}
            )
        except MediaError as error:
            errors.append(str(error))
        if errors and not official and not anilist_data:
            raise MediaError('Anime collections are unavailable. ' + ' '.join(errors))
        related = anime_related(official.get('related_anime'))
        recommended = anime_related(official.get('recommendations'))
        related_anilist = anime_related(
            (anilist_data.get('relations') or {}).get('edges'), anilist_edges=True
        )
        recommendations = (anilist_data.get('recommendations') or {}).get('nodes') or []
        recommended_anilist = anime_related(
            [
                {'node': row.get('mediaRecommendation')}
                for row in recommendations
                if isinstance(row, dict)
            ],
            anilist_edges=True,
        )

        def combine(primary, secondary):
            by_id = {item['malId']: item for item in secondary}
            merged = [
                {
                    **by_id.get(item['malId'], {}),
                    **{
                        key: value
                        for key, value in item.items()
                        if value or key in ('id', 'malId', 'title', 'relation')
                    },
                }
                for item in primary
            ]
            seen = {item['malId'] for item in merged}
            return merged + [item for item in secondary if item['malId'] not in seen]

        sections = []
        for label, items in (
            ('Related anime', combine(related, related_anilist)),
            ('Recommended', combine(recommended, recommended_anilist)),
        ):
            if items:
                sections.append(dict(label=label, items=items))
        return dict(sections=sections)

    def tmdb_collections(self, title):
        if not self.config().get('tmdb_key'):
            raise MediaError(
                'Configure tmdb in providers.json to load collections and recommendations.'
            )
        title = self.identity(title)
        kind = title['kind']
        tmdb_id = title['tmdbId']
        sections = []
        errors = []
        if kind == 'movie':
            try:
                details = self.tmdb(f'movie/{tmdb_id}')
                collection = details.get('belongs_to_collection') or {}
                if isinstance(collection.get('id'), int) and collection['id'] > 0:
                    data = self.tmdb(f'collection/{collection["id"]}')
                    parts = [
                        tmdb_title(row, 'movie')
                        for row in data.get('parts') or []
                        if isinstance(row, dict)
                        and isinstance(row.get('id'), int)
                        and not row.get('adult')
                    ]
                    parts.sort(key=lambda row: row.get('year') or '9999')
                    if parts:
                        sections.append(
                            dict(
                                label=data.get('name') or 'Movie collection',
                                items=parts,
                            )
                        )
            except MediaError as error:
                errors.append(str(error))
        try:
            data = self.tmdb(f'{kind}/{tmdb_id}/recommendations', page=1)
            items = [
                tmdb_title(row, kind)
                for row in data.get('results') or []
                if isinstance(row, dict)
                and isinstance(row.get('id'), int)
                and not row.get('adult')
            ]
            if items:
                sections.append(dict(label='Recommended', items=items))
        except MediaError as error:
            errors.append(str(error))
        if errors and not sections:
            raise MediaError('Collections are unavailable. ' + ' '.join(errors))
        return dict(sections=sections)

    def anime_episode_metadata(self, mal_id, airing=False):
        key = 'anime:episode_metadata:v1:' + str(mal_id)
        cached = self.get(key, 86400 if airing else 86400 * 7)
        if cached and (cached.get('available') or self.get(key, 86400)):
            return cached.get('episodes') or {}
        episodes = {}
        available = False
        try:
            mapping = http(f'{ANIMAP}/api/v1/map/mal/{int(mal_id)}', timeout=8)
            sources = mapping.get('sources') or []
            mal_source = rf'https://myanimelist\.net/anime/{int(mal_id)}(?:/[^?#]*)?/?'
            if any(re.fullmatch(mal_source, str(source)) for source in sources):
                kitsu_ids = {
                    match[1]
                    for source in sources
                    if (
                        match := re.fullmatch(
                            r'https://kitsu\.(?:app|io)/anime/(\d+)/?', str(source)
                        )
                    )
                }
                if len(kitsu_ids) == 1:
                    data = http(
                        f'{ANIMAP}/api/kitsu/{next(iter(kitsu_ids))}/episodes',
                        timeout=8,
                    )
                    rows = data.get('episodes') or []
                    if isinstance(rows, list):
                        duplicates = set()
                        for row in rows:
                            if not isinstance(row, dict):
                                continue
                            number = row.get('number')
                            if (
                                not isinstance(number, int)
                                or number <= 0
                                or number > 10000
                            ):
                                continue
                            number = str(number)
                            if number in duplicates:
                                continue
                            if number in episodes:
                                episodes.pop(number)
                                duplicates.add(number)
                                continue
                            name = (
                                row.get('title_en_us')
                                or row.get('title_en_jp')
                                or row.get('canonical_title')
                                or ''
                            )
                            image = row.get('thumbnail') or ''
                            episode = dict(
                                plot=row.get('description') or '',
                                image=image
                                if str(image).startswith('https://')
                                else '',
                                date=row.get('airdate') or '',
                            )
                            if name:
                                episode['title'] = name
                            episodes[number] = episode
        except (MediaError, ValueError, TypeError, AttributeError):
            pass
        available = bool(episodes)
        self.put(key, dict(available=available, episodes=episodes))
        return episodes

    def anime_episodes(self, r):
        title = r['title']
        mal_id = title.get('malId') or title['id'].split(':')[-1]
        if title['kind'] != 'tv':
            raise MediaError('Anime movies do not have episodes.')
        if r.get('season') is None:
            return dict(seasons=['1'])
        page = int(str(r.get('page') or 'anime:1').split(':')[-1])
        metadata = self.anime_episode_metadata(
            mal_id,
            str(title.get('status') or '').lower() in ('currently_airing', 'releasing'),
        )
        count = int(title.get('episodesCount') or 0)
        if count <= 0:
            count = max((int(number) for number in metadata), default=0)
        items = [
            dict(
                season='1', number=number, title=f'Episode {number}', plot='', image=''
            )
            | metadata.get(str(number), {})
            for number in range((page - 1) * 24 + 1, min(page * 24, count) + 1)
        ]
        next_page = f'anime:{page + 1}' if page * 24 < count else ''
        return dict(items=items, next=next_page)

    def browse_tmdb(self, kind, q, f, token):
        page = int(str(token).split(':')[-1]) if str(token).startswith('tmdb:') else 1
        params: dict[str, object] = dict(page=page, include_adult='false')
        if q:
            params['query'] = q
        else:
            sort = SORTS.get(f.get('sort'), SORTS['popular'])
            if kind == 'tv':
                sort = sort.replace('primary_release_date', 'first_air_date')
            genre = TMDB_GENRES[kind].get(f.get('genre'))
            if f.get('genre') and genre is None:
                raise MediaError(
                    'This genre is unavailable from TMDB. Choose a different genre.'
                )
            params.update(
                sort_by=sort,
                with_genres=genre,
                with_origin_country=f.get('country'),
                **{
                    'vote_average.gte': f.get('rating'),
                    'vote_count.gte': f.get('votes'),
                },
            )
            date = 'first_air_date' if kind == 'tv' else 'primary_release_date'
            if f.get('minYear'):
                params[date + '.gte'] = str(f['minYear']) + '-01-01'
            if f.get('maxYear'):
                params[date + '.lte'] = str(f['maxYear']) + '-12-31'
        d = self.tmdb(('search/' if q else 'discover/') + kind, **params)
        return [
            tmdb_title(t, kind) for t in d.get('results', [])
        ], f'tmdb:{page + 1}' if page < min(d.get('total_pages', 1), 500) else ''

    def browse_omdb(self, kind, q, f, token):
        page = int(str(token).split(':')[-1]) if str(token).startswith('omdb:') else 1
        d = self.omdb(s=q, type='series' if kind == 'tv' else 'movie', page=page)
        items = [omdb_title(t) for t in d.get('Search', []) if t.get('imdbID')]
        # OMDb search only supplies identity/poster/year; hydrate only for filters.
        if any(f.get(key) for key in ('genre', 'country', 'rating', 'votes', 'sort')):
            items = [self.details(dict(title=t)) for t in items]
        return items, f'omdb:{page + 1}' if page * 10 < int(
            d.get('totalResults', 0)
        ) and page < 100 else ''

    def details(self, r):
        if str(r['title']['id']).startswith('mal:'):
            return self.anime_details(r)
        t = r['title']
        cached = self.get('detail:' + self.canonical(t['id']), 86400)
        if (
            cached
            and not r.get('refresh')
            and (
                t['kind'] != 'movie'
                or 'releaseDates' in cached
                or not self.config().get('tmdb_key')
            )
        ):
            return cached
        errors = []
        result = None
        if self.config().get('tmdb_key'):
            try:
                t = self.identity(t)
                data = self.tmdb(
                    f'{t["kind"]}/{t["tmdbId"]}',
                    append_to_response='external_ids,credits,videos'
                    + (',release_dates' if t['kind'] == 'movie' else ''),
                )
                result = tmdb_title(data, t['kind'])
                if t['kind'] == 'movie':
                    result['releaseDates'] = tmdb_release_dates(data)
                if t.get('imdbId') and not result.get('imdbId'):
                    result['id'] = result['imdbId'] = t['imdbId']
            except MediaError as error:
                errors.append(str(error))
        if result is None and self.config().get('omdb_key') and t.get('imdbId'):
            try:
                d = self.omdb(i=t['imdbId'], plot='full')
                if d:
                    result = omdb_title(d)
                    if t['kind'] == 'movie':
                        result['releaseDates'] = {}
            except MediaError as error:
                errors.append(str(error))
        if result is None and t.get('mazeId'):
            result = t
        if result is None and re.fullmatch('tt[0-9]+', t.get('imdbId') or ''):
            media = 'movie' if t['kind'] == 'movie' else 'series'
            meta = http(f'{CINEMETA}/meta/{media}/{t["imdbId"]}.json').get('meta')
            if meta:
                result = public_title(meta, kind=t['kind'])
        if result is None:
            raise MediaError(
                'No title details found in configured providers. ' + ' '.join(errors)
            )
        return self.put(
            'detail:' + self.canonical(t['id']), self.save_title(t | result)
        )

    def artwork(self, r):
        if str(r['title']['id']).startswith('mal:'):
            return dict(title=r['title'], warnings=[], version=3)
        t = r['title']
        cachekey = 'art:' + self.canonical(t['id'])
        cached = self.get(cachekey, 86400)
        if (
            cached
            and cached.get('version') == 3
            and not cached.get('warnings')
            and not r.get('refresh')
        ):
            return cached
        result = {}
        warnings = []

        def optional(fn):
            try:
                fn()
            except MediaError as e:
                warnings.append(str(e))

        if self.config().get('tmdb_key'):

            def tmdb():
                nonlocal t
                t = self.identity(t)
                result['tmdbId'] = t['tmdbId']
                d = self.tmdb(
                    f'{t["kind"]}/{t["tmdbId"]}',
                    append_to_response='images,videos,credits,external_ids',
                    include_image_language='en,null',
                )
                if d.get('external_ids', {}).get('imdb_id'):
                    result['imdbId'] = d['external_ids']['imdb_id']
                    t = t | {'imdbId': result['imdbId']}
                images = d.get('images', {})
                logos = images.get('logos', [])
                logos.sort(
                    key=lambda x: (
                        x.get('iso_639_1') == 'en',
                        x.get('vote_average', 0),
                        x.get('width', 0),
                    ),
                    reverse=True,
                )
                if logos:
                    result['logo'] = image_url(logos[0]['file_path'])
                backdrops = images.get('backdrops', [])
                backdrops.sort(
                    key=lambda x: (
                        not x.get('iso_639_1'),
                        x.get('vote_average', 0),
                        x.get('width', 0),
                    ),
                    reverse=True,
                )
                if backdrops:
                    result['backdrop'] = image_url(backdrops[0]['file_path'])
                result['screenshots'] = [
                    dict(
                        url=image_url(i['file_path']),
                        thumbnail=image_url(i['file_path'], 'w300'),
                    )
                    for i in backdrops[:12]
                    if i.get('file_path')
                ]
                result['trailers'] = tmdb_trailers(d)
                result['cast'] = tmdb_credits(d)

            optional(tmdb)
        if not result.get('backdrop') and t.get('backdrop'):
            result['backdrop'] = t['backdrop']
        if self.config().get('omdb_key'):

            def omdb():
                imdb_id = result.get('imdbId') or t.get('imdbId')
                if not imdb_id:
                    return
                d = self.omdb(i=imdb_id, plot='full')
                if not d:
                    return
                mapped = omdb_title(d)
                result['ratings'] = merge_ratings(
                    t.get('ratings', []), result.get('ratings', []), mapped['ratings']
                )
                # OMDb cannot supply backdrops/logos or linked people.
                for field in ('plot', 'poster', 'runtime', 'genres'):
                    if not t.get(field) and mapped.get(field):
                        result[field] = mapped[field]

            optional(omdb)
        if self.config().get('mdblist_key') and t.get('imdbId'):

            def mdblist():
                d = http(
                    'https://api.mdblist.com/imdb/'
                    + ('show' if t['kind'] == 'tv' else 'movie')
                    + '/'
                    + t['imdbId']
                    + '/',
                    dict(apikey=self.config()['mdblist_key']),
                )
                if d.get('backdrop') or d.get('backdrop_url'):
                    result['backdrop'] = d.get('backdrop') or d['backdrop_url']
                result['rottenTomatoesUrl'] = (
                    d.get('tomatoes_url') or d.get('rt_url') or ''
                )
                result['metacriticUrl'] = d.get('metacritic_url') or ''
                result['ratings'] = merge_ratings(
                    t.get('ratings', []),
                    result.get('ratings', []),
                    [
                        dict(source=x['source'], value=x['value'], url=x.get('url', ''))
                        for x in d.get('ratings', [])
                        if x.get('value') is not None
                    ],
                )

            optional(mdblist)
        updated = self.save_title(
            {k: v for k, v in t.items() if k in ('id', 'kind', 'imdbId', 'tmdbId')}
            | result
        )
        for field in ('cast', 'trailers'):
            if field in result:
                updated[field] = result[field]
        self.put('title:' + updated['id'], updated)
        return self.put(cachekey, dict(title=updated, warnings=warnings, version=3))

    def episodes(self, r):
        if str(r['title']['id']).startswith('mal:'):
            return self.anime_episodes(r)
        t = r['title']
        season = r.get('season')
        page = r.get('page', '')
        if t['kind'] != 'tv':
            raise MediaError('Movies do not have episodes.')
        key = 'episodes:' + json.dumps([t['id'], season, page])
        cached = None if r.get('refresh') else self.get(key, 3600)
        if cached:
            return cached
        try:
            t = self.identity(t)
            if season is None:
                d = self.tmdb(f'tv/{t["tmdbId"]}')
                return self.put(
                    key,
                    dict(
                        seasons=[str(s['season_number']) for s in d.get('seasons', [])]
                    ),
                )
            d = self.tmdb(f'tv/{t["tmdbId"]}/season/{int(season)}')
            result = dict(
                items=[
                    dict(
                        season=str(season),
                        number=e['episode_number'],
                        title=e.get('name', ''),
                        plot=e.get('overview', ''),
                        image=image_url(e.get('still_path'), 'w300'),
                        date=e.get('air_date') or '',
                        rating=e.get('vote_average')
                        if e.get('vote_count') != 0
                        else None,
                        ratingSource='TMDB',
                        catalogUrl=(
                            f'https://www.themoviedb.org/tv/{t["tmdbId"]}'
                            f'/season/{season}/episode/{e["episode_number"]}'
                        ),
                    )
                    for e in d.get('episodes', [])
                ],
                next='',
            )
        except MediaError:
            if not self.config().get('omdb_key') or not t.get('imdbId'):
                return self.put(key, public_episodes(t, season))
            d = self.omdb(
                i=t['imdbId'], **({'Season': season} if season is not None else {})
            )
            if season is None:
                count = d.get('totalSeasons', '0')
                return self.put(
                    key,
                    dict(
                        seasons=[str(n) for n in range(1, int(count) + 1)]
                        if str(count).isdigit()
                        else []
                    ),
                )
            result = dict(
                items=[
                    dict(
                        season=str(season),
                        number=int(e['Episode']),
                        title=e.get('Title', ''),
                        plot='',
                        image='',
                        date=e.get('Released', ''),
                        ratingSource='IMDb',
                        catalogUrl=f'https://www.imdb.com/title/{e["imdbID"]}/'
                        if re.fullmatch(r'tt[0-9]+', e.get('imdbID') or '')
                        else '',
                        rating=e.get('imdbRating')
                        if e.get('imdbRating') != 'N/A'
                        else None,
                    )
                    for e in d.get('Episodes', [])
                ],
                next='',
            )
        return self.put(key, result)

    def watch(self, r):
        t = r['title']
        key = self.config().get('watchmode_key')
        if not key:
            raise MediaError(
                'Configure watchmode in providers.json to load watch-provider links.'
            )
        if not t.get('imdbId'):
            t = self.details(r)
        if not t.get('imdbId'):
            raise MediaError('Watch-provider links need an IMDb ID for this title.')
        cached = self.get('watch:' + t['id'], 86400)
        if cached is not None:
            return cached
        d = http(
            'https://api.watchmode.com/v1/search/',
            dict(apiKey=key, search_field='imdb_id', search_value=t.get('imdbId')),
        )
        rows = d.get('title_results', [])
        if not rows:
            return []
        rows = http(
            f'https://api.watchmode.com/v1/title/{rows[0]["id"]}/sources/',
            dict(apiKey=key),
        )
        region = self.config().get('region', 'US')
        preferred = [x for x in rows if x.get('region') == region]
        links = {
            x['web_url']: dict(
                name=x.get('name', 'Watch') + ' / ' + x.get('type', ''),
                url=x['web_url'],
            )
            for x in (preferred or rows)
            if x.get('web_url', '').startswith(('http://', 'https://'))
        }
        return self.put('watch:' + t['id'], list(links.values()))

    def spoilers(self, r):
        t = r['title']
        imdb = t.get('imdbId', '')
        anime = str(t.get('id', '')).startswith('mal:')
        if not anime and not re.fullmatch(r'tt\d+', imdb):
            raise MediaError('An IMDb ID is required for spoilers.')
        key = 'spoiler:' + str(t['id'] if anime else imdb)
        cached = self.get(key)
        if cached:
            return cached | {'text': clean_spoiler(cached.get('text', ''))}
        if anime:
            names = [t.get('title'), t.get('originalTitle'), *(t.get('aliases') or [])]
            names = [
                name.strip() for name in names if isinstance(name, str) and name.strip()
            ]
            if not names:
                return dict(text='No Wikipedia plot is available.')
            results = http(
                'https://en.wikipedia.org/w/api.php',
                dict(
                    action='query',
                    list='search',
                    srsearch=names[0] + ' anime',
                    srlimit=10,
                    srnamespace=0,
                    format='json',
                ),
            )

            def normalized(value):
                return re.sub(r'[^a-z0-9]+', ' ', value.lower()).strip()

            aliases = {normalized(name) for name in names if normalized(name)}

            def matches(value):
                base = re.sub(r'\s*\([^()]+\)$', '', value)
                return normalized(base) in aliases

            page = next(
                (
                    row['title']
                    for row in results.get('query', {}).get('search', [])
                    if matches(row.get('title', ''))
                ),
                None,
            )
            if not page:
                return dict(text='No Wikipedia plot is available.')
            url = 'https://en.wikipedia.org/wiki/' + urllib.parse.quote(
                page.replace(' ', '_')
            )
        else:
            query = (
                'SELECT ?article WHERE { ?item wdt:P345 "'
                + imdb
                + '". ?article schema:about ?item; schema:isPartOf <https://en.wikipedia.org/>. } LIMIT 1'
            )
            rows = (
                http(
                    'https://query.wikidata.org/sparql',
                    dict(query=query, format='json'),
                )
                .get('results', {})
                .get('bindings', [])
            )
            if not rows:
                return dict(text='No Wikipedia plot is available.')
            url = rows[0]['article']['value']
            page = urllib.parse.unquote(url.split('/wiki/')[-1])
        params = dict(action='parse', page=page, format='json', formatversion=2)
        sections = (
            http('https://en.wikipedia.org/w/api.php', params | dict(prop='sections'))
            .get('parse', {})
            .get('sections', [])
        )
        section = next(
            (
                s['index']
                for s in sections
                if s.get('line', '').lower()
                in ('plot', 'synopsis', 'plot synopsis', 'story')
            ),
            None,
        )
        if section is None:
            return dict(text='No Wikipedia plot section is available.')
        raw = (
            http(
                'https://en.wikipedia.org/w/api.php',
                params | dict(prop='text', section=section),
            )
            .get('parse', {})
            .get('text', '')
        )
        raw = re.sub(r'<(sup|table|style|h[1-6])\b.*?</\1>', '', raw, flags=re.S)
        text = clean_spoiler(
            html.unescape(re.sub('<[^>]+>', '', raw.replace('</p>', '\n\n')))
        )
        return self.put(key, dict(text=text, url=url))

    def person(self, r):
        person = r['person']
        id = person.get('id', '')
        staff = re.fullmatch(
            r'https://anilist.co/staff/([0-9]+)', person.get('url') or ''
        )
        page = max(1, int(r.get('page', 1)))
        character = re.fullmatch(
            r'https://anilist.co/character/([0-9]+)', person.get('url') or ''
        )
        key = (
            f'staff:{staff[1]}:{page}'
            if staff
            else f'character:{character[1]}:{page}'
            if character
            else 'person:v3:' + id
        )
        cached = self.get(key, 86400)
        if cached:
            return cached
        result = staff_profile(int(staff[1]), page) if staff else None
        if character:
            result = staff_profile(int(character[1]), page, True)
        if re.fullmatch(r'maze-person:[0-9]+', id):
            result = maze_profile(int(id.split(':')[1]))
        if id.startswith('nm'):
            found = self.tmdb('find/' + id, external_source='imdb_id').get(
                'person_results', []
            )
            if not found:
                raise MediaError('No matching person found in TMDB.')
            id = 'tmdb:' + str(found[0]['id'])
        if result is None and id.startswith('tmdb:'):
            d = self.tmdb(
                'person/' + id.split(':')[-1], append_to_response='combined_credits'
            )
            combined = d.get('combined_credits', {})
            titles = [
                tmdb_title(c, c['media_type'])
                | {
                    'roles': [
                        'Actor'
                        if section == 'cast'
                        else credit_role(c.get('job') or c.get('department'))
                    ]
                }
                for section in ('cast', 'crew')
                for c in combined.get(section, [])
                if c.get('media_type') in ('movie', 'tv')
            ]
            result = dict(
                name=d.get('name', ''),
                biography=d.get('biography', ''),
                image=image_url(d.get('profile_path'), 'w185'),
                credits=titles,
            )
        if result is None:
            raise MediaError('Person details are unavailable.')
        titles = {}
        for title in result['credits']:
            existing = titles.setdefault(title['id'], title | {'roles': []})
            existing['roles'] = sorted(
                set(
                    existing['roles']
                    + [role for role in title.get('roles', []) if role]
                )
            )
        result['credits'] = sorted(
            titles.values(), key=lambda t: int(t.get('year') or 0), reverse=True
        )
        return self.put(key, result)

    def launch_target(self, url):
        # A provider webpage and a playable media URL are distinct source types.
        direct = (
            urllib.parse.urlparse(url)
            .path.lower()
            .endswith(('.mp4', '.mkv', '.webm', '.m3u8', '.mpd', '.avi', '.mov'))
        )
        if direct:
            return dict(type='direct', command=self.player() + ['--', url])
        return dict(type='web', url=url)

    def local_titles(self, r):
        items = self.local.list(r.get('kind', 'movie'))
        if not items:
            return dict(items=[], next='')
        # Resolve aliases and cached metadata together, without opening two
        # SQLite connections per file or loading unrelated provider responses.
        with self.db() as db:
            saved = dict(
                db.execute(
                    'SELECT ids.value, c.value FROM json_each(?) ids '
                    'LEFT JOIN aliases a ON a.alias = ids.value '
                    "JOIN cache c ON c.key = 'title:' || COALESCE(a.id, ids.value)",
                    (json.dumps([item['id'] for item in items]),),
                )
            )
        for index, local in enumerate(items):
            if local['id'] in saved:
                items[index] = (
                    local
                    | json.loads(saved[local['id']])
                    | {
                        'local': True,
                        'localPath': local['localPath'],
                        'torrent': local['torrent'],
                    }
                )
        return dict(items=items, next='')

    def local_posters(self, r):
        missing = [title for title in r['titles'] if not title.get('poster')]

        def enrich(title):
            try:
                result = self.details({'title': title})
                if not result.get('poster'):
                    result = self.artwork({'title': result})['title']
                return {'id': title['id'], 'poster': result.get('poster') or ''}
            except MediaError:
                return {'id': title['id'], 'poster': ''}

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            return [item for item in pool.map(enrich, missing) if item['poster']]

    def snapshot(self, r):
        if r.get('favorites'):
            return self.browse(r)
        key = self.browse_key(
            r.get('kind', 'movie'), r.get('query', '').strip(), r.get('filters', {}), ''
        )
        return self.get(key)

    @staticmethod
    def change_watch_link(personal, change):
        scope = change['scope']
        if not re.fullmatch(r'series|(?:0|[1-9][0-9]*):[1-9][0-9]*', scope):
            raise MediaError('Invalid episode.')
        url = change['url'].strip()
        try:
            parsed = urllib.parse.urlsplit(url)
            valid = (
                parsed.scheme == 'https'
                and parsed.hostname
                and parsed.username is None
                and parsed.port != 0
                and not re.search(r'[\s\\]', url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise MediaError('Enter an HTTPS address without credentials.')
        scopes = personal.setdefault('watchLinks', {})
        links = scopes.setdefault(scope, {})
        if change.get('remove'):
            links.pop(url, None)
            if not links:
                del scopes[scope]
        elif url in links:
            raise MediaError('This link is already saved here.')
        else:
            links[url] = change.get('name', '').strip() or parsed.hostname

    def save(self, r):
        t = self.save_title(r['title'])
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # Resolve inside the write transaction: an identity merge committed
            # meanwhile must not leave this change under the retired alias.
            alias = db.execute(
                'SELECT id FROM aliases WHERE alias=?', (t['id'],)
            ).fetchone()
            id = alias[0] if alias else t['id']
            row = db.execute('SELECT value FROM personal WHERE id=?', (id,)).fetchone()
            p = json.loads(row[0]) if row else dict(favorite=False, note='', url='')
            if t.get('kind') == 'tv' and 'watchLink' in r['values']:
                self.change_watch_link(p, r['values']['watchLink'])
            if t.get('kind') == 'tv' and 'bookmark' in r['values']:
                mark = r['values']['bookmark']
                if mark is None:
                    p.pop('bookmark', None)
                elif (
                    isinstance(mark, dict)
                    and type(mark.get('season')) is int
                    and mark['season'] >= 0
                    and type(mark.get('number')) is int
                    and mark['number'] > 0
                ):
                    p['bookmark'] = dict(season=mark['season'], number=mark['number'])
                else:
                    raise MediaError('Invalid episode bookmark.')
            p.update(
                {
                    k: v
                    for k, v in r['values'].items()
                    if k in ('favorite', 'note', 'url')
                }
            )
            db.execute(
                'INSERT OR REPLACE INTO personal VALUES (?,?)', (id, json.dumps(p))
            )
        return p

    def anilist_id(self, mal_id):
        key = f'anilist-id:{mal_id}'
        cached = self.get(key, 86400)
        if cached:
            return cached
        media = anilist(
            'query ($malId:Int!) { Media(idMal:$malId, type:ANIME) { id } }',
            {'malId': mal_id},
        ).get('Media')
        if media and media.get('id'):
            return self.put(key, media['id'])
        return None

    def play(self, r):
        t = r['title']
        if str(t['id']).startswith('mal:'):
            sources = self.config().get('anime_sources', [])
            index = r.get('provider', 0)
            if not isinstance(index, int) or index < 0 or index >= len(sources):
                raise MediaError('Choose an available anime source in providers.json.')
            source = sources[index]
            uses_command = 'command' in source
            needs_id = uses_command or any(
                '{anilistId}' in value
                for key, value in source.items()
                if (key == 'url' or key.endswith('_url')) and isinstance(value, str)
            )
            if needs_id and not t.get('anilistId') and str(t.get('malId')).isdigit():
                try:
                    t = t | {'anilistId': self.anilist_id(int(t['malId']))}
                except MediaError:
                    # Commands can still resolve a title by MAL ID alone.
                    if not uses_command:
                        raise
            web = source['strategy'] == 'web'
            player = None if web else self.player(mpv=True)
            try:
                stream = anime_sources.resolve(
                    source,
                    t,
                    r.get('episode') or 1,
                    source.get('audio_mode', 'sub'),
                    runner=self.anime_commands,
                    config_path=video_registry(self.config_path),
                )
            except anime_sources.SourceError as error:
                raise MediaError(str(error)) from None
            if web:
                return dict(type='web', url=stream['url'])
            command = player
            if stream['referer']:
                command.append('--referrer=' + stream['referer'])
            if stream['subtitle']:
                command.append('--sub-file=' + stream['subtitle'])
            return dict(type='direct', command=command + ['--', stream['url']])
        if not r.get('online'):
            chosen = next(
                (
                    f
                    for f in self.local.files(t)
                    if t['kind'] == 'movie'
                    or (
                        r.get('season') is not None
                        and r.get('episode') is not None
                        and int(f['season']) == int(r['season'])
                        and int(f['episode']) == int(r['episode'])
                    )
                ),
                None,
            )
            if chosen:
                return dict(
                    type='direct', command=self.player() + ['--', chosen['path']]
                )
        custom = None if r.get('online') else self.personal(t['id']).get('url')
        providers = self.playback_providers(t['kind'])
        index = r.get('provider', 0)
        if (
            not custom
            and providers
            and (not isinstance(index, int) or index < 0 or index >= len(providers))
        ):
            raise MediaError(
                'Playback provider is unavailable. Reopen the module to reload providers.'
            )
        template = custom or (providers[index][1] if providers else '')
        # Search cards can contain only a TMDB identity. Resolve the provider's
        # required ID here too: playback must not race the UI's details request.
        if (
            '{imdbId}' in template
            or (template.strip() and '{' not in template and not custom)
        ) and not t.get('imdbId'):
            t = self.details(dict(title=t))
        if '{tmdbId}' in template and not t.get('tmdbId'):
            t = self.save_title(self.identity(t))
        if custom and '{' not in custom:
            if urllib.parse.urlparse(custom).scheme not in ('http', 'https'):
                raise MediaError('Custom URLs must use http or https.')
            return self.launch_target(custom)
        return self.launch_target(
            template_url(template, t, r.get('season'), r.get('episode'))
        )

    def init(self, r):
        providers = self.playback_providers(r.get('kind', 'movie'))
        return dict(
            configPath=str(self.config_path),
            providers=[name for name, url in providers],
            episodeProviders=[
                '{season}' in url or '{episode}' in url for name, url in providers
            ],
            animeProviders=[
                source['name'] for source in self.config().get('anime_sources', [])
            ],
            hasTmdb=bool(self.config().get('tmdb_key')),
            genres=list(TMDB_GENRES[r.get('kind', 'movie')]),
        )

    OPERATIONS = frozenset(
        (
            'anime_entry',
            'artwork',
            'browse',
            'collections',
            'details',
            'episodes',
            'init',
            'local_posters',
            'local_titles',
            'person',
            'play',
            'save',
            'snapshot',
            'spoilers',
            'watch',
        )
    )

    def handle(self, r):
        op = r['op']
        if op == 'anime_genres':
            return self.anime_genres()
        if op == 'finished_downloads':
            return self.local.finished_downloads(r.get('kind'))
        if op == 'local_files':
            return self.local.files(r['title'])
        if op == 'personal':
            return self.personal(r['title']['id'])
        if op not in self.OPERATIONS:
            raise MediaError('Unknown request.')
        return getattr(self, op)(r)


def main():
    from spaces.movies.worker import serve, own_process_group

    backend = Backend()
    own_process_group(backend.anime_commands.close)
    backend.prune_cache()
    serve(
        backend.handle,
        errors=(MediaError,),
        latest=(
            'browse',
            'details',
            'artwork',
            'personal',
            'episodes',
            'person',
            'watch',
            'spoilers',
        ),
        controls=('save',),
        # A season list and an episode page are separate views of one title.
        scope=lambda r: (r['op'], r.get('season') is None),
    )


if __name__ == '__main__':
    main()
