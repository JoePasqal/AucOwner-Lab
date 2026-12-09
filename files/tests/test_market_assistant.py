import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import State
from market import UTC, atomic_json, LabError
from market_assistant import opportunities, positions
from pollinations_client import Pollinations


class MarketAssistantTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = datetime.now(UTC)
        self.allowed = lambda item: item['id'] != 'hidden'

    def snapshot(self, key, *, count=12, first_price=100, age=0, expired=False, extra=None):
        now = self.now
        item = {'id':key, 'name':key, 'group':'other', 'scanned':(now-timedelta(minutes=age)).isoformat()}
        rows = [{'price':200, 'amount':1, 'time':(now-timedelta(hours=1+i*(10 if count<10 else 3))).isoformat(),
                 'additional':extra or {}} for i in range(count)]
        lots = [{'unit_price':price, 'total_price':price, 'amount':1,
                 'end':(now+timedelta(hours=-1 if expired else 2)).isoformat(),
                 'variant':json.dumps(extra, separators=(',', ':')) if extra else '{}'}
                for price in (first_price, 180)]
        atomic_json(self.root/'data'/'market'/f'RU-{key}.json', {
            'item':item, 'snapshot':{'downloaded':now.isoformat(), 'rows':rows}, 'lots':lots,
            'settings':{'days':90},
        })
        return item

    def test_opportunities_use_fresh_matched_lots_and_separate_turnover(self):
        for key, extras in [('regular',{}), ('rare',{'count':5}), ('old',{'age':16}),
                            ('expired',{'expired':True}), ('hidden',{})]:
            self.snapshot(key, **extras)
        out = opportunities(self.root, 'RU', self.allowed, 5, 50, 100, 10, self.now)
        self.assertEqual([r['item']['id'] for r in out['regular']], ['regular'])
        self.assertEqual([r['item']['id'] for r in out['rare']], ['rare'])
        self.assertEqual(out['regular'][0]['target'], 180)
        self.assertEqual(out['regular'][0]['profit'], 71)

    def test_position_profit_uses_journal_quantity_and_fee_without_writing(self):
        item = self.snapshot('gear', first_price=160)
        row = {'id':'purchase', 'item':item, 'region':'RU', 'planned_price':'210',
               'buy_price':'100', 'fee':'10', 'quantity':2}
        advice, = positions(self.root, [row], self.allowed, self.now)
        self.assertEqual(advice['action'], 'Рассмотреть снижение')
        self.assertEqual((advice['target'], advice['profit'], advice['quantity']), (160, 88, 2))
        self.assertEqual(row['planned_price'], '210')
        row['planned_price'] = '160'
        self.assertEqual(positions(self.root, [row], self.allowed, self.now)[0]['action'], 'Держать цену')
        row['buy_price'] = '170'
        self.assertEqual(positions(self.root, [row], self.allowed, self.now)[0]['action'], 'Проверить рынок')

    def test_unverified_variant_has_no_sell_target(self):
        item = self.snapshot('gear', extra={'upgrade':5})
        row = {'id':'purchase', 'item':item, 'region':'RU', 'planned_price':'210',
               'buy_price':'100', 'fee':'10', 'quantity':2}
        advice, = positions(self.root, [row], self.allowed, self.now)
        self.assertEqual(advice['action'], 'Проверить рынок')
        self.assertNotIn('target', advice)

    def test_ai_prioritizes_only_server_calculated_candidates(self):
        self.snapshot('gear')
        state = State(self.root)
        self.addCleanup(state.close)
        with patch.object(state.ai, 'choose_market', return_value='0') as ai, \
             patch.object(state, 'auction', side_effect=AssertionError('No game API for saved scans')):
            result = state.assistant_view({'mode':'opportunities', 'minimum':0, 'use_ai':True})
        self.assertTrue(result['regular'][0]['ai_choice'])
        _, facts, _ = ai.call_args.args
        self.assertEqual(set(facts['options']['0']), {'profit','roi','recent','records','hours'})

    def test_ai_cannot_return_an_invented_choice(self):
        ai = Pollinations(self.root)
        with patch.object(ai, 'status', return_value={'enabled':True, 'configured':True}), \
             patch.object(ai, '_completion', return_value=({'choice':'missing'}, {})):
            with self.assertRaises(LabError):
                ai.choose_market('opportunities', {'options':{'0':{}}}, None)
