"""Partial observations and explicit refresh. Synthetic data, no live API requests."""
from copy import deepcopy
from datetime import datetime,timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from analysis import analyze,history_window,historical_trade_plan,recent_activity
from app import State
from explain_facts import build_briefing
from market import Cancelled,LabError,UTC,atomic_json,normalize_lots,prepare_series,stamp,variant
from storage import HistoryArchive,snapshot_interval
from test_history_oauth_variants import Scripted

ITEM={'id':'wjr9d','name':'Глушитель Salvo 12','group':'attachment'}
SETTINGS={'days':90,'fee':5,'min_return':10}

def fresh_snapshot(count=200,price=1600000,amount=1,additional=None):
    now=datetime.now(UTC)
    return {'downloaded':stamp(),'notes':[],'received_count':count,'all_history_complete':False,
            'rows':[{'time':(now-timedelta(seconds=30*i+10)).isoformat(),
                     'price':price*amount,'amount':amount,'additional':additional or {}}
                    for i in range(count)]}

def live_reply(price=1690000,additional=None):
    return {'total':3,'lots':[{'buyoutPrice':price+i*10000,'amount':1,
            'additional':additional or {},'endTime':(datetime.now(UTC)+timedelta(days=1)).isoformat()} for i in range(3)]}

class PartialHistoryTests(unittest.TestCase):
    def test_first_partial_day_is_retained_for_observations_but_not_model(self):
        now=datetime(2026,11,3,20,tzinfo=UTC)
        s={'downloaded':now.isoformat(),'rows':[{'time':(now-timedelta(hours=1)).isoformat(),'price':100,'amount':1}]}
        p=prepare_series(s,[],SETTINGS,now)
        self.assertEqual(len(p['sales']),1);self.assertEqual(p['daily'],[]);self.assertEqual(p['series'],[])

    def test_200_fresh_sales_produce_price_plan_without_fake_long_forecast(self):
        s=fresh_snapshot()
        with tempfile.TemporaryDirectory() as root,patch('analysis.measure_method',return_value={'error':'Synthetic short sample'}):
            s=HistoryArchive(root,'RU',ITEM['id']).merge(s)
            r=analyze(root,ITEM,s,normalize_lots(live_reply()['lots']),SETTINGS,threading.Event(),lambda _:None)
        self.assertEqual(r['recent_activity']['records'],200);self.assertEqual(r['series_days'],0)
        self.assertEqual(r['trade_plan']['target'],1600000);self.assertEqual(r['trade_plan']['entry'],1381818)
        self.assertTrue(r['trade_plan']['recent_sample']);self.assertIsNone(r['trade_plan']['holding_days'])
        self.assertTrue(all(x['price'] is None for x in r['future_prices']))
        self.assertTrue(r['intraday']);self.assertEqual(sum(x['sales'] for x in r['intraday']),200)
        self.assertIsNone(r['trade_plan']['turnover']['sales_per_day'])

    def test_recent_sample_uses_unit_prices_and_preserves_record_unit_distinction(self):
        s=fresh_snapshot(count=20,price=100,amount=10);p=prepare_series(s,[],SETTINGS)
        plan=historical_trade_plan(history_window(p,s),SETTINGS)
        self.assertEqual((plan['target'],plan['records'],plan['units']),(100,20,200))

    def test_nine_rows_remain_visible_without_claiming_price_plan(self):
        s=fresh_snapshot(9);p=prepare_series(s,[],SETTINGS)
        activity,hours=recent_activity(p,s)
        self.assertEqual(activity['records'],9);self.assertTrue(hours)
        self.assertEqual(historical_trade_plan(history_window(p,s),SETTINGS)['status'],'unavailable')

    def test_old_partial_rows_do_not_supply_a_fresh_price_plan(self):
        s=fresh_snapshot()
        for row in s['rows']:row['time']=(datetime.now(UTC)-timedelta(days=4)).isoformat()
        s['coverage_unreliable']=True
        self.assertIsNone(history_window(prepare_series(s,[],SETTINGS),s)['days'])

    def test_nonmatching_live_variant_does_not_hide_received_history_or_mix_prices(self):
        s=fresh_snapshot(additional={'ptn':0});lots=normalize_lots(live_reply(additional={'ptn':5})['lots'])
        p=prepare_series(s,lots,SETTINGS)
        self.assertEqual(len(p['sales']),200);self.assertEqual(p['lots'],[])
        self.assertEqual(p['variant_audit']['selection'],'most_observed_history_without_matching_lots')
        self.assertEqual(p['variant'],variant({'ptn':0}))

    def test_manual_variant_does_not_fall_back_silently(self):
        s=fresh_snapshot(additional={'ptn':0})
        p=prepare_series(s,[],dict(SETTINGS,variant=variant({'ptn':5})))
        self.assertEqual(p['sales'],[]);self.assertEqual(p['variant_audit']['selection'],'manual')

    def test_short_sample_briefing_retains_missing_attribute_warning(self):
        b=build_briefing({'item':ITEM,'downloaded':stamp(),'variant':'{}',
          'trade_plan':{'recent_sample':True,'entry':80,'target':100,'records':200,'units':200}})
        self.assertIn('200',b['why']);self.assertIn('частичная',b['risk']);self.assertIn('заточки',b['risk'])

class IrregularPageTests(unittest.TestCase):
    def test_unordered_page_keeps_observations_without_claiming_complete_days(self):
        rows=fresh_snapshot(20)['rows'];rows.reverse()
        api=Scripted(lambda p:{'total':20,'prices':rows})
        s=api.history('RU','wjr9d',90,5)
        self.assertEqual(len(s['rows']),20);self.assertEqual(s['stop_reason'],'unordered_page')
        self.assertTrue(s['coverage_unreliable']);self.assertEqual(snapshot_interval(s),[])
        self.assertLessEqual(api.calls,2)

    def test_one_invalid_date_does_not_discard_other_199_sales(self):
        rows=fresh_snapshot()['rows'];rows[50]['time']='invalid'
        s=Scripted(lambda p:{'total':200,'prices':rows}).history('RU','wjr9d',90,5)
        self.assertEqual(len(s['rows']),199);self.assertEqual(s['stop_reason'],'invalid_dates')
        self.assertEqual(snapshot_interval(s),[])
        self.assertEqual(len(prepare_series(s,[],SETTINGS)['sales']),199)

    def test_archive_keeps_unreliable_observations_without_full_coverage(self):
        s=fresh_snapshot();s['coverage_unreliable']=True
        with tempfile.TemporaryDirectory() as root:
            merged=HistoryArchive(root,'RU','wjr9d').merge(s)
        self.assertEqual(len(merged['rows']),200);self.assertEqual(merged['coverage_intervals'],[])

class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.state=State(self.root)
        self.path=self.root/'data/market/RU-wjr9d.json'
        self.old=fresh_snapshot(20,price=1500000)
        self.old['downloaded']=(datetime.now(UTC)-timedelta(hours=1)).isoformat()
        atomic_json(self.path,{'item':dict(ITEM,scanned=self.old['downloaded']),
                             'snapshot':self.old,'lots':[],'settings':SETTINGS})
        self.state.items=[dict(ITEM)]
        outer=self
        class Fake:
            calls=0
            def get(self,*args,**kwargs):
                self.calls+=1;outer.requests.append(('lots',args,kwargs));return live_reply()
            def history(self,*args,**kwargs):
                self.calls+=1;outer.requests.append(('history',args,kwargs));return fresh_snapshot()
        self.api=Fake();self.requests=[]
        self.auction_patch=patch.object(self.state,'auction',return_value=self.api);self.auction_patch.start()
        self.model_patch=patch('analysis.measure_method',return_value={'error':'Synthetic short sample'});self.model_patch.start()
        self.ai_patch=patch.object(self.state.ai,'explain',return_value={'status':'disabled'});self.ai_patch.start()
    def tearDown(self):
        self.ai_patch.stop();self.model_patch.stop();self.auction_patch.stop();self.state.close();self.tmp.cleanup()

    def test_refresh_fetches_lots_and_history_then_updates_card_cache_and_report(self):
        self.state.refresh_analysis({'id':'wjr9d'})
        raw=json.loads(self.path.read_text())
        self.assertEqual([x[0] for x in self.requests],['lots','history'])
        self.assertEqual(self.requests[1][1][:4],('RU','wjr9d',90,5))
        self.assertTrue(self.requests[0][2]['_fresh'])
        self.assertEqual(raw['lots'][0]['unit_price'],1690000)
        self.assertEqual(self.state.items[0]['best']['unit_price'],1690000)
        self.assertEqual(self.state.report['lots_downloaded'],raw['item']['scanned'])
        self.assertEqual(self.state.report['processing']['phase'],'done')
        self.assertEqual(self.state.report['recent_activity']['records'],220)
        self.assertTrue(self.state.card_results().path.exists())
        self.assertTrue((self.root/'results/reports/RU-wjr9d.json').exists())

    def test_manual_variant_and_clock_are_preserved_during_refresh(self):
        raw=json.loads(self.path.read_text());raw['settings']['variant']=variant({'ptn':5});atomic_json(self.path,raw)
        self.state.refresh_analysis({'id':'wjr9d','timezone':'Asia/Yekaterinburg','utc_offset_minutes':300})
        self.assertEqual(self.state.report['variant'],variant({'ptn':5}))
        self.assertEqual(self.state.report['settings']['utc_offset_minutes'],300)
        self.assertEqual(self.state.report['history_meta']['matching_sales'],0)

    def test_history_failure_preserves_old_timestamp_and_records_with_explicit_note(self):
        self.api.history=lambda *a,**k:(_ for _ in ()).throw(LabError('HTTP 429 synthetic'))
        self.state.refresh_analysis({'id':'wjr9d'})
        raw=json.loads(self.path.read_text())
        self.assertEqual(raw['snapshot']['downloaded'],self.old['downloaded'])
        self.assertEqual(raw['snapshot']['rows'],self.old['rows'])
        self.assertNotEqual(raw['item']['scanned'],self.old['downloaded'])
        self.assertTrue(any('История не обновилась' in n for n in self.state.report['history_notes']))

    def test_lots_failure_leaves_previous_data_intact(self):
        before=self.path.read_bytes()
        self.api.get=lambda *a,**k:(_ for _ in ()).throw(LabError('HTTP 503 synthetic'))
        with self.assertRaises(LabError):self.state.refresh_analysis({'id':'wjr9d'})
        self.assertEqual(self.path.read_bytes(),before);self.assertIsNone(self.state.report)

    def test_cancel_after_fetch_does_not_replace_cache(self):
        before=self.path.read_bytes();orig=self.api.history
        def stopped(*a,**k):
            result=orig(*a,**k);self.state.stop.set();return result
        self.api.history=stopped
        with self.assertRaises(Cancelled):self.state.refresh_analysis({'id':'wjr9d'})
        self.assertEqual(self.path.read_bytes(),before)

    def test_other_region_saved_report_refresh_does_not_change_current_catalog(self):
        other=self.root/'data/market/EU-wjr9d.json';other.write_bytes(self.path.read_bytes())
        self.state.refresh_analysis({'id':'wjr9d','region':'EU'})
        self.assertEqual(self.state.report['region'],'EU');self.assertEqual(self.state.region,'RU')
        self.assertEqual(self.requests[0][1][0],'EU');self.assertNotIn('best',self.state.items[0])
        self.assertEqual(json.loads(self.path.read_text())['snapshot']['downloaded'],self.old['downloaded'])
        self.assertTrue((self.root/'results/reports/EU-wjr9d.json').exists())

    def test_hidden_item_refresh_is_rejected_before_api(self):
        with self.assertRaises(LabError):self.state.refresh_analysis({'id':'qj2zk'})
        self.assertEqual(self.requests,[])

    def test_unknown_item_refresh_does_not_make_requests(self):
        with self.assertRaises(LabError):self.state.refresh_analysis({'id':'unknown'})
        self.assertEqual(self.requests,[])

if __name__=='__main__':unittest.main()
