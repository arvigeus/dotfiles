import importlib.util
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import sys
import support

sys.path.insert(0, str(support.DESKTOP))
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    'books_backend', support.DESKTOP / 'spaces/books/backend.py'
)
books = importlib.util.module_from_spec(spec)
spec.loader.exec_module(books)


class BooksBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.backend = books.BooksBackend(
            root / 'config/books.json', root / 'data', root / 'cache'
        )
        self.fixtures = ROOT / 'tests/fixtures/books'
        self.book = {
            'id': 'OL100W',
            'title': 'The Example Book',
            'authors': [{'id': 'OL1A', 'name': 'Ada Lovelace'}],
            'firstPublishYear': 1843,
            'coverId': '1200',
            'coverSmall': 'https://covers.openlibrary.org/b/id/1200-M.jpg',
            'coverLarge': 'https://covers.openlibrary.org/b/id/1200-L.jpg',
            'editionCount': 8,
            'subjects': ['Computing'],
            'subjectCount': 1,
            'languages': ['eng'],
            'ratingAverage': 4.3,
            'ratingCount': 12,
            'ebookAccess': 'public',
            'hasFulltext': True,
            'openLibraryUrl': 'https://openlibrary.org/works/OL100W',
        }

    def test_author_results_keep_distinct_ids_and_filter_their_works(self):
        docs = [dict(key=k, name='Alex') for k in ('OL1A', 'OL2A', 'OL3W')]
        with patch.object(
            self.backend,
            'request',
            side_effect=[dict(docs=docs, numFound=3), dict(docs=[])],
        ) as api:
            rows = self.backend.browse(
                dict(query='Alex', filters=dict(searchBy='author'))
            )['items']
            self.assertEqual([row['profile']['id'] for row in rows], ['OL1A', 'OL2A'])
            self.backend.author_works(
                dict(
                    author=rows[1]['profile'], filters=dict(scans=True, language='eng')
                )
            )
        self.assertEqual(api.call_args_list[0].args[0], '/search/authors.json')
        self.assertEqual(
            api.call_args.args[1]['q'],
            'ebook_access:public AND author_key:OL2A AND language:eng',
        )

    def test_scoped_search(self):
        with patch.object(self.backend, 'request', return_value=dict(docs=[])) as api:
            for mode in ('isbn', 'title', 'subject'):
                self.backend.browse(dict(query='Sam', filters=dict(searchBy=mode)))
                self.assertEqual(api.call_args.args[1]['q'], f'{mode}:"Sam"')

    def test_archive_returns_readable_works_even_for_author_search(self):
        doc = dict(key='/works/OL1W', title='Example', ebook_access='public')
        with patch.object(
            self.backend,
            'request',
            return_value=dict(docs=[doc, doc | dict(ia=['scan1'])]),
        ) as api:
            result = self.backend.browse(
                dict(query='Ada', filters=dict(searchBy='author', scans=True))
            )
        self.assertEqual(api.call_args.args[0], '/search.json')
        self.assertEqual(
            api.call_args.args[1]['q'], 'ebook_access:public AND author:"Ada"'
        )
        self.assertEqual([book['scanId'] for book in result['items']], ['scan1'])

    def test_manga_browses_without_text_and_scopes_title_filters(self):
        page = dict(media=[], pageInfo=dict(hasNextPage=True))
        with patch(
            'spaces.movies.backend.anilist', return_value=dict(Page=page)
        ) as api:
            filters = dict(searchBy='manga')
            result = self.backend.browse(dict(filters=filters))
            self.assertEqual(result['next'], '25')
            self.assertIsNone(api.call_args.args[1]['q'])
            self.assertEqual(api.call_args.args[1]['sort'], ['POPULARITY_DESC'])
            self.backend.browse(dict(query='Test', filters=filters))
            self.assertEqual(api.call_args.args[1]['sort'], ['SEARCH_MATCH'])
            filters.update(genre='Drama', minYear='1999', maxYear='2005', sort='rating')
            self.backend.browse(dict(query='Test', filters=filters, offset=25))
            self.assertEqual(
                api.call_args.args[1],
                dict(
                    q='Test',
                    page=2,
                    sort=['SCORE_DESC'],
                    genre='Drama',
                    after=19981231,
                    before=20060101,
                ),
            )

    def test_manga_staff_credits(self):
        staff = dict(id=3, name=dict(full='Sam'), primaryOccupations=['Writer'])
        manga = dict(
            id=5,
            format='MANGA',
            title=dict(romaji='Example'),
            staff=dict(edges=[dict(role='Story', node=staff)]),
        )
        works = dict(
            pageInfo=dict(hasNextPage=False),
            edges=[dict(node=manga, staffRole='Story')],
        )
        with patch(
            'spaces.movies.backend.anilist',
            side_effect=[
                dict(Page=dict(results=[staff], pageInfo=dict(hasNextPage=True))),
                dict(person=staff | dict(works=works)),
            ],
        ):
            page = self.backend.browse(
                dict(query='Sam', filters=dict(searchBy='staff'))
            )
            self.assertEqual(page['next'], '25')
            result = self.backend.author_works(dict(author=page['items'][0]['profile']))
        self.assertEqual(result['items'][0]['id'], 'manga:5')
        self.assertEqual(result['items'][0]['authors'][0]['id'], 'anilist:staff:3')

    def fixture(self, name):
        return json.loads((self.fixtures / name).read_text())

    def test_search_normalizes_work_identity_metadata_and_skips_editions(self):
        with patch.object(
            self.backend, 'request', return_value=self.fixture('search.json')
        ) as api:
            result = self.backend.browse({})
        self.assertEqual([item['id'] for item in result['items']], ['OL100W', 'OL101W'])
        first = result['items'][0]
        self.assertEqual(first['authors'], [{'id': 'OL1A', 'name': 'Ada Lovelace'}])
        self.assertEqual(first['firstPublishYear'], 1843)
        self.assertEqual(
            first['coverSmall'],
            'https://covers.openlibrary.org/b/id/1200-M.jpg?default=false',
        )
        self.assertEqual(first['editionCount'], 8)
        self.assertEqual(first['ratingAverage'], 4.2)
        self.assertEqual(first['ratingCount'], 12)
        self.assertEqual(first['subjectCount'], 14)
        self.assertEqual(len(first['subjects']), 12)
        self.assertEqual(api.call_args.args[0], '/search.json')
        self.assertEqual(api.call_args.args[1]['q'], '*:*')
        self.assertEqual(api.call_args.args[1]['sort'], 'trending')
        self.assertIn('author_key', api.call_args.args[1]['fields'])
        self.assertNotIn('editions', api.call_args.args[1]['fields'])

    def test_missing_fields_are_normal_and_safe(self):
        result = books.normalize_work({'key': '/works/OL101W', 'title': 'Sparse Work'})
        self.assertEqual(result['title'], 'Sparse Work')
        self.assertEqual(result['authors'], [])
        self.assertEqual(result['coverSmall'], '')
        self.assertIsNone(result['firstPublishYear'])
        self.assertIsNone(result['ratingAverage'])
        self.assertEqual(result['editionCount'], 0)
        self.assertFalse(result['hasFulltext'])
        self.assertIsNone(
            books.normalize_work({'key': '/books/OL100M', 'title': 'Edition'})
        )
        with self.assertRaises(books.BooksError):
            books.work_id('OL100M')

    def test_author_ids_survive_normalized_records_and_sparse_detail_merges(self):
        catalogue = books.normalize_work(
            {
                'key': '/works/OL5682519W',
                'title': 'Dog Days',
                'author_name': ['Jeff Kinney'],
                'author_key': ['OL2832500A'],
            }
        )
        renormalized = books.normalize_work(catalogue)
        self.assertEqual(
            renormalized['authors'], [{'id': 'OL2832500A', 'name': 'Jeff Kinney'}]
        )

        hydrated = books.merge_book(
            catalogue,
            {
                'authors': [
                    {'name': 'Jeff Kinney'},
                    {'id': 'OL2832500A'},
                ]
            },
        )
        self.assertEqual(
            hydrated['authors'], [{'id': 'OL2832500A', 'name': 'Jeff Kinney'}]
        )

    def test_cached_sparse_author_duplicates_are_repaired_on_read(self):
        self.backend.put_cache(
            'work:OL100W',
            {
                'id': 'OL100W',
                'title': 'The Example Book',
                'authors': [
                    {'id': '', 'name': 'Ada Lovelace'},
                    {'id': 'OL1A', 'name': ''},
                ],
            },
        )
        result = self.backend.details({'book': self.book})
        self.assertEqual(result['authors'], [{'id': 'OL1A', 'name': 'Ada Lovelace'}])

    def test_query_supports_text_isbn_subject_language_year_and_sort(self):
        response = {'num_found': 0, 'docs': []}
        with patch.object(self.backend, 'request', return_value=response) as api:
            self.backend.browse(
                {
                    'query': '9780000000001',
                    'filters': {
                        'subject': 'science "history',
                        'language': 'eng',
                        'minYear': '1800',
                        'maxYear': '1900',
                        'sort': 'newest',
                    },
                }
            )
        params = api.call_args.args[1]
        self.assertIn('9780000000001', params['q'])
        self.assertIn('subject:"science \\"history"', params['q'])
        self.assertIn('language:eng', params['q'])
        self.assertIn('first_publish_year:[1800 TO 1900]', params['q'])
        self.assertEqual(params['sort'], 'new')

    def test_free_text_defaults_to_relevance_and_discovery_to_trending(self):
        with patch.object(
            self.backend, 'request', return_value={'num_found': 0, 'docs': []}
        ) as api:
            self.backend.browse({'query': 'rambo'})
            self.assertNotIn('sort', api.call_args.args[1])
            self.backend.browse({})
            self.assertEqual(api.call_args.args[1]['sort'], 'trending')
            self.backend.browse({'query': 'rambo', 'filters': {'sort': 'trending'}})
            self.assertEqual(api.call_args.args[1]['sort'], 'trending')
        self.assertEqual(
            books.browse_cache_key('rambo', {}, 0),
            books.browse_cache_key('rambo', {'sort': 'relevance'}, 0),
        )
        self.assertNotEqual(
            books.browse_cache_key('rambo', {}, 0),
            books.browse_cache_key('rambo', {'sort': 'trending'}, 0),
        )

    def test_free_text_escapes_lucene_operators_and_keeps_symbols_literal(self):
        with patch.object(
            self.backend, 'request', return_value={'num_found': 0, 'docs': []}
        ) as api:
            self.backend.browse({'query': 'C++ (a:b)'})
        self.assertEqual(api.call_args.args[1]['q'], r'(C\+\+ \(a\:b\))')

    def test_language_filter_rejects_non_iso639_2_input(self):
        with self.assertRaisesRegex(books.BooksError, 'three-letter'):
            self.backend.browse({'filters': {'language': 'english'}})

    def test_no_key_is_required_and_contact_only_changes_the_shared_rate_limit(self):
        self.assertEqual(
            self.backend.handle({'op': 'init'})['contactConfigured'], False
        )
        self.assertEqual(self.backend._request_interval(), 1.02)
        self.backend.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.backend.config_path.write_text(
            json.dumps({'contact': 'reader@example.org'})
        )
        self.assertEqual(self.backend.handle({'op': 'init'})['contactConfigured'], True)
        self.assertEqual(self.backend._request_interval(), 0.36)

    def test_catalogue_pagination_uses_offsets_and_work_counts(self):
        def response(path, params):
            offset = params['offset']
            rows = [
                {'key': f'/works/OL{i}W', 'title': f'Work {i}'}
                for i in range(offset, min(offset + books.PAGE_SIZE, 81))
            ]
            return {'num_found': 81, 'docs': rows}

        with patch.object(self.backend, 'request', side_effect=response) as api:
            page1 = self.backend.browse({})
            page2 = self.backend.browse({'offset': page1['next']})
            page3 = self.backend.browse({'offset': page2['next']})
        self.assertEqual(page1['next'], '40')
        self.assertEqual(page2['next'], '80')
        self.assertEqual(page3['next'], '')
        self.assertEqual(api.call_args_list[1].args[1]['offset'], 40)
        self.assertEqual(len(page3['items']), 1)

    def test_fresh_browse_cache_and_snapshot_avoid_repeat_api_calls(self):
        payload = self.fixture('search.json')
        with patch.object(self.backend, 'request', return_value=payload) as api:
            first = self.backend.browse({})
            snapshot = self.backend.snapshot({})
            second = self.backend.browse({})
        self.assertEqual(api.call_count, 1)
        self.assertEqual(snapshot['items'][0]['id'], first['items'][0]['id'])
        self.assertEqual(second['items'], first['items'])

    def test_stale_catalogue_is_kept_when_open_library_is_unavailable(self):
        with patch.object(
            self.backend, 'request', return_value=self.fixture('search.json')
        ):
            cached = self.backend.browse({})
        key = books.browse_cache_key('', {}, 0)
        with self.backend.db(self.backend.cache_db) as db:
            db.execute(
                'UPDATE cache SET updated=? WHERE key=?',
                (time.time() - books.CATALOGUE_TTL - 5, key),
            )
        with patch.object(
            self.backend, 'request', side_effect=books.BooksError('offline')
        ):
            stale = self.backend.browse({'refresh': True})
        self.assertEqual(stale['items'], cached['items'])
        self.assertIn('saved results', stale['warning'])

    def test_favorites_persist_by_work_id_and_search_locally_offline(self):
        self.backend.handle({'op': 'save', 'book': self.book, 'favorite': True})
        restarted = books.BooksBackend(
            self.backend.config_path, self.backend.data, self.backend.cache
        )
        with patch.object(
            restarted,
            'request',
            side_effect=AssertionError('favorites should not hit the network'),
        ):
            favorites = restarted.browse({'favorites': True, 'query': 'ada'})
            missing = restarted.browse({'favorites': True, 'query': '9780000000001'})
        self.assertEqual([book['id'] for book in favorites['items']], ['OL100W'])
        self.assertEqual(favorites['items'][0]['coverId'], '1200')
        self.assertEqual(missing['items'], [])
        restarted.handle({'op': 'save', 'book': self.book, 'favorite': False})
        self.assertEqual(restarted.browse({'favorites': True})['items'], [])

    def test_details_are_hydrated_once_cached_and_keep_catalogue_values(self):
        with patch.object(
            self.backend, 'request', return_value=self.fixture('work.json')
        ) as api:
            details = self.backend.details({'book': self.book})
            repeated = self.backend.details({'book': self.book})
        self.assertEqual(api.call_count, 1)
        self.assertEqual(
            details['description'], 'A short fixture synopsis for the selected work.'
        )
        self.assertEqual(details['authors'][0]['name'], 'Ada Lovelace')
        self.assertEqual(details['coverId'], '1200')
        self.assertEqual(details['editionCount'], self.book['editionCount'])
        self.assertEqual(details['ratingAverage'], self.book['ratingAverage'])
        self.assertEqual(details['ratingCount'], self.book['ratingCount'])
        self.assertTrue(details['hasFulltext'])
        self.assertEqual(repeated['description'], details['description'])

    def test_details_keep_saved_copy_after_temporary_error(self):
        with patch.object(
            self.backend, 'request', return_value=self.fixture('work.json')
        ):
            details = self.backend.details({'book': self.book})
        with patch.object(
            self.backend, 'request', side_effect=books.BooksError('offline')
        ):
            stale = self.backend.details({'book': self.book, 'refresh': True})
        self.assertEqual(stale['description'], details['description'])
        self.assertIn('saved book details', stale['warning'])

    def test_author_profile_and_work_pages_are_normalized_and_paginated(self):
        with patch.object(
            self.backend, 'request', return_value=self.fixture('author.json')
        ) as api:
            author = self.backend.author_details({'author': {'id': 'OL1A'}})
        self.assertEqual(author['name'], 'Ada Lovelace')
        self.assertEqual(author['biography'], 'English mathematician and writer.')
        self.assertTrue(author['image'].endswith('/a/id/76-M.jpg?default=false'))
        self.assertEqual(api.call_args.args[0], '/authors/OL1A.json')

        with patch.object(
            self.backend, 'request', return_value=self.fixture('author-works.json')
        ) as api:
            works = self.backend.author_works({'author': {'id': 'OL1A'}})
        self.assertEqual([book['id'] for book in works['items']], ['OL200W', 'OL201W'])
        self.assertEqual(works['next'], '2')
        self.assertEqual(api.call_args.args[1], {'limit': books.PAGE_SIZE, 'offset': 0})

    def test_author_context_survives_cached_works_and_details(self):
        sparse = {
            'id': 'OL200W',
            'title': 'Work',
            'authors': [{'id': 'OL1A', 'name': ''}],
        }
        self.backend.put_cache('author-works:OL1A:0', {'items': [sparse], 'next': ''})
        self.backend.put_cache('work:OL200W', sparse)
        person = {'id': 'OL1A', 'name': 'Ada Lovelace'}
        with patch.object(
            self.backend, 'request', side_effect=AssertionError('No network needed')
        ):
            page = self.backend.author_works({'author': person})
            selected = self.backend.details({'book': page['items'][0]})
        self.assertEqual(selected['authors'], [person])

    def test_editions_are_lazy_paginated_and_keep_only_edition_differences(self):
        with patch.object(
            self.backend, 'request', return_value=self.fixture('editions.json')
        ) as api:
            result = self.backend.editions({'book': self.book})
        self.assertEqual(api.call_args.args[0], '/works/OL100W/editions.json')
        self.assertEqual(
            api.call_args.args[1], {'limit': books.EDITION_PAGE_SIZE, 'offset': 0}
        )
        self.assertEqual(result['next'], '1')
        edition = result['items'][0]
        self.assertEqual(edition['id'], 'OL100M')
        self.assertEqual(edition['year'], 2001)
        self.assertEqual(edition['languages'], ['eng'])
        self.assertEqual(edition['publishers'], ['Example Press'])
        self.assertEqual(edition['pages'], 312)
        self.assertEqual(edition['isbn'], ['9780000000001', '0000000000'])
        self.assertNotIn('authors', edition)

    def test_removed_cover_and_photo_placeholders_do_not_become_image_urls(self):
        work = books.normalize_work({'key': '/works/OL1W', 'covers': [-1, 55]})
        self.assertEqual(work['coverId'], '55')
        self.assertIn('/b/id/55-M.jpg', work['coverSmall'])
        for doc in ({'covers': [-1]}, {'cover_i': -1}, {'cover_i': True}):
            work = books.normalize_work({'key': '/works/OL1W', **doc})
            self.assertEqual((work['coverId'], work['coverSmall']), ('', ''))
        edition = books.normalize_edition({'key': '/books/OL1M', 'covers': [-1]})
        self.assertEqual(edition['cover'], '')
        self.assertEqual(books.normalize_author({'photos': [-1]}, 'OL1A')['image'], '')

    def test_explicit_sort_alone_keeps_the_discovery_catalogue_ttl(self):
        response = {'num_found': 0, 'docs': []}
        request = {'filters': {'sort': 'trending', 'subject': '', 'language': ''}}
        with patch.object(self.backend, 'request', return_value=response) as api:
            self.backend.browse(request)
        key = books.browse_cache_key('', request['filters'], 0)
        with self.backend.db(self.backend.cache_db) as db:
            db.execute(
                'UPDATE cache SET updated=? WHERE key=?',
                (time.time() - books.CATALOGUE_TTL - 5, key),
            )
        with patch.object(self.backend, 'request', return_value=response) as api:
            self.backend.browse(request)
        self.assertEqual(api.call_count, 1)

    def test_detail_hydration_keeps_favorite_order_and_never_recreates_one(self):
        for index in (1, 2, 3):
            self.backend._save_favorite(
                {'id': f'OL{index}W', 'title': f'Book {index}'}, True
            )

        def listed():
            items = self.backend.browse({'favorites': True})['items']
            return [book['id'] for book in items]

        self.assertEqual(listed(), ['OL1W', 'OL2W', 'OL3W'])
        work = {'key': '/works/OL1W', 'title': 'Hydrated'}
        with patch.object(self.backend, 'request', return_value=work):
            self.backend.details({'book': {'id': 'OL1W'}, 'refresh': True})
            self.assertEqual(listed(), ['OL1W', 'OL2W', 'OL3W'])
            self.assertEqual(
                self.backend.browse({'favorites': True})['items'][0]['title'],
                'Hydrated',
            )
            # A removal that lands while details are loading stays removed.
            self.backend.handle(
                {'op': 'save', 'book': {'id': 'OL1W'}, 'favorite': False}
            )
            self.backend.details({'book': {'id': 'OL1W'}, 'refresh': True})
        self.assertEqual(listed(), ['OL2W', 'OL3W'])
        self.assertEqual(
            self.backend._save_favorite({'id': 'OL1W'}, True, refresh=True),
            {'favorite': False},
        )
        self.assertEqual(listed(), ['OL2W', 'OL3W'])

    def test_favorite_markers_follow_saved_state_not_cached_or_imported_copies(self):
        payload = self.fixture('search.json')
        self.backend.handle({'op': 'save', 'book': self.book, 'favorite': True})
        with patch.object(self.backend, 'request', return_value=payload):
            page = self.backend.browse({})
        self.assertEqual(
            {book['id']: book['favorite'] for book in page['items']},
            {'OL100W': True, 'OL101W': False},
        )
        self.assertEqual(self.backend.snapshot({})['items'][0]['favorite'], True)
        with self.backend.db(self.backend.cache_db) as db:
            cached = db.execute('SELECT value FROM cache').fetchall()
        self.assertNotIn('"favorite"', str(cached))
        self.backend.put_cache(
            'author-works:OL1A:0', {'items': [{'id': 'OL100W'}], 'next': ''}
        )
        works = self.backend.author_works({'author': {'id': 'OL1A', 'name': 'Ada'}})
        self.assertTrue(works['items'][0]['favorite'])

        documents = Path(self.temp.name) / 'documents'
        source = Path(self.temp.name) / 'book.epub'
        source.write_bytes(b'epub')
        with patch.dict(books.os.environ, {'XDG_DOCUMENTS_DIR': str(documents)}):
            # An import title may carry the selection's favorite flag of that moment.
            self.backend.local.add(
                self.book | {'kind': 'book', 'author': 'Ada', 'favorite': True}, source
            )
            self.backend.handle({'op': 'save', 'book': self.book, 'favorite': False})
            local = self.backend.handle({'op': 'local_list'})
        self.assertEqual([book['favorite'] for book in local], [False])

    def test_pacing_is_shared_by_backends_in_one_process(self):
        other = books.BooksBackend(
            self.backend.config_path, self.backend.data, self.backend.cache
        )
        self.addCleanup(other.close)
        self.addCleanup(self.backend.close)

        class Response(io.BytesIO):
            def __exit__(self, *_):
                return False

        with (
            patch.object(
                books.urllib.request,
                'urlopen',
                side_effect=lambda *_a, **_k: Response(b'{}'),
            ),
            patch.object(books.time, 'sleep') as sleep,
        ):
            self.backend.request('/works/OL1W.json')
            other.request('/works/OL2W.json')
        self.assertEqual(sleep.call_count, 1)
        self.assertGreater(sleep.call_args.args[0], books.ANONYMOUS_INTERVAL - 0.5)

    def test_close_is_instance_scoped_and_startup_sweeps_only_stale_staging(self):
        from spaces.movies.local import transfer

        directory = Path(self.temp.name) / 'library'
        directory.mkdir()
        with transfer(directory, '.import-') as in_flight:
            self.backend.close()
            # Another backend's import copy in this process is not this instance's.
            self.assertTrue(in_flight.exists())

        staging = self.backend.data / 'downloads'
        staging.mkdir()
        old = time.time() - books.TRANSFER_DEADLINE - books.STAGING_GRACE - 60
        stale, live, foreign = (
            staging / 'tmpstale',
            staging / 'tmplive',
            staging / 'kept',
        )
        for path in (stale, live, foreign):
            path.mkdir()
            (path / 'partial.epub').write_bytes(b'partial')
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        (outside / 'keep.epub').write_bytes(b'keep')
        link = staging / 'tmplink'
        link.symlink_to(outside, target_is_directory=True)
        for path in (stale, foreign, outside):
            books.os.utime(path, (old, old))
        books.os.utime(link, (old, old), follow_symlinks=False)
        books.sweep_staging(self.backend.data)
        self.assertEqual(
            sorted(path.name for path in staging.iterdir()),
            ['kept', 'tmplink', 'tmplive'],
        )
        self.assertTrue((outside / 'keep.epub').is_file())

    def test_provider_errors_are_concise_and_do_not_echo_response_body(self):
        from spaces.movies import provider_http

        self.enterContext(patch.object(provider_http, '_STATE', None))
        self.enterContext(patch.object(provider_http, '_deadlines', {}))
        with patch.object(
            books.urllib.request,
            'urlopen',
            side_effect=HTTPError(
                'https://openlibrary.org/search.json?q=private',
                429,
                'rate limit',
                {},
                None,
            ),
        ):
            with self.assertRaises(books.BooksError) as raised:
                self.backend.request('/search.json', {'q': 'private'})
            with self.assertRaisesRegex(books.BooksError, 'asked clients to wait'):
                self.backend.request('/search.json', {'q': 'another'})
            self.assertEqual(books.urllib.request.urlopen.call_count, 1)
        self.assertEqual(
            str(raised.exception),
            'openlibrary.org returned HTTP 429. Try again in 60 s.',
        )
        self.assertNotIn('private', str(raised.exception))


class BooksLocalIntegrationTests(unittest.TestCase):
    def test_scan_matches_open_library_and_registers_imported_books(self):
        from spaces.movies.torrent_backend import TorrentBackend, TorrentError
        import os

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'incoming/Example book.epub'
            source.parent.mkdir()
            source.write_bytes(b'fixture epub')
            backend = TorrentBackend(config=root / 'torrents.json', data=root / 'data')
            with (
                patch.object(backend, 'qbit', side_effect=TorrentError('Offline')),
                patch.dict(os.environ, {'XDG_DOCUMENTS_DIR': str(root / 'Documents')}),
            ):
                review = backend.scan({'kind': 'book', 'path': str(source)})['review']
                self.assertEqual(len(review), 1)
                catalogue = books.BooksBackend(
                    config=root / 'books.json', data=root / 'data', cache=root / 'cache'
                )
                with (
                    patch('spaces.books.backend.BooksBackend', return_value=catalogue),
                    patch.object(
                        catalogue,
                        'browse',
                        return_value={
                            'items': [
                                {
                                    'id': 'OL100W',
                                    'title': 'Example book',
                                    'authors': [{'name': 'Example author'}],
                                    'firstPublishYear': 2024,
                                }
                            ]
                        },
                    ),
                ):
                    matches = backend.scan_lookup(
                        {'token': review[0]['token'], 'query': 'Example book'}
                    )
                self.assertEqual(matches[0]['kind'], 'book')
                self.assertEqual(matches[0]['author'], 'Example author')
                result = backend.scan_import(
                    {'token': review[0]['token'], 'title': matches[0]}
                )
                self.assertTrue(Path(result['path']).is_file())
                self.assertEqual(backend.library.list('book')[0]['id'], 'OL100W')
                self.assertEqual(len(backend.library.files(matches[0])), 1)


if __name__ == '__main__':
    unittest.main()


class BookLinkTests(unittest.TestCase):
    def test_ordered_fallback(self):
        template = 'https://example.org/{isbn|title}'
        self.assertEqual(
            books.external_link(template, isbn='', title='A/B'),
            'https://example.org/A%2FB',
        )
        self.assertEqual(
            books.external_link(template, isbn='123', title='A/B'),
            'https://example.org/123',
        )
        self.assertFalse(books.external_link(template, title='A'))

    def test_link_provider_does_not_use_worker_serial(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            registry = root / 'providers.json'
            registry.write_text(
                json.dumps(
                    dict(
                        providers=[
                            dict(
                                id='web',
                                adapter='link',
                                name='Example',
                                settings=dict(url='https://example.org/{isbn|title}'),
                            )
                        ]
                    )
                )
            )
            registry.chmod(0o600)
            backend = books.BooksBackend(
                root / 'books.json', root / 'data', root / 'cache'
            )
            link = backend.handle(dict(op='init'))['links'][0]
            self.assertEqual(
                backend.handle(
                    dict(id=7, op='link', providerId=link['id'], title='A B')
                )['url'],
                'https://example.org/A%20B',
            )
