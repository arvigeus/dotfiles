"""Authenticated provider streams keep secrets out of replies and process argv."""

from contextlib import ExitStack
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import io
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen
import sys
import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.music import backend
from spaces.music.cloud_stream import StreamBroker, ProviderSession
from integrations.subsonic import MusicError


class ProviderReferenceTests(unittest.TestCase):
    def test_rejected_format_switches_once_before_playback_and_pins_seeks(self):
        primary = 'https://provider.example/first'
        alternate = 'https://provider.example/second'
        session = ProviderSession(
            primary,
            {'Authorization': 'first'},
            'http://127.0.0.1:1234/ticket',
            [
                (alternate, {'Authorization': 'second'}, 0),
                ('https://provider.example/third', {}, 0),
            ],
        )

        def denied():
            return HTTPError(primary, 403, 'Forbidden', {}, io.BytesIO())

        with patch(
            'spaces.music.cloud_stream.urlopen', side_effect=[denied(), 'ok', denied()]
        ) as fetch:
            self.assertEqual(session.open(primary, {}), 'ok')
            with self.assertRaises(HTTPError) as caught:
                session.open(primary, {'Range': 'bytes=123-'})
            caught.exception.close()
        first, second, seek = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(
            [first.full_url, second.full_url, seek.full_url],
            [primary, alternate, alternate],
        )
        self.assertEqual(second.get_header('Authorization'), 'second')
        self.assertEqual(seek.get_header('Range'), 'bytes=123-')

    def test_a_url_that_is_not_served_yet_is_retried_before_its_alternatives(self):
        url = 'https://provider.example/first'
        base = 'http://127.0.0.1:1234/ticket'

        def denied():
            return HTTPError(url, 403, 'Forbidden', {}, io.BytesIO())

        with (
            patch('spaces.music.cloud_stream.time') as clock,
            patch('spaces.music.cloud_stream.urlopen') as fetch,
        ):
            clock.time.return_value = 1000
            session = ProviderSession(
                url, {}, base, [('https://provider.example/second', {}, 0)], 1004
            )
            clock.sleep.side_effect = lambda _: setattr(
                clock.time, 'return_value', clock.time.return_value + 2
            )
            fetch.side_effect = [denied(), denied(), 'ok']
            self.assertEqual(session.open(url, {}), 'ok')
            self.assertEqual(
                [call.args[0].full_url for call in fetch.call_args_list], [url] * 3
            )
            # A promise far ahead cannot hold the player past its own timeout.
            clock.time.return_value = 1000
            session = ProviderSession(url, {}, base, (), 9000)
            fetch.side_effect = lambda *_, **__: (_ for _ in ()).throw(denied())
            with self.assertRaises(HTTPError) as caught:
                session.open(url, {})
            caught.exception.close()
            self.assertLess(clock.time.return_value, 1020)

    def test_playlists_cannot_open_local_files_or_other_protocols(self):
        session = ProviderSession(
            'https://provider.example/stream', {}, 'http://127.0.0.1:1234/ticket'
        )
        for target in (
            'file:///private/song.flac',
            'data:audio/flac;base64,AAAA',
            'ftp://provider.example/song.flac',
        ):
            with self.subTest(target=target):
                response = io.BytesIO(('#EXTM3U\n' + target + '\n').encode())
                response.geturl = lambda: 'https://provider.example/stream.m3u8'
                with self.assertRaises(MusicError):
                    session.manifest(response, 'application/vnd.apple.mpegurl')
                with self.assertRaises(MusicError):
                    session.open(target, {})

    def test_reference_tails_stay_inside_their_directory(self):
        session = ProviderSession(
            'https://provider.example/stream.mpd', {}, 'http://127.0.0.1:1234/ticket'
        )
        directory = session.reference('https://cdn.example/audio/', True)
        single = session.reference('https://cdn.example/audio/init.mp4')
        prefix = '/ticket/'
        directory_key = directory.rsplit('/', 2)[1]
        single_key = single.rsplit('/', 1)[1]
        self.assertEqual(
            session.resolve(prefix + directory_key + '/seg-1.m4s?part=2'),
            'https://cdn.example/audio/seg-1.m4s?part=2',
        )
        self.assertEqual(
            session.resolve(prefix + single_key), 'https://cdn.example/audio/init.mp4'
        )
        # Tails that leave the directory would carry provider headers elsewhere.
        for tail in (
            directory_key + '///attacker.example/collect',
            directory_key + '/../../private',
            directory_key + '/https://attacker.example/x',
            single_key + '/seg-1.m4s',
        ):
            with self.subTest(tail=tail):
                self.assertIsNone(session.resolve(prefix + tail))


class ProviderStreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.requests = []
        case = self
        subprocess.run(
            [
                'ffmpeg',
                '-v',
                'error',
                '-f',
                'lavfi',
                '-i',
                'anullsrc',
                '-t',
                '0.6',
                '-c:a',
                'aac',
                '-f',
                'hls',
                '-hls_time',
                '0.2',
                '-hls_segment_filename',
                str(self.root / 'segment%d.ts'),
                str(self.root / 'entry.m3u8'),
            ],
            check=True,
        )

        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                case.requests.append((self.path, self.headers.get('Authorization')))
                if (
                    self.headers.get('Authorization')
                    != 'Bearer fixture-header-secret,with-comma'
                ):
                    self.send_error(403)
                    return
                super().do_GET()

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(
            ('127.0.0.1', 0), partial(Handler, directory=str(self.root))
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.broker = StreamBroker()
        self.addCleanup(self.broker.close)
        self.url = f'http://127.0.0.1:{self.server.server_port}/entry.m3u8?token=fixture-url-secret'
        self.headers = {'Authorization': 'Bearer fixture-header-secret,with-comma'}
        self.song = dict(
            id='song:abcdefghijk',
            kind='song',
            source='catalogue:youtube',
            title='Title',
            artist='Artist',
            album='Album',
            releaseDate='2020-01-01',
        )
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(backend, 'STREAMS', self.broker))
        self.stack.enter_context(patch.object(backend, 'DATA', self.root / 'data'))
        self.stack.enter_context(
            patch.object(backend.player_ipc, 'directory', return_value=self.root)
        )
        self.resolve_track = backend.resolve_track
        self.stack.enter_context(
            patch.object(
                backend,
                'resolve_track',
                return_value=({'url': self.url, 'headers': self.headers}, False),
            )
        )

    def assert_private(self, value):
        serialized = json.dumps(value)
        self.assertNotIn('fixture-url-secret', serialized)
        self.assertNotIn('fixture-header-secret', serialized)
        self.assertNotIn('Authorization', serialized)

    def test_youtube_catalogue_stream_stays_on_its_selected_provider(self):
        youtube = dict(
            id='youtube',
            name='YouTube Music',
            settings={},
            env={},
            capabilities=['catalogue', 'playback', 'download.track'],
        )
        config = dict(catalogues={'youtube': youtube}, providers=[])
        calls = []

        def invoke(runner, provider, request):
            calls.append((provider['id'], request['op']))
            if request['op'] == 'catalogue-search':
                return dict(
                    items=[
                        dict(
                            id='song:abcdefghijk',
                            title='Title',
                            recording=dict(
                                artistNames=['Artist'], album='Album', duration=180
                            ),
                        )
                    ]
                )
            self.assertEqual(request, dict(op='resolve', ref='abcdefghijk'))
            return dict(url=self.url, headers=self.headers)

        with (
            patch.object(backend, 'resolve_track', self.resolve_track),
            patch.object(backend, 'music_config', return_value=config),
            patch.object(backend, 'invoke', side_effect=invoke),
        ):
            page = backend.dispatch(
                dict(op='catalogue-search', providerId='youtube', query='Title')
            )
            (track,) = page['items']
            self.assertEqual(track['kind'], 'song')
            result = backend.dispatch(dict(op='play', track=track))
        self.assertEqual(
            calls, [('youtube', 'catalogue-search'), ('youtube', 'resolve')]
        )
        self.assertNotIn('nextProvider', result)
        self.assert_private(result)
        self.assertNotIn('abcdefghijk', json.dumps(result))
        try:
            result['command'].insert(1, '--ao=null')
            subprocess.run(
                result['command'], check=True, capture_output=True, timeout=8
            )
            self.assertGreaterEqual(len(self.requests), 2)
        finally:
            backend.cleanup_player(dict(ipcPath=result['ipcPath']))
        self.assertFalse(self.broker.tickets)

    def test_real_mpv_plays_authenticated_hls_without_secrets_in_command(self):
        result = backend.start_player(dict(track=self.song))
        self.assert_private(result)
        result['command'].insert(1, '--ao=null')
        process = subprocess.run(result['command'], capture_output=True, timeout=8)
        self.assertEqual(process.returncode, 0)
        self.assertGreaterEqual(len(self.requests), 2)
        self.assertTrue(
            all(auth == self.headers['Authorization'] for _, auth in self.requests)
        )
        public_url = result['command'][-1]
        backend.cleanup_player(dict(ipcPath=result['ipcPath']))
        with self.assertRaises(HTTPError) as error:
            urlopen(public_url, timeout=1)
        error.exception.close()

    def test_manifest_references_are_revoked_with_the_main_ticket(self):
        url = self.broker.provider_url(self.url, self.headers)
        self.broker.bind('fixture', url)
        with urlopen(url, timeout=2) as reply:
            body = reply.read().decode()
        self.assert_private(body)
        child = next(
            line for line in body.splitlines() if line and not line.startswith('#')
        )
        with urlopen(child, timeout=2) as reply:
            self.assertTrue(reply.read())
        self.broker.release('fixture')
        with self.assertRaises(HTTPError) as error:
            urlopen(child, timeout=1)
        error.exception.close()

    def test_real_ffmpeg_downloads_authenticated_dash_templates(self):
        subprocess.run(
            [
                'ffmpeg',
                '-v',
                'error',
                '-f',
                'lavfi',
                '-i',
                'anullsrc',
                '-t',
                '0.6',
                '-c:a',
                'aac',
                '-f',
                'dash',
                '-seg_duration',
                '0.2',
                str(self.root / 'entry.mpd'),
            ],
            check=True,
        )
        url = self.broker.provider_url(
            self.url.replace('entry.m3u8', 'entry.mpd'), self.headers
        )
        command = ['ffmpeg', '-v', 'error', '-i', url, '-f', 'null', '-']
        self.assert_private(command)
        subprocess.run(command, check=True, capture_output=True, timeout=8)
        self.assertTrue(any('.m4s' in url for url, _ in self.requests))
        self.assertTrue(
            all(auth == self.headers['Authorization'] for _, auth in self.requests)
        )
