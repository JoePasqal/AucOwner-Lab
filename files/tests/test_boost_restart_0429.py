"""Inventory price jumps, repeat protection, queue restarts and purchase analysis."""
import json,tempfile,threading,time,unittest
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import Mock,patch
from app import State
from inventory_boost import InventoryBoost
from market import UTC,LabError,Cancelled,atomic_json
from opportunity_scanner import OpportunityScanner
from trade_selection import filters


def until(check):
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        if check():return
        time.sleep(.005)
    raise AssertionError('Worker did not resume')


class BoostTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.notify=Mock();self.boost=InventoryBoost(self.root,self.notify);self.boost.configure({'enabled':True});self.now=datetime.now(UTC)
        self.item={'id':'boostfixture','name':'Test boost','group':'other'}
        self.book={'open':[{'item':self.item,'region':'RU','quantity':2,'buy_price':'10'}]}
        self.path=self.root/'data/market/RU-boostfixture.json'
    def sample(self,price,ago,offers=2,**extra):
        snapshot={'downloaded':self.now.isoformat(),'notes':[],'rows':[{'price':100000,'amount':1,'time':(self.now-timedelta(hours=i+1)).isoformat(),'additional':{}} for i in range(6)]}
        raw={'snapshot':snapshot,'item':dict(self.item,scanned=(self.now-timedelta(seconds=ago)).isoformat()),'settings':{},'lots':[{'unit_price':price+i,'amount':1,'end':(self.now+timedelta(hours=2)).isoformat()} for i in range(offers)]}
        raw.update(extra);atomic_json(self.path,raw)
        return self.boost.monitor(self.root,self.book,lambda _:True,self.now)
    def seed(self):self.assertEqual(self.sample(100000,120),0)
    def test_two_fresh_confirmations_emit_opportunity_sound_and_popup(self):
        self.seed();self.assertEqual(self.sample(300000,60),0);self.assertEqual(self.sample(300000,0),1)
        self.notify.assert_called_once();self.assertEqual(self.notify.call_args.kwargs,{'sound_kind':'opportunities'})
        alert,=self.boost.view(self.book,lambda _:True)['alerts']
        self.assertEqual((alert['baseline'],alert['price'],alert['growth'],alert['quantity']),(100000,300000,200,2))
    def test_purchase_cost_does_not_replace_market_baseline(self):
        empty={'downloaded':self.now.isoformat(),'rows':[]}
        self.assertEqual(self.sample(300000,60,snapshot=empty),0);self.assertEqual(self.sample(300000,0,snapshot=empty),0)
        self.notify.assert_not_called()
    def test_identical_snapshot_cannot_confirm_twice(self):
        self.seed();self.sample(300000,0);self.assertEqual(self.sample(300000,0),0);self.notify.assert_not_called()
    def test_older_snapshot_does_not_replace_newer_observation(self):
        self.seed();before=json.loads(self.boost.path.read_text())
        self.sample(300000,240)
        self.assertEqual(json.loads(self.boost.path.read_text()),before)
    def test_short_spike_disappearing_resets_confirmation(self):
        self.seed();self.sample(300000,60);self.sample(100000,30);self.sample(300000,0,offers=1);self.notify.assert_not_called()
    def test_small_change_and_stale_or_filtered_snapshots_are_ignored(self):
        self.seed();self.sample(140000,60);self.sample(140000,0)
        self.sample(300000,500);self.sample(300000,300)
        self.sample(300000,30,refresh_error={'message':'failed'})
        self.sample(300000,0,settings={'max_price':500000})
        self.notify.assert_not_called()
    def test_repeat_protection_and_baseline_survive_restart(self):
        self.seed();self.sample(300000,60);self.sample(300000,30)
        self.boost=InventoryBoost(self.root,self.notify);self.sample(300000,0)
        self.assertEqual(self.notify.call_count,1)
        self.assertEqual(self.boost.alert_count,1)
    def test_sold_removed_or_hidden_items_leave_monitor_and_visible_alerts(self):
        self.seed();self.sample(300000,60);self.sample(300000,30)
        self.book['open']=[];self.assertEqual(self.boost.candidates(self.book,lambda _:True),[])
        self.assertEqual(self.boost.view(self.book,lambda _:True)['alerts'],[])
        self.sample(500000,0);self.assertEqual(self.notify.call_count,1)
    def test_duplicate_batches_are_one_item_with_remaining_quantity(self):
        self.book['open'].append(dict(self.book['open'][0],quantity=3))
        self.assertEqual(len(self.boost.candidates(self.book,lambda _:True)),1)
        self.seed();self.sample(300000,60);self.sample(300000,0)
        self.assertEqual(self.boost.alerts[0]['quantity'],5)
        self.book['open'][0]['quantity']=1
        self.assertEqual(self.boost.view(self.book,lambda _:True)['alerts'][0]['quantity'],4)
    def test_region_isolation(self):
        self.seed();self.book['open'][0]['region']='EU'
        self.sample(300000,60);self.sample(300000,0);self.notify.assert_not_called()
    def test_disabled_mode_does_not_scan_and_settings_round_trip(self):
        self.boost.configure({'enabled':False,'threshold':100});self.assertTrue(self.boost.stop_event.is_set())
        self.assertEqual(self.boost.candidates(self.book,lambda _:True),[])
        restored=InventoryBoost(self.root,self.notify);self.assertFalse(restored.enabled);self.assertEqual(restored.threshold,100)
        for p in [{'threshold':0},{'threshold':12.3},{'threshold':'NaN'},{'enabled':'false'}]:
            with self.assertRaises(LabError):self.boost.configure(p)
        self.boost.configure({'enabled':True});self.assertFalse(self.boost.stop_event.is_set())
    def test_save_failure_does_not_lose_pending_alert_and_can_retry(self):
        self.seed();self.sample(300000,60)
        with patch('inventory_boost.atomic_json',side_effect=OSError()),self.assertRaises(LabError):self.sample(300000,0)
        self.notify.assert_not_called();self.assertEqual(self.boost.alert_count,0)
        self.assertEqual(self.sample(300000,0),1);self.assertEqual(self.notify.call_count,1)
    def test_history_older_than_day_cannot_trigger(self):
        stale={'downloaded':(self.now-timedelta(days=1)).isoformat(),'rows':[]}
        self.sample(300000,60,snapshot=stale);self.sample(300000,0,snapshot=stale);self.notify.assert_not_called()


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
    def worker(self,refresh,busy=lambda:False,**kw):
        worker=OpportunityScanner(self.tmp.name,threading.Lock(),refresh,Mock(return_value=0),Mock(),busy,Mock(),**kw)
        self.addCleanup(worker.shutdown);return worker
    def test_stop_start_repeatedly_uses_fresh_cancel_event_and_resumes(self):
        calls=[];worker=self.worker(lambda item,region,stop:calls.append(stop))
        for n in range(3):
            worker.start([{'id':'test','name':'Test'}],'RU',filters({}));until(lambda:len(calls)>n)
            self.assertFalse(calls[-1].is_set());worker.stop();until(lambda:not worker.active)
        self.assertTrue(all(e.is_set() for e in calls))
    def test_start_during_manual_refresh_queues_and_runs_when_slot_returns(self):
        busy=threading.Event();busy.set();calls=[];worker=self.worker(lambda *a:calls.append(a),busy.is_set)
        worker.start([{'id':'test','name':'Test'}],'RU',filters({}));self.assertTrue(worker.enabled)
        self.assertIn('ждёт',worker.view()['message']);self.assertFalse(calls)
        busy.clear();worker.wake.set();until(lambda:bool(calls))
    def test_cancelled_old_request_cannot_disable_restarted_search(self):
        entered=threading.Event();release=threading.Event();calls=[]
        def refresh(item,region,stop):
            calls.append(stop)
            if len(calls)==1:entered.set();release.wait(2);raise LabError('API 401')
        worker=self.worker(refresh);items=[{'id':'test','name':'Test'}]
        worker.start(items,'RU',filters({}));self.assertTrue(entered.wait(1));worker.stop();worker.start(items,'RU',filters({}));release.set()
        until(lambda:len(calls)==2);self.assertTrue(worker.enabled);self.assertEqual(worker.checked,1)
    def test_inventory_scan_runs_with_buy_search_stopped(self):
        calls=[];event=threading.Event()
        worker=self.worker(lambda *a:calls.append(a),inventory_candidates=lambda:[{'id':'held','name':'Held','region':'EU'}],inventory_stop=lambda:event)
        worker.launch();until(lambda:bool(calls));self.assertFalse(worker.enabled)
        self.assertEqual((calls[0][0]['id'],calls[0][1]),('held','EU'));self.assertIs(calls[0][2],event)


class PurchaseAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.state=State(self.tmp.name);self.addCleanup(self.state.close)
        self.item={'id':'purchasefixture','name':'Purchased','group':'other'}
        self.key=self.state.trades.create(self.item,'EU',{'quantity':1,'buy_price':100,'planned_price':200,'fee':5})
    def test_missing_market_snapshot_fetches_on_primary_with_purchase_region(self):
        with patch.object(self.state,'refresh_analysis') as refresh:self.state.trade_analysis({'purchase_id':self.key,'region':'RU','id':'wrong'})
        self.assertEqual(refresh.call_args.args[0]['region'],'EU');self.assertEqual(refresh.call_args.args[0]['id'],self.item['id']);self.assertEqual(refresh.call_args.kwargs,{'known_item':self.item})
    def test_saved_snapshot_goes_directly_to_analysis(self):
        atomic_json(self.state.root/'data/market/EU-purchasefixture.json',{})
        with patch.object(self.state,'analysis') as analysis,patch.object(self.state,'refresh_analysis') as refresh:self.state.trade_analysis({'purchase_id':self.key})
        self.assertEqual(analysis.call_args.args[0]['region'],'EU');refresh.assert_not_called()
    def test_closed_purchase_is_rejected(self):
        self.state.trades.remove(self.key,True)
        with self.assertRaises(LabError):self.state.trade_analysis({'purchase_id':self.key})


if __name__=='__main__':unittest.main()
