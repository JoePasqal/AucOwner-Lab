"""No game API and no OS notifications: synthetic monitoring fixtures only."""
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import State
from market import Cancelled, LabError, RequestGate, UTC, variant
from watchlist import Watchlist, limits, matching_lots
from windows_notifications import WindowsNotifications, short_text


def row(ident='one', total=1000, amount=10, extra=None, seconds=3600):
    return {'id': ident, 'buyoutPrice': total, 'amount': amount,
            'endTime': (datetime.now(UTC)+timedelta(seconds=seconds)).isoformat(),
            'startTime': '2026-10-01T00:00:00Z', 'additional': extra or {}}


class Notices:
    def __init__(self): self.messages=[]
    def status(self): return {'supported': True, 'ready': True, 'error': ''}
    def notify(self, title, body): self.messages.append((title, body)); return True


class FakeAPI:
    def __init__(self, pages, stop=None): self.pages=pages; self.calls=0; self.requests=[]; self.stop=stop
    def get(self, *args, **kwargs):
        self.requests.append((args, kwargs)); self.calls+=1
        value=self.pages[min(self.calls-1,len(self.pages)-1)]
        if isinstance(value,Exception): raise value
        if callable(value): return value(self.stop)
        return value


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.notices=Notices(); self.apis=[]
        self.pages=[{'lots':[row()], 'total':1}]
        self.allowed=lambda item:item['id']!='banned'
        def factory(stop, budget):
            api=FakeAPI(self.pages,stop); self.apis.append(api); return api
        self.factory=factory
        self.watch=Watchlist(self.tmp.name,factory,self.allowed,threading.Lock(),self.notices)
        self.key=self.watch.add({'id':'crab','name':'КРАБ','group':'containers'},'RU')

    def tearDown(self): self.watch.shutdown(); self.tmp.cleanup()

    def enable(self, payload=None, key=None):
        with patch('watchlist.threading.Thread'):
            self.watch.start(key or self.key, payload or {'max_unit':100, 'max_total':1000})

    def test_add_does_not_start_thread_or_make_api_requests(self):
        self.assertIsNone(self.watch.thread); self.assertEqual(self.apis,[])
        self.assertFalse(self.watch.view()['rules'][0]['enabled'])

    def test_prices_and_quantity_must_match_together_and_expired_or_bid_only_lots_are_ignored(self):
        rule={'params':limits({'max_unit':100,'max_total':1500,'min_amount':2,'max_amount':10})}
        rows=[row(),row('expensive',1100,10),row('too-many',500,20),row('expired',50,2,seconds=-1),row('no-buyout',0,2)]
        self.assertEqual(len(matching_lots(rows,rule)),1)
        rule['params']=limits({'min_amount':10})
        self.assertEqual(len(matching_lots([row()],rule)),1)

    def test_exact_variant_filters_and_ignores_seller_names(self):
        rule={'params':limits({'max_unit':100,'use_variant':True}), 'variant':variant({'ptn':15})}
        rows=[row('right',100,1,{'ptn':15,'sellerName':'PRIVATE'}),row('wrong',100,1,{'ptn':0})]
        result=matching_lots(rows,rule)
        self.assertEqual(len(result),1); self.assertNotIn('PRIVATE',json.dumps(result))

    def test_alert_once_per_lot_and_new_id_triggers_another(self):
        self.enable(); self.watch.check(self.key); self.watch.check(self.key)
        self.assertEqual(len(self.notices.messages),1)
        self.pages[0]={'lots':[row('second')], 'total':1}
        self.watch.check(self.key)
        self.assertEqual(len(self.notices.messages),2)
        self.assertEqual(len(self.watch.view()['alerts']),2)

    def test_both_signals_use_one_scan_and_different_filters(self):
        self.pages[0] = {'lots':[row('regular', 1200, 10), row('cheap', 300, 5),
                                 row('expired', 1, 1, seconds=-1), row('bid-only', 0, 1)], 'total':4}
        self.enable({'price_direction':'above', 'max_unit':110, 'min_amount':10,
                     'max_total':1200, 'minimum_alert_price':60})
        self.watch.check(self.key)
        self.assertEqual(self.apis[-1].calls, 1)
        regular, minimum = self.watch.view()['alerts']
        self.assertEqual((regular['kind'], regular['lot']['unit_price']), ('new_lots', 120))
        self.assertEqual((minimum['kind'], minimum['lot']['unit_price'], minimum['threshold']), ('minimum_price', 60, 60))
        self.assertEqual(self.watch.view()['rules'][0]['observed_minimum'], 60)
        (_, body), = self.notices.messages
        self.assertIn('Новых лотов: 1', body)
        self.assertIn('Минимум 60 ₽/шт.', body)
        self.assertTrue(regular['windows_accepted'] and minimum['windows_accepted'])

    def test_minimum_only_rearms_after_rise_and_survives_restart(self):
        payload = {'lot_alert':False, 'minimum_alert_price':100}
        self.enable(payload)
        self.watch.check(self.key)
        saved = Watchlist(self.tmp.name,self.factory,self.allowed,threading.Lock(),self.notices)
        with patch('watchlist.threading.Thread'): saved.start(self.key, payload)
        for price in (90, 120, 95):
            self.pages[0] = {'lots':[row(str(price), price, 1)], 'total':1}
            saved.check(self.key)
        self.assertEqual([a['lot']['unit_price'] for a in saved.view()['alerts']], [100, 95])
        saved.shutdown()

    def test_minimum_uses_requested_variant_and_all_received_pages(self):
        self.watch.add({'id':'crab','name':'КРАБ'}, 'RU', selected_variant=variant({'ptn':15}))
        self.pages[:] = [{'lots':[row('other-variant', 10, 1), row('single', 105, 1, {'ptn':15})], 'total':3},
                         {'lots':[row('stack', 700, 10, {'ptn':15})], 'total':3}]
        self.enable({'lot_alert':False, 'minimum_alert_price':80, 'use_variant':True})
        self.watch.check(self.key)
        alert, = self.watch.view()['alerts']
        self.assertEqual(alert['lot']['unit_price'], 70)
        self.assertEqual(self.apis[-1].calls, 2)

    def test_partial_above_threshold_does_not_rearm_minimum(self):
        self.enable({'lot_alert':False, 'minimum_alert_price':100, 'pages':1})
        self.watch.check(self.key)
        self.pages[0] = {'lots':[row('high', 200, 1)], 'total':2}
        self.watch.check(self.key)
        self.pages[0] = {'lots':[row('cheap', 90, 1)], 'total':1}
        self.watch.check(self.key)
        self.assertEqual(len(self.notices.messages), 1)

    def test_editing_minimum_does_not_resend_regular_signal(self):
        self.enable()
        self.watch.check(self.key)
        self.enable({'max_unit':100, 'max_total':1000, 'minimum_alert_price':110})
        self.watch.check(self.key)
        self.assertEqual([a['kind'] for a in self.watch.view()['alerts']], ['new_lots', 'minimum_price'])

    def test_alert_remains_in_history_if_windows_rejects_it(self):
        self.enable()
        with patch.object(self.notices, 'notify', return_value=False) as notify:
            self.watch.check(self.key)
            self.watch.check(self.key)
        notify.assert_called_once()
        alert, = json.loads(self.watch.path.read_text())['alerts']
        self.assertFalse(alert['windows_accepted'])
        self.assertEqual(alert['lot']['unit_price'], 100)

    def test_persistence_restores_rules_paused_and_preserves_dedup(self):
        self.enable(); self.watch.check(self.key)
        saved=Watchlist(self.tmp.name,self.factory,self.allowed,threading.Lock(),self.notices)
        self.assertFalse(saved.view()['rules'][0]['enabled']); self.assertIsNone(saved.thread)
        with patch('watchlist.threading.Thread'):saved.start(self.key,{'max_unit':100,'max_total':1000})
        saved.check(self.key)
        self.assertEqual(len(self.notices.messages),1)
        saved.shutdown()

    def test_changed_parameters_reset_dedup_but_pause_restart_keeps_it(self):
        self.enable(); self.watch.check(self.key); self.watch.pause(self.key); self.enable(); self.watch.check(self.key)
        self.assertEqual(len(self.notices.messages),1)
        self.enable({'max_unit':101,'max_total':1000}); self.watch.check(self.key)
        self.assertEqual(len(self.notices.messages),2)

    def test_link_preference_alone_does_not_repeat_seen_lot_alerts(self):
        self.pages[:]=[{'lots':[row(total=100,amount=1)],'total':1}]
        self.enable({'max_unit':100,'max_total':100,'max_total_linked':True});self.watch.check(self.key)
        self.enable({'max_unit':100,'max_total':100,'max_total_linked':False});self.watch.check(self.key)
        self.assertEqual(len(self.notices.messages),1)

    def test_repeated_pages_stop_without_double_matches_or_unbounded_requests(self):
        self.pages[:]=[{'lots':[row()], 'total':500}]
        # Pagination fixture explicitly allows stacks; the default linked cap now equals 100.
        self.enable({'pages':5,'max_unit':100,'max_total':0,'max_total_linked':False}); self.watch.check(self.key)
        api=self.apis[-1]
        self.assertEqual(api.calls,2)
        self.assertEqual(self.watch.view()['rules'][0]['matching_count'],1)
        self.assertIn('повторило',self.watch.view()['rules'][0]['note'])
        for args,params in api.requests:
            self.assertEqual(args[2],'lots'); self.assertEqual(params['limit'],200)
            self.assertEqual(params['additional'],'true'); self.assertTrue(params['_fresh'])

    def test_pause_cancels_current_check_and_prevents_late_alert(self):
        entered=threading.Event()
        def block(stop):
            entered.set(); stop.wait(2); raise Cancelled('Stopped')
        self.pages[:]=[block]; self.enable()
        thread=threading.Thread(target=self.watch.check,args=(self.key,)); thread.start()
        self.assertTrue(entered.wait(1)); self.watch.pause(self.key); thread.join(2)
        self.assertFalse(thread.is_alive()); self.assertEqual(self.notices.messages,[])

    def test_rate_limit_sets_global_backoff_and_auth_error_pauses_all(self):
        self.pages[:]=[LabError('Лимит API (429).')]; self.enable(); self.watch.check(self.key)
        self.assertGreater(self.watch.backoff_until,time.monotonic()); self.assertIsNotNone(self.watch.view()['retry_at'])
        self.pages[:]=[LabError('API отказало (401).')]; self.watch.check(self.key)
        self.assertEqual(self.watch.view()['active'],0)
        self.assertEqual(self.apis[-1].calls,1)

    def test_excluded_rules_cannot_be_added_or_started(self):
        with self.assertRaises(LabError):self.watch.add({'id':'banned','name':'blocked'},'RU')
        self.watch.allowed=lambda x:False
        with self.assertRaises(LabError):self.enable()
        self.assertEqual(self.apis,[])

    def test_regions_have_separate_rules_and_limit_is_bounded(self):
        second=self.watch.add({'id':'crab','name':'КРАБ'},'EU')
        self.assertNotEqual(second,self.key)
        for i in range(18):self.watch.add({'id':'item'+str(i),'name':'item'},'RU')
        with self.assertRaises(LabError):self.watch.add({'id':'overflow','name':'item'},'RU')

    def test_invalid_limits_are_rejected(self):
        for payload in ({'interval':1},{'pages':6},{'max_unit':float('nan')},{'min_amount':5,'max_amount':2},
                        {'min_amount':1.5},{'lot_alert':False},{'minimum_alert_price':-1}):
            with self.assertRaises(LabError):limits(payload)

    def test_failed_poll_does_not_create_sales_or_notifications(self):
        self.pages[:]=[LabError('Network error')]; self.enable(); self.watch.check(self.key)
        self.assertEqual(self.notices.messages,[])
        self.assertEqual(self.watch.view()['alerts'],[])
        self.assertFalse((Path(self.tmp.name)/'data/history-archive').exists())

    def test_monitor_waits_for_manual_work_without_querying(self):
        self.watch.work_lock.acquire()
        self.watch.rules[self.key].update(enabled=True,params=limits({'max_unit':100}),next_due=0)
        thread=threading.Thread(target=self.watch._loop); thread.start()
        self.watch.closing.wait(.05); self.watch.closing.set(); self.watch.wake.set(); thread.join(1)
        self.watch.work_lock.release()
        self.assertEqual(self.apis,[])

    def test_no_keys_or_raw_metadata_in_view_or_disk(self):
        self.pages[:]=[{'lots':[row(extra={'sellerName':'PRIVATE_SELLER','ptn':5})],'total':1}]
        self.enable(); self.watch.check(self.key)
        text=self.watch.path.read_text()+json.dumps(self.watch.view())
        self.assertNotIn('PRIVATE_SELLER',text)
        self.assertNotIn('Client-Secret',text)

    def test_catalog_change_disables_newly_excluded_rule(self):
        self.enable()
        self.watch.allowed=lambda x:False
        self.watch.refresh_policy('RU',{'items':[]})
        self.assertEqual(self.watch.view()['active'],0)


class WatchIntegrationTests(unittest.TestCase):
    def test_notification_status_follows_shell_result_not_message_queue(self):
        notifier = WindowsNotifications()
        notifier.thread = threading.current_thread()
        notifier.ready.set()
        notifier.hwnd = 1
        with patch('windows_notifications.os', SimpleNamespace(name='nt')):
            for accepted in (False, True):
                def post(hwnd, message, request_id, unused):
                    threading.Thread(target=notifier._deliver_pending,
                                     args=(request_id, lambda title, body: accepted),
                                     daemon=True).start()
                    return True
                notifier.post = post
                self.assertIs(notifier.notify('Тест', 'Новый лот'), accepted)
                self.assertEqual(bool(notifier.status()['error']), not accepted)
            notifier.post = lambda *args: False
            self.assertFalse(notifier.notify('Тест', 'Новый лот'))
        self.assertEqual(notifier.pending, {})

    def test_watch_has_independent_cadence_and_token_cache_from_primary(self):
        with tempfile.TemporaryDirectory() as folder:
            state=State(folder); state.credentials=('1234','synthetic-only','https://eapi.stalzone.com')
            state.secondary_credentials=('5678','second-synthetic','https://eapi.stalzone.com')
            first=state.auction({'request_budget':2});second=state.watch_api(threading.Event(),2)
            self.assertIsNot(first.gate,second.gate);self.assertIsNot(first.token_cache,second.token_cache)
            self.assertEqual((first.client_id,second.client_id),('1234','5678'))
            state.close()

    def test_native_text_is_truncated_by_windows_utf16_units(self):
        value=short_text('😀'*100+'long',63)
        self.assertLessEqual(len(value.encode('utf-16-le')),126)

    def test_gate_honors_cancel(self):
        gate=RequestGate(); stop=threading.Event();stop.set()
        with self.assertRaises(Cancelled):gate.wait(stop)


if __name__=='__main__':unittest.main()
