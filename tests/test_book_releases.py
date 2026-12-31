"""Serial catalogue, provider matching, release merge and cache behavior."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.books import releases
from spaces.books.backend import BooksBackend


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.backend = BooksBackend(
            root / 'config/books.json', root / 'data', root / 'cache'
        )
        self.addCleanup(self.backend.close)
        self.book = dict(source='comics', id='comics:fixture', title='Fixture')
        self.manga = dict(
            source='anilist', id='manga:3', title='Series', romaji='Alternate'
        )

    def test_shelves_fields_paging_favorites_and_offline(self):
        data = dict(
            response=dict(
                numFound=83,
                docs=[
                    dict(identifier='fixture', title='Fixture', creator=['A', 'B']),
                    dict(identifier='../bad', title='Invalid'),
                ],
            )
        )
        for shelf in releases.SHELVES:
            request = dict(
                op='browse',
                query='A',
                filters=dict(
                    shelf=shelf, searchBy='author', minYear='2020', sort='newest'
                ),
                offset=40,
            )
            with patch.object(releases, 'request', return_value=data) as fetch:
                result = self.backend.handle(request)
                params = fetch.call_args.args[1]
                self.assertIn('collection:' + releases.SHELVES[shelf], params['q'])
                self.assertIn('creator:"A"', params['q'])
                self.assertIn('year:[2020 TO *]', params['q'])
                self.assertEqual(params['page'], 2)
                self.assertEqual(result['next'], '80')
                self.assertEqual(len(result['items']), 1)
                book = result['items'][0]
                self.assertEqual(book['id'], shelf + ':fixture')
                self.backend.handle(dict(op='save', book=book, favorite=True))
            with patch.object(
                releases, 'request', side_effect=releases.ReleaseError('Offline')
            ):
                self.assertTrue(
                    self.backend.handle(request | dict(refresh=True))['items'][0][
                        'favorite'
                    ]
                )
        self.backend.handle(dict(op='save', book=self.manga, favorite=True))
        self.assertEqual(
            [b['id'] for b in self.backend.browse(dict(favorites=True))['items']],
            ['comics:fixture', 'periodicals:fixture', 'manga:3'],
        )
        self.backend.handle(dict(op='save', book=self.manga, favorite=False))
        self.assertEqual(len(self.backend.browse(dict(favorites=True))['items']), 2)

    def test_collection_discovery_gaps_and_cached_fallback(self):
        metadata = dict(
            files=[
                dict(name='Fixture Vol. 1.pdf'),
                dict(name='Fixture Vol. 1_jp2.zip'),
                dict(name='Fixture Vol. 3_jp2.zip'),
                dict(name='Fixture Vol. 2.pdf', private='true'),
            ]
        )
        docs = [
            dict(identifier='extra', title='Fixture Volume 4'),
            dict(identifier='bad', title='Fixture Other Vol. 2'),
            dict(identifier='duplicate', title='Fixture Volume 3'),
        ]
        req = dict(op='releases', book=self.book)
        with patch.object(
            releases,
            'request',
            side_effect=[metadata, dict(response=dict(docs=docs, numFound=3))],
        ) as fetch:
            rows = self.backend.handle(req)['items']
            self.assertEqual(
                [r['label'] for r in rows],
                ['Volume 1', 'Volume 2', 'Volume 3', 'Volume 4'],
            )
            self.assertTrue(rows[0]['url'].endswith('/fixture/Fixture%20Vol.%201'))
            self.assertEqual(rows[1]['url'], '')
            self.assertTrue(
                rows[2]['url'].startswith('https://archive.org/details/fixture/')
            )
            self.assertEqual(self.backend.handle(req)['items'], rows)
            self.assertEqual(fetch.call_count, 2)
        with patch.object(
            releases, 'request', side_effect=releases.ReleaseError('Offline')
        ):
            saved = self.backend.handle(req | dict(refresh=True))
            self.assertEqual(saved['items'], rows)
            self.assertIn('Offline', saved['warning'])

    def test_mangadex_exact_identity_language_restarts_and_deduplication(self):
        def uid(n):
            return f'00000000-0000-0000-0000-{n:012d}'

        def chapter(n, volume, **kw):
            return dict(
                id=uid(n),
                attributes=dict(
                    volume=volume, chapter='1', pages=12, translatedLanguage='en'
                )
                | kw,
            )

        pages = [
            dict(data=[dict(id=uid(8), attributes=dict(links=dict(al='33')))]),
            dict(data=[dict(id=uid(9), attributes=dict(links=dict(al='3')))]),
            dict(
                data=[
                    chapter(1, '1', externalUrl='https://example.com'),
                    chapter(2, '1'),
                    chapter(3, '2'),
                    chapter(4, '3', translatedLanguage='it'),
                ],
                total=501,
            ),
            dict(data=[chapter(5, '2', chapter='5')], total=501),
        ]
        with patch.object(releases, 'request', side_effect=pages) as fetch:
            rows = releases.manga(self.manga)
            self.assertIn(uid(9), fetch.call_args.args[0])
            self.assertEqual(fetch.call_args.args[1]['offset'], 500)
        rows = releases.merge(rows + [releases.scan('duplicate', 'Series Ch. 1')])
        self.assertEqual([r['number'] for r in rows], ['1', '1', '5'])
        self.assertTrue(rows[0]['url'].endswith(uid(2)))

    def test_dated_issues_do_not_imply_frequency(self):
        rows = releases.merge(
            [
                releases.scan('b', 'Journal 2024-05'),
                releases.scan('a', 'Journal 202401 (US)'),
            ]
        )
        self.assertEqual([r['label'] for r in rows], ['2024-01', '2024-05'])
        self.assertIsNone(releases.part('Journal 01-93'))
