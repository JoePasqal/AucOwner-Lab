"""Synthetic correctness tests; fixtures never enter the user's actual journal."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
import urllib.request, urllib.error
from unittest.mock import patch

from analysis import finish_report
from app import Handler, State, valid_settings
from market import UTC, LabError, stamp
from storage import MarketEvidence
from timing import purchase_timing
from trades import TradeBook

ITEM={'id':'fixture','name':'Контейнер тестовый','group':'container','category':'container','realm':'ru','path':'ru/items/container/fixture.json'}
PARAMS={'quantity':2,'buy_price':100,'planned_price':150,'fee':5}


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.book=TradeBook(self.tmp.name)
    def tearDown(self):self.tmp.cleanup()
    def test_purchase_fee_and_profit_are_calculated_per_whole_position(self):
        key=self.book.create(ITEM,'RU',PARAMS)
        row=self.book.view()['open'][0]
        self.assertEqual(row['id'],key)
        self.assertEqual(row['totals']['profit'],85)
        self.assertEqual(row['totals']['commission'],15)
        self.assertEqual(self.book.view()['summary']['realized_profit'],0)
    def test_clone_is_independent_and_keeps_item_prices_and_quantity(self):
        source=self.book.create(ITEM,'RU',PARAMS);clone=self.book.clone(source)
        self.assertNotEqual(source,clone)
        self.book.update(clone,dict(PARAMS,buy_price=120))
        self.assertEqual(self.book.positions[source]['buy_price'],'100.00')
        self.assertEqual(self.book.positions[clone]['quantity'],2)
    def test_actual_sale_moves_to_history_once_and_survives_restart(self):
        key=self.book.create(ITEM,'RU',PARAMS)
        self.book.sell(key,dict(PARAMS,sold_price=140))
        book=TradeBook(self.tmp.name);view=book.view()
        self.assertEqual(len(view['open']),0);self.assertEqual(len(view['history']),1)
        self.assertEqual(view['history'][0]['sold_price'],'140.00')
        self.assertEqual(view['summary']['realized_profit'],66)
        with self.assertRaises(LabError):book.sell(key,dict(PARAMS,sold_price=100))
        with self.assertRaises(LabError):book.clone(key)
    def test_actual_sale_requires_explicit_actual_price(self):
        key=self.book.create(ITEM,'RU',PARAMS)
        with self.assertRaises(LabError):self.book.sell(key,PARAMS)
        self.assertEqual(len(self.book.view()['open']),1)
    def test_fractional_money_uses_decimal_and_preserves_losses(self):
        key=self.book.create(ITEM,'RU',dict(PARAMS,quantity=3,buy_price='.10',planned_price='.10',fee=5))
        self.book.sell(key,dict(PARAMS,quantity=3,buy_price='.10',planned_price='.10',fee=5,sold_price='.10'))
        self.assertEqual(self.book.view()['history'][0]['totals']['profit'],-.02)
    def test_invalid_values_do_not_write_or_replace_any_position(self):
        key=self.book.create(ITEM,'RU',PARAMS);before=self.book.path.read_bytes()
        for params in (dict(PARAMS,quantity=1.5),dict(PARAMS,buy_price=-1),dict(PARAMS,fee=100),dict(PARAMS,planned_price='NaN'),dict(PARAMS,quantity=True)):
            with self.assertRaises(LabError):self.book.update(key,params)
            self.assertEqual(self.book.path.read_bytes(),before)
    def test_corrupt_journal_is_not_silently_overwritten(self):
        self.book.path.parent.mkdir(parents=True,exist_ok=True);self.book.path.write_text('broken')
        book=TradeBook(self.tmp.name)
        self.assertIsNotNone(book.view()['error'])
        with self.assertRaises(LabError):book.create(ITEM,'RU',PARAMS)
        self.assertEqual(book.path.read_text(),'broken')
    def test_failed_disk_save_does_not_mutate_in_memory_positions(self):
        key=self.book.create(ITEM,'RU',PARAMS)
        with patch('trades.atomic_json',side_effect=OSError('Synthetic disk failure')):
            with self.assertRaises(LabError):self.book.update(key,dict(PARAMS,buy_price=500))
        self.assertEqual(self.book.positions[key]['buy_price'],'100.00')
    def test_parallel_duplicate_sale_is_counted_only_once(self):
        key=self.book.create(ITEM,'RU',PARAMS);errors=[]
        def sell():
            try:self.book.sell(key,dict(PARAMS,sold_price=150))
            except LabError:errors.append(1)
        ts=[threading.Thread(target=sell) for _ in range(2)]
        for t in ts:t.start()
        for t in ts:t.join()
        self.assertEqual(len(errors),1);self.assertEqual(self.book.view()['summary']['realized_profit'],85)


def timed_rows(cheap=True,trend=False,days=14):
    rows=[];tz=timezone(timedelta(hours=5))
    for d in range(days):
        day=datetime(2026,10,1,tzinfo=tz)+timedelta(days=d)
        for hour in (6,7,12,13,18,19):
            price=(100+d*5) if trend else 100
            if cheap and hour in (6,7):price*=.8
            rows.append({'time':day.replace(hour=hour).astimezone(UTC).isoformat(),'price':price})
    return {'days':days,'sales':rows}


class TimingTests(unittest.TestCase):
    def test_repeated_cheap_window_uses_local_clock_and_paired_days(self):
        result=purchase_timing(timed_rows(),{'timezone':'Asia/Yekaterinburg','utc_offset_minutes':300})
        self.assertEqual(result['status'],'observed')
        self.assertEqual((result['best']['start_hour'],result['best']['end_hour']),(6,9))
        self.assertAlmostEqual(result['best']['discount_pct'],20)
        self.assertEqual(result['best']['paired_days'],14)
    def test_overall_trend_is_not_a_false_intraday_discount(self):
        self.assertEqual(purchase_timing(timed_rows(cheap=False,trend=True),{})['status'],'no_pattern')
    def test_one_lucky_day_never_produces_hour_recommendation(self):
        self.assertEqual(purchase_timing(timed_rows(days=1),{})['status'],'insufficient')
    def test_effect_only_in_first_half_is_rejected(self):
        period=timed_rows()
        for row in period['sales'][42:]:row['price']=100
        self.assertEqual(purchase_timing(period,{'utc_offset_minutes':300})['status'],'no_pattern')
    def test_timezone_fallback_is_explicit_when_database_is_unavailable(self):
        with patch('timing.ZoneInfo',side_effect=ValueError('Synthetic timezone missing')):
            result=purchase_timing(timed_rows(),{'timezone':'Asia/Yekaterinburg','utc_offset_minutes':300})
        self.assertEqual(result['timezone'],'UTC+05:00');self.assertTrue(result['fixed_offset_fallback'])
        self.assertEqual(result['best']['start_hour'],6)
    def test_different_period_dates_without_within_day_controls_do_not_create_pattern(self):
        rows=[]
        for i in range(20):
            for j in range(4):rows.append({'time':f'2026-10-{i+1:02d}T{6 if i<10 else 18:02d}:{j:02d}:00Z','price':80 if i<10 else 100})
        self.assertNotEqual(purchase_timing({'days':20,'sales':rows},{})['status'],'observed')
    def test_timezone_input_is_bounded_and_not_a_file_path(self):
        with self.assertRaises(LabError):valid_settings({'timezone':'../../etc/passwd'})
        with self.assertRaises(LabError):valid_settings({'utc_offset_minutes':1500})


class ValuationTests(unittest.TestCase):
    def report(self,prices=(200,80,100,1)):
        return {'lots':[{'unit_price':p} for p in prices], 'settings':{'fee':5,'min_return':10},
                'trade_plan':{'target':150,'entry':120},'series_days':14,'analyzed':stamp(),'methods':[]}
    def test_current_price_is_exact_median_of_three_cheapest_lots(self):
        report=finish_report(self.report())
        self.assertEqual(report['current_assessment']['current_price'],80)
        self.assertEqual(report['current_assessment']['prices'],[1,80,100])
        self.assertAlmostEqual(report['current_assessment']['net_profit'],62.5)
    def test_less_than_three_lots_does_not_pretend_to_have_three(self):
        report=finish_report(self.report([100,110]))
        self.assertEqual(report['current_assessment']['status'],'unavailable')
        self.assertNotIn('current_price',report['current_assessment'])
    def test_expensive_current_median_is_rejected(self):
        report=finish_report(self.report([200,210,220]))
        self.assertEqual(report['current_assessment']['status'],'expensive')
    def test_absent_models_have_explicit_flat_scenarios_and_no_validated_claim(self):
        report=finish_report(self.report())
        self.assertEqual([x['days'] for x in report['future_prices']],[7,14,60,90])
        for row in report['future_prices']:
            self.assertEqual(row['basis'],'historical_level');self.assertFalse(row['checked']);self.assertEqual(row['price'],150)
    def test_long_model_points_are_used_without_fabricating_validation(self):
        report=self.report();report['methods']=[{'method':'median','forecast':{'point':[100.0]*91},'validation':{}}, {'method':'stats','forecast':{'point':[120.0]*91},'validation':{}}]
        report=finish_report(report)
        self.assertEqual(report['future_prices'][-1]['price'],110)
        self.assertFalse(report['future_prices'][-1]['checked'])


class JournalAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.state.index={'items':[ITEM,dict(ITEM,id='blocked',name='Тест (А)')]};self.state.region='RU'
        self.state.evidence=MarketEvidence(self.tmp.name,'RU')
        self.state.evidence.observe('fixture',sales=True);self.state.evidence.observe('blocked',sales=True)
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.state=self.state
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.state.close();self.tmp.cleanup()
    def request(self,path,payload=None,nonce=True):
        headers={'X-Lab-Session':self.state.nonce} if nonce else {}
        if payload is not None:headers['Content-Type']='application/json'
        req=urllib.request.Request(self.base+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
        with urllib.request.urlopen(req) as result:return json.load(result)
    def test_category_choices_exclude_hidden_items(self):
        result=self.request('/api/trade-choices?group=container')
        self.assertEqual([x['id'] for x in result['items']],['fixture'])
    def test_create_clone_sell_and_state_are_consistent_without_game_credentials(self):
        key=self.request('/api/trade-create',dict(PARAMS,item_id='fixture'))['id']
        self.request('/api/trade-clone',{'id':key})
        self.request('/api/trade-sell',dict(PARAMS,id=key,sold_price=140))
        book=self.request('/api/state')['trades']
        self.assertEqual(len(book['open']),1);self.assertEqual(len(book['history']),1)
        self.assertEqual(book['summary']['realized_profit'],66)
        self.assertFalse(self.state.credentials)
    def test_hidden_item_and_requests_without_nonce_cannot_write(self):
        for path,payload,nonce in [('/api/trade-create',dict(PARAMS,item_id='blocked'),True),('/api/trade-create',dict(PARAMS,item_id='fixture'),False)]:
            with self.assertRaises(urllib.error.HTTPError):self.request(path,payload,nonce)
        self.assertEqual(self.state.trades.view()['open'],[])


if __name__=='__main__':unittest.main()
