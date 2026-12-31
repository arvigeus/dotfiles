import email.message
import http.client
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
import sys
import support

sys.path.insert(0, str(support.DESKTOP))
from unittest.mock import patch

from spaces.movies.local import LocalLibrary, destination
from spaces.movies.torrent_backend import (
    QBitClient,
    QBitConnectionError,
    TorrentBackend,
    TorrentError,
    result_row,
    search_query,
)


class RedirectOnce(urllib.request.BaseHandler):
    """The first HTTP request gets a 302; later ones succeed, through real urllib."""

    handler_order = 100  # Ahead of the network HTTPHandler.

    def __init__(self, location):
        self.location = location
        self.requests = []

    def http_open(self, request):
        self.requests.append((request.full_url, request.get_header('Authorization')))
        headers = email.message.Message()
        code = 200
        if len(self.requests) == 1:
            code = 302
            headers['Location'] = self.location
        response = urllib.response.addinfourl(
            io.BytesIO(b'[]'), headers, request.full_url, code
        )
        response.msg = 'Found' if code == 302 else 'OK'
        return response


class FakeQBit:
    def __init__(self):
        self.save_path = ''
        self.files = []
        self.calls = []
        self.tags = ''

    def call(self, path, values=None):
        self.calls.append((path, values))
        if path == 'search/plugins':
            return [{'name': 'public', 'enabled': True}]
        if path == 'search/start':
            return {'id': 42}
        if path.startswith('search/results'):
            return {
                'results': [
                    {
                        'fileName': 'The General (1998)',
                        'fileUrl': 'magnet:?xt=urn:btih:abc',
                        'nbSeeders': 8,
                    }
                ],
                'status': 'Stopped',
                'total': 1,
            }
        if path.startswith('search/status'):
            return [{'id': 1907502276, 'status': 'Running', 'total': 145}]
        if path == 'torrents/add':
            self.save_path = values['savepath']
            self.tags = values.get('tags', '')
            return 'Ok.'
        if path == 'torrents/fetchMetadata':
            return {
                'info': {
                    'files': [
                        {'path': file['name'], 'length': 100} for file in self.files
                    ]
                }
            }
        if path == 'torrents/delete':
            if values.get('deleteFiles') == 'true':
                for file in self.files:
                    (Path(self.save_path) / file['name']).unlink(missing_ok=True)
            self.save_path = ''
            return ''
        if path == 'torrents/renameFile':
            old = Path(self.save_path) / values['oldPath']
            new = Path(self.save_path) / values['newPath']
            new.parent.mkdir(parents=True, exist_ok=True)
            old.rename(new)
            for file in self.files:
                if file['name'] == values['oldPath']:
                    file['name'] = values['newPath']
            return ''
        if path == 'torrents/setLocation':
            new_root = Path(values['location'])
            for file in self.files:
                source = Path(self.save_path) / file['name']
                target = new_root / file['name']
                target.parent.mkdir(parents=True, exist_ok=True)
                if source.is_file():
                    shutil.move(source, target)
            self.save_path = str(new_root)
            return ''
        if path == 'torrents/setAutoManagement':
            return ''
        if path == 'torrents/info':
            return (
                [
                    {
                        'save_path': self.save_path,
                        'tags': self.tags,
                        'progress': 1,
                        'hash': 'a' * 40,
                        'name': 'The General 1926 WEB-DL',
                    }
                ]
                if self.save_path
                else []
            )
        if path.startswith('torrents/files'):
            return self.files
        raise AssertionError(path)


class TorrentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(
            os.environ,
            {
                'XDG_VIDEOS_DIR': str(self.root / 'Videos'),
                'XDG_MUSIC_DIR': str(self.root / 'Music'),
                'XDG_DOCUMENTS_DIR': str(self.root / 'Documents'),
                'XDG_DATA_HOME': str(self.root / 'data'),
                'XDG_CONFIG_HOME': str(self.root / 'config'),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        # Import naming tests never depend on a user's configured catalogue providers.
        episodes = patch(
            'spaces.movies.backend.Backend.episodes',
            return_value={'items': [], 'next': ''},
        )
        episodes.start()
        self.addCleanup(episodes.stop)
        self.movie = {
            'id': 'tt0017925',
            'imdbId': 'tt0017925',
            'tmdbId': 961,
            'kind': 'movie',
            'title': 'The General',
            'year': 1926,
        }
        self.fake = FakeQBit()
        self.backend = TorrentBackend(
            self.root / 'config/torrents.json',
            self.root / 'data/quickshell/desktop/spaces/movies',
            self.fake,
        )

    def test_library_reports_terminal_jobs_only_and_preserves_the_live_format(self):
        self.assertEqual(
            LocalLibrary(self.root / 'empty').finished_downloads('movie'), []
        )
        library = self.backend.library
        with library.db() as db:
            for status in ('imported', 'review', 'queued'):
                title = (
                    self.movie if status != 'queued' else {'kind': 'tv', 'id': 'serie'}
                )
                db.execute(
                    'INSERT INTO torrent_downloads '
                    '(id,search_url,save_path,title_json,status,message,created_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (status, '', '/fixture', json.dumps(title), status, 'details', 1),
                )
        self.assertEqual(
            library.finished_downloads('movie'), self.backend.jobs({'kind': 'movie'})
        )
        self.assertIsNone(library.finished_downloads('tv'))
        self.assertIsNone(library.finished_downloads(None))
        self.assertEqual(self.fake.calls, [])

    def test_monitor_starts_on_demand_and_ignores_stale_library_results(self):
        def setup(root):
            (root / 'spaces/movies/torrent_backend.py').write_text(
                """import json, sys
for line in sys.stdin:
    r = json.loads(line)
    jobs = [dict(id='live', status='queued', active=True)] if r['op'] == 'jobs' else []
    print(json.dumps(dict(id=r['id'], result=jobs)))
"""
            )

        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "spaces/movies"
ShellRoot {
 QtObject {
  id: library
  property var reply
  function request(op, args, callback) {
   if (op !== "finished_downloads" || args.kind !== "movie") console.error("DISPLAY_FAIL op");
   reply = callback;
  }
 }
 TorrentService { id: monitor; libraryService: library; monitorKind: "movie" }
 TorrentService { id: active; libraryService: library; monitorKind: "movie" }
 Component.onCompleted: {
  monitor.refreshJobs();
  library.reply([{id:"old", status:"review", active:false}], "");
  if (monitor.serial || !monitor.jobsLoaded || monitor.jobs[0]?.id !== "old")
   console.error("DISPLAY_FAIL helper started for review");
  monitor.refreshJobs();
  monitor.request("probe", {});
  library.reply([], "");
  active.refreshJobs();
  library.reply(null, "");
 }
 Timer {
  interval: 30; running: true; repeat: true
  onTriggered: {
   if (monitor.jobsLoading || active.jobsLoading) return;
   if (monitor.jobs[0]?.id === "live" && active.jobs[0]?.id === "live")
    console.log("DISPLAY_PASS");
   else console.error("DISPLAY_FAIL stale jobs");
   Qt.quit();
  }
 }
 Timer {interval:5000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=setup,
        )

    def test_probe_only_offers_start_for_missing_local_process(self):
        with (
            patch.object(
                self.backend,
                'init',
                side_effect=QBitConnectionError('Web UI unreachable'),
            ),
            patch.object(self.backend, 'qbit_running', return_value=False),
            patch.object(
                self.backend, 'qbit_launcher', return_value=['/usr/bin/qbittorrent']
            ),
        ):
            self.assertTrue(self.backend.handle({'op': 'probe'})['canStart'])
            self.backend.config_path.parent.mkdir(parents=True)
            self.backend.config_path.write_text(
                json.dumps({'url': 'http://example.org:8080'})
            )
            self.assertFalse(self.backend.handle({'op': 'probe'})['canStart'])
            self.backend.config_path.write_text(
                json.dumps({'url': 'http://127.0.0.1:8080'})
            )
            with patch.object(self.backend, 'qbit_running', return_value=True):
                self.assertFalse(self.backend.handle({'op': 'probe'})['canStart'])
            with patch.object(self.backend, 'qbit_launcher', return_value=None):
                self.assertFalse(self.backend.handle({'op': 'probe'})['canStart'])
        with patch.object(
            self.backend, 'init', side_effect=TorrentError('Invalid credentials')
        ):
            with self.assertRaisesRegex(TorrentError, 'Invalid credentials'):
                self.backend.handle({'op': 'probe'})

    def test_search_starts_local_client_and_submits_the_original_query(self):
        offline = QBitConnectionError('Web UI unreachable')
        ready = self.backend.init({})
        with (
            patch.object(self.backend, 'init', side_effect=[offline, offline, ready]),
            patch.object(self.backend, 'qbit_running', return_value=False),
            patch.object(
                self.backend, 'qbit_launcher', return_value=['/usr/bin/qbittorrent']
            ),
            patch('spaces.movies.torrent_backend.subprocess.run') as launch,
            patch('spaces.movies.torrent_backend.time.sleep'),
        ):
            result = self.backend.handle({'op': 'search', 'query': 'The General 1926'})
            launch.assert_called_once_with(
                [
                    'uwsm',
                    'app',
                    '-t',
                    'service',
                    '-u',
                    'app-quickshell-qbittorrent.service',
                    '--',
                    '/usr/bin/qbittorrent',
                    '--no-splash',
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=5,
            )
        self.assertEqual(result, {'id': 42, 'query': 'The General 1926'})
        self.assertEqual(
            [call for call in self.fake.calls if call[0] == 'search/start'],
            [
                (
                    'search/start',
                    {
                        'pattern': 'The General 1926',
                        'plugins': 'enabled',
                        'category': 'all',
                    },
                )
            ],
        )

    def test_search_reports_remote_and_running_client_connection_errors(self):
        with (
            patch.object(
                self.backend, 'init', side_effect=QBitConnectionError('Offline')
            ),
            patch.object(self.backend, 'qbit_running', side_effect=[True]),
            patch.object(self.backend, 'qbit_launcher') as launcher,
        ):
            with self.assertRaisesRegex(QBitConnectionError, 'Offline'):
                self.backend.handle({'op': 'search', 'query': 'The General'})
            self.backend.config_path.parent.mkdir(parents=True)
            self.backend.config_path.write_text(
                json.dumps({'url': 'http://example.org:8080'})
            )
            with self.assertRaisesRegex(QBitConnectionError, 'Offline'):
                self.backend.handle({'op': 'search', 'query': 'The General'})
            launcher.assert_not_called()

    def test_search_reports_timeout_when_launched_client_stays_unreachable(self):
        with (
            patch.object(
                self.backend, 'init', side_effect=QBitConnectionError('Offline')
            ),
            patch.object(self.backend, 'qbit_running', return_value=False),
            patch.object(self.backend, 'qbit_launcher', return_value=['qbittorrent']),
            patch('spaces.movies.torrent_backend.subprocess.run'),
            patch(
                'spaces.movies.torrent_backend.time.monotonic', side_effect=[0, 1, 30]
            ),
            patch('spaces.movies.torrent_backend.time.sleep'),
        ):
            with self.assertRaisesRegex(TorrentError, 'did not become available'):
                self.backend.handle({'op': 'search', 'query': 'The General'})

    def test_flatpak_launcher_is_supported(self):
        with (
            patch(
                'spaces.movies.torrent_backend.shutil.which',
                side_effect=lambda name: (
                    '/usr/bin/flatpak' if name == 'flatpak' else None
                ),
            ),
            patch('spaces.movies.torrent_backend.subprocess.run') as installed,
        ):
            installed.return_value.returncode = 0
            self.assertEqual(
                TorrentBackend.qbit_launcher(),
                ['/usr/bin/flatpak', 'run', 'org.qbittorrent.qBittorrent'],
            )

    def test_network_failure_is_distinct_from_web_ui_rejection(self):
        client = QBitClient({'url': 'http://127.0.0.1:8080'})
        with patch.object(
            client.opener, 'open', side_effect=urllib.error.URLError('offline')
        ):
            with self.assertRaises(QBitConnectionError):
                client.call('search/plugins')
        # Something other than qBittorrent answered on the Web UI port.
        with patch.object(
            client.opener, 'open', side_effect=http.client.BadStatusLine('not http')
        ):
            with self.assertRaises(QBitConnectionError):
                client.call('search/plugins')

    def test_redirects_never_forward_the_api_key_to_another_origin(self):
        client = QBitClient({'url': 'http://127.0.0.1:8080', 'api_key': 'fixture-key'})
        server = RedirectOnce('http://attacker.invalid/api/v2/torrents/info')
        client.opener.add_handler(server)
        with self.assertRaisesRegex(TorrentError, 'redirected') as raised:
            client.call('torrents/info')
        self.assertEqual(
            server.requests,
            [('http://127.0.0.1:8080/api/v2/torrents/info', 'Bearer fixture-key')],
        )
        self.assertNotIn('fixture-key', str(raised.exception))
        for key in ('fixture\nkey', 'fixture key', 'fixture\tkey'):
            # http.client would echo an invalid header value in its error text.
            with self.subTest(key=key), self.assertRaises(TorrentError) as raised:
                QBitClient({'url': 'http://127.0.0.1:8080', 'api_key': key})
            self.assertNotIn('fixture', str(raised.exception))

    def test_shared_connection_credentials_need_a_private_file_that_may_be_linked(
        self,
    ):
        path = self.backend.config_path
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'url': 'http://127.0.0.1:8080'}))
        path.chmod(0o644)
        # A credential-free loopback connection carries nothing to protect.
        self.assertEqual(self.backend.config(), {'url': 'http://127.0.0.1:8080'})
        for secret in ({'api_key': 'fixture-key'}, {'username': 'u', 'password': 'p'}):
            path.write_text(json.dumps({'url': 'http://127.0.0.1:8080', **secret}))
            with self.subTest(secret=secret):
                with self.assertRaisesRegex(TorrentError, '0600') as raised:
                    self.backend.config()
                self.assertNotIn('fixture-key', str(raised.exception))
        # A private checkout may provide the file as a link; its target is checked.
        target = self.root / 'private/torrents.json'
        target.parent.mkdir()
        path.replace(target)
        target.chmod(0o600)
        path.symlink_to(target)
        self.assertEqual(self.backend.config()['password'], 'p')
        target.chmod(0o640)
        with self.assertRaisesRegex(TorrentError, '0600'):
            self.backend.config()
        path.unlink()
        os.mkfifo(path, 0o600)
        # Without O_NONBLOCK, opening a FIFO with no writer never returns.
        with self.assertRaisesRegex(TorrentError, 'regular file'):
            self.backend.config()

    def test_context_search_and_wrong_year(self):
        self.assertEqual(search_query(self.movie), 'The General 1926')
        self.assertTrue(
            result_row({'fileName': 'The General (1998)'}, self.movie)['yearMismatch']
        )
        self.assertFalse(
            result_row({'fileName': 'The General 1926 1080p'}, self.movie)[
                'yearMismatch'
            ]
        )
        result = self.backend.handle({'op': 'search', 'title': self.movie})
        self.assertEqual(result['id'], 42)
        self.assertEqual(self.fake.calls[-1][1]['pattern'], 'The General 1926')
        episode = {
            'id': 'tt9',
            'kind': 'tv',
            'title': 'Example',
            'year': 2020,
            'season': 1,
            'episode': 2,
        }
        self.assertEqual(search_query(episode), 'Example S01E02')
        self.assertTrue(
            result_row({'fileName': 'Example 2020 S01E03'}, episode)['episodeMismatch']
        )
        self.assertEqual(
            search_query(
                {
                    'kind': 'music',
                    'scope': 'song',
                    'title': 'Prelude',
                    'artist': 'A Writer',
                    'releaseDate': '2020-07-03',
                }
            ),
            'A Writer Prelude 2020',
        )
        self.assertEqual(
            search_query(
                {
                    'kind': 'music',
                    'scope': 'album',
                    'title': 'First Album',
                    'artist': 'A Writer',
                    'releaseDate': '2020-07-03',
                }
            ),
            'A Writer First Album 2020',
        )
        self.assertEqual(
            search_query(
                {
                    'kind': 'music',
                    'scope': 'artist',
                    'title': 'A Writer',
                    'artist': 'A Writer',
                }
            ),
            'A Writer discography',
        )
        self.assertEqual(
            search_query({'kind': 'tv', 'id': 'tt9', 'title': 'Example', 'year': 2020}),
            'Example complete',
        )
        self.assertEqual(
            search_query(
                {
                    'kind': 'tv',
                    'id': 'tt9',
                    'title': 'Example',
                    'year': 2020,
                    'season': 2,
                }
            ),
            'Example S02',
        )
        self.assertTrue(
            result_row({'fileName': 'Example S01E01'}, {'kind': 'tv', 'season': 2})[
                'seasonMismatch'
            ]
        )

    def test_results_uses_qbittorrent_job_id_not_worker_request_id(self):
        self.backend.handle(
            {
                'op': 'results',
                'id': 7,
                'job_id': 1907502276,
                'title': self.movie,
                'offset': 0,
            }
        )
        self.assertEqual(
            self.fake.calls[-1][0], 'search/results?id=1907502276&limit=100&offset=0'
        )
        self.assertEqual(
            self.backend.handle({'op': 'status', 'id': 8, 'job_id': 1907502276}),
            {'running': True, 'total': 145},
        )
        self.assertEqual(self.fake.calls[-1][0], 'search/status?id=1907502276')

    def test_completed_movie_import_moves_seeding_source_and_ids(self):
        queued = self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        source = Path(self.fake.save_path) / 'The.General.1926.mkv'
        source.write_bytes(b'video' * 250000)
        subtitle = source.with_suffix('.srt')
        language_subtitle = source.with_name(source.stem + '-bg.srt')
        added_later = source.with_name(source.stem + '.en.srt')
        for path in (subtitle, language_subtitle):
            path.write_text('subtitle')
        added_later.write_text('later subtitle')
        self.fake.files = [
            {'name': path.name, 'priority': 1}
            for path in (source, subtitle, language_subtitle)
        ]
        jobs = self.backend.handle({'op': 'jobs'})
        self.assertEqual(jobs[0]['status'], 'imported')
        target = destination(self.movie, source)
        self.assertFalse(source.exists())
        self.assertTrue(target.is_file())
        self.assertTrue(target.with_suffix('.srt').is_file())
        self.assertTrue(target.with_name(target.stem + '-bg.srt').is_file())
        self.assertEqual(
            target.with_name(target.stem + '.en.srt').read_text(), 'later subtitle'
        )
        self.assertFalse(subtitle.exists())
        self.assertFalse(added_later.exists())
        self.assertIn(
            (
                'torrents/renameFile',
                {
                    'hash': 'a' * 40,
                    'oldPath': language_subtitle.name,
                    'newPath': target.stem + '-bg.srt',
                },
            ),
            self.fake.calls,
        )
        self.assertFalse(
            any(
                path == 'torrents/renameFile' and values['oldPath'] == added_later.name
                for path, values in self.fake.calls
            )
        )
        self.assertFalse(
            any(path == 'torrents/setLocation' for path, _ in self.fake.calls)
        )
        self.assertEqual(self.backend.library.files(self.movie)[0]['path'], str(target))
        nfo = (target.parent / 'movie.nfo').read_text()
        self.assertIn('tt0017925', nfo)
        self.assertIn('961', nfo)
        self.assertIn('The General 1926 WEB-DL', nfo)
        self.assertIn('The.General.1926.mkv', nfo)
        self.assertIn('qBittorrent', nfo)
        self.assertEqual(
            self.backend.handle({'op': 'local_list', 'kind': 'movie'})[0]['id'],
            self.movie['id'],
        )
        self.assertEqual(jobs[0]['id'], queued['id'])
        self.assertEqual(self.backend.jobs({})[0]['progress'], 1)

    def test_video_queue_downloads_directly_into_title_folder(self):
        queued = self.backend.queue(
            {'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        folder = self.root / 'Videos/Movies/The General (1926)'
        self.assertEqual(Path(queued['savePath']), folder)
        self.assertEqual(Path(self.fake.save_path), folder)
        self.assertIn(self.backend.job_tag(queued['id']), self.fake.tags)
        with self.backend.db() as db:
            saved = Path(
                db.execute('SELECT save_path FROM torrent_downloads').fetchone()[0]
            )
        self.assertEqual(saved, folder)
        self.assertFalse((self.backend.data / 'torrents').exists())

    def test_duplicate_queue_is_rejected_without_a_second_add(self):
        request = {'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        self.backend.queue(request)
        with self.assertRaisesRegex(TorrentError, 'already tracked'):
            self.backend.queue(request)
        self.assertEqual(sum(path == 'torrents/add' for path, _ in self.fake.calls), 1)

    def test_untagged_torrent_in_title_folder_does_not_claim_job(self):
        queued = self.backend.queue(
            {'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        torrents = [
            {
                'hash': 'b' * 40,
                'save_path': queued['savePath'],
                'progress': 1,
                'tags': '',
            }
        ]
        with patch.object(self.fake, 'call', return_value=torrents):
            job = self.backend.jobs({})[0]
        self.assertEqual(job['status'], 'queued')
        self.assertEqual(job['progress'], 0)
        with self.backend.db() as db:
            self.assertEqual(
                db.execute('SELECT torrent_hash FROM torrent_downloads').fetchone()[0],
                '',
            )

    def test_unaccepted_download_uses_persisted_queue_time(self):
        with patch('spaces.movies.torrent_backend.time.time', return_value=1000):
            self.backend.queue({'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'})
        with (
            patch.object(self.fake, 'call', return_value=[]),
            patch('spaces.movies.torrent_backend.time.time', return_value=1121),
        ):
            job = self.backend.jobs({})[0]
        self.assertFalse(job['active'])
        self.assertIn('did not add', job['message'])

    def test_download_resumes_by_tag_after_worker_reopens(self):
        self.backend.queue({'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'})
        source = Path(self.fake.save_path) / 'The.General.1926.mkv'
        source.write_bytes(b'video' * 250000)
        self.fake.files = [{'name': source.name, 'priority': 1}]
        reopened = TorrentBackend(
            self.backend.config_path, self.backend.data, self.fake
        )
        self.assertEqual(reopened.jobs({})[0]['status'], 'imported')
        self.assertTrue(destination(self.movie, source).is_file())
        self.assertFalse(source.exists())

    def test_scan_never_imports_incomplete_torrent_as_ordinary_video(self):
        folder = self.root / 'Videos/Movies/Incomplete'
        folder.mkdir(parents=True)
        source = folder / 'The.General.1926.mkv'
        source.write_bytes(b'partial video')
        self.fake.save_path = str(folder)
        self.fake.files = [{'name': source.name, 'priority': 1}]
        torrents = [{'save_path': str(folder), 'hash': 'a' * 40, 'progress': 0.2}]
        from spaces.movies.scanner import candidates

        self.assertEqual(
            list(
                candidates(
                    'movie', self.root / 'Videos/Movies', self.fake, torrents=torrents
                )
            ),
            [],
        )
        self.assertTrue(source.exists())

    def test_scan_with_unavailable_qbittorrent_excludes_tracked_title_folder(self):
        self.backend.queue({'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'})
        source = Path(self.fake.save_path) / 'The.General.1926.mkv'
        source.write_bytes(b'partial video' * 250000)
        with patch.object(
            self.fake, 'call', side_effect=QBitConnectionError('Offline')
        ):
            result = self.backend.scan({'kind': 'movie'})
        self.assertEqual(result['imported'], [])
        self.assertEqual(result['review'], [])
        self.assertTrue(source.exists())

    def test_jobs_waits_while_qbittorrent_is_moving_completed_files(self):
        self.backend.queue({'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'})
        torrents = [
            {
                'save_path': self.fake.save_path,
                'hash': 'a' * 40,
                'tags': self.fake.tags,
                'progress': 1,
                'state': 'moving',
            }
        ]
        with patch.object(self.fake, 'call', return_value=torrents):
            jobs = self.backend.jobs({})
        self.assertEqual(jobs[0]['status'], 'moving')
        self.assertTrue(jobs[0]['active'])

    def test_delete_unlinked_job_uses_tag_and_preserves_shared_folder(self):
        show = {'kind': 'tv', 'id': 'tt9', 'title': 'Example', 'year': 2020}
        queued = self.backend.queue({'title': show, 'url': 'magnet:?xt=urn:btih:abc'})
        unrelated = Path(self.fake.save_path) / 'other-episode.mkv'
        unrelated.write_bytes(b'another download')
        self.backend.delete_job({'job_id': queued['id']})
        self.assertTrue(unrelated.exists())
        self.assertIn(
            ('torrents/delete', {'hashes': 'a' * 40, 'deleteFiles': 'true'}),
            self.fake.calls,
        )

    def test_ambiguous_movie_requires_explicit_file(self):
        queued = self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        staging = Path(self.fake.save_path)
        for name in ('The.General.1926.mkv', 'The.General.1998.mkv'):
            (staging / name).write_bytes(b'video' * 250000)
        self.fake.files = [
            {'name': name, 'priority': 1}
            for name in ('The.General.1926.mkv', 'The.General.1998.mkv')
        ]
        self.assertEqual(self.backend.handle({'op': 'jobs'})[0]['status'], 'review')
        files = self.backend.handle({'op': 'review', 'job_id': queued['id']})
        self.assertEqual(len(files), 2)
        self.backend.handle(
            {
                'op': 'import_selected',
                'job_id': queued['id'],
                'path': 'The.General.1926.mkv',
            }
        )
        self.assertEqual(self.backend.handle({'op': 'jobs'})[0]['status'], 'imported')

    def test_movie_content_year_mismatch_requires_review(self):
        self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        source = Path(self.fake.save_path) / 'The.General.1998.mkv'
        source.write_bytes(b'video' * 250000)
        self.fake.files = [{'name': source.name, 'priority': 1}]
        jobs = self.backend.handle({'op': 'jobs'})
        self.assertEqual(jobs[0]['status'], 'review')
        self.assertIn('different year', jobs[0]['message'])
        self.assertFalse(destination(self.movie, source).exists())

    def test_scan_moves_unmanaged_movie_with_nfo_and_deletes_related_files(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        source = incoming / 'The.General.1926.mkv'
        source.write_bytes(b'video')
        subtitle = incoming / 'English.srt'
        subtitle.write_text('subtitle')
        (incoming / 'movie.nfo').write_text(
            '<movie><title>The General</title><year>1926</year>'
            '<uniqueid type="imdb">tt0017925</uniqueid></movie>'
        )
        (incoming / 'unrelated.txt').write_text('extra')
        result = self.backend.handle(
            {'op': 'scan', 'kind': 'movie', 'path': str(incoming)}
        )
        self.assertEqual(len(result['imported']), 1)
        self.assertFalse(source.exists())
        target = Path(result['imported'][0]['path'])
        self.assertTrue(target.is_file())
        self.assertFalse(subtitle.exists())
        self.assertEqual(target.with_suffix('.srt').read_text(), 'subtitle')
        self.assertTrue((target.parent / 'movie.nfo').exists())
        self.backend.handle({'op': 'delete_local', 'path': str(target)})
        self.assertFalse(target.exists())
        self.assertFalse((target.parent / 'movie.nfo').exists())
        self.assertFalse(target.parent.exists())

    def test_scan_leaves_bonus_and_hidden_videos_out_of_the_movie(self):
        folder = self.root / 'Incoming/The General (1926)'
        (folder / 'Extras').mkdir(parents=True)
        (folder / 'movie.nfo').write_text(
            '<movie><title>The General</title><year>1926</year>'
            '<uniqueid type="imdb">tt0017925</uniqueid></movie>'
        )
        feature = folder / 'The.General.1926.mkv'
        bonus = [
            folder / 'Extras/Making.Of.mkv',
            folder / 'The.General.1926-trailer.mkv',
            folder / 'The.General.1926.sample.mkv',
        ]
        hidden = [
            self.root / 'Incoming/.cache/The.General.1926.mkv',
            self.root / 'Incoming/.The.General.1926.mkv',
        ]
        for path in [feature, *bonus, *hidden]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(path.name.encode())
        result = self.backend.handle(
            {'op': 'scan', 'kind': 'movie', 'path': str(self.root / 'Incoming')}
        )
        self.assertEqual(len(result['imported']), 1)
        self.assertEqual(result['imported'][0]['source'], str(feature))
        self.assertEqual(
            Path(result['imported'][0]['path']).read_bytes(), feature.name.encode()
        )
        self.assertEqual(result['review'], [])
        self.assertTrue(all(path.exists() for path in bonus + hidden))

    @patch('spaces.movies.backend.Backend.browse', return_value={'items': []})
    def test_folder_nfo_names_no_movie_when_several_features_share_it(self, browse):
        folder = self.root / 'Incoming'
        folder.mkdir()
        (folder / 'movie.nfo').write_text(
            '<movie><title>The General</title><year>1926</year>'
            '<uniqueid type="imdb">tt0017925</uniqueid></movie>'
        )
        for name in ('The.General.1926.mkv', 'Battleship.Potemkin.1925.mkv'):
            (folder / name).write_bytes(name.encode())
        result = self.backend.handle(
            {'op': 'scan', 'kind': 'movie', 'path': str(folder)}
        )
        self.assertEqual(result['imported'], [])
        self.assertEqual(len(result['review']), 2)
        self.assertTrue((folder / 'Battleship.Potemkin.1925.mkv').exists())

    def test_finished_jobs_leave_no_import_lock_behind(self):
        queued = self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        source = Path(self.fake.save_path) / 'The.General.1926.mkv'
        source.write_bytes(b'video' * 250000)
        self.fake.files = [{'name': source.name, 'priority': 1}]
        self.assertEqual(self.backend.handle({'op': 'jobs'})[0]['status'], 'imported')
        self.assertFalse(self.backend.lock_path(queued['id']).exists())
        self.backend.handle({'op': 'jobs'})
        self.assertFalse(self.backend.lock_path(queued['id']).exists())

    def test_manual_review_waits_while_qbittorrent_moves_files(self):
        queued = self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        for name in ('The.General.1926.mkv', 'The.General.1998.mkv'):
            (Path(self.fake.save_path) / name).write_bytes(b'video' * 250000)
        self.fake.files = [
            {'name': name, 'priority': 1}
            for name in ('The.General.1926.mkv', 'The.General.1998.mkv')
        ]
        self.assertEqual(self.backend.handle({'op': 'jobs'})[0]['status'], 'review')
        info = self.fake.call
        self.fake.call = lambda path, values=None: (
            [torrent | {'state': 'moving'} for torrent in info(path, values)]
            if path == 'torrents/info'
            else info(path, values)
        )
        with self.assertRaisesRegex(TorrentError, 'not complete'):
            self.backend.handle({'op': 'review', 'job_id': queued['id']})
        self.fake.call = info
        self.assertEqual(
            len(self.backend.handle({'op': 'review', 'job_id': queued['id']})), 2
        )

    @unittest.skipUnless(
        __import__('importlib').util.find_spec('guessit'), 'python-guessit is required'
    )
    def test_scan_does_not_guess_unmatched_subtitle_in_multi_video_folder(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        for name in ('First.2024.mkv', 'Second.2025.mkv'):
            (incoming / name).write_bytes(b'video')
        subtitle = incoming / 'English.srt'
        subtitle.write_text('subtitle')
        titles = {
            '2024': self.movie
            | {'id': 'tt-first', 'imdbId': 'tt-first', 'title': 'First', 'year': 2024},
            '2025': self.movie
            | {
                'id': 'tt-second',
                'imdbId': 'tt-second',
                'title': 'Second',
                'year': 2025,
            },
        }
        with patch(
            'spaces.movies.torrent_backend.catalogue_match',
            side_effect=lambda _catalogue, _kind, parsed: titles[str(parsed['year'])],
        ):
            result = self.backend.handle(
                {'op': 'scan', 'kind': 'movie', 'path': str(incoming)}
            )
        self.assertEqual(len(result['imported']), 2)
        self.assertTrue(subtitle.exists())
        self.assertFalse(
            any(
                Path(row['path']).with_suffix('.srt').exists()
                for row in result['imported']
            )
        )

    def test_movie_scan_ignores_completed_tv_torrent(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        self.fake.save_path = str(incoming)
        name = '01E01.The.Crocodiles.Dilemma.mkv'
        (incoming / name).write_bytes(b'video')
        self.fake.files = [{'name': name, 'priority': 1}]
        result = self.backend.handle({'op': 'scan', 'kind': 'movie'})
        self.assertEqual(result['review'], [])

    def test_scan_keeps_uncertain_movie_for_explicit_catalogue_match(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        source = incoming / 'The.General.1926.mkv'
        source.write_bytes(b'video')
        with patch('spaces.movies.torrent_backend.catalogue_match', return_value=None):
            result = self.backend.handle(
                {'op': 'scan', 'kind': 'movie', 'path': str(incoming)}
            )
        self.assertEqual(len(result['review']), 1)
        self.assertTrue(source.exists())
        token = result['review'][0]['token']
        imported = self.backend.handle(
            {'op': 'scan_import', 'token': token, 'title': self.movie}
        )
        self.assertTrue(Path(imported['path']).exists())
        self.assertFalse(source.exists())

    def library_config(self, **settings):
        path = self.root / 'config/quickshell/desktop/integrations/media-library.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings))
        return path

    def test_extra_library_roots_scan_once_and_keep_collections_in_place(self):
        folder = self.root / 'Ghibli'
        folder.mkdir()
        self.library_config(
            movies=[str(folder), str(folder), str(folder.parent / 'Ghibli')]
        )
        files = [folder / f'Film {n}.mkv' for n in (1, 2)]
        for n, source in enumerate(files, 1):
            source.write_bytes(b'video')
            source.with_suffix('.nfo').write_text(
                f'<movie><title>Film {n}</title><uniqueid type="imdb">tt{n}</uniqueid></movie>'
            )
        files[0].with_suffix('.en.srt').write_text('subtitles')
        result = self.backend.scan({'kind': 'movie'})
        self.assertEqual(len(result['imported']), 2)
        self.assertEqual(result['review'], [])
        self.assertEqual(
            {row['path'] for row in result['imported']}, set(map(str, files))
        )
        self.assertFalse((self.root / 'Videos/Movies').exists())
        self.assertEqual(self.backend.scan({'kind': 'movie'})['imported'], [])
        self.backend.delete_local({'path': str(files[0])})
        self.assertFalse(files[0].exists())
        self.assertFalse(files[0].with_suffix('.en.srt').exists())
        self.assertTrue(files[1].exists())
        self.assertTrue(files[1].with_suffix('.nfo').exists())

    def test_extra_library_manual_match_and_torrent_stay_in_collection(self):
        folder = self.root / 'Ghibli'
        folder.mkdir()
        self.library_config(movies=[str(folder)])
        source = folder / 'Unknown.mkv'
        source.write_bytes(b'video')
        with patch('spaces.movies.torrent_backend.catalogue_match', return_value=None):
            review = self.backend.scan({'kind': 'movie'})['review']
        self.assertEqual(len(review), 1)
        result = self.backend.scan_import(
            {'token': review[0]['token'], 'title': self.movie}
        )
        self.assertEqual(result['path'], str(source))
        self.assertTrue(source.with_suffix('.nfo').exists())

        torrent_source = folder / 'The.General.1926.mkv'
        torrent_source.write_bytes(b'torrent')
        self.fake.save_path = str(folder)
        self.fake.files = [{'name': torrent_source.name, 'priority': 1}]
        result = self.backend.import_torrent_files(
            self.fake.call('torrents/info')[0],
            [(torrent_source, self.movie, None, None, False)],
        )
        self.assertEqual(result, [str(torrent_source)])
        self.assertFalse(any(op == 'torrents/setLocation' for op, _ in self.fake.calls))

    def test_invalid_extra_directory_config_fails_before_importing(self):
        config = self.library_config(movies='not a list')
        with self.assertRaisesRegex(ValueError, 'list of directory paths'):
            self.backend.scan({'kind': 'movie'})
        config.write_text('{broken')
        with self.assertRaisesRegex(ValueError, 'Cannot read'):
            self.backend.scan({'kind': 'movie'})

    def test_refresh_normalizes_registered_episode_and_preserves_sidecars(self):
        show = dict(
            id='tt101',
            kind='tv',
            title='NieR Automata Ver1.1a',
            year='2023',
            episodeTitle='or not to [B]e',
        )
        folder = self.root / 'Videos/Series/NieR Automata Ver1.1a (2023)/Season 01'
        folder.mkdir(parents=True)
        source = folder / 'NieR Automata Ver1.1a (2023) - S01E01 - or not to [B]e.mkv'
        source.write_bytes(b'episode')
        source.with_suffix('.en.srt').write_text('subtitles')
        source.with_suffix('.release.nfo').write_text(
            '<episodedetails><seriesrelease><originalfilename>original.mkv</originalfilename></seriesrelease></episodedetails>'
        )
        with self.backend.library.db() as db:
            db.execute(
                'INSERT INTO local_files VALUES (?,?,?,?,?,?)',
                ('tv', 'tt101', 1, 1, str(source), json.dumps(show)),
            )
            db.execute(
                'INSERT INTO local_sources VALUES (?,?,?)',
                (str(source), '', 'original.mkv'),
            )
        result = self.backend.scan({'kind': 'tv'})
        target = folder / 'S01E01 - or not to [B]e.mkv'
        self.assertEqual([row['path'] for row in result['imported']], [str(target)])
        self.assertFalse(source.exists())
        self.assertEqual(target.read_bytes(), b'episode')
        self.assertEqual(target.with_suffix('.en.srt').read_text(), 'subtitles')
        self.assertIn('original.mkv', target.with_suffix('.release.nfo').read_text())
        self.assertFalse(source.with_suffix('.release.nfo').exists())
        from spaces.movies.scanner import guess

        parsed = guess(target, 'tv')
        self.assertEqual(parsed['title'], show['title'])
        self.assertEqual(parsed['episodeTitle'], show['episodeTitle'])
        self.assertEqual(
            [row['path'] for row in self.backend.library.files(show)], [str(target)]
        )
        self.assertEqual(self.backend.scan({'kind': 'tv'})['imported'], [])

    @unittest.skipUnless(
        __import__('importlib').util.find_spec('guessit'), 'python-guessit is required'
    )
    def test_ronja_numbers_and_combined_episodes_import_with_explicit_match(self):
        from spaces.movies.scanner import guess

        folder = self.root / 'Videos/Series/Sanzoku no Musume Ronja'
        folder.mkdir(parents=True)
        source = (
            folder
            / '[Cleo]Sanzoku_no_Musume_Ronja_-_01_02_(Dual Audio_10bit_1080p_x265).mkv'
        )
        source.write_bytes(b'combined episodes')
        third = (
            folder
            / '[Cleo]Sanzoku_no_Musume_Ronja_-_03_(Dual Audio_10bit_1080p_x265).mkv'
        )
        third.write_bytes(b'episode three')
        self.assertEqual(
            (guess(third, 'tv')['season'], guess(third, 'tv')['episode']), (1, 3)
        )
        with patch('spaces.movies.torrent_backend.catalogue_match', return_value=None):
            review = self.backend.scan({'kind': 'tv'})['review']
        item = next(row for row in review if row['path'] == str(source))
        self.assertEqual(item['guess']['episodeEnd'], 2)
        show = dict(
            id='tt101', kind='tv', title="Ronja, the Robber's Daughter", year='2014'
        )
        result = self.backend.scan_import(
            {
                'token': item['token'],
                'title': show,
                'season': 1,
                'episode': 1,
                'episodeEnd': 2,
            }
        )
        target = Path(result['path'])
        self.assertTrue(target.name.startswith('S01E01E02 - '))
        self.assertEqual(target.read_bytes(), b'combined episodes')
        self.assertEqual(
            [row['episode'] for row in self.backend.library.files(show)], [1, 2]
        )
        self.assertTrue(third.exists())

    def test_scan_existing_qbit_file_moves_seeding_source(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        self.fake.save_path = str(incoming)
        source = incoming / 'The.General.1926.mkv'
        source.write_bytes(b'video')
        subtitle = incoming / 'English.srt'
        subtitle.write_text('subtitle')
        self.fake.files = [
            {'name': source.name, 'priority': 1},
            {'name': subtitle.name, 'priority': 1},
        ]
        (incoming / 'movie.nfo').write_text(
            '<movie><title>The General</title><year>1926</year>'
            '<uniqueid type="imdb">tt0017925</uniqueid></movie>'
        )
        result = self.backend.handle(
            {'op': 'scan', 'kind': 'movie', 'path': str(incoming)}
        )
        self.assertEqual(len(result['imported']), 1)
        self.assertFalse(source.exists())
        self.assertFalse(subtitle.exists())
        self.assertTrue(
            Path(result['imported'][0]['path']).with_suffix('.srt').exists()
        )
        self.assertTrue(self.backend.library.files(self.movie)[0]['torrent'])

    def test_scan_does_not_overwrite_existing_library_file(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        self.fake.save_path = str(incoming)
        source = incoming / 'The.General.1926.mkv'
        source.write_bytes(b'video')
        self.fake.files = [{'name': source.name, 'priority': 1}]
        target = Path(self.backend.library.add(self.movie, source))
        with patch(
            'spaces.movies.torrent_backend.catalogue_match', return_value=self.movie
        ):
            result = self.backend.handle({'op': 'scan', 'kind': 'movie'})
        self.assertEqual(len(result['imported']), 0)
        self.assertEqual(len(result['review']), 1)
        self.assertIn('already exists', result['review'][0]['reason'])
        self.assertTrue(source.exists())
        self.assertTrue(target.is_file())

    def test_torrent_import_does_not_overwrite_library_subtitle(self):
        incoming = self.root / 'Incoming'
        incoming.mkdir()
        self.fake.save_path = str(incoming)
        source = incoming / 'The.General.1926.mkv'
        subtitle = source.with_suffix('.srt')
        source.write_bytes(b'video')
        subtitle.write_bytes(b'incoming subtitle')
        self.fake.files = [
            {'name': path.name, 'priority': 1} for path in (source, subtitle)
        ]
        target = destination(self.movie, source)
        target.parent.mkdir(parents=True)
        target.with_suffix('.srt').write_bytes(b'existing subtitle')
        with patch(
            'spaces.movies.torrent_backend.catalogue_match', return_value=self.movie
        ):
            result = self.backend.handle(
                {'op': 'scan', 'kind': 'movie', 'path': str(incoming)}
            )
        self.assertEqual(result['imported'], [])
        self.assertIn('subtitle already exists', result['review'][0]['reason'])
        self.assertTrue(source.exists())
        self.assertTrue(subtitle.exists())
        self.assertEqual(target.with_suffix('.srt').read_bytes(), b'existing subtitle')

    def test_deleting_torrent_import_removes_torrent_and_library_link(self):
        self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        source = Path(self.fake.save_path) / 'The.General.1926.mkv'
        source.write_bytes(b'video' * 250000)
        self.fake.files = [{'name': source.name, 'priority': 1}]
        self.backend.handle({'op': 'jobs'})
        target = destination(self.movie, source)
        self.assertTrue(self.backend.library.files(self.movie)[0]['torrent'])
        result = self.backend.handle({'op': 'delete_local', 'path': str(target)})
        self.assertTrue(result['torrent'])
        self.assertFalse(target.exists())
        self.assertEqual(self.backend.library.files(self.movie), [])
        self.assertIn(
            ('torrents/delete', {'hashes': 'a' * 40, 'deleteFiles': 'true'}),
            self.fake.calls,
        )

    def test_delete_job_removes_tracked_download_without_local_file(self):
        queued = self.backend.handle(
            {'op': 'queue', 'title': self.movie, 'url': 'magnet:?xt=urn:btih:abc'}
        )
        staging = Path(self.fake.save_path)
        download = staging / 'The.General.1926.mkv'
        download.write_bytes(b'video')
        self.fake.files = [{'name': download.name, 'priority': 1}]
        with self.backend.db() as db:
            db.execute(
                "UPDATE torrent_downloads SET status='imported' WHERE id=?",
                (queued['id'],),
            )
        result = self.backend.handle({'op': 'delete_job', 'job_id': queued['id']})
        self.assertTrue(result['torrent'])
        self.assertFalse(staging.exists())
        with self.backend.db() as db:
            self.assertIsNone(
                db.execute(
                    'SELECT id FROM torrent_downloads WHERE id=?', (queued['id'],)
                ).fetchone()
            )

    def test_local_default_needs_no_config_file(self):
        self.assertEqual(self.backend.config(), {'url': 'http://127.0.0.1:8080'})


if __name__ == '__main__':
    unittest.main()
