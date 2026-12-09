"""Manual refresh queue: shared API slot, stale-data failures and stock scope."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from app import State
from market import LabError, Cancelled, atomic_json, stamp, UTC
from market_assistant import market_snapshot
from test_history_refresh_0411 import fresh_snapshot, live_reply, SETTINGS


def until(check):
    end=time.monotonic()+4
    while time.monotonic()<end:
        if check():return
        time.sleep(.005)
    raise AssertionError('Timed out')


class SelectionRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.state=State(self.tmp.name);self.addCleanup(self.state.close)
        self.state.credentials=('1','test-secret','https://fixture.invalid');self.state.secondary_credentials=('2','test-secret-second','https://fixture.invalid')
        self.items=[{'id':key,'name':'Item '+key,'group':'other'} for key in ('a','b','c')]
        self.state.index={'items':copy.deepcopy(self.items)}
        self.requests=[];outer=self
        class Fake:
            def __init__(self):self.calls=0
            def get(self,region,key,*args,**kwargs):
                self.calls+=1;outer.requests.append(('lots',region,key,kwargs));return live_reply(price=100)
            def history(self,region,key,*args,**kwargs):
                self.calls+=1;outer.requests.append(('history',region,key,{}));return fresh_snapshot(20,price=200)
        self.fake=Fake
        self.patcher=patch.object(self.state,'secondary_api',side_effect=lambda *a,**k:Fake());self.patcher.start();self.addCleanup(self.patcher.stop)
        self.model=patch.object(self.state,'analysis',side_effect=AssertionError('No heavy analysis'));self.model.start();self.addCleanup(self.model.stop)
        self.ai=patch.object(self.state.ai,'explain',side_effect=AssertionError('No AI'));self.ai.start();self.addCleanup(self.ai.stop)
        for item in self.items:
            atomic_json(self.path(item['id']),{'item':dict(item,scanned=stamp()),'snapshot':fresh_snapshot(20,price=200),'lots':[],'settings':SETTINGS})
    def path(self,key):return self.state.root/'data'/'market'/f'RU-{key}.json'
    def start(self,**kw):self.state.start_market_refresh({'region':'RU','scope':'shown','ids':['a'],**kw})
    def join(self):
        self.state.secondary_worker.join(4);self.assertFalse(self.state.secondary_worker.is_alive())
        self.assertFalse(self.state.job['busy']);self.assertFalse(self.state.market_refresh['active'])
    def trade(self,item,region='RU'):
        return self.state.trades.create(item,region,{'quantity':1,'buy_price':50,'planned_price':150,'fee':5})
    def test_shown_deduplicates_and_fetches_both_endpoints_without_models(self):
        self.start(ids=['a','a','b']);self.join()
        self.assertEqual([(x[0],x[2]) for x in self.requests],[('lots','a'),('history','a'),('lots','b'),('history','b')])
        self.assertTrue(all(x[3]['_fresh'] for x in self.requests if x[0]=='lots'))
        self.assertEqual(len(self.requests),4)
        self.assertTrue(all(x['status']=='updated' and x.get('checked') and x.get('sales_checked') for x in self.state.market_refresh['rows']))
    def test_inventory_includes_unrated_dedupes_batches_and_excludes_other_region(self):
        self.trade(self.items[0]);self.trade(self.items[0]);self.trade(self.items[1]);self.trade(self.items[2],'EU');self.path('b').unlink()
        before=self.state.trades.path.read_bytes()
        self.start(scope='inventory');self.join()
        self.assertEqual({r['id'] for r in self.state.market_refresh['rows']},{'a','b'})
        self.assertEqual(before,self.state.trades.path.read_bytes());self.assertTrue(self.path('b').exists())
    def test_empty_scope_invalid_ids_region_and_hidden_items_rejected_before_api(self):
        for payload in ({'ids':[]},{'ids':['../a']},{'ids':'a'},{'region':'EU'},{'scope':'oops'},{'scope':'inventory'}):
            with self.assertRaises(LabError):self.start(**payload)
        with patch.object(self.state,'catalog_allowed',return_value=False):
            with self.assertRaises(LabError):self.start()
        self.assertEqual(self.requests,[])
    def test_no_credentials_or_concurrent_manual_job(self):
        self.state.secondary_credentials=None
        with self.assertRaises(LabError):self.start()
        self.state.secondary_credentials=('2','xxxxxxxx','x');self.state.market_refresh['active']=True
        with self.assertRaises(LabError):self.start()
        self.state.market_refresh['active']=False
    def test_lots_failure_preserves_timestamps_and_excludes_stale_numeric_recommendation(self):
        before=json.loads(self.path('a').read_text())
        with patch.object(self.state,'secondary_api',side_effect=LabError('API недоступен')):
            self.start();self.join()
        raw=json.loads(self.path('a').read_text());self.assertEqual(raw['item']['scanned'],before['item']['scanned'])
        self.assertEqual(raw['snapshot'],before['snapshot']);self.assertIn('refresh_error',raw)
        self.assertIsNone(market_snapshot(self.path('a'),lambda _:True,__import__('datetime').datetime.now(UTC)))
        self.assertEqual(self.state.market_refresh['rows'][0]['status'],'error')
    def test_one_failure_does_not_block_remaining_items_and_retry_clears_failure(self):
        original=self.state.refresh_analysis
        def refresh(payload,**kwargs):
            if payload['id']=='a':raise LabError('Нет соединения')
            return original(payload,**kwargs)
        with patch.object(self.state,'refresh_analysis',side_effect=refresh):self.start(ids=['a','b']);self.join()
        self.assertEqual([r['status'] for r in self.state.market_refresh['rows']],['error','updated'])
        self.start();self.join();self.assertNotIn('refresh_error',json.loads(self.path('a').read_text()))
    def test_history_failure_is_not_reported_as_fully_updated(self):
        fake=self.fake();fake.history=lambda *a,**k:(_ for _ in ()).throw(LabError('История недоступна'))
        with patch.object(self.state,'secondary_api',return_value=fake):self.start();self.join()
        raw=json.loads(self.path('a').read_text());self.assertIn('refresh_error',raw)
        self.assertTrue(any(n.startswith('История не обновилась') for n in raw['snapshot']['notes']))
        self.assertEqual(self.state.market_refresh['rows'][0]['status'],'error')
    def test_cancel_after_first_item_preserves_completed_results(self):
        original=self.state.refresh_analysis
        def refresh(*a,**k):
            result=original(*a,**k);self.state.secondary_stop.set();return result
        with patch.object(self.state,'refresh_analysis',side_effect=refresh):self.start(ids=['a','b']);self.join()
        self.assertEqual([r['status'] for r in self.state.market_refresh['rows']],['updated','cancelled'])
        self.assertEqual(len(self.requests),2)
    def test_cancel_while_waiting_for_slot_does_not_touch_snapshots(self):
        self.state.secondary_lock.acquire()
        try:
            self.start(ids=['a','b']);self.state.secondary_stop.set();self.join()
            self.assertEqual(self.requests,[]);self.assertTrue(all(r['status']=='cancelled' for r in self.state.market_refresh['rows']))
        finally:self.state.secondary_lock.release()
    def test_auth_failure_stops_remaining_queue(self):
        with patch.object(self.state,'secondary_api',side_effect=LabError('API 401')):self.start(ids=['a','b']);self.join()
        self.assertEqual([r['status'] for r in self.state.market_refresh['rows']],['error','cancelled'])
    def test_secondary_refresh_and_watch_run_while_primary_scanner_is_busy(self):
        events=[];entered=threading.Event();release=threading.Event()
        def auto(item,settings,stop):
            events.append('auto-'+item)
            if item=='a':entered.set();release.wait(3)
        self.state.auto.scan_one=auto
        original=self.state.refresh_analysis
        def refresh(payload,**kw):events.append('refresh-'+payload['id']);return original(payload,**kw)
        def watch():
            self.assertTrue(self.state.secondary_lock.locked());self.assertFalse(self.state.watch.manual_busy());events.append('watch')
        with patch.object(self.state,'refresh_analysis',side_effect=refresh),patch.object(self.state.watch,'check_due_once',side_effect=watch):
            self.state.auto.start(self.items,{}, {'region':'RU'},cycle_pause=60);self.assertTrue(entered.wait(2))
            generation=self.state.auto.generation
            self.start(ids=['b','c']);self.join()
            self.assertEqual(events[:5],['auto-a','watch','refresh-b','watch','refresh-c'])
            self.assertTrue(self.state.auto.active);self.assertEqual(self.state.auto.generation,generation)
            release.set();until(lambda:'auto-c' in events)

    def test_due_watch_selection_respects_backoff_and_picks_oldest(self):
        watch=self.state.watch
        for item in self.items[:2]:
            key=watch.add(item,'RU');watch.rules[key].update(enabled=True,next_due=0 if item['id']=='b' else time.monotonic()-1)
        with patch.object(watch,'check') as check:
            with self.state.secondary_lock:watch.check_due_once()
            self.assertEqual(check.call_args.args[0],watch.key('RU','b'))
            watch.backoff_until=time.monotonic()+30
            with self.state.secondary_lock:watch.check_due_once()
            self.assertEqual(check.call_count,1)

    def test_unexpected_watch_error_defers_rule_without_aborting_refresh(self):
        key=self.state.watch.add(self.items[0],'RU');self.state.watch.rules[key].update(enabled=True,next_due=0)
        with patch.object(self.state.watch,'check',side_effect=RuntimeError('Synthetic notification error')):
            self.start();self.join()
        self.assertEqual(self.state.market_refresh['rows'][0]['status'],'updated')
        self.assertGreater(self.state.watch.rules[key]['next_due'],time.monotonic())
