"""Fast-path, progressive publication, cache and honest liquidity regression fixtures."""
from copy import deepcopy
from datetime import datetime,timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from analysis import analyze,measure_method,historical_trade_plan,history_window
from app import State
from liquidity import observed_turnover
from market import Cancelled,atomic_json,stamp
from test_prices_042 import fixture


ITEM={'id':'fixture','name':'Тестовый предмет','group':'device'}
SETTINGS={'days':90,'fee':5,'min_return':10}


class ProgressiveAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.snapshot,_=fixture(20)
        atomic_json(Path(self.tmp.name)/'data/market/RU-fixture.json',
                    {'item':ITEM,'snapshot':self.snapshot,'lots':[],'settings':SETTINGS})
        self.state.credentials=('fixture','fixture','https://eapi.stalzone.com')
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def test_default_analysis_makes_no_game_requests_and_publishes_before_ai(self):
        def explanation(report,stop):
            self.assertEqual(self.state.report['processing']['phase'],'ai')
            self.assertEqual(self.state.report['trade_plan']['target'],100)
            saved=json.loads((Path(self.tmp.name)/'results/reports/RU-fixture.json').read_text())
            self.assertEqual(saved['processing']['phase'],'ai')
            self.assertEqual(len(self.state.reports),1)
            return {'status':'disabled'}
        with patch.object(self.state,'auction',side_effect=AssertionError('Analysis must not fetch game data')), \
             patch('analysis.measure_method',return_value={'error':'fixture unavailable'}), \
             patch.object(self.state.ai,'explain',side_effect=explanation):
            self.state.analysis({'id':'fixture'})
        self.assertEqual(self.state.report['processing']['phase'],'done')
    def test_prices_are_readable_while_model_is_blocked(self):
        entered,release=threading.Event(),threading.Event()
        def slow(*args):
            entered.set()
            if not release.wait(3):raise AssertionError('Test did not release model')
            return {'error':'fixture unavailable'}
        try:
            with patch('analysis.measure_method',side_effect=slow),patch.object(self.state.ai,'explain',return_value={'status':'disabled'}):
                self.state.start(lambda:self.state.analysis({'id':'fixture'}))
                self.assertTrue(entered.wait(2));view=self.state.view()
                self.assertTrue(view['job']['busy']);self.assertEqual(view['report']['trade_plan']['target'],100)
                self.assertEqual(view['report']['processing']['phase'],'models')
                release.set();self.state.worker.join(3)
                self.assertFalse(self.state.job['busy'])
        finally:release.set()
    def test_slow_ai_does_not_hide_completed_local_report(self):
        entered,release=threading.Event(),threading.Event()
        def slow(*args):
            entered.set();release.wait(3);return {'status':'disabled'}
        try:
            with patch('analysis.measure_method',return_value={'error':'fixture unavailable'}),patch.object(self.state.ai,'explain',side_effect=slow):
                self.state.start(lambda:self.state.analysis({'id':'fixture'}))
                self.assertTrue(entered.wait(2));self.assertEqual(self.state.view()['report']['processing']['phase'],'ai')
                self.assertIsNotNone(self.state.report['trade_plan']['entry'])
                release.set();self.state.worker.join(3)
        finally:release.set()
    def test_cancellation_retains_early_prices_and_clears_running_indicator(self):
        entered=threading.Event()
        def cancellable(*args):
            entered.set();self.state.stop.wait(3);raise Cancelled('Synthetic stop')
        with patch('analysis.measure_method',side_effect=cancellable):
            self.state.start(lambda:self.state.analysis({'id':'fixture'}))
            self.assertTrue(entered.wait(2));self.state.stop.set();self.state.worker.join(3)
        self.assertEqual(self.state.report['processing']['phase'],'stopped')
        self.assertEqual(self.state.report['trade_plan']['target'],100)
        self.assertNotEqual(self.state.report['ai']['status'],'pending')
    def test_model_failure_retains_early_results_with_error_phase(self):
        with patch('analysis.measure_method',side_effect=RuntimeError('Synthetic failure')):
            with self.assertRaises(RuntimeError):self.state.analysis({'id':'fixture'})
        self.assertEqual(self.state.report['processing']['phase'],'error')
        self.assertEqual(self.state.report['trade_plan']['target'],100)
    def test_progressive_snapshots_do_not_mutate_prior_publications(self):
        snapshots=[]
        def measured(*args):return {'method':args[2],'error':'fixture unavailable'}
        with patch('analysis.measure_method',side_effect=measured):
            analyze(self.tmp.name,ITEM,self.snapshot,[],SETTINGS,threading.Event(),lambda _:None,publish=snapshots.append)
        self.assertEqual([len(x['methods']) for x in snapshots],[0,1,2])
    def test_interrupted_report_loaded_after_restart_is_not_permanently_running(self):
        with patch('analysis.measure_method',side_effect=RuntimeError('fixture')):
            with self.assertRaises(RuntimeError):self.state.analysis({'id':'fixture'})
        p=Path(self.tmp.name)/'results/reports/RU-fixture.json';data=json.loads(p.read_text());data['processing']['phase']='models';atomic_json(p,data)
        self.state.show_report({'id':'fixture'})
        self.assertEqual(self.state.report['processing']['phase'],'stopped')


class ForecastCacheTests(unittest.TestCase):
    @patch.dict('sys.modules', {'psutil':SimpleNamespace(Process=lambda pid:SimpleNamespace(memory_info=lambda:SimpleNamespace(rss=0),cpu_times=lambda:SimpleNamespace(user=0,system=0)),Error=RuntimeError)})
    def test_same_series_reuses_completed_model_without_spawning_worker(self):
        with tempfile.TemporaryDirectory() as root:
            today=datetime.now().date()
            series=[{'date':(today-timedelta(days=35-i)).isoformat(),'price':100+i} for i in range(35)]
            first=measure_method(root,series,'median',threading.Event(),lambda _:None)
            self.assertNotIn('error',first)
            with patch('analysis.subprocess.Popen',side_effect=AssertionError('Worker must be cached')):
                second=measure_method(root,series,'median',threading.Event(),lambda _:None)
            self.assertTrue(second['cache_hit']);self.assertEqual(first['forecast'],second['forecast'])
            changed=deepcopy(series);changed[-1]['price']+=10
            with patch('analysis.subprocess.Popen',side_effect=AssertionError('History changed')):
                with self.assertRaisesRegex(AssertionError,'History changed'):
                    measure_method(root,changed,'median',threading.Event(),lambda _:None)
    def test_stop_is_respected_even_when_a_cache_might_exist(self):
        stop=threading.Event();stop.set()
        with self.assertRaises(Cancelled):measure_method('.',[],'median',stop,lambda _:None)


class TurnoverTests(unittest.TestCase):
    def test_market_frequency_is_not_forced_to_one_day_of_own_waiting(self):
        snap,prepared=fixture(20)
        plan=historical_trade_plan(history_window(prepared,snap),SETTINGS)
        self.assertIsNone(plan['holding_days']);self.assertEqual(plan['turnover']['sales_per_day'],1)
    def test_high_and_low_volume_have_different_observed_turnover(self):
        base={'days':10,'covered_days':10,'sales':[{'amount':1}]*10}
        high=deepcopy(base);high['sales']*=100
        self.assertEqual(observed_turnover(base)['sales_per_day'],1)
        self.assertEqual(observed_turnover(high)['sales_per_day'],100)
        self.assertIsNone(observed_turnover(high)['own_sale_days'])
    def test_units_and_transactions_remain_separate(self):
        r=observed_turnover({'days':10,'covered_days':10,'sales':[{'amount':20}]*10})
        self.assertEqual(r['sales_per_day'],1);self.assertEqual(r['units_per_day'],20)
    def test_missing_coverage_does_not_create_false_inter_trade_intervals(self):
        today=datetime.now().astimezone()
        rows=[{'time':(today-timedelta(days=i)).isoformat(),'amount':1} for i in range(7)]
        r=observed_turnover({'days':30,'covered_days':7,'sales':rows})
        self.assertEqual(r['sales_per_day'],1);self.assertNotIn('gap_median_hours',r)
    def test_different_item_prices_are_not_replaced_by_one_shared_plan(self):
        plans=[]
        for price in (100,500):
            snap,p=fixture(20,price);plans.append(historical_trade_plan(history_window(p,snap),SETTINGS))
        self.assertEqual([x['target'] for x in plans],[100,500])


if __name__=='__main__':unittest.main()
