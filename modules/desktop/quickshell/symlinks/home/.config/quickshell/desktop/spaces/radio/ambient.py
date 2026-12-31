"""Generated loops, licensed recordings and portable Radio mixes."""

import hashlib
import html
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request

from spaces.movies.provider_http import open_provider
from spaces.radio import api
from spaces.radio.storage import atomic_json, read_json

# Each slow modulation repeats an integer number of times in 24 seconds.
FILTERS = (
    'pink,highpass=f=700,lowpass=f=6500,tremolo=f=0.5:d=0.12,volume=2',
    'pink,lowpass=f=1700,tremolo=f=0.125:d=0.91,volume=1.6',
    'brown,highpass=f=80,lowpass=f=550,tremolo=f=0.208333:d=0.72',
    'white,aeval=val(0)*if(gt(abs(val(0))\\,0.998)\\,2\\,0.022),lowpass=f=3200',
    'brown,volume=0.5',
    'white,volume=0.14',
    'pink,volume=0.75',
    'pink,lowpass=f=420,equalizer=f=110:t=q:w=6:g=14,tremolo=f=14:d=0.22',
    'brown,highpass=f=90,tremolo=f=3:d=0.79,tremolo=f=1.5:d=0.45',
    'brown,lowpass=f=115,tremolo=f=0.125:d=1,tremolo=f=0.25:d=0.85',
)


def loop(cache, index):
    if type(index) is not int or not 0 <= index < len(FILTERS):
        raise api.RadioError('Unknown ambient layer.')
    folder = cache / 'ambient'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f'v1-{index}.wav'
    if not path.exists():
        graph = (
            f'anoisesrc=r=24000:d=24:s={100 + index}:c={FILTERS[index]},'
            'afade=t=in:d=0.012,afade=t=out:st=23.988:d=0.012'
        )
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            output = Path(tmp) / 'loop.wav'
            try:
                subprocess.run(
                    [
                        'ffmpeg',
                        '-nostdin',
                        '-loglevel',
                        'error',
                        '-f',
                        'lavfi',
                        '-i',
                        graph,
                        '-c:a',
                        'pcm_s16le',
                        str(output),
                    ],
                    check=True,
                    timeout=8,
                )
            except (OSError, subprocess.SubprocessError):
                raise api.RadioError(
                    'Could not generate ambient sound with FFmpeg.'
                ) from None
            output.replace(path)
    return dict(url=path.as_uri())


CAFE = dict(
    source='freesound',
    id=823831,
    name='Café',
    artist='Ultra-Edward',
    license='CC0',
    duration=60,
    url='https://cdn.freesound.org/previews/823/823831_16786392-hq.mp3',
)
MAX_BYTES = 16_000_000


def recording(raw):
    if not isinstance(raw, dict):
        return None
    clip = {k: raw.get(k) for k in CAFE}
    if not all(
        isinstance(clip[k], str) and clip[k].strip()
        for k in ('name', 'artist', 'license', 'url')
    ):
        return None
    if (
        type(clip['id']) is not int
        or not 0 < clip['id'] < 2**53
        or type(clip['duration']) not in (int, float)
        or not 3 <= clip['duration'] <= 180
        or not re.fullmatch(
            r'CC0|Public domain|CC BY(-SA)? [1-4]\.[05]', clip['license']
        )
    ):
        return None
    if clip['source'] == 'commons':
        pattern = r'https://upload\.wikimedia\.org/wikipedia/commons/[a-f0-9]/[a-f0-9]{2}/[^/?#\\\s]+\.(?i:ogg|oga|wav|mp3|flac|opus)'
    elif clip['source'] == 'freesound':
        pattern = (
            rf'https://cdn\.freesound\.org/previews/[0-9]+/{clip["id"]}_[0-9]+-hq\.mp3'
        )
    else:
        return None
    if re.fullmatch(pattern, clip['url']):
        return clip


def fetch(url, token='', limit=MAX_BYTES):
    request = Request(url, headers={'User-Agent': api.USER_AGENT})
    if token:
        request.add_unredirected_header('Authorization', 'Token ' + token)
    try:
        with open_provider(request, timeout=15, error_type=api.RadioError) as response:
            body = response.read(limit + 1)
    except OSError:
        raise api.RadioError(
            'Recording service unavailable. Check your connection or service key.'
        ) from None
    if len(body) > limit:
        raise api.RadioError('Recording response is too large.')
    return body


def freesound_token(config):
    try:
        token = (config / 'freesound-token').read_text().strip()
    except (OSError, UnicodeError):
        return ''
    return token if token.isascii() and token.isprintable() else ''


def commons_search(params):
    for attempt in range(2):
        data = json.loads(
            fetch(
                'https://commons.wikimedia.org/w/api.php?' + urlencode(params),
                limit=2_000_000,
            )
        )
        error = data.get('error')
        if not error:
            return data
        code = str(error.get('code', 'unknown'))
        if code == 'ratelimited':
            raise api.RadioError(
                'Commons rate limit reached. Wait a minute before searching again.'
            )
        if attempt or code in ('invalidparammix', 'badvalue', 'missingparam'):
            reason = str(error.get('info') or code)[:240]
            raise api.RadioError('Commons search failed: ' + reason)
        time.sleep(1)
        params = dict(
            params,
            gsrlimit=12,
            gsrsearch=params['gsrsearch'].removesuffix(' -intitle:LL'),
        )


def pinned(data, request=None):
    path = data / 'ambient-pins.json'
    rows = read_json(path, [])
    if not isinstance(rows, list) or not all(recording(row) for row in rows):
        raise api.RadioError('Invalid pinned recordings.')
    if request is not None:
        clip = recording(request.get('clip'))
        if not clip or type(request.get('pinned')) is not bool:
            raise api.RadioError('Invalid recording.')
        rows = [
            r for r in rows if (r['source'], r['id']) != (clip['source'], clip['id'])
        ]
        if request['pinned']:
            if len(rows) >= 12:
                raise api.RadioError('Remove a recording before adding another.')
            rows.append(clip)
        atomic_json(path, rows)
    return rows


def search(config, request):
    query = request['query'].strip()[:120]
    if not query:
        raise api.RadioError('Enter a sound to search for.')
    rows = []
    try:
        if request.get('source') == 'freesound':
            path = config / 'freesound-token'
            token = freesound_token(config)
            if not token:
                raise api.RadioError('Save your Freesound API token in ' + str(path))
            params = dict(
                query=query,
                page_size=24,
                fields='id,name,username,duration,license,previews',
                filter='duration:[3 TO 180] license:"Creative Commons 0"',
            )
            data = json.loads(
                fetch(
                    'https://freesound.org/apiv2/search/?' + urlencode(params),
                    token,
                    2_000_000,
                )
            )
            for s in data['results']:
                if re.fullmatch(
                    r'Creative Commons 0|CC0|https?://creativecommons.org/publicdomain/zero/1\.0/?',
                    s.get('license', ''),
                ):
                    rows.append(
                        dict(
                            source='freesound',
                            id=s['id'],
                            name=s['name'],
                            artist=s['username'],
                            license='CC0',
                            duration=s['duration'],
                            url=(s.get('previews') or {}).get('preview-hq-mp3'),
                        )
                    )
        else:
            params = dict(
                action='query',
                format='json',
                generator='search',
                gsrsearch='filetype:audio ' + query + ' -intitle:LL',
                gsrnamespace=6,
                gsrlimit=30,
                prop='imageinfo',
                iiprop='url|extmetadata|size|mime',
                iiextmetadatafilter='LicenseShortName|Artist',
            )
            data = commons_search(params)
            for page in sorted(
                data.get('query', {}).get('pages', {}).values(),
                key=lambda p: p.get('index', 0),
            ):
                info = (page.get('imageinfo') or [{}])[0]
                if info.get('size', 0) > MAX_BYTES:
                    continue
                meta = info.get('extmetadata', {})
                artist = html.unescape(
                    re.sub('<[^>]+>', '', meta.get('Artist', {}).get('value', ''))
                ).strip()
                rows.append(
                    dict(
                        source='commons',
                        id=page['pageid'],
                        name=re.sub(r'^File:|\.\w+$', '', page['title']),
                        duration=info.get('duration'),
                        artist=artist,
                        license=meta.get('LicenseShortName', {}).get('value'),
                        url=info.get('url', '').split('?')[0],
                    )
                )
    except api.RadioError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        raise api.RadioError('The recording search returned invalid data.') from None
    return dict(items=[clip for row in rows if (clip := recording(row))])


def recorded_loop(cache, raw):
    clip = recording(raw)
    if not clip:
        raise api.RadioError('Unsupported ambient recording.')
    folder = cache / 'ambient'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (
        'clip-' + hashlib.sha256(clip['url'].encode()).hexdigest() + '.wav'
    )
    if not path.exists():
        body = fetch(clip['url'])
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            out = Path(tmp) / 'audio.wav'
            try:
                subprocess.run(
                    [
                        'ffmpeg',
                        '-nostdin',
                        '-loglevel',
                        'error',
                        '-protocol_whitelist',
                        'pipe',
                        '-format_whitelist',
                        'ogg,mp3,wav,flac',
                        '-i',
                        'pipe:0',
                        '-t',
                        '180',
                        '-vn',
                        '-ac',
                        '1',
                        '-ar',
                        '24000',
                        '-c:a',
                        'pcm_s16le',
                        str(out),
                    ],
                    input=body,
                    timeout=20,
                    check=True,
                )
                if out.stat().st_size < 48000:
                    raise ValueError()
            except (OSError, ValueError, subprocess.SubprocessError):
                raise api.RadioError('Cannot decode this recording.') from None
            out.replace(path)
        files = sorted(
            folder.glob('clip-*.wav'), key=lambda f: f.stat().st_mtime, reverse=True
        )
        for old in files[24:]:
            old.unlink(missing_ok=True)
    else:
        path.touch()
    return dict(url=path.as_uri())


def normalize(raw):
    if not isinstance(raw, dict):
        raise api.RadioError('Invalid mix.')
    levels = raw.get('levels')
    online = raw.get('online', [])
    name = raw.get('name')
    if not (
        isinstance(name, str)
        and 0 < len(name.strip()) <= 80
        and isinstance(levels, list)
        and len(levels) in (6, 10, 11)
        and all(type(n) is int and 0 <= n <= 100 for n in levels)
        and isinstance(online, list)
        and len(online) <= 12
        and (any(levels) or online)
    ):
        raise api.RadioError('Choose a name and at least one sound.')
    levels = levels + [0] * (11 - len(levels))
    clips = []
    keys = set()
    for raw_clip in online:
        clip = recording(raw_clip)
        if (
            not clip
            or type(raw_clip.get('level')) is not int
            or not 1 <= raw_clip['level'] <= 100
        ):
            raise api.RadioError('Invalid online recording.')
        key = (clip['source'], clip['id'])
        if key in keys:
            raise api.RadioError('Repeated recording.')
        keys.add(key)
        clips.append(dict(clip, level=raw_clip['level']))
    return dict(name=name.strip(), levels=levels, online=clips)


def identity(mix):
    return tuple(mix['levels']), tuple(
        sorted((c['source'], c['id'], c['level']) for c in mix['online'])
    )


def mixes(data, request=None):
    path = data / 'mixes.json'
    items = read_json(path, [])
    if not isinstance(items, list):
        raise api.RadioError('Invalid saved mixes.')
    items = [normalize(m) for m in items]
    if request is not None:
        name = request['name'].strip()
        items = [m for m in items if m['name'] != name]
        if 'levels' in request:
            items.append(normalize(request))
        atomic_json(path, items)
    return dict(items=items, cafe=CAFE)
