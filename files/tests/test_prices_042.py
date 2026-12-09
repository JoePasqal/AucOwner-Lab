"""Regression fixtures only: never loaded as actual market data."""
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from analysis import analyze, historical_trade_plan, history_window
from catalog_rules import CatalogRules
from exclusions import Exclusions
from market import Auction, Catalog, LabError, TransientAPIError, UTC, atomic_json, prepare_series, stamp
from app import State

NOW = datetime.now(UTC)


def fixture(days, price=100, amount=1, sparse=False):
    rows = [{'time': (NOW-timedelta(days=i)).replace(hour=12).isoformat(),
             'price': price*amount, 'amount': amount, 'additional': {'ptn': 0}}
            for i in range(1, days+1) if not sparse or i % 3 == 1]
    start = (NOW-timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    snapshot = {'rows': rows, 'downloaded': stamp(), 'notes': [],
                'coverage_intervals': [{'start': start.isoformat(), 'end': NOW.isoformat()}]}
    prepared = prepare_series(snapshot, [], {'days': 90}, NOW)
    return snapshot, prepared


class PeriodTests(unittest.TestCase):
    def test_20_days_selects_14_not_90(self):
        snapshot, prepared = fixture(20)
        period = history_window(prepared, snapshot, NOW)
        self.assertEqual(period['days'], 14)
        self.assertEqual(len(period['sales']), 14)
        self.assertEqual([x['days'] for x in period['attempts']], [90, 30, 14])

    def test_40_days_selects_30(self):
        snapshot, prepared = fixture(40)
        self.assertEqual(history_window(prepared, snapshot, NOW)['days'], 30)

    def test_100_days_selects_90(self):
        snapshot, prepared = fixture(100)
        self.assertEqual(history_window(prepared, snapshot, NOW)['days'], 90)

    def test_covered_quiet_days_do_not_require_synthetic_prices(self):
        snapshot, prepared = fixture(90, sparse=True)
        period = history_window(prepared, snapshot, NOW)
        self.assertEqual(period['days'], 90)
        self.assertEqual(len(period['sales']), 30)
        self.assertLess(len(prepared['series']), 14)
        self.assertEqual(historical_trade_plan(period, {})['target'], 100)

    def test_gap_in_coverage_falls_back_to_30(self):
        snapshot, prepared = fixture(90)
        split = NOW-timedelta(days=40)
        snapshot['coverage_intervals'][0]['start'] = split.isoformat()
        self.assertEqual(history_window(prepared, snapshot, NOW)['days'], 30)

    def test_10_days_marked_partial(self):
        snapshot, prepared = fixture(10)
        period = history_window(prepared, snapshot, NOW)
        self.assertEqual(period['days'], 10)
        self.assertFalse(period['complete'])
        self.assertFalse(historical_trade_plan(period, {})['complete'])

    def test_too_few_sales_no_fabricated_prices(self):
        snapshot, prepared = fixture(2)
        period = history_window(prepared, snapshot, NOW)
        self.assertIsNone(period['days'])
        self.assertEqual(historical_trade_plan(period, {})['status'], 'unavailable')

    def test_price_available_when_current_lot_is_expensive(self):
        snapshot, prepared = fixture(20, 100)
        plan = historical_trade_plan(history_window(prepared, snapshot, NOW), {'fee': 5, 'min_return': 10}, {'unit_price': 200})
        self.assertEqual(plan['target'], 100)
        self.assertEqual(plan['entry'], 86)
        self.assertFalse(plan['current_within_entry'])
        self.assertGreaterEqual(plan['net_profit_at_entry']/plan['entry'], .10)
        self.assertIsNone(plan['holding_days'])
        self.assertEqual(plan['turnover']['sales_per_day'],1)

    def test_quantity_is_not_confused_with_record_count(self):
        snapshot, prepared = fixture(20, 100, amount=4)
        plan = historical_trade_plan(history_window(prepared, snapshot, NOW), {})
        self.assertEqual(plan['units'],plan['records']*4)
        self.assertEqual((plan['window_hours'],plan['target']),(168,100))
        self.assertLessEqual(plan['records'],7)
        self.assertEqual(plan['coverage_records'],14)

    def test_older_high_prices_do_not_inflate_target_over_recent_market(self):
        snapshot, _ = fixture(30, 200)
        for row in snapshot['rows'][:7]: row['price'] = 80
        prepared = prepare_series(snapshot, [], {'days': 90}, NOW)
        plan = historical_trade_plan(history_window(prepared, snapshot, NOW), {})
        self.assertEqual(plan['target'], 80)
        self.assertLess(plan['entry'], 80)

    def test_report_keeps_prices_even_when_both_models_fail(self):
        snapshot, _ = fixture(20)
        with patch('analysis.measure_method', return_value={'error': 'Synthetic unavailable method'}):
            report = analyze('.', {'id': 'fixture', 'group': 'device'}, snapshot, [], {'days':90,'fee':5}, threading.Event(), lambda _: None)
        self.assertEqual(report['trade_plan']['history_days'], 14)
        self.assertEqual(report['trade_plan']['target'], 100)
        self.assertEqual(report['decisions'], [])


class Catalog042Tests(unittest.TestCase):
    def test_detectors_move_without_changing_asset_paths(self):
        for name in ('Детектор «Пионер»', 'Детектор широкого диапазона «Эльбрус»', 'Pioneer detector'):
            item = {'id': 'fixture', 'name': name, 'group': 'other', 'path': 'ru/items/other/fixture.json'}
            result = CatalogRules().classify({'items':[item]})['items'][0]
            self.assertEqual(result['group'], 'device')
            self.assertEqual(result['path'], item['path'])
            self.assertEqual(item['group'], 'other')

    def test_similarly_named_non_detector_unchanged(self):
        item = {'id':'fixture','name':'Костюм «Пионер»','group':'armor'}
        self.assertEqual(CatalogRules().classify({'items':[item]})['items'][0]['group'], 'armor')

    def test_suffix_only_and_both_alphabets(self):
        exclusions = Exclusions()
        for name in ('Костюм (А)', 'Костюм (A) ', 'Костюм ( А )'):
            self.assertTrue(exclusions.blocked({'id':'fixture','name':name}))
        for name in ('Костюм (А) улучшенный', 'Костюм (Б)', 'Костюм А'):
            self.assertFalse(exclusions.blocked({'id':'fixture','name':name}))

    def test_cached_suffix_cannot_enter_analysis_or_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State(tmp)
            try:
                item = {'id':'fixture', 'name':'Тест (А)', 'group':'device'}
                with self.assertRaises(LabError): state.guard_item(item)
                with self.assertRaises(LabError): state.watch.add(item, 'RU')
            finally: state.close()

    def test_stale_catalog_can_open_offline_and_is_reclassified(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Catalog(tmp)
            atomic_json(catalog.cache/'index-ru.json', {'schema':2,'updated':'2020-01-01T00:00:00Z',
                'items':[{'id':'fixture','name':'Детектор «Эльбрус»','group':'other'}]})
            with patch('market.public_get', side_effect=LabError('Synthetic offline')):
                result = catalog.index('ru')
            self.assertTrue(result['offline_cache'])
            self.assertEqual(result['items'][0]['group'], 'device')


class RetryTests(unittest.TestCase):
    def test_transient_failure_retries_same_offset_and_keeps_existing_rows(self):
        class Fake(Auction):
            def __init__(self):
                super().__init__('fixture','fixture',budget=10)
                self.offsets=[]
                class Stop:
                    def wait(self, _): return False
                self.stop=Stop()
            def get(self,*args,**kwargs):
                self.calls+=1
                self.offsets.append(kwargs['offset'])
                if self.calls==2: raise TransientAPIError('Synthetic timeout')
                offset=kwargs['offset']
                return {'total':2,'prices':[{'time':(NOW-timedelta(days=offset+1)).isoformat(),'price':100,'amount':1}]}
        api=Fake()
        result=api.history('RU','fixture',90,100)
        self.assertEqual(api.offsets,[0,1,1])
        self.assertEqual(len(result['rows']),2)
        self.assertTrue(result['all_history_complete'])

    def test_failed_explicit_deepening_preserves_existing_report_prices(self):
        snapshot, _ = fixture(20)
        with tempfile.TemporaryDirectory() as tmp:
            state=State(tmp)
            try:
                state.credentials=('fixture','fixture','https://eapi.stalzone.com')
                raw={'item':{'id':'fixture','name':'Тест','group':'device'},'snapshot':snapshot,'lots':[], 'settings':{'days':90,'fee':5}}
                atomic_json(Path(tmp)/'data/market/RU-fixture.json',raw)
                with patch.object(state,'auction') as auction, patch('analysis.measure_method',return_value={'error':'fixture'}):
                    auction.return_value.history.side_effect=LabError('Synthetic unavailable')
                    state.analysis({'id':'fixture','fetch_history':True})
                self.assertEqual(state.report['trade_plan']['target'],100)
                self.assertEqual(state.report['history_period']['days'],14)
            finally: state.close()


if __name__=='__main__': unittest.main()
