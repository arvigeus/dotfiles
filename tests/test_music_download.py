"""Offline checks for the single-provider song and download boundary."""

import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.music import backend as music
from spaces.music import local_files, tags


class YoutubeDownloadTests(unittest.TestCase):
    song = dict(
        source='catalogue:youtube',
        id='song:abcdefghijk',
        kind='song',
        title='Fixture',
        artist='Artist',
    )

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.music = self.root / 'Music'
        self.enterContext(patch.object(music, 'xdg_dir', return_value=self.music))
        self.enterContext(patch.object(local_files, 'DATA', self.root / 'data'))
        self.report = self.enterContext(patch.object(music, 'progress'))
        self.command = self.enterContext(
            patch.object(music.COMMANDS, 'call', side_effect=self.download)
        )
        picture = self.root / 'cover.png'
        self.ffmpeg('color=s=32x32', '-frames:v', '1', picture)
        self.artwork = self.enterContext(
            patch.object(music, 'request_body', return_value=picture.read_bytes())
        )

    @staticmethod
    def ffmpeg(source, *output):
        command = ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', source, *output]
        subprocess.run([str(part) for part in command], check=True)

    def download(self, provider, request, **options):
        if request['videoId'] in self.missing:
            raise music.ProviderError('unavailable')
        Path(request['progressPath']).write_text('{"downloaded":5,"total":10}')
        options['on_poll']()
        aac = request['formatId'] == '140'
        path = request['outputTemplate'].replace('%(ext)s', 'm4a' if aac else 'webm')
        codec = ('-t', '0.1', '-c:a', 'aac' if aac else 'libopus')
        self.ffmpeg('anullsrc', *codec, path)
        return dict(filename=path, album='Label name', releaseDate='20200102')

    missing = ()

    def read(self, path):
        return tags.read(Path(path), local_files.run)

    def test_songs_are_saved_as_indexable_tagged_library_files(self):
        self.music.mkdir()
        original = self.music / 'Fixture - Artist - Album (2020-01-02).opus'
        original.write_bytes(b'original')
        song = self.song | dict(
            album='Album',
            albumArtist='Band',
            trackNumber=3,
            trackTotal=9,
            releaseDate='2019',
            cover='https://yt3.googleusercontent.com/a=w120-h120-l90-rj',
        )
        result = music.youtube_download(song, {}, '251')
        self.report.assert_any_call(
            detail='Downloading Fixture', done=5, total=10, unit='bytes'
        )
        self.assertEqual(
            Path(result['path']).name, 'Fixture - Artist - Album (2020-01-02) (2).opus'
        )
        self.assertEqual(original.read_bytes(), b'original')
        details = self.read(result['path'])
        self.assertEqual(
            {key: value for key, value in details['tags'].items() if value},
            dict(
                title='Fixture',
                artist='Artist',
                album='Album',
                album_artist='Band',
                date='2020-01-02',
                track='3/9',
            ),
        )
        self.assertEqual(len(details['coverIndexes']), 1)
        self.assertEqual(
            self.artwork.call_args.args[0],
            'https://yt3.googleusercontent.com/a=w1000-h1000-l90-rj',
        )
        # Only finished songs may appear in the watched folder.
        self.assertEqual(len(list(self.music.iterdir())), 2)

    def test_aac_keeps_its_container_and_missing_artwork_is_not_fatal(self):
        self.artwork.side_effect = music.MusicError('offline')
        song = self.song | dict(cover='https://yt3.googleusercontent.com/a')
        for cover in (None, b'not an image'):
            if cover:
                self.artwork.side_effect = None
                self.artwork.return_value = cover
            result = music.youtube_download(song, {}, '140')
            details = self.read(result['path'])
            self.assertEqual(Path(result['path']).suffix, '.m4a')
            self.assertEqual(details['tags']['album'], 'Label name')
            self.assertFalse(details['coverIndexes'])

    def test_collections_fetch_only_missing_songs_and_report_failures(self):
        songs = [
            self.song | dict(id='song:' + letter * 11, title=letter.upper())
            for letter in 'abcde'
        ]
        self.missing = ('b' * 11,)
        with self.assertRaisesRegex(music.MusicError, '4 of 5 songs'):
            music.youtube_download_all(songs, {})
        self.assertEqual(self.command.call_count, 5)
        self.missing = ()
        self.command.reset_mock()
        self.assertEqual(
            music.youtube_download_all(songs, {}), dict(saved=5, failed=0, path='')
        )
        (call,) = self.command.call_args_list
        self.assertEqual(call.args[1]['videoId'], 'b' * 11)
        self.assertEqual(call.args[1]['formatId'], 'best')
        self.report.assert_any_call(
            detail='Downloading B', done=1.5, total=5, unit='tracks'
        )
        # A file the listener deleted is missing again.
        next(self.music.glob('A - *')).unlink()
        self.command.reset_mock()
        music.youtube_download_all(songs, {})
        self.assertEqual(self.command.call_count, 1)

    def test_a_lost_connection_ends_a_collection_early(self):
        songs = [self.song | dict(id=f'song:{index:011}') for index in range(9)]
        self.missing = {f'{index:011}' for index in range(9)}
        with self.assertRaisesRegex(music.MusicError, '0 of 9 songs'):
            music.youtube_download_all(songs, {})
        self.assertEqual(self.command.call_count, 3)

    def test_invalid_references_never_start_a_command(self):
        with patch.object(music.COMMANDS, 'call') as command:
            for change in (
                dict(source='other'),
                dict(kind='external'),
                dict(id='song:bad'),
            ):
                with self.assertRaises(music.MusicError):
                    music.resolve_track(self.song | change)
            with self.assertRaises(music.MusicError):
                music.youtube_download(self.song, {}, '251/best')
            with self.assertRaises(music.MusicError):
                music.youtube_download_all([], {})
            command.assert_not_called()


class StreamCacheTests(unittest.TestCase):
    def test_reuses_streams_until_they_could_expire_mid_song(self):
        cache = music.StreamCache()
        with patch.object(music, 'time') as clock:
            clock.time.return_value = 1000
            stream = dict(expiresAt=1000 + cache.MARGIN + 10)
            self.assertEqual(cache.get('a', lambda: stream), (stream, False))
            self.assertEqual(cache.get('a', self.fail), (stream, True))
            newer = dict(stream)
            self.assertFalse(cache.get('a', lambda: newer, fresh=True)[1])
            self.assertIs(cache.get('a', self.fail)[0], newer)
            clock.time.return_value = 1010
            self.assertFalse(cache.get('a', lambda: stream)[1])

    def test_waiting_playback_shares_a_preload_but_failures_are_not_kept(self):
        cache = music.StreamCache()
        started, release = threading.Event(), threading.Event()

        def resolve():
            started.set()
            release.wait(5)
            return dict(expiresAt=time.time() + 2 * cache.MARGIN)

        with ThreadPoolExecutor() as pool:
            preload = pool.submit(cache.get, 'a', resolve)
            self.assertTrue(started.wait(5))
            playback = pool.submit(cache.get, 'a', self.fail)
            release.set()
            self.assertIs(preload.result(5)[0], playback.result(5)[0])
            self.assertTrue(playback.result()[1])

        def fail():
            raise music.TrackUnavailable('gone')

        with self.assertRaises(music.TrackUnavailable):
            cache.get('b', fail)
        self.assertEqual(cache.get('b', lambda: {}), ({}, False))

    def test_only_unplayable_catalogue_songs_are_skippable(self):
        with (
            patch.object(
                music, 'resolve_track', side_effect=music.TrackUnavailable('gone')
            ),
            patch.object(music.shutil, 'which', return_value='/usr/bin/mpv'),
        ):
            self.assertEqual(
                music.start_player(dict(track=YoutubeDownloadTests.song)),
                dict(unavailable='gone'),
            )


class RadioTests(unittest.TestCase):
    def test_library_songs_are_described_by_their_tags(self):
        row = dict(id='song:bcdefghijkl', title='Next')
        with (
            patch.object(music, 'youtube', return_value=dict(id='youtube')),
            patch.object(
                music, 'invoke', return_value=dict(items=[row, dict(row, id='other')])
            ) as invoke,
        ):
            for item, expected in (
                (YoutubeDownloadTests.song, dict(videoId='abcdefghijk')),
                (
                    dict(source='nextcloud', id='7', title='Song', artist='Artist'),
                    dict(title='Song', artist='Artist'),
                ),
            ):
                result = music.dispatch(dict(op='catalogue-radio', item=item))
                self.assertEqual(
                    [song['id'] for song in result['items']], ['song:bcdefghijkl']
                )
                self.assertEqual(
                    invoke.call_args.args[2], dict(op='catalogue-radio') | expected
                )
            with self.assertRaises(music.MusicError):
                music.dispatch(dict(op='catalogue-radio', item=dict(title='Song')))
