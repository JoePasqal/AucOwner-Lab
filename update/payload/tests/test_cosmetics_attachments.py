"""Regression fixtures for the supplied cosmetics and attachment ID lists."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import State
from catalog_rules import CatalogRules
from exclusions import Exclusions
from market import Catalog, LabError, atomic_json, stamp
from storage import MarketEvidence


class CosmeticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rules = CatalogRules()

    def tearDown(self): self.tmp.cleanup()

    def sample(self):
        key = next(iter(self.rules.cosmetics))
        return {'id': key, 'name': 'Official localized name', 'group': 'other',
                'category': 'other', 'path': f'ru/items/other/{key}.json',
                'icon_path': f'ru/icons/other/{key}.png', 'status': {}}

    def test_all_cosmetic_ids_classify_without_renaming_or_changing_paths(self):
        self.assertEqual(len(self.rules.cosmetics), 328)
        items = [dict(self.sample(), id=key) for key in self.rules.cosmetics]
        original = json.dumps(items)
        result = self.rules.classify({'items': items})
        self.assertEqual(json.dumps(items), original)
        for before, after in zip(items, result['items']):
            self.assertEqual(after['group'], 'cosmetics')
            for field in ('id', 'name', 'path', 'category', 'icon_path'):
                self.assertEqual(before[field], after[field])
        same_name = dict(self.sample(), id='unlisted', group='weapon')
        self.assertEqual(self.rules.classify({'items': [same_name]})['items'][0]['group'], 'weapon')

    def test_existing_valid_cache_is_reclassified_without_network(self):
        catalog = Catalog(self.tmp.name)
        atomic_json(catalog.cache / 'index-ru.json', {'schema': 2, 'updated': stamp(), 'items': [self.sample()]})
        with patch('market.public_get', side_effect=AssertionError('No network for cache')):
            result = catalog.index('ru')
        self.assertEqual(result['items'][0]['group'], 'cosmetics')
        self.assertEqual(result['items'][0]['original_group'], 'other')

    def test_fresh_listing_is_classified_and_id_does_not_appear_twice(self):
        item = self.sample()
        fixture = [{'data': '/items/other/'+item['id']+'.json', 'name': {'lines': {'ru': item['name']}},
                    'icon': '/icons/other/'+item['id']+'.png', 'status': {}}]
        with patch('market.public_get', return_value=json.dumps(fixture).encode()):
            result = Catalog(self.tmp.name).index('ru')
        self.assertEqual(len(result['items']), 2)  # Official item plus verified RU gift.
        self.assertEqual(sum(x['id'] == item['id'] for x in result['items']), 1)
        self.assertEqual(result['items'][0]['group'], 'cosmetics')

    def test_whole_category_is_visible_before_auction_proof(self):
        state = State(self.tmp.name)
        item = self.rules.classify({'items': [self.sample()]})['items'][0]
        state.index = {'items': [item]}; state.active_group = 'cosmetics'
        state.evidence = MarketEvidence(self.tmp.name, 'RU')
        state.refresh_catalog_page()
        self.assertEqual([x['id'] for x in state.items], [item['id']])
        self.assertFalse(state.evidence.confirmed(item))
        group = next(x for x in state.view()['groups'] if x['id']=='cosmetics')
        self.assertEqual(group['name'], 'Облики и скины')
        self.assertEqual((group['count'], group['candidates']), (1, 1))
        state.evidence.observe(item['id'], sales=True)
        state.refresh_catalog_page()
        self.assertEqual(len(state.items), 1)


class BarterAttachmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.exclusions = Exclusions()
        self.attachments = [r for r in self.exclusions.records if r['reason'] == 'barter_attachment']

    def tearDown(self): self.tmp.cleanup()

    def test_all_attachment_ids_are_blocked_but_same_name_other_id_is_allowed(self):
        self.assertEqual(len(self.attachments), 172)
        for row in self.attachments:
            self.assertEqual(self.exclusions.reason({'id': row['ids'][0], 'name': 'Localized name'}), 'barter_attachment')
            self.assertFalse(self.exclusions.blocked({'id': 'differentID', 'name': row['name']}))

    def test_confirmed_attachment_never_appears_in_category_or_scanner(self):
        state = State(self.tmp.name)
        row = self.attachments[0]
        item = {'id': row['ids'][0], 'name': row['name'], 'group': 'attachment'}
        state.index = {'items': [item]}; state.active_group = 'attachment'
        state.evidence = MarketEvidence(self.tmp.name, 'RU')
        state.evidence.observe(item['id'], active=True)
        state.refresh_catalog_page()
        self.assertEqual(state.items, [])
        self.assertEqual(state.view()['catalog_candidates'], 0)
        self.assertEqual(state.view()['exclusions']['barter_attachments'], 1)
        # Even an old in-memory card cannot force a scan by ID.
        state.items = [item]
        with patch.object(state, 'auction', side_effect=AssertionError('Must not call game API')):
            with self.assertRaises(LabError): state.scan({'ids': [item['id']]})

    def test_direct_cached_analysis_deepening_and_reports_are_blocked(self):
        state = State(self.tmp.name)
        row = self.attachments[0]
        item = {'id': row['ids'][0], 'name': row['name'], 'group': 'attachment'}
        atomic_json(Path(self.tmp.name) / f'data/market/RU-{item["id"]}.json', {'item': item})
        atomic_json(Path(self.tmp.name) / f'results/reports/RU-{item["id"]}.json', {'item': item})
        with patch.object(state, 'auction', side_effect=AssertionError('Must not call game API')):
            with self.assertRaises(LabError): state.analysis({'id': item['id']})
            with self.assertRaises(LabError): state.deepen({'id': item['id']})
            with self.assertRaises(LabError): state.show_report({'id': item['id']})


if __name__ == '__main__': unittest.main()
