"""Multi-lot buy sets, conservative targets and informative resale annotations."""
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import State
from market import UTC, LabError, atomic_json
from market_assistant import market_snapshot
from trade_selection import base_row, choose, eligible, filters, ordered, sale_pace


class SelectionImprovementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = datetime.now(UTC)
        self.path = self.root/'data/market/RU-selectionfixture.json'
        self.item = {'id':'selectionfixture','name':'Предмет подборки','group':'armor'}

    def snapshot(self, prices=(100000,105000,110000,150000), median=150000,
                 amounts=None, signature='{}', sales=12):
        amounts = amounts or [1]*len(prices)
        lots = [{'unit_price':price,'total_price':price*amount,'amount':amount,'variant':signature,
                 'end':(self.now+timedelta(minutes=10+i)).isoformat()}
                for i,(price,amount) in enumerate(zip(prices,amounts))]
        rows = [{'time':(self.now-timedelta(hours=1+i*3)).isoformat(),
                 'price':median,'amount':1,'additional':json.loads(signature)} for i in range(sales)]
        raw = {'item':dict(self.item,scanned=self.now.isoformat()),'settings':{'days':90},'lots':lots,
               'snapshot':{'downloaded':self.now.isoformat(),'rows':rows,'all_history_complete':True,'notes':[]}}
        atomic_json(self.path,raw)
        return raw

    def select(self, direction='buy', opened=None, **values):
        config = filters({'direction':direction,'minimum':0,'min_return':0,**values})
        return choose(self.root,'RU',lambda _:True,opened or [],config,self.now)

    def purchase(self, quantity=1, fee=5):
        return {'id':'position1','item':self.item,'region':'RU','status':'open',
                'quantity':quantity,'buy_price':'50000','planned_price':'150000','fee':str(fee)}

    def test_three_cheap_lots_form_profitable_set_instead_of_loss_on_first(self):
        raw = self.snapshot()
        single_profit = Decimal(103950)*Decimal('.95')-100000
        self.assertLess(single_profit,0)
        before = self.path.read_bytes()
        row, = self.select()['items']
        self.assertEqual((row['lots_count'],row['quantity'],row['investment'],row['target']),
                         (3,3,315000,150000))
        self.assertEqual((row['profit'],row['commission']),(112500,22500))
        self.assertEqual(row['lot'],row['lots'][0])
        for actual,expected in zip(row['lots'],raw['lots'][:3]):
            for field,value in expected.items():
                self.assertEqual(actual[field],value)
        self.assertEqual(row['expires_at'],raw['lots'][0]['end'])
        self.assertEqual(self.path.read_bytes(),before)

    def test_chosen_set_budget_and_thresholds_use_total_cost_quantity_and_profit(self):
        self.snapshot()
        self.assertEqual(len(self.select(budget=315000,minimum=112500)['items']),1)
        self.assertFalse(self.select(budget=314999)['items'])
        self.assertFalse(self.select(minimum=112501)['items'])
        self.assertFalse(self.select(min_return=36)['items'])
        row, = self.select(min_return=35)['items']
        self.assertAlmostEqual(row['roi'],112500/315000*100)

    def test_stack_quantities_and_lot_count_are_distinct(self):
        self.snapshot(amounts=[2,3,4,1])
        row, = self.select()['items']
        self.assertEqual((row['lots_count'],row['quantity'],row['investment']), (3,9,955000))
        self.assertEqual(row['profit'],327500)
        self.assertAlmostEqual(row['profit_unit'],327500/9)

    def test_unsorted_mixed_variants_are_sorted_and_filtered_before_choosing(self):
        raw = self.snapshot()
        raw['lots'] = [raw['lots'][2],dict(raw['lots'][0],unit_price=1,total_price=1,variant='{"ptn":5}'),
                       raw['lots'][3],raw['lots'][0],raw['lots'][1]]
        atomic_json(self.path,raw)
        row, = self.select()['items']
        self.assertEqual([lot['unit_price'] for lot in row['lots']],[100000,105000,110000])
        self.assertTrue(all(lot['variant']=='{}' for lot in row['lots']))
        self.assertEqual(row['competition'],4)
        injected = market_snapshot(self.path,lambda _:True,self.now)
        injected['lots'] = list(reversed(injected['lots'])) + [
            dict(raw['lots'][0],unit_price=1,total_price=1,variant='{"ptn":10}')]
        with patch('trade_selection.market_snapshot',return_value=injected):
            repeated, = self.select()['items']
        self.assertEqual([lot['unit_price'] for lot in repeated['lots']],[100000,105000,110000])
        self.assertEqual(repeated['competition'],4)

    def test_no_more_than_five_lots_and_expiry_tracks_every_included_lot(self):
        raw = self.snapshot(prices=[100000,101000,102000,103000,104000,105000])
        raw['lots'][4]['end'] = (self.now+timedelta(minutes=1)).isoformat()
        atomic_json(self.path,raw)
        row, = self.select(fee=0,undercut=0)['items']
        self.assertEqual(row['lots_count'],5)
        self.assertEqual(row['target'],105000)
        self.assertEqual(row['expires_at'],raw['lots'][4]['end'])

    def test_best_profit_can_be_a_smaller_set_and_median_is_used_without_next_lot(self):
        self.snapshot(prices=[50000,149999],amounts=[1,1000])
        row, = self.select()['items']
        self.assertEqual((row['lots_count'],row['target']),(1,148499))
        self.snapshot(prices=[100000,105000,110000])
        row, = self.select()['items']
        self.assertEqual((row['lots_count'],row['target']),(3,150000))

    def test_buy_and_sell_estimate_days_and_profit_per_day_without_extra_filters(self):
        self.snapshot()
        for direction,opened in [('buy',None),('sell',[self.purchase(quantity=20)])]:
            row, = self.select(direction,opened)['items']
            self.assertEqual(row['activity'],6)
            self.assertEqual(row['lots_ahead'],0)
            self.assertAlmostEqual(row['expected_days'],1/6)
            self.assertAlmostEqual(row['profit_per_day'],row['profit']*6)
        row = {'target':110,'activity':2,'profit':300}
        sale_pace(row,[{'unit_price':100},{'unit_price':105},{'unit_price':110}])
        self.assertEqual((row['lots_ahead'],row['expected_days'],row['profit_per_day']), (2,1.5,200))

    def test_missing_activity_has_unknown_days_and_still_passes_existing_filters(self):
        self.snapshot()
        market = market_snapshot(self.path,lambda _:True,self.now)
        market['activity_recent'] = 0
        with patch('trade_selection.market_snapshot',return_value=market):
            for direction,opened in [('buy',None),('sell',[self.purchase()])]:
                row, = self.select(direction,opened)['items']
                self.assertIsNone(row['expected_days'])
                self.assertIsNone(row['profit_per_day'])
                self.assertTrue(row['low_resale'])

    def test_per_day_sort_unknown_last_and_existing_sort_modes_unchanged(self):
        rows = [dict(item={'id':str(i),'name':str(i)},profit=profit,roi=roi,activity=activity,profit_per_day=pace)
                for i,(profit,roi,activity,pace) in enumerate([(1000,10,0,None),(100,50,2,200),(500,20,5,100)])]
        for mode,expected in [('profit',['0','2','1']),('roi',['1','2','0']),
                              ('activity',['2','1','0']),('per_day',['1','2','0'])]:
            self.assertEqual([r['item']['id'] for r in ordered(rows,mode)],expected)
        self.assertEqual(filters({})['order'],'profit')
        self.assertEqual(filters({'order':'per_day'})['order'],'per_day')

    def test_choose_per_day_keeps_zero_activity_rows_at_end_in_both_modes(self):
        self.snapshot()
        known = market_snapshot(self.path,lambda _:True,self.now)
        unknown = dict(known,item=dict(self.item,id='unknownactivity'),activity_recent=0)
        other_path = self.root/'data/market/RU-unknownactivity.json'
        other_path.write_bytes(self.path.read_bytes())
        def markets(path, *_):
            return unknown if path==other_path else known
        positions = [self.purchase(),dict(self.purchase(),id='position2',item=unknown['item'])]
        with patch('trade_selection.market_snapshot',side_effect=markets):
            for direction,opened in [('buy',None),('sell',positions)]:
                result = self.select(direction,opened,order='per_day')
                self.assertEqual(len(result['items']),2)
                self.assertEqual(result['items'][-1]['item']['id'],'unknownactivity')
                self.assertIsNone(result['items'][-1]['profit_per_day'])

    def test_undercut_applies_only_if_competitor_strictly_limits_target_in_both_modes(self):
        self.snapshot(prices=[50000,100000],amounts=[1,1000],median=101000)
        buy, = self.select()['items']
        self.assertEqual((buy['lots_count'],buy['target']),(1,99000))
        self.assertEqual(buy['profit'],44050)

    def test_sell_competitor_undercut_and_median_limit_use_journal_commission(self):
        purchase = dict(self.purchase(quantity=2,fee=10),buy_price='10000')
        self.snapshot(prices=[100000,150000])
        row, = self.select('sell',[purchase],fee=50)['items']
        self.assertEqual((row['target'],row['commission'],row['profit']),(99000,19800,158200))
        self.snapshot(prices=[150000,160000])
        row, = self.select('sell',[purchase])['items']
        self.assertEqual(row['target'],150000)
        self.snapshot(prices=[])
        row, = self.select('sell',[purchase])['items']
        self.assertEqual(row['target'],150000)

    def test_undercut_bounds_default_and_whole_target(self):
        self.assertEqual(filters({})['undercut'],1)
        self.snapshot(prices=[50000,100001],amounts=[1,1000],median=101000)
        row, = self.select(undercut=1.5)['items']
        self.assertEqual(row['target'],98500)
        for value in (-1,11,'NaN',True):
            with self.assertRaises(LabError):filters({'undercut':value})
        self.assertEqual(filters({'undercut':0})['undercut'],0)
        self.assertEqual(filters({'undercut':10})['undercut'],10)

    def test_low_resale_marks_regular_and_sample_size_without_changing_eligibility(self):
        self.snapshot()
        market = market_snapshot(self.path,lambda _:True,self.now)
        for regular,activity,expected in [(True,12,False),(False,12,True),(True,9,True)]:
            annotated = dict(market,regular=regular,activity_recent=activity,history_complete=False)
            row = base_row(annotated,True)
            row.update(profit=1000,roi=10,investment=100)
            self.assertEqual(row['low_resale'],expected)
            self.assertIn('История за 48 ч получена частично',row['warnings'])
            self.assertTrue(eligible(row,filters({'minimum':0,'min_return':0})))
            with patch('trade_selection.market_snapshot',return_value=annotated):
                result = self.select()
                self.assertEqual(len(result['items']),1)
                self.assertEqual(result['items'][0]['target'],150000)
                self.assertEqual(len(result['rare']),int(not regular))
                sell, = self.select('sell',[dict(self.purchase(),buy_price='10000')])['items']
                self.assertEqual(sell['low_resale'],expected)

    def test_market_assistant_entry_uses_new_fields_without_writing_snapshots_or_journal(self):
        self.snapshot()
        state = State(self.root)
        self.addCleanup(state.close)
        before = self.path.read_bytes()
        result = state.assistant_view({'mode':'trade-selection','direction':'buy','minimum':0,'min_return':0,'order':'per_day'})
        row, = result['items']
        self.assertEqual(row['lots_count'],3)
        self.assertIn('profit_per_day',row)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertFalse(state.trades.path.exists())


if __name__ == '__main__':
    unittest.main()
