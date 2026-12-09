"""Fresh revalidation, stale-card lifecycle and an independent second-channel queue."""
import json,tempfile,threading,unittest
from datetime import datetime,timedelta
from unittest.mock import Mock,patch
from app import State
from inventory_boost import InventoryBoost
from market import API_BASES,LabError,UTC,atomic_json
import test_boost_restart_0429 as fixture
from test_history_refresh_0411 import fresh_snapshot,live_reply


class RevalidationTests(unittest.TestCase):
    def setUp(self):
        fixture.BoostTests.setUp(self)
        fixture.BoostTests.sample(self,300000,60)
        fixture.BoostTests.sample(self,300000,0)
        self.key='RU:boostfixture'
    def write(self,price=300000,**kw):
        self.now+=timedelta(seconds=30)
        raw=json.loads(self.path.read_text());raw['item']['scanned']=self.now.isoformat();raw['snapshot']['downloaded']=self.now.isoformat()
        for lot in raw['lots']:lot['unit_price']=price
        raw.update(kw);atomic_json(self.path,raw);return raw
    def recheck(self):return self.boost.revalidate(self.key,self.root,self.book,lambda _:True,self.now)
    def test_retained_card_updates_prices_time_and_quantity_without_sound(self):
        self.write(400000);self.book['open'][0]['quantity']=1
        self.assertEqual(self.recheck()['status'],'kept')
        row,=self.boost.alerts
        self.assertEqual((row['price'],row['growth'],row['quantity']),(400000,300,1))
        self.assertEqual(row['checked_at'],self.now.isoformat());self.assertEqual(self.boost.alert_count,1);self.assertEqual(self.notify.call_count,1)
    def test_return_of_cheap_lot_removes_old_card_and_preserves_daily_dedup(self):
        last=self.boost.records[self.key]['last_alert'];self.write(100000)
        self.assertEqual(self.recheck()['status'],'removed');self.assertEqual(self.boost.alerts,[])
        self.assertEqual(self.boost.records[self.key]['last_alert'],last)
    def test_no_current_buyouts_removes_card(self):
        self.write(lots=[]);self.assertEqual(self.recheck()['status'],'removed')
    def test_lost_sales_basis_removes_card(self):
        self.write(snapshot={'downloaded':self.now.isoformat(),'rows':[]});self.assertEqual(self.recheck()['status'],'removed')
    def test_increased_threshold_is_applied_to_existing_card(self):
        self.boost.configure({'threshold':300});self.write(300000);self.assertEqual(self.recheck()['status'],'removed')
    def test_sold_position_removes_card_without_reading_market(self):
        self.book['open']=[];self.path.unlink();self.assertEqual(self.recheck()['status'],'removed');self.assertFalse(self.boost.alerts)
    def test_unknown_snapshot_is_not_treated_as_proven_inactive(self):
        self.write(refresh_error={'message':'API unavailable'})
        with self.assertRaises(LabError):self.recheck()
        self.boost.mark_validation_error(self.key,'Не удалось проверить API')
        self.assertTrue(self.boost.alerts);self.assertIn('API',self.boost.alerts[0]['validation_error'])
    def test_successful_retry_clears_error_badge(self):
        self.boost.mark_validation_error(self.key,'Old error');self.write(400000);self.recheck()
        self.assertNotIn('validation_error',self.boost.alerts[0])
    def test_manual_recheck_works_when_background_boost_is_disabled(self):
        self.boost.configure({'enabled':False});self.write(400000);self.assertEqual(self.recheck()['status'],'kept');self.assertFalse(self.boost.enabled)
    def test_failed_save_preserves_previous_card(self):
        self.write(100000);before=json.loads(self.boost.path.read_text())
        with patch('inventory_boost.atomic_json',side_effect=OSError()),self.assertRaises(LabError):self.recheck()
        self.assertTrue(self.boost.alerts);self.assertEqual(json.loads(self.boost.path.read_text()),before)
    def test_background_checks_also_remove_inactive_cards(self):
        self.write(100000);self.assertEqual(self.boost.monitor(self.root,self.book,lambda _:True,self.now),0);self.assertFalse(self.boost.alerts)
    def test_reconfirmed_card_can_reappear_silently_within_daily_cooldown(self):
        self.write(100000);self.boost.monitor(self.root,self.book,lambda _:True,self.now)
        for _ in range(2):self.write(300000);self.boost.monitor(self.root,self.book,lambda _:True,self.now)
        self.assertEqual(len(self.boost.alerts),1);self.assertEqual(self.notify.call_count,1)
    def test_changed_market_variant_does_not_silently_replace_old_card(self):
        raw=self.write(400000)
        for lot in raw['lots']:lot['variant']='{"ptn":1}'
        for sale in raw['snapshot']['rows']:sale['additional']={'ptn':1}
        atomic_json(self.path,raw)
        self.assertEqual(self.recheck()['status'],'removed');self.assertEqual(self.notify.call_count,1)
    def test_unavailable_journal_is_not_treated_as_empty_inventory(self):
        book={'error':'Fixture read error','open':[]}
        self.assertEqual(self.boost.monitor(self.root,book,lambda _:True,self.now),0)
        with self.assertRaises(LabError):self.boost.revalidate(self.key,self.root,book,lambda _:True,self.now)
        self.assertEqual(len(self.boost.alerts),1)
    def test_expired_daily_card_can_be_detected_again_after_two_checks(self):
        expired=(self.now-timedelta(hours=25)).isoformat()
        self.boost.alerts[0]['time']=expired;self.boost.records[self.key]['last_alert']=expired
        for _ in range(2):self.write(300000);self.boost.monitor(self.root,self.book,lambda _:True,self.now)
        self.assertEqual(len(self.boost.alerts),1);self.assertEqual(self.notify.call_count,2)


class RecheckQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.state=State(self.temp.name);self.addCleanup(self.state.close)
        self.state.credentials=('101','synthetic-main',API_BASES[0]);self.state.secondary_credentials=('202','synthetic-second',API_BASES[0])
        self.state.boost.configure({'enabled':True});self.state.boost.notify=Mock();self.items=[{'id':key,'name':'Fixture '+key,'group':'other'} for key in ('rechecka','recheckb','recheckc')]
        self.positions={item['id']:self.state.trades.create(item,'RU',{'quantity':1,'buy_price':50000,'planned_price':300000,'fee':5}) for item in self.items}
        now=datetime.now(UTC)
        for ago in (60,0):
            for item in self.items:
                lots=[{'unit_price':300000,'total_price':300000,'amount':1,'variant':'{}','end':(now+timedelta(hours=2)).isoformat()}]
                atomic_json(self.path(item['id']),{'item':dict(item,scanned=(now-timedelta(seconds=ago)).isoformat()),'lots':lots,'snapshot':dict(fresh_snapshot(1,price=100000),downloaded=now.isoformat()),'settings':{}})
            book=self.state.trades.view();book['open'].sort(key=lambda r:r['item']['id'])
            self.state.boost.monitor(self.state.root,book,lambda _:True,now)
        self.assertEqual(len(self.state.boost.alerts),3)
        self.requests=[];self.prices={'rechecka':100000,'recheckb':400000,'recheckc':300000};outer=self
        class Fake:
            calls=0
            def get(self,region,key,*a,**kw):
                self.calls+=1;outer.requests.append(('lots',key,kw))
                price=outer.prices[key]
                if isinstance(price,Exception):raise price
                return live_reply(price=price)
            def history(self,region,key,*a,**kw):self.calls+=1;outer.requests.append(('history',key,kw));return fresh_snapshot(1,price=100000)
        patcher=patch.object(self.state,'secondary_api',side_effect=lambda *a,**kw:Fake());patcher.start();self.addCleanup(patcher.stop)
    def path(self,key):return self.state.root/'data/market'/('RU-'+key+'.json')
    def join(self):
        self.state.secondary_worker.join(4);self.assertFalse(self.state.secondary_worker.is_alive());self.assertFalse(self.state.boost_refresh['active'])
    def test_forced_api_refresh_prunes_updates_and_keeps_errors_distinct(self):
        self.prices['recheckc']=LabError('API fixture failed');before=self.state.trades.path.read_bytes();count=self.state.boost.alert_count
        with patch.object(self.state,'auction',side_effect=AssertionError('primary')),patch.object(self.state,'analysis',side_effect=AssertionError('models')):
            self.state.start_boost_recheck();self.join()
        self.assertEqual([r['status'] for r in self.state.boost_refresh['rows']],['removed','kept','error'])
        self.assertEqual([a['item']['id'] for a in self.state.boost.alerts],['recheckb','recheckc'])
        self.assertEqual(self.state.boost.alerts[0]['price'],400000);self.assertTrue(self.state.boost.alerts[1]['validation_error'])
        self.assertEqual(len(self.requests),5);self.assertTrue(all(kw['_fresh'] for kind,key,kw in self.requests if kind=='lots'))
        self.assertEqual(self.state.boost.alert_count,count);self.assertEqual(self.state.boost.notify.call_count,1);self.assertEqual(self.state.trades.path.read_bytes(),before)
    def test_primary_job_does_not_block_recheck(self):
        self.state.job['busy']=True
        with self.state.work_lock:self.state.start_boost_recheck();self.join()
        self.assertTrue(self.state.job['busy']);self.assertEqual(len(self.requests),6)
    def test_simultaneous_manual_batches_are_rejected(self):
        self.state.market_refresh['active']=True
        with self.assertRaises(LabError):self.state.start_boost_recheck()
        self.state.market_refresh['active']=False;self.state.boost_refresh['active']=True
        with self.assertRaises(LabError):self.state.start_market_refresh({'scope':'inventory'})
        self.state.boost_refresh['active']=False
    def test_cancel_waiting_queue_does_not_fetch_or_delete_unchecked_cards(self):
        with self.state.secondary_lock:
            self.state.start_boost_recheck();self.state.secondary_stop.set();self.join()
        self.assertFalse(self.requests);self.assertEqual(len(self.state.boost.alerts),3)
        self.assertTrue(all(r['status']=='cancelled' for r in self.state.boost_refresh['rows']))
    def test_sold_while_waiting_is_removed_without_api_request(self):
        with self.state.secondary_lock:
            self.state.start_boost_recheck();self.state.trades.remove(self.positions['rechecka'],True)
        self.join();self.assertFalse(any(key=='rechecka' for kind,key,kw in self.requests));self.assertEqual(self.state.boost_refresh['rows'][0]['status'],'removed')
    def test_watch_gets_turn_between_rechecked_items(self):
        with patch.object(self.state.watch,'check_due_once') as watch:
            self.state.start_boost_recheck();self.join();self.assertEqual(watch.call_count,3)
    def test_auth_failure_cancels_rest_without_erasing_their_cards(self):
        self.prices['rechecka']=LabError('API 401')
        self.state.start_boost_recheck();self.join()
        self.assertEqual([r['status'] for r in self.state.boost_refresh['rows']],['error','cancelled','cancelled'])
        self.assertEqual(len(self.state.boost.alerts),3);self.assertEqual(len(self.requests),1)
    def test_disabled_boost_can_be_rechecked_and_api_error_can_be_retried(self):
        self.state.boost.configure({'enabled':False});self.prices['recheckc']=LabError('API failed')
        self.state.start_boost_recheck();self.join()
        self.prices['recheckc']=400000;self.state.start_boost_recheck();self.join()
        self.assertTrue(all(r['status']=='kept' for r in self.state.boost_refresh['rows']));self.assertTrue(all('validation_error' not in a for a in self.state.boost.alerts))


if __name__=='__main__':unittest.main()
