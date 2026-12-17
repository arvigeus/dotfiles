"""Lyrics drafts cache independently of tags; thumbnails never expose credentials or alter audio."""

from contextlib import ExitStack, closing
from io import BytesIO
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.music import backend, local_files
from spaces.music.cache import JsonCache
from spaces.music.cloud import CloudLibrary


class LyricsCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = JsonCache('lyrics', self.tmp.name)
        self.song = dict(
            id='one',
            title='Fixture title',
            artist='Fixture artist',
            album='Album',
            duration=120,
        )
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(backend, 'lyrics_cache', return_value=self.cache)
        )
        self.stack.enter_context(
            patch.object(
                backend.audio_lyrics,
                'read_config',
                return_value=[
                    {
                        'name': 'Fixture',
                        'base_url': 'https://lyrics.example/api',
                        'headers': {'Authorization': 'fixture-private-token'},
                    }
                ],
            )
        )

    def test_embedded_lyrics_never_contact_provider(self):
        with patch.object(
            backend.audio_lyrics,
            'request_json',
            side_effect=AssertionError('Already saved lyrics must not be looked up'),
        ):
            self.assertEqual(
                backend.fetch_lyrics({'song': self.song | {'lyrics': 'Already saved'}})[
                    'lyrics'
                ],
                'Already saved',
            )

    def test_offline_lyrics_reuse_cache_without_cloud_or_provider_requests(self):
        with patch.object(
            backend.audio_lyrics,
            'request_json',
            return_value={'plainLyrics': 'Cached words'},
        ):
            backend.fetch_lyrics({'song': self.song})
        with (
            patch.object(
                backend.audio_lyrics,
                'request_json',
                side_effect=AssertionError('Offline provider request'),
            ),
            patch.object(
                CloudLibrary,
                'lyrics',
                side_effect=AssertionError('Offline cloud request'),
            ),
        ):
            self.assertEqual(
                backend.fetch_lyrics({'song': self.song, 'online': False})['lyrics'],
                'Cached words',
            )
            self.assertFalse(
                backend.fetch_lyrics(
                    {
                        'song': dict(self.song, title='Unknown', source='nextcloud'),
                        'online': False,
                    }
                )['available']
            )

    def test_unsaved_lyrics_are_reused_across_ids_and_worker_restarts(self):
        with patch.object(
            backend.audio_lyrics,
            'request_json',
            return_value={'plainLyrics': 'Found lyrics'},
        ) as request:
            self.assertEqual(
                backend.fetch_lyrics({'song': self.song})['lyrics'], 'Found lyrics'
            )
            with patch.object(
                backend, 'lyrics_cache', return_value=JsonCache('lyrics', self.tmp.name)
            ):
                self.assertEqual(
                    backend.fetch_lyrics({'song': self.song | {'id': 'another'}})[
                        'lyrics'
                    ],
                    'Found lyrics',
                )
            self.assertEqual(request.call_count, 1)
        with self.cache.path.open('rb') as stream:
            self.assertNotIn(b'fixture-private-token', stream.read())

    def test_missing_local_lyrics_fall_back_to_saved_server_lyrics(self):
        song = dict(self.song, source='nextcloud', local=True)
        with (
            patch.object(
                local_files, 'cached', return_value=Path('/fixture/song.flac')
            ),
            patch('spaces.music.tags.read', return_value={'tags': {'lyrics': ''}}),
            # Constructing the library itself needs a signed-in account.
            patch('spaces.music.cloud.CloudLibrary') as library,
            patch.object(
                backend.audio_lyrics,
                'request_json',
                side_effect=AssertionError('Saved server lyrics must win'),
            ),
        ):
            library.return_value.lyrics.return_value = dict(
                available=True,
                lyrics='Saved server words',
                provider='Song tags',
                saved=True,
            )
            self.assertEqual(
                backend.fetch_lyrics(dict(song=song))['lyrics'], 'Saved server words'
            )

    def test_no_match_is_cached_but_explicit_retry_bypasses_it(self):
        with patch.object(
            backend.audio_lyrics,
            'request_json',
            side_effect=[{}, {'plainLyrics': 'Now available'}],
        ) as request:
            self.assertFalse(backend.fetch_lyrics({'song': self.song})['available'])
            self.assertFalse(backend.fetch_lyrics({'song': self.song})['available'])
            self.assertEqual(request.call_count, 1)
            self.assertEqual(
                backend.fetch_lyrics({'song': self.song, 'refresh': True})['lyrics'],
                'Now available',
            )

    def test_failed_provider_does_not_poison_cache(self):
        with patch.object(
            backend.audio_lyrics,
            'request_json',
            side_effect=[
                backend.audio_lyrics.LyricsError('Offline'),
                {'plainLyrics': 'Recovered'},
            ],
        ):
            with self.assertRaises(backend.MusicError):
                backend.fetch_lyrics({'song': self.song})
            self.assertEqual(
                backend.fetch_lyrics({'song': self.song})['lyrics'], 'Recovered'
            )


class MusicCoverTests(unittest.TestCase):
    def test_artist_without_cover_id_uses_artist_info(self):
        with tempfile.TemporaryDirectory() as directory:
            client = MagicMock()
            client.account_id = 'fixture-account'
            library = CloudLibrary(client, Path(directory))
            artist = dict(kind='artist', id='a', account=client.account_id)
            with patch.object(
                library,
                'artist_info',
                return_value=dict(artist=dict(cover='file:///portrait')),
            ) as info:
                self.assertEqual(library.cover(artist), 'file:///portrait')
                info.assert_called_once_with(artist)
                client.request.assert_not_called()

    def test_server_artwork_uses_authenticated_transport_and_reuses_album_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            client = MagicMock()
            client.account_id = 'fixture-account'
            client.request.return_value = {'song': {'coverArt': 'album-12'}}
            reply = BytesIO(b'fixture-image')
            reply.headers = {'Content-Type': 'image/jpeg'}
            client.open.return_value = reply
            library = CloudLibrary(client, Path(directory) / 'cache')
            song = dict(
                id='song-1',
                kind='song',
                source='nextcloud',
                account='fixture-account',
                albumId='album-12',
            )
            first = library.cover(song)
            second = library.cover(song | {'id': 'song-2'})
            self.assertEqual(first, second)
            self.assertEqual(client.open.call_count, 1)
            client.open.assert_called_once_with(
                'getCoverArt', {'id': 'album-12', 'size': 128}
            )
            self.assertNotIn('https:', first)
            self.assertEqual(
                Path(first.removeprefix('file://')).read_bytes(), b'fixture-image'
            )
            with self.assertRaises(ValueError):
                library.cover(song | {'account': 'wrong-account'})

    def test_embedded_cover_is_cached_without_changing_the_song(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            music = root / 'Music'
            music.mkdir()
            art = root / 'cover.jpg'
            song = music / 'song.mp3'
            subprocess.run(
                [
                    'ffmpeg',
                    '-v',
                    'error',
                    '-f',
                    'lavfi',
                    '-i',
                    'color=c=red:s=64x64',
                    '-frames:v',
                    '1',
                    str(art),
                ],
                check=True,
            )
            subprocess.run(
                [
                    'ffmpeg',
                    '-v',
                    'error',
                    '-f',
                    'lavfi',
                    '-i',
                    'anullsrc',
                    '-i',
                    str(art),
                    '-t',
                    '0.1',
                    '-map',
                    '0:a',
                    '-map',
                    '1:v',
                    '-c:v',
                    'copy',
                    '-disposition:v',
                    'attached_pic',
                    str(song),
                ],
                check=True,
            )
            before = song.read_bytes()
            item = dict(
                id='local:song.mp3',
                source='music-local',
                account='fixture',
                serverPath='/song.mp3',
            )
            with (
                patch.object(local_files, 'ROOT', music),
                patch.object(local_files, 'account_id', return_value='fixture'),
                patch.dict('os.environ', {'XDG_CACHE_HOME': str(root / 'cache')}),
            ):
                first = local_files.cover(item)
                self.assertTrue(first.startswith('file://'))
                with patch.object(
                    local_files,
                    'run',
                    side_effect=AssertionError(
                        'Cached cover must not be extracted again'
                    ),
                ):
                    self.assertEqual(first, local_files.cover(item))
            self.assertEqual(song.read_bytes(), before)


class MetadataEditingTests(unittest.TestCase):
    def test_lyrics_only_edits_preserve_comments_custom_tags_and_audio_packets(self):
        from mutagen import File
        from mutagen.id3 import ID3, TXXX
        from mutagen.mp4 import MP4Tags, MP4FreeForm
        from spaces.music import tags

        with tempfile.TemporaryDirectory() as directory:
            for extension in ('mp3', 'flac', 'm4a', 'ogg', 'opus'):
                with self.subTest(extension=extension):
                    path = Path(directory) / ('song.' + extension)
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
                            '0.2',
                            '-metadata',
                            'title=Title',
                            '-metadata',
                            'comment=Private comment',
                            '-metadata',
                            'lyrics=Existing lyrics',
                            str(path),
                        ],
                        check=True,
                    )
                    audio = File(path)
                    if isinstance(audio.tags, ID3):
                        audio.tags.add(
                            TXXX(encoding=3, desc='Custom', text=['Keep me'])
                        )
                        key = 'TXXX:Custom'
                    elif isinstance(audio.tags, MP4Tags):
                        key = '----:com.apple.iTunes:Custom'
                        audio.tags[key] = [MP4FreeForm(b'Keep me')]
                    else:
                        key = 'custom'
                        audio.tags[key] = ['Keep me']
                    audio.save()
                    custom = File(path).tags[key]
                    self.assertEqual(
                        tags.read(path, local_files.run)['tags']['lyrics'],
                        'Existing lyrics',
                    )
                    command = [
                        'ffmpeg',
                        '-v',
                        'error',
                        '-i',
                        str(path),
                        '-map',
                        '0:a:0',
                        '-c',
                        'copy',
                        '-f',
                        'hash',
                        '-',
                    ]
                    packets = subprocess.check_output(command)
                    tags.write(
                        path,
                        {'lyrics': 'New lyrics'},
                        local_files.run,
                        local_files.signature,
                        local_files.register,
                        local_files.unregister,
                    )
                    self.assertEqual(File(path).tags[key], custom)
                    self.assertEqual(subprocess.check_output(command), packets)
                    result = tags.read(path, local_files.run)['tags']
                    self.assertEqual(result['comment'], 'Private comment')
                    self.assertEqual(result['lyrics'], 'New lyrics')
                    self.assertEqual(result['title'], 'Title')
                    tags.write(
                        path,
                        {'lyrics': ''},
                        local_files.run,
                        local_files.signature,
                        local_files.register,
                        local_files.unregister,
                    )
                    self.assertEqual(
                        tags.read(path, local_files.run)['tags']['lyrics'], ''
                    )
                    self.assertEqual(File(path).tags[key], custom)
                    self.assertEqual(subprocess.check_output(command), packets)

    def test_cover_replacement_preserves_audio_and_existing_tags_in_supported_formats(
        self,
    ):
        from spaces.music import tags

        from mutagen import File
        from mutagen.id3 import POPM, UFID, USLT
        from mutagen.mp4 import MP4FreeForm

        # Frames outside the editable fields must survive a cover change.
        extras = {
            'mp3': lambda tags: [
                tags.add(USLT(encoding=3, lang='eng', desc='', text='Kept lyrics')),
                tags.add(UFID(owner='http://musicbrainz.org', data=b'id')),
                tags.add(POPM(email='rating@example.test', rating=200, count=3)),
            ],
            'flac': lambda tags: tags.update(
                lyrics='Kept lyrics', musicbrainz_trackid='id'
            ),
            'm4a': lambda tags: tags.update(
                {
                    '©lyr': ['Kept lyrics'],
                    'soar': ['Sort artist'],
                    'tmpo': [120],
                    '----:com.apple.iTunes:MusicBrainz Track Id': [MP4FreeForm(b'id')],
                }
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            images = []
            for color, extension in (('red', 'png'), ('blue', 'webp'), ('lime', 'jpg')):
                image = root / (color + ' cover.' + extension)
                subprocess.run(
                    [
                        'ffmpeg',
                        '-v',
                        'error',
                        '-f',
                        'lavfi',
                        '-i',
                        'color=c=' + color + ':s=64x64',
                        '-frames:v',
                        '1',
                        str(image),
                    ],
                    check=True,
                )
                images.append(image)
            for extension in ('mp3', 'flac', 'm4a'):
                with self.subTest(extension=extension):
                    song = root / ('song.' + extension)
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
                            '0.1',
                            '-metadata',
                            'title=Original',
                            str(song),
                        ],
                        check=True,
                    )
                    audio = File(song)
                    extras[extension](audio.tags)
                    audio.save()
                    kept = {key: str(value) for key, value in File(song).tags.items()}

                    def audio_hash():
                        return subprocess.check_output(
                            [
                                'ffmpeg',
                                '-v',
                                'error',
                                '-i',
                                str(song),
                                '-map',
                                '0:a:0',
                                '-f',
                                'hash',
                                '-hash',
                                'sha256',
                                '-',
                            ]
                        )

                    before = audio_hash()
                    for image in images:
                        tags.write(
                            song,
                            {},
                            local_files.run,
                            local_files.signature,
                            local_files.register,
                            local_files.unregister,
                            artwork=image.as_uri(),
                        )
                        details = tags.read(song, local_files.run)
                        self.assertEqual(len(details['coverIndexes']), 1)
                        self.assertEqual(details['tags']['title'], 'Original')
                        self.assertEqual(details['tags']['lyrics'], 'Kept lyrics')
                        self.assertEqual(audio_hash(), before)
                        current = {
                            key: str(value) for key, value in File(song).tags.items()
                        }
                        self.assertEqual({key: current.get(key) for key in kept}, kept)

    def test_file_summary_uses_real_bit_depth_and_rate(self):
        from spaces.music import tags

        with tempfile.TemporaryDirectory() as directory:
            song = Path(directory) / 'high-res.flac'
            subprocess.run(
                [
                    'ffmpeg',
                    '-v',
                    'error',
                    '-f',
                    'lavfi',
                    '-i',
                    'anullsrc=r=96000',
                    '-t',
                    '0.1',
                    '-sample_fmt',
                    's32',
                    str(song),
                ],
                check=True,
            )
            details = tags.read(song, local_files.run)
            self.assertIn('FLAC', details['fileInfo'])
            self.assertIn('24-bit', details['fileInfo'])
            self.assertIn('96 kHz', details['fileInfo'])

    def test_invalid_cover_leaves_the_original_song_untouched(self):
        from spaces.music import tags

        with tempfile.TemporaryDirectory() as directory:
            song = Path(directory) / 'song.flac'
            bad = Path(directory) / 'not-an-image.png'
            bad.write_text('Not an image')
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
                    '0.1',
                    str(song),
                ],
                check=True,
            )
            before = song.read_bytes()
            with self.assertRaises(backend.MusicError):
                tags.write(
                    song,
                    {},
                    local_files.run,
                    local_files.signature,
                    local_files.register,
                    local_files.unregister,
                    artwork=bad.as_uri(),
                )
            self.assertEqual(song.read_bytes(), before)


class StoredLyricsTests(unittest.TestCase):
    def test_properties_cache_server_lyrics_for_search_and_later_opens(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = MagicMock()
            client.account_id = 'fixture'
            client.request.return_value = dict(
                lyricsList=dict(
                    structuredLyrics=[
                        dict(synced=True, line=[dict(value='Another variant')]),
                        dict(
                            synced=False,
                            line=[
                                dict(value='Café, still here.'),
                                dict(value='Second line.'),
                            ],
                        ),
                    ]
                )
            )
            library = CloudLibrary(client, root)
            song = dict(
                id='track-7',
                source='nextcloud',
                account='fixture',
                serverPath='/song.flac',
            )
            with (
                closing(sqlite3.connect(library.index.lyrics_path)) as database,
                database,
            ):
                database.execute("""CREATE TABLE lyrics(account TEXT,id TEXT,path TEXT,
                    version TEXT,text TEXT,PRIMARY KEY(account,id))""")
                database.execute(
                    'INSERT INTO lyrics VALUES(?,?,?,?,?)',
                    (
                        'fixture',
                        'track-7',
                        'song.flac',
                        'old-version',
                        'cafe, still here.',
                    ),
                )
            with patch('spaces.music.cloud.CloudLibrary', return_value=library):
                result = backend.dispatch(dict(op='stored-lyrics', song=song))
                self.assertEqual(result['lyrics'], 'Café, still here.\nSecond line.')
                client.request.side_effect = AssertionError(
                    'Cached lyrics were fetched again'
                )
                self.assertEqual(
                    backend.dispatch(dict(op='stored-lyrics', song=song)), result
                )
            client.request.assert_called_once_with('getLyricsBySongId', id='track-7')
            with closing(library.index.open_lyrics()) as database:
                text = database.execute(
                    'SELECT text FROM lyrics WHERE id=?', (song['id'],)
                ).fetchone()[0]
            self.assertEqual(text, 'cafe, still here.\nsecond line.\nanother variant')

    def test_server_information_reads_metadata_only_and_preserves_missing_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = MagicMock()
            client.account_id = 'fixture'
            client.request.return_value = {
                'song': {
                    'id': 'one',
                    'title': 'Server title',
                    'artist': 'Artist',
                    'album': 'Album',
                    'path': '/Artist/song.flac',
                    'composer': 'Composer',
                    'track': 3,
                }
            }
            library = CloudLibrary(client, root / 'cache')
            song = dict(
                id='one',
                source='nextcloud',
                kind='song',
                account='fixture',
                serverPath='/Artist/song.flac',
            )
            with (
                patch.object(local_files, 'DATA', root / 'data'),
                patch.object(
                    local_files,
                    'cached',
                    side_effect=backend.MusicError(
                        'rclone configuration is unavailable'
                    ),
                ),
                patch.object(
                    local_files,
                    'download',
                    side_effect=AssertionError('Preview must not download audio'),
                ),
                patch('spaces.music.cloud.CloudLibrary', return_value=library),
            ):
                result = backend.song_information({'song': song})
            self.assertEqual(result['tags']['composer'], 'Composer')
            self.assertEqual(result['tags']['comment'], '')
            self.assertNotIn('comment', result['knownFields'])
            self.assertIn('composer', result['knownFields'])
            self.assertEqual(result['relativePath'], 'Artist/song.flac')
            client.request.assert_called_once_with('getSong', id='one')
            client.open.assert_not_called()

    def test_server_lyrics_use_song_identity_without_downloading_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            client = MagicMock()
            client.account_id = 'fixture'
            client.request.return_value = {
                'lyricsList': {
                    'structuredLyrics': [
                        {
                            'synced': False,
                            'line': [
                                {'value': 'Saved line one'},
                                {'value': 'Saved line two'},
                            ],
                        }
                    ]
                }
            }
            library = CloudLibrary(client, Path(directory) / 'cache')
            song = dict(
                id='track-7',
                source='nextcloud',
                account='fixture',
                artist='Artist',
                title='Title',
            )
            with (
                patch('spaces.music.cloud.CloudLibrary', return_value=library),
                patch.object(
                    local_files,
                    'download',
                    side_effect=AssertionError('Lyrics must not download audio'),
                ),
                patch.object(
                    backend.audio_lyrics,
                    'request_json',
                    side_effect=AssertionError(
                        'Saved lyrics must skip internet lookup'
                    ),
                ),
            ):
                result = backend.fetch_lyrics({'song': song})
            self.assertTrue(result['saved'])
            self.assertEqual(result['lyrics'], 'Saved line one\nSaved line two')
            client.request.assert_called_once_with('getLyricsBySongId', id='track-7')

    def test_cached_file_lyrics_take_precedence_without_cloud_or_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            song = root / 'saved.flac'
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
                    '0.1',
                    '-metadata',
                    'lyrics=Saved local lyrics',
                    str(song),
                ],
                check=True,
            )
            item = dict(
                id='local:saved.flac',
                source='music-local',
                account='fixture',
                serverPath='/saved.flac',
                localPath=str(song),
                title='Song',
                artist='Artist',
            )
            with (
                patch.object(local_files, 'ROOT', root),
                patch.object(local_files, 'account_id', return_value='fixture'),
                patch.object(
                    local_files,
                    'download',
                    side_effect=AssertionError('No download permitted'),
                ),
                patch(
                    'spaces.music.cloud.CloudLibrary',
                    side_effect=AssertionError('No cloud read needed'),
                ),
            ):
                result = backend.fetch_lyrics({'song': item})
            self.assertTrue(result['saved'])
            self.assertEqual(result['lyrics'], 'Saved local lyrics')
            self.assertIn('FLAC', result['fileInfo'])
