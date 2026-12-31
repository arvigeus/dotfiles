"""Interchange must work without the user's library or network."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/space-library.py'


def fixture():
    url = 'https://example.org/live'
    return dict(
        format='lurkle.backup',
        version=2,
        favorites=[
            dict(
                kind='title',
                space='movies',
                name='Film',
                ref=dict(source='imdb', id='tt123'),
            ),
            dict(
                kind='title',
                space='series',
                name='Show',
                ref=dict(source='anime', id=12),
            ),
            *[
                dict(kind='book', space='books', name='Book', id=key, author='Author')
                for key in [
                    'OL123W',
                    'manga-77',
                    'comics-abc',
                    'audiobooks-abc',
                    'periodicals-abc',
                ]
            ],
            dict(kind='mix', space='radio', name='Storm', levels=[50, 0, 0, 0, 0, 0]),
            *[
                dict(
                    kind='broadcast',
                    space=s,
                    name='Station',
                    id='channel',
                    streams=[dict(url=url, label='Live')],
                )
                for s in ['radio', 'television']
            ],
            dict(kind='concert', space='music', name='Live', id='archive-live1970'),
            dict(kind='podcast', space='music', name='Show', id='14'),
            dict(kind='episode', space='music', name='Episode', id='21', url=url),
        ],
        links=[
            dict(key='movies/tt123', space='movies', name='Site', title='Film', url=url)
        ],
        games=[dict(system='Web', title='Game', url=url, favorite=True)],
    )


class LibraryTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(
                os.environ,
                HOME=tmp,
                XDG_DATA_HOME=tmp + '/data',
                XDG_CONFIG_HOME=tmp + '/config',
                XDG_CACHE_HOME=tmp + '/cache',
            )

            def run(*args):
                return subprocess.check_output(
                    [sys.executable, '-B', SCRIPT, *args], cwd=root, env=env, text=True
                )

            sample = fixture()
            sample['favorites'].extend(
                [
                    dict(kind='mix', space='radio', name='Café', levels=[0] * 10 + [5]),
                    dict(
                        kind='mix',
                        space='radio',
                        name='Field',
                        levels=[0] * 11,
                        online=[
                            dict(
                                source='commons',
                                id=12,
                                name='Forest',
                                artist='Artist',
                                license='CC BY 4.0',
                                duration=40,
                                url='https://upload.wikimedia.org/wikipedia/commons/a/ab/Forest.ogg',
                                level=35,
                            )
                        ],
                    ),
                    dict(
                        kind='episode',
                        space='music',
                        id='22',
                        name='Bad',
                        url='file:///private',
                    ),
                ]
            )
            (root / 'a').write_text(json.dumps(sample))
            self.assertIn('unsupported', run('import', 'a'))
            run('export', 'empty')
            self.assertFalse(json.loads((root / 'empty').read_text())['favorites'])
            run('import', 'a', '--apply', '--only', 'books')
            run('export', 'books')
            self.assertEqual(
                len(json.loads((root / 'books').read_text())['favorites']), 5
            )
            run('import', 'a', '--apply')
            run('export', 'b')
            exported = json.loads((root / 'b').read_text())
            self.assertEqual(len(exported['favorites']), 15)
            self.assertEqual(exported['links'][0]['key'], 'movies/tt123')
            self.assertTrue(exported['games'][0]['favorite'])
            self.assertEqual((root / 'b').stat().st_mode & 0o777, 0o600)
            result = run('import', 'b', '--apply')
            self.assertNotIn('added', result)
            self.assertNotIn('unsupported', result)
            concert = dict(
                kind='concert', space='music', id='archive-other', name='Another show'
            )
            (root / 'list').write_text(
                json.dumps(
                    dict(format='lurkle.providers', version=1, concerts=[concert])
                )
            )
            self.assertIn("'new': 1", run('import', 'list'))
