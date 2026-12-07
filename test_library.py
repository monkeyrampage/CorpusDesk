"""Check collections, ranked library search, compact lists, reading activity, and enrichment."""

from unittest import TestCase
from unittest.mock import patch

import crossref
from fake_firestore import FakeFirestore, seed_account, seed_paper
from main import app
import openalex

ALPHA, BETA, GAMMA = 'a' * 64, 'b' * 64, 'c' * 64


class LibraryTest(TestCase):
    """Run the library routes against an in-memory Firestore."""

    def setUp(self):
        """Give Alice three papers and Bob an empty account."""
        crossref.CACHE.clear()
        openalex.CACHE.clear()
        self.store = FakeFirestore()
        self.enterContext(self.store.install())
        self.client = app.test_client()
        self.alice = seed_account(self.store, 'alice')
        self.bob = seed_account(self.store, 'bob')
        seed_paper(self.store, 'alice', ALPHA, title='Serverless computing at scale',
                   authors=['Ada Lovelace'], abstract='We measure cold starts in function platforms.',
                   tags=['cloud'], notes='Great related work section.')
        seed_paper(self.store, 'alice', BETA, title='Graph neural networks',
                   authors=['Alan Turing'], abstract='Message passing on molecules and serverless graphs.')
        seed_paper(self.store, 'alice', GAMMA, title='A survey of caching', authors=['Grace Hopper'],
                   summary={'main_idea': 'Cold starts dominate latency.', 'key_findings': ['Warm pools help.']})

    def papers(self, **params):
        return self.client.get('/api/papers', query_string=params, headers=self.alice)

    def test_list_omits_heavy_text_but_reports_it(self):
        """Keep list responses small; the single-paper route returns the full text."""
        items = {item['id']: item for item in self.papers().get_json()['items']}
        self.assertNotIn('abstract', items[ALPHA])
        self.assertTrue(items[ALPHA]['has_abstract'])
        self.assertTrue(items[GAMMA]['has_summary'])
        self.assertFalse(items[GAMMA]['has_abstract'])
        full = self.client.get(f'/api/papers/{ALPHA}', headers=self.alice).get_json()
        self.assertEqual(full['abstract'], 'We measure cold starts in function platforms.')

    def test_search_ranks_title_matches_above_abstract_matches(self):
        """Require every term and rank by where the terms appear."""
        result = self.papers(q='serverless').get_json()
        self.assertEqual([item['id'] for item in result['items']], [ALPHA, BETA])
        self.assertEqual(result['items'][1]['match']['field'], 'abstract')
        self.assertIn('serverless graphs', result['items'][1]['match']['snippet'])

    def test_search_covers_notes_summaries_and_requires_all_terms(self):
        """Find words in notes and AI summaries, and drop papers missing any term."""
        self.assertEqual([item['id'] for item in self.papers(q='warm pools').get_json()['items']], [GAMMA])
        self.assertEqual([item['id'] for item in self.papers(q='related work').get_json()['items']], [ALPHA])
        self.assertEqual(self.papers(q='serverless molecules').get_json()['items'][0]['id'], BETA)
        self.assertEqual(self.papers(q='quantum').get_json()['items'], [])

    def test_search_validates_input_and_stays_private(self):
        """Reject empty or symbol-only searches and never return another reader's papers."""
        self.assertEqual(self.papers(q='').status_code, 400)
        self.assertEqual(self.papers(q='!!!').status_code, 400)
        self.assertEqual(self.papers(q='x' * 201).status_code, 400)
        bob = self.client.get('/api/papers', query_string={'q': 'serverless'}, headers=self.bob)
        self.assertEqual(bob.get_json()['items'], [])

    def test_collection_lifecycle(self):
        """Create, rename, assign, filter by, and delete a collection without deleting papers."""
        created = self.client.post('/api/collections', json={'name': '  Thesis   ch 2 '}, headers=self.alice)
        self.assertEqual(created.status_code, 201)
        collection = created.get_json()
        self.assertEqual(collection['name'], 'Thesis ch 2')
        self.assertEqual(created.headers['Location'], f"/api/collections/{collection['id']}")
        duplicate = self.client.post('/api/collections', json={'name': 'thesis CH 2'}, headers=self.alice)
        self.assertEqual(duplicate.status_code, 409)

        assigned = self.client.patch(f'/api/papers/{ALPHA}', json={'collections': [collection['id']]},
                                     headers=self.alice)
        self.assertEqual(assigned.get_json()['collections'], [collection['id']])
        filtered = self.papers(collection=collection['id']).get_json()['items']
        self.assertEqual([item['id'] for item in filtered], [ALPHA])

        renamed = self.client.patch(f"/api/collections/{collection['id']}", json={'name': 'Chapter two'},
                                    headers=self.alice)
        self.assertEqual(renamed.get_json()['name'], 'Chapter two')
        deleted = self.client.delete(f"/api/collections/{collection['id']}", headers=self.alice)
        self.assertEqual(deleted.status_code, 204)
        paper = self.client.get(f'/api/papers/{ALPHA}', headers=self.alice).get_json()
        self.assertEqual(paper['collections'], [])
        self.assertEqual(self.client.get('/api/collections', headers=self.alice).get_json()['items'], [])

    def test_collections_are_private_and_validated(self):
        """Refuse unknown or foreign collection IDs and bad names."""
        alice_collection = self.client.post('/api/collections', json={'name': 'Mine'},
                                            headers=self.alice).get_json()['id']
        for body in [{'name': ''}, {'name': 'x' * 61}, {'name': 5}, {'name': 'ok', 'extra': 1}]:
            with self.subTest(body=body):
                self.assertEqual(self.client.post('/api/collections', json=body, headers=self.alice).status_code, 400)
        self.assertEqual(self.client.patch(f'/api/collections/{alice_collection}', json={'name': 'Theirs'},
                                           headers=self.bob).status_code, 404)
        self.assertEqual(self.client.delete(f'/api/collections/{alice_collection}',
                                            headers=self.bob).status_code, 404)
        seed_paper(self.store, 'bob', ALPHA)
        foreign = self.client.patch(f'/api/papers/{ALPHA}', json={'collections': [alice_collection]},
                                    headers=self.bob)
        self.assertEqual(foreign.status_code, 400)
        self.assertEqual(self.papers(collection='bad id').status_code, 400)

    def test_marking_read_records_when_it_happened_once(self):
        """Set read_at on the first move to read and keep it on later edits."""
        first = self.client.patch(f'/api/papers/{ALPHA}', json={'status': 'read'}, headers=self.alice).get_json()
        self.assertIn('read_at', first)
        again = self.client.patch(f'/api/papers/{ALPHA}', json={'status': 'read', 'notes': 'x'},
                                  headers=self.alice).get_json()
        self.assertEqual(again['read_at'], first['read_at'])

    def test_enrichment_adds_openalex_fields_without_replacing_an_abstract(self):
        """Store citations, topics, and a link, and fill only a missing abstract."""
        found = {'openalex_id': 'https://openalex.org/W1', 'citations': 42,
                 'oa_url': 'https://example.org/paper.pdf', 'topics': ['Cloud computing'],
                 'abstract': 'From OpenAlex.'}
        with patch('openalex.lookup', return_value=found):
            kept = self.client.post(f'/api/papers/{ALPHA}/enrich', headers=self.alice).get_json()
            filled = self.client.post(f'/api/papers/{GAMMA}/enrich', headers=self.alice).get_json()
        self.assertEqual(kept['citations'], 42)
        self.assertEqual(kept['topics'], ['Cloud computing'])
        self.assertEqual(kept['abstract'], 'We measure cold starts in function platforms.')
        self.assertEqual(filled['abstract'], 'From OpenAlex.')
        self.assertEqual(filled['abstract_source'], 'OpenAlex')
        self.assertIn('enriched_at', filled)
        missing = self.client.post('/api/papers/' + 'd' * 64 + '/enrich', headers=self.alice)
        self.assertEqual(missing.status_code, 404)


class OpenAlexParsingTest(TestCase):
    """Check how OpenAlex responses are reduced to safe stored fields."""

    def test_abstract_is_rebuilt_from_the_inverted_index(self):
        """Order words by position and ignore malformed entries."""
        index = {'cold': [1], 'Measuring': [0], 'starts': [2], 'bad': ['x'], 'far': [10_000]}
        self.assertEqual(openalex.abstract_from_index(index), 'Measuring cold starts')
        self.assertEqual(openalex.abstract_from_index(None), '')

    def test_links_topics_and_counts_are_validated(self):
        """Keep only http(s) links, distinct topic names, and non-negative integer counts."""
        work = {'id': 'https://openalex.org/W9', 'cited_by_count': True,
                'open_access': {'oa_url': 'javascript:alert(1)'},
                'primary_topic': {'display_name': 'Cloud'},
                'topics': [{'display_name': 'Cloud'}, {'display_name': 'Caching'}, 'bad'],
                'keywords': [{'display_name': f'k{index}'} for index in range(9)]}
        result = openalex.to_enrichment(work)
        self.assertIsNone(result['oa_url'])
        self.assertIsNone(result['citations'])
        self.assertEqual(result['topics'], ['Cloud', 'Caching', 'k0', 'k1', 'k2'])
        self.assertEqual(openalex.safe_link('https://example.org/a.pdf'), 'https://example.org/a.pdf')

    def test_crossref_abstract_markup_becomes_plain_text(self):
        """Strip JATS tags and headings and decode entities."""
        markup = '<jats:title>Abstract</jats:title><jats:p>Fast &amp; <jats:italic>safe</jats:italic>.</jats:p>'
        self.assertEqual(crossref.plain_text(markup), 'Fast & safe.')
