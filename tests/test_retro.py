import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.games import retro
from spaces.games.backend import GamesBackend


class RetroTests(unittest.TestCase):
    def test_cached_duplicate_scan_and_play(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / 'games.json'
            cfg.write_text(
                json.dumps(dict(rom_root=tmp, emulators=dict(nes='/bin/true')))
            )
            cfg.chmod(0o600)
            db = GamesBackend(cfg, root / 'data')
            for name in ('first.nes', 'copy.nes'):
                (root / name).write_bytes(b'NES\x1a' + bytes(12) + b'fixture')
            (root / 'ambiguous.bin').write_bytes(b'other')
            files, skipped = retro.scan(root, {})
            self.assertEqual(skipped, 1)
            with patch.object(retro, 'fingerprint', side_effect=AssertionError):
                self.assertEqual(retro.scan(root, files)[0], files)
            db._cache_put(retro.LIBRARY, files)
            sha = next(iter(files.values()))['sha']
            db._cache_put(
                'retro:dat:nes',
                retro.parse_dat(f'game (\n name "Test"\n rom ( sha1 {sha} )\n)'),
            )
            with patch.object(db, 'libraries', return_value={}):
                db.handle(
                    dict(op='web_save', title='Web', url='https://example.org/game')
                )
                items = db.library_games({})['items']
                self.assertEqual([g['title'] for g in items], ['Test', 'Web'])
                self.assertEqual(items[0]['installedBy'], ['retro'])
                self.assertEqual(
                    db.library_games(dict(source='web'))['items'], items[1:]
                )
            listing = db.handle(dict(op='retro'))
            self.assertEqual([g['title'] for g in listing['items']], ['Test'])
            gid = listing['items'][0]['id']
            db.set_favorite(dict(gameId=gid, favorite=True))
            self.assertTrue(db.handle(dict(op='retro'))['items'][0]['favorite'])
            with patch.object(db, '_spawn_detached') as launch:
                db.handle(dict(op='retro_play', gameId=gid))
                self.assertIn(launch.call_args.args[0][-1], files)

    def test_web_bookmark_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = GamesBackend(Path(tmp) / 'games.json', Path(tmp) / 'data')
            row = db.handle(
                dict(op='web_save', title='Web', url='https://example.org/game')
            )
            self.assertEqual(
                db.handle(dict(op='web_games', query='we'))['items'][0]['id'], row['id']
            )
            db.handle(dict(op='web_remove', gameId=row['id']))
            self.assertFalse(db.handle(dict(op='web_games'))['items'])

    def test_hash_enrichment_and_romm(self):
        import io
        from unittest.mock import Mock

        sha = 'a' * 40
        with tempfile.TemporaryDirectory() as tmp:
            request = Mock(
                return_value=dict(
                    metadata=[
                        dict(
                            source='IGDB',
                            objectType='Game',
                            status='Mapped',
                            link='https://www.igdb.com/games/example',
                        )
                    ]
                )
            )
            db = GamesBackend(
                Path(tmp) / 'games.json', Path(tmp) / 'data', request=request
            )
            row = retro.game('nes', sha, dict(name='Fixture (USA)'), '')
            db._save_game(sha, row)
            db.handle(dict(op='retro_details', gameId=row['id']))
            request.assert_not_called()
            for _ in range(2):
                result = db.handle(dict(op='retro_metadata', gameId=row['id']))
                self.assertEqual(result['metadata']['igdbSlug'], 'example')
            request.assert_called_once_with(
                'https://hasheous.org/api/v1/Lookup/ByHash/sha1/' + sha
            )
            with patch.object(retro.urllib.request, 'build_opener') as opener:
                opener.return_value.open.return_value = io.BytesIO(b'{"id":123}')
                result = retro.romm(
                    dict(
                        settings=dict(url='https://example.org'),
                        env=dict(TOKEN='fixture'),
                    ),
                    sha,
                )
                self.assertEqual(result['url'], 'https://example.org/rom/123/ejs')
