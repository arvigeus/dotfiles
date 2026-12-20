import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import support

sys.path.insert(0, str(support.DESKTOP))
from integrations.command import export_stream
from integrations.providers import ProviderError


class LinkTests(unittest.TestCase):
    def test_export_one_stream(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch('subprocess.run') as command,
        ):
            command.return_value.returncode = 0
            command.return_value.stdout = folder
            url = 'https://example.org/test'
            path = Path(
                export_stream('A\nB', url, 'Browser', 'https://example.org')['path']
            )
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(
                path.read_text().splitlines(),
                [
                    '#EXTM3U',
                    '#EXTINF:-1,A B',
                    '#EXTVLCOPT:http-user-agent=Browser',
                    '#EXTVLCOPT:http-referrer=https://example.org',
                    url,
                ],
            )
            with self.assertRaises(ProviderError):
                export_stream('Test', url + '\n#EXTVLCOPT:foo')

    def test_import_only_links_once(self):
        tool = runpy.run_path(str(support.REPO / 'scripts/space-links.py'))
        rows = [dict(id='tmdb', env=dict(API_KEY='private'))]
        link = dict(
            space='Series',
            name='Test',
            mode='External link',
            url='https://example.org/{imdbId}/{episode}',
        )
        tool['merge']('video', rows, [link, link])
        self.assertEqual(list(tool['exported']('video', rows)), [link])
