"""Synthetic regression tests; never use live credentials or market quotas."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import State
from catalog_additions import GIFT, GIFT_ID, supplement
from catalog_rules import CatalogRules
from market import Catalog, LabError, UTC, atomic_json, normalize_lots, stamp
from stack_prices import supports_stacks
from storage import MarketEvidence


class GiftCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.catalog = Catalog(self.tmp.name)
        self.ordinary = dict(GIFT, id='ordinary', name='Обычный предмет')

    def tearDown(self):
        self.tmp.cleanup()

    def cache(self, age=0, realm='ru', items=None):
        value = {'schema': 2, 'updated': (datetime.now(UTC)-timedelta(days=age)).isoformat(),
                 'items': items if items is not None else [self.ordinary]}
        atomic_json(self.catalog.cache/f'index-{realm}.json', value)
        return value

    def test_existing_cache_adds_once_without_mutating_cache(self):
        self.cache()
        path = self.catalog.cache/'index-ru.json'
        original = path.read_bytes()
        with patch('market.public_get', side_effect=AssertionError('No network')):
            for _ in range(2):
                result = self.catalog.index('ru')
                gifts = [x for x in result['items'] if x['id'] == GIFT_ID]
                self.assertEqual(len(gifts), 1)
                self.assertTrue(gifts[0]['catalog_listed'])
                self.assertEqual(gifts[0]['group'], 'other')
                self.assertTrue(supports_stacks(gifts[0]))
        self.assertEqual(path.read_bytes(), original)

    def test_refresh_and_offline_fallback_both_keep_gift(self):
        raw = [{'data': '/items/other/ordinary.json', 'name': {'text': 'Предмет'}}]
        with patch('market.public_get', return_value=json.dumps(raw).encode()):
            self.assertIn(GIFT_ID, [x['id'] for x in self.catalog.index('ru', refresh=True)['items']])
        self.cache(age=2)
        with patch('market.public_get', side_effect=LabError('Offline')):
            result = self.catalog.index('ru')
        self.assertTrue(result['offline_cache'])
        self.assertIn(GIFT_ID, [x['id'] for x in result['items']])

    def test_future_official_entry_is_not_duplicated_or_renamed(self):
        official = dict(GIFT, name='Официальное новое имя', color='RANK_STALKER')
        before = {'items': [official], 'schema': 2, 'updated': stamp()}
        saved = deepcopy(before)
        result = supplement(before, 'ru', self.catalog.rules)
        self.assertEqual(before, saved)
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['name'], official['name'])
        self.assertEqual(result['items'][0]['color'], official['color'])

    def test_only_ru_is_added_and_explicit_category_is_preserved(self):
        result = supplement({'items': []}, 'global', self.catalog.rules)
        self.assertEqual(result['items'], [])
        rules = CatalogRules()
        rules.members[GIFT_ID] = {'id': GIFT_ID, 'group': 'parts', 'subtype': 'Своя категория'}
        item = supplement({'items': []}, 'ru', rules)['items'][0]
        self.assertEqual(item['group'], 'parts')
        self.assertEqual(item['category_label'], 'Своя категория')

    def test_local_hydration_and_icon_do_not_require_nonexistent_exbo_files(self):
        with patch('market.public_get', side_effect=AssertionError('No external assets')):
            hydrated = self.catalog.hydrate(dict(GIFT))
            self.assertEqual(hydrated['info'], [])
            self.assertEqual(hydrated['id'], GIFT_ID)
            self.assertTrue(self.catalog.image(GIFT).startswith(b'\x89PNG'))
            self.assertEqual(self.catalog.hydrate(GIFT), hydrated)

    def test_state_catalog_watch_and_purchase_choices_use_the_same_real_id(self):
        self.cache()
        state = State(self.tmp.name)
        try:
            with patch('market.public_get', side_effect=AssertionError('No market requests')):
                state.load_catalog({'region': 'RU', 'group': 'other'})
                for rows in [state.items, state.catalog_choices('other'), state.trade_choices('other')]:
                    gift = next(x for x in rows if x['id'] == GIFT_ID)
                    self.assertTrue(gift['stack_prices'])
                gift = next(x for x in state.index['items'] if x['id'] == GIFT_ID)
                key = state.watch.add(gift, 'RU')
                self.assertEqual(state.watch.rules[key]['item']['id'], GIFT_ID)
                self.assertTrue(state.catalog_allowed(gift))
                state.exclusions.hidden[GIFT_ID] = {'id': GIFT_ID}
                self.assertFalse(state.catalog_allowed(gift))
        finally:
            state.close()

    def test_no_fake_market_evidence_is_created(self):
        self.cache()
        gift = next(x for x in self.catalog.index('ru')['items'] if x['id'] == GIFT_ID)
        evidence = MarketEvidence(self.tmp.name, 'RU')
        self.assertFalse(evidence.confirmed(gift))
        self.assertFalse(Path(self.tmp.name, 'data', 'market', 'RU-j0gv7.json').exists())

    def test_real_id_is_used_for_api_and_stack_prices_are_per_unit(self):
        # A stack of 10 for 900000 must be 90000 each, not 900000 each.
        rows = normalize_lots([{'itemId': GIFT_ID, 'amount': 10, 'buyoutPrice': 900000,
                               'endTime': (datetime.now(UTC)+timedelta(hours=1)).isoformat(),
                               'additional': {}}])
        self.assertEqual(rows[0]['unit_price'], 90000)
        self.assertEqual(rows[0]['total_price'], 900000)


if __name__ == '__main__':
    unittest.main()
