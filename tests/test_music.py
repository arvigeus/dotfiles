import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys
import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.music import backend as music


class MusicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / 'config'
        self.data = Path(self.tmp.name) / 'data'
        for key, value in (
            ('CONFIG', self.config),
            ('DATA', self.data),
            ('_music_config', None),
        ):
            context = patch.object(music, key, value)
            context.start()
            self.addCleanup(context.stop)

    def test_player_state_distinguishes_socket_from_media_readiness(self):
        values = {'pause': False, 'volume': 70, 'time-pos': None, 'duration': 0}
        with (
            patch.object(music.player_ipc, 'validate', return_value='socket'),
            patch.object(
                music.player_ipc,
                'property',
                side_effect=lambda path, name: values[name],
            ),
        ):
            state = music.player_state({'ipcPath': 'socket'})
            self.assertTrue(state['ready'])
            self.assertFalse(state['mediaReady'])
            values['time-pos'] = 0
            self.assertTrue(music.player_state({'ipcPath': 'socket'})['mediaReady'])

    def test_external_catalogue_is_scoped_and_browser_only(self):
        package = self.config / 'providers' / 'youtube'
        package.mkdir(parents=True)
        (package / 'manifest.json').write_text(
            json.dumps(
                dict(
                    id='youtube',
                    name='Videos',
                    api_version=1,
                    capabilities=['catalogue'],
                    command=['fixture-command'],
                )
            )
        )
        registry = self.config / 'providers.json'
        registry.touch(mode=0o600)
        registry.write_text(
            json.dumps(
                dict(
                    providers=[
                        dict(id='youtube', env=dict(TEST='private-value')),
                        dict(id='apple-music', env=dict(CATALOG_TOKEN='private-value')),
                    ]
                )
            )
        )
        with self.subTest('registry'):
            initial = music.dispatch(dict(op='init'))
            self.assertEqual(
                initial['catalogues'],
                [
                    dict(id='youtube', name='Videos', downloadTrack=False),
                ],
            )
            self.assertNotIn('private-value', json.dumps(initial))
            request = dict(
                op='catalogue-search',
                providerId='youtube',
                query='fixture',
                cursor='opaque',
            )
            result = dict(
                items=[
                    dict(
                        id='1',
                        title='Video',
                        subtitle='Artist · Album',
                        source='untrusted',
                        kind='song',
                        artist='Wrong',
                        url='private-value',
                    )
                ],
                cursor='next',
            )
            with patch.object(music.COMMANDS, 'call', return_value=result) as call:
                page = music.dispatch(request)
                self.assertEqual(
                    call.call_args.args[1],
                    dict(op='catalogue-search', query='fixture', cursor='opaque'),
                )
                self.assertTrue(page['hasMore'])
                (row,) = page['items']
                self.assertEqual(
                    row,
                    dict(
                        id='1',
                        title='Video',
                        subtitle='Artist · Album',
                        source='catalogue:youtube',
                        kind='external',
                    ),
                )
                for change in [
                    dict(providerId='unknown'),
                    dict(cursor='next'),
                    dict(query=''),
                ]:
                    with self.assertRaises(music.MusicError):
                        music.dispatch(request | change)
            with self.assertRaises(music.MusicError):
                music.resolve_track(row)
            with self.assertRaises(music.MusicError):
                music.start_player(dict(track=row))
            with self.assertRaises(music.MusicError):
                music.open_download(dict(item=row, kind='track'))
            with (
                patch.object(music, 'open_browser') as browser,
                patch.object(music.COMMANDS, 'call') as call,
            ):
                action = dict(op='catalogue-open', providerId='youtube', itemId='1')
                call.return_value = dict(url='file:///private')
                with self.assertRaises(music.MusicError):
                    music.dispatch(action)
                browser.assert_not_called()
                call.return_value = dict(url='https://example.test/video/1')
                music.dispatch(action)
                browser.assert_called_once_with(call.return_value['url'])

    def test_youtube_audio_formats_keep_download_on_the_selected_catalogue(self):
        package = self.config / 'providers' / 'youtube'
        package.mkdir(parents=True)
        (package / 'manifest.json').write_text(
            json.dumps(
                dict(
                    id='youtube',
                    name='YouTube Music',
                    api_version=1,
                    capabilities=['catalogue', 'download.track'],
                    command=['fixture-command'],
                )
            )
        )
        registry = self.config / 'providers.json'
        registry.touch(mode=0o600)
        registry.write_text(json.dumps({'providers': [{'id': 'youtube'}]}))
        item = dict(
            id='song:abcdefghijk',
            kind='song',
            source='catalogue:youtube',
            title='Fixture',
            artist='Artist',
        )
        with patch.object(music.COMMANDS, 'call') as call:
            call.return_value = {
                'formats': [
                    dict(
                        id='251', name='Opus · 160 kbps · webm', ext='webm', size=1234
                    ),
                    dict(id='bad format', name='invalid', ext='webm', size=0),
                ]
            }
            result = music.dispatch(
                dict(op='download-formats', providerId='youtube', item=item)
            )
            self.assertEqual(result['formats'][0]['id'], '251')
            self.assertEqual(
                call.call_args.args[1],
                {'op': 'download-formats', 'videoId': 'abcdefghijk'},
            )
        with (
            patch.object(
                music, 'youtube_download', return_value={'saved': 1}
            ) as download,
        ):
            result = music.open_download(
                dict(
                    kind='track',
                    item=item,
                    providerId='youtube',
                    formatId='251',
                )
            )
        self.assertEqual(result, {'saved': 1})
        download.assert_called_once_with(
            item,
            music.music_config()['catalogues']['youtube'],
            '251',
        )

    def test_cached_song_information_keeps_server_play_count_and_local_tags(self):
        from spaces.music import cloud, local_files, tags

        song = dict(id='s1', source='nextcloud', serverPath='/song.flac', playCount=2)
        local = dict(tags={'title': 'Local edit'}, fileInfo='FLAC · 24-bit')
        with (
            patch.object(
                local_files, 'cached', return_value=Path('/fixture/song.flac')
            ),
            patch.object(tags, 'read', return_value=local),
            patch.object(local_files, 'signature', return_value=[1, 2, 3]),
            patch.object(cloud.CloudLibrary, 'song_info') as info,
            patch.object(cloud.CloudLibrary, '__init__', return_value=None),
        ):
            info.return_value = dict(
                song=dict(song, playCount=17),
                tags={'title': 'Server title'},
                fileInfo='FLAC · 800 kbps',
            )
            result = music.song_information({'song': song})
            self.assertEqual(result['song']['playCount'], 17)
            self.assertEqual(result['tags'], local['tags'])
            self.assertEqual(result['fileInfo'], local['fileInfo'])
            # CloudLibrary raises the Subsonic transport's error class, not Music's.
            info.side_effect = cloud.MusicError('Nextcloud Music is unreachable.')
            result = music.song_information({'song': song})
            self.assertEqual(result['song']['playCount'], 2)
            self.assertEqual(result['tags'], local['tags'])
            # Without a local copy, the server failure is the answer.
            local_files.cached.return_value = None
            with self.assertRaises(cloud.MusicError):
                music.song_information({'song': song})

    def test_rejected_catalog_token_is_fetched_again_once(self):
        rejected = music.MusicError('A configured music endpoint returned HTTP 401.')
        rejected.status = 401
        cache = music.JsonCache('fixture', self.tmp.name)
        with (
            patch.object(music, 'apple_token', side_effect=['old', 'new']),
            patch.object(
                music, 'request_json', side_effect=[rejected, {'data': []}]
            ) as request,
            patch.object(music, 'catalog_cache', return_value=cache),
        ):
            self.assertEqual(
                music.apple_get('https://fixture.invalid/v1'), {'data': []}
            )
        self.assertEqual(
            [call.args[1]['Authorization'] for call in request.call_args_list],
            ['Bearer old', 'Bearer new'],
        )

    def test_duration_units_preserve_long_song_lyrics(self):
        from urllib.parse import parse_qs, urlsplit

        url = music.audio_lyrics.provider_url(
            {}, dict(title='Long track', artist='Artist', duration=1800)
        )
        self.assertEqual(parse_qs(urlsplit(url).query)['duration'], ['1800'])

    def test_metadata_constraints_are_separate_from_youtube_search(self):
        query = dict(category='songs', query='Title')
        with (
            patch.object(
                music, 'apple_search_page', return_value=([dict(id='1')], 1, False)
            ) as apple,
            patch.object(
                music,
                'catalogue_request',
                return_value=dict(items=[dict(id='song:abcdefghijk')]),
            ) as youtube,
        ):
            self.assertEqual(
                music.search_page(query)['items'][0]['id'], 'song:abcdefghijk'
            )
            apple.assert_not_called()
            self.assertEqual(
                music.search_page(query | dict(requireReleaseDate=True))['items'][0][
                    'id'
                ],
                '1',
            )
            youtube.assert_called_once()

    def test_video_uses_streaming_window_and_validates_id(self):
        track = dict(
            id='song:abcdefghijk',
            source='catalogue:youtube',
            kind='song',
            title='Fixture',
        )
        with (
            patch.object(music, 'youtube'),
            patch.object(music, 'player_socket', return_value='/tmp/fixture.sock'),
            patch.object(music, 'resolve_track') as resolve,
        ):
            result = music.start_player(dict(track=track | dict(videoId='bcdefghijkl')))
            self.assertIn('--force-window=immediate', result['command'])
            self.assertIn('--save-position-on-quit=yes', result['command'])
            self.assertEqual(
                result['command'][-1], 'https://www.youtube.com/watch?v=bcdefghijkl'
            )
            with self.assertRaises(music.MusicError):
                music.start_player(dict(track=track | dict(videoId='invalid')))
            resolve.assert_not_called()


class MusicWorkerCloseTests(unittest.TestCase):
    def test_close_cancels_running_transfer_removes_partials_and_reaps_downloader(self):
        import signal
        import subprocess
        import time

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / 'config/quickshell/desktop/spaces/music'
            config.mkdir(parents=True)
            package = config / 'providers/youtube'
            package.mkdir(parents=True)
            (package / 'manifest.json').write_text(
                json.dumps(
                    dict(
                        id='youtube',
                        name='Test',
                        api_version=1,
                        capabilities=['catalogue', 'download.track'],
                        command=[str(root / 'worker-fixture')],
                    )
                )
            )
            (config / 'providers.json').touch(mode=0o600)
            (config / 'providers.json').write_text(
                json.dumps(dict(providers=[dict(id='youtube')]))
            )
            executable = root / 'worker-fixture'
            executable.write_text(
                '#!/usr/bin/env python3\nimport os,sys,time,json\nfrom pathlib import Path\nPath(json.load(sys.stdin)["outputTemplate"]).write_bytes(b"partial")\nPath(os.environ["MUSIC_DOWNLOADER_PID"]).write_text(str(os.getpid()))\ntime.sleep(60)\n'
            )
            executable.chmod(0o700)
            worker = support.DESKTOP / 'spaces/music/backend.py'
            env = {
                **os.environ,
                'PYTHONPATH': os.pathsep.join(
                    (str(support.DESKTOP), str(support.AUDIO_LIB))
                ),
                'PATH': str(root) + os.pathsep + os.environ['PATH'],
                'QUICKSHELL_MEDIA_SPACE': 'music',
                'XDG_CONFIG_HOME': str(root / 'config'),
                'XDG_DATA_HOME': str(root / 'data'),
                'XDG_CACHE_HOME': str(root / 'cache'),
                'XDG_RUNTIME_DIR': str(root / 'runtime'),
                'XDG_MUSIC_DIR': str(root / 'Music'),
                'MUSIC_DOWNLOADER_PID': str(root / 'downloader.pid'),
            }
            process = subprocess.Popen(
                [sys.executable, '-u', str(worker)],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            try:
                process.stdin.write(
                    json.dumps(
                        {
                            'id': 1,
                            'op': 'download_start',
                            'providerId': 'youtube',
                            'formatId': '251',
                            'kind': 'track',
                            'item': {
                                'id': 'song:abcdefghijk',
                                'source': 'catalogue:youtube',
                                'kind': 'song',
                                'title': 'Track',
                                'artist': 'Artist',
                                'album': 'Album',
                                'releaseDate': '2020-01-01',
                            },
                        }
                    )
                    + '\n'
                )
                process.stdin.flush()
                reply = json.loads(process.stdout.readline())
                self.assertIn('job_id', reply['result'])
                deadline = time.monotonic() + 5
                while (
                    not (root / 'downloader.pid').exists()
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.02)
                self.assertTrue(
                    (root / 'downloader.pid').exists(), 'downloader did not start'
                )
                downloader = int((root / 'downloader.pid').read_text())
                self.assertTrue(list((root / 'Music').glob('.music-*')))
                process.send_signal(signal.SIGTERM)
                process.wait(timeout=5)
                self.assertEqual(list((root / 'Music').glob('.music-*')), [])
                stat = Path(f'/proc/{downloader}/stat')
                self.assertTrue(
                    not stat.exists() or stat.read_text().split()[2] == 'Z',
                    'downloader survived worker close',
                )
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdin.close()
                process.stdout.close()
