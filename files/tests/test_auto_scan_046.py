"""Deterministic loop scheduling and paper API fixtures, never actual game requests."""
from datetime import datetime,timedelta
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from auto_scan import CategoryScanner
from app import State,valid_settings
from market import UTC,LabError,RequestGate,stamp
from storage import MarketEvidence

ITEMS=[{'id':x,'name':x} for x in ('a','b','c')]
SCOPE={'region':'RU','group':'armor','name':'Броня'}


def until(condition,seconds=3):
    limit=time.monotonic()+seconds
    while time.monotonic()<limit:
        if condition():return
        time.sleep(.005)
    raise AssertionError('Condition did not become true')


class SchedulingTests(unittest.TestCase):
    def test_priority_then_original_remainder_without_duplicate_in_same_cycle(self):
        calls=[];first=threading.Event();release=threading.Event()
        def scan(key,settings,stop):
            calls.append(key)
            if len(calls)==1:first.set();release.wait(2)
        auto=CategoryScanner(scan,threading.Lock(),lambda:False)
        try:
            auto.start(ITEMS,{},SCOPE,cycle_pause=30)
            self.assertTrue(first.wait(2));auto.enqueue([ITEMS[2],ITEMS[2]])
            release.set();until(lambda:len(calls)>=3)
            auto.stop();until(lambda:not auto.view()['active'])
            self.assertEqual(calls,['a','c','b'])
        finally:release.set();auto.shutdown()
    def test_last_item_is_followed_by_first_in_next_cycle(self):
        calls=[];holder={}
        def scan(key,settings,stop):
            calls.append(key)
            if len(calls)==4:holder['auto'].stop()
        auto=CategoryScanner(scan,threading.Lock(),lambda:False);holder['auto']=auto
        try:
            auto.start(ITEMS[:2],{},SCOPE,cycle_pause=.01)
            until(lambda:len(calls)==4)
            self.assertEqual(calls,['a','b','a','b'])
        finally:auto.shutdown()
    def test_manual_task_wait_blocks_auto_until_released(self):
        busy=threading.Event();busy.set();calls=[]
        auto=CategoryScanner(lambda key,*_:calls.append(key),threading.Lock(),busy.is_set)
        try:
            auto.start(ITEMS,{},SCOPE)
            time.sleep(.1);self.assertEqual(calls,[])
            busy.clear();auto.wake.set();until(lambda:bool(calls));auto.stop()
        finally:auto.shutdown()
    def test_work_lock_prevents_parallel_auto_requests(self):
        lock=threading.Lock();lock.acquire();calls=[]
        auto=CategoryScanner(lambda key,*_:calls.append(key),lock,lambda:False)
        try:
            auto.start(ITEMS,{},SCOPE);time.sleep(.1);self.assertEqual(calls,[])
            lock.release();auto.wake.set();until(lambda:bool(calls));auto.stop()
        finally:
            if lock.locked():
                # Only release the lock we hold at the beginning; callbacks are immediate.
                pass
            auto.shutdown()
    def test_stop_cancels_in_flight_operation_and_drops_priority(self):
        active=threading.Event();ended=threading.Event();calls=[]
        def scan(key,settings,stop):active.set();calls.append(key);stop.wait(2);ended.set()
        auto=CategoryScanner(scan,threading.Lock(),lambda:False)
        try:
            auto.start(ITEMS,{},SCOPE);self.assertTrue(active.wait(2));auto.enqueue([ITEMS[2]])
            auto.stop();self.assertTrue(ended.wait(2));until(lambda:not auto.view()['active'])
            self.assertEqual(calls,['a']);self.assertEqual(auto.view()['queued'],0)
        finally:auto.shutdown()
    def test_active_item_is_not_queued_for_an_unnecessary_duplicate(self):
        active=threading.Event();release=threading.Event()
        def scan(*_):active.set();release.wait(2)
        auto=CategoryScanner(scan,threading.Lock(),lambda:False)
        try:
            auto.start(ITEMS,{},SCOPE);active.wait(2);auto.enqueue([ITEMS[0]])
            self.assertEqual(auto.view()['queued'],0)
        finally:release.set();auto.shutdown()
    def test_cannot_start_two_simultaneous_loops(self):
        auto=CategoryScanner(lambda *_:None,threading.Lock(),lambda:True)
        try:
            auto.start(ITEMS,{},SCOPE)
            with self.assertRaises(LabError):auto.start(ITEMS,{},SCOPE)
        finally:auto.shutdown()
    def test_auth_failure_stops_without_polling_next_item(self):
        calls=[]
        def scan(key,*_):calls.append(key);raise LabError('API 401')
        auto=CategoryScanner(scan,threading.Lock(),lambda:False)
        try:
            auto.start(ITEMS,{},SCOPE);until(lambda:not auto.view()['enabled'])
            self.assertEqual(calls,['a'])
        finally:auto.shutdown()
    def test_rate_limit_defers_all_requests_and_retries_same_item(self):
        calls=[];deferred=[];holder={}
        def scan(key,*_):
            calls.append(key)
            if len(calls)==1:raise LabError('Лимит API 429')
            holder['auto'].stop()
        auto=CategoryScanner(scan,threading.Lock(),lambda:False,deferred.append);holder['auto']=auto
        try:
            auto.start(ITEMS,{},SCOPE);until(lambda:bool(auto.view()['retry_at']))
            self.assertEqual(deferred,[60]);self.assertEqual(calls,['a'])
            with auto.lock:auto.retry_until=0
            auto.wake.set();until(lambda:len(calls)==2)
            self.assertEqual(calls,['a','a'])
        finally:auto.shutdown()
    def test_settings_are_restricted_to_one_history_page_and_one_item(self):
        captured=[]
        auto=CategoryScanner(lambda key,settings,stop:captured.append(settings),threading.Lock(),lambda:False)
        try:
            auto.start(ITEMS,{'pages':200,'item_limit':40,'request_budget':300},SCOPE)
            until(lambda:bool(captured));auto.stop()
            self.assertEqual((captured[0]['pages'],captured[0]['item_limit'],captured[0]['request_budget']),(1,1,12))
        finally:auto.shutdown()


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.item={'id':'a','name':'A','group':'armor'};self.other={'id':'b','name':'B','group':'weapon'}
        self.state.index={'items':[self.item,self.other]};self.state.active_group='armor'
        self.state.evidence=MarketEvidence(self.tmp.name,'RU')
        for item in (self.item,self.other):self.state.evidence.observe(item['id'],sales=True)
        self.state.refresh_catalog_page();self.state.credentials=('123','SYNTHETIC_SECRET','https://eapi.stalzone.com')
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def fake(self,lots,total):
        class Fake:
            calls=0
            def get(self,*args,**kwargs):self.calls+=1;return {'lots':lots,'total':total}
            def history(self,*args,**kwargs):self.calls+=1;return {'rows':[],'notes':[],'downloaded':stamp(),'all_history_complete':True}
        return Fake()
    def test_auto_scan_never_invokes_models_or_ai(self):
        self.state.auto.scope=SCOPE
        with patch.object(self.state,'auction',return_value=self.fake([],0)),patch.object(self.state,'analysis',side_effect=AssertionError('No analysis')),patch.object(self.state.ai,'explain',side_effect=AssertionError('No AI')):
            self.state.auto_scan_one('a',valid_settings({'pages':1}),threading.Event())
        self.assertEqual(self.state.items[0]['market_status'],'absent')
    def test_absence_filters_and_bids_have_distinct_labels(self):
        end=(datetime.now(UTC)+timedelta(days=1)).isoformat()
        for lots,total,params,status in [([],0,{},'absent'),([],10,{},'unconfirmed'),([{'amount':1,'startPrice':100,'endTime':end}],1,{},'no_buyout'),([{'amount':1,'buyoutPrice':100,'endTime':end}],1,{'max_price':50},'filtered')]:
            with patch.object(self.state,'auction',return_value=self.fake(lots,total)):
                self.state.scan(dict(params,ids=['a']))
            self.assertEqual(self.state.items[0]['market_status'],status)
    def test_background_base_category_keeps_working_while_other_category_is_visible(self):
        self.state.active_group='weapon';self.state.refresh_catalog_page();self.state.auto.scope=SCOPE
        with patch.object(self.state,'auction',return_value=self.fake([],0)):
            self.state.auto_scan_one('a',valid_settings({}),threading.Event())
        self.assertEqual([x['id'] for x in self.state.items],['b'])
        self.state.active_group='armor';self.state.refresh_catalog_page()
        self.assertEqual(self.state.items[0]['market_status'],'absent')
    def test_background_factory_shares_gate_but_has_its_own_stop_event(self):
        stop=threading.Event();api=self.state.auction(valid_settings({}),stop=stop,background=True)
        self.assertIs(api.gate,self.state.api_gate);self.assertIs(api.stop,stop)
    def test_main_manual_job_counters_are_not_overwritten_by_background_scan(self):
        self.state.auto.scope=SCOPE;self.state.job.update(busy=True,total=99,done=10,calls=45)
        with patch.object(self.state,'auction',return_value=self.fake([],0)):
            self.state.auto_scan_one('a',valid_settings({}),threading.Event())
        self.assertEqual((self.state.job['total'],self.state.job['done'],self.state.job['calls']),(99,10,45))
    def test_controller_does_not_auto_resume_after_process_restart(self):
        second=State(self.tmp.name)
        try:self.assertFalse(second.auto.view()['enabled'])
        finally:second.close()


if __name__=='__main__':unittest.main()
