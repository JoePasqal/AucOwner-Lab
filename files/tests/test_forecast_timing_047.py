"""Synthetic fixtures only: validate calculations, not accuracy on the live market."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from analysis import finish_report
from explain_facts import build_briefing, money
from forecasting import projection
from market import stamp
from pollinations_client import commentary_input, Pollinations
from timing import purchase_timing, sale_timing
from test_journal_timing_043 import timed_rows
from test_pollinations_exclusions import Opener


def method(name, point=100, predicted=100, horizon=7, origins=(14,25,36,47,58)):
    return {'method':name, 'forecast':{'point':[point]*91},
            'validation':{str(horizon):{'windows':len(origins), 'origins':list(origins),
                          'actual':[100]*len(origins), 'predicted':[predicted]*len(origins)}}}


def report():
    now = datetime.now(timezone.utc)
    return {'item':{'id':'fixture','name':'Тест','group':'device'}, 'variant':'{}',
            'analyzed':stamp(), 'downloaded':stamp(), 'series_days':90,
            'settings':{'fee':5,'min_return':10}, 'summary':{'recent_sales':70,'cheapest':{'unit_price':70}},
            'daily':[{'date':(now-timedelta(days=i)).date().isoformat(),'price':110 if i<=7 else 100,'sales':10} for i in range(14,0,-1)],
            'lots':[{'unit_price':p} for p in (70,75,80)],
            'trade_plan':{'status':'estimate','source':'observed_sales','entry':80,'target':100,'holding_days':2},
            'methods':[method('median'),method('stats',110,105)], 'decisions':[]}


class TimeOfDayTests(unittest.TestCase):
    def setUp(self):self.settings={'timezone':'Asia/Yekaterinburg','utc_offset_minutes':300}
    def expensive(self, days=14):
        p=timed_rows(cheap=False,days=days)
        for x in p['sales']:
            if datetime.fromisoformat(x['time']).astimezone(timezone(timedelta(hours=5))).hour in (18,19):x['price']*=1.2
        return p
    def test_sale_window_is_based_on_completed_trades_in_user_timezone(self):
        r=sale_timing(self.expensive(),self.settings)
        self.assertEqual(r['status'],'observed');self.assertEqual(r['direction'],'sell')
        self.assertEqual((r['best']['start_hour'],r['best']['end_hour']),(18,21))
        self.assertAlmostEqual(r['best']['premium_pct'],20)
        self.assertEqual(r['best']['higher_days'],14)
    def test_buy_and_sell_are_independent_windows(self):
        p=self.expensive()
        for x in p['sales']:
            if datetime.fromisoformat(x['time']).astimezone(timezone(timedelta(hours=5))).hour in (6,7):x['price']*=.8
        self.assertEqual(purchase_timing(p,self.settings)['best']['start_hour'],6)
        self.assertEqual(sale_timing(p,self.settings)['best']['start_hour'],18)
    def test_overall_daily_inflation_is_not_expensive_hour_pattern(self):
        self.assertEqual(sale_timing(timed_rows(cheap=False,trend=True),self.settings)['status'],'no_pattern')
    def test_rare_high_day_cannot_establish_sale_window(self):
        self.assertEqual(sale_timing(self.expensive(1),self.settings)['status'],'insufficient')
    def test_sale_pattern_disappearing_in_recent_half_is_rejected(self):
        p=self.expensive()
        for x in p['sales'][42:]:x['price']=100
        self.assertEqual(sale_timing(p,self.settings)['status'],'no_pattern')


class ProjectionTests(unittest.TestCase):
    def test_more_accurate_method_gets_more_weight(self):
        r=projection([method('median',110,90),method('stats',150,50)],7)
        self.assertTrue(r['checked']);self.assertGreater(r['weights'][0]['weight'],r['weights'][1]['weight'])
        self.assertLess(r['price'],120);self.assertLessEqual(r['low'],r['price']);self.assertGreaterEqual(r['high'],r['price'])
    def test_overlapping_fold_outcomes_never_leak_into_weights(self):
        # All earlier outcomes are still unknown at these origins; every fold must use equal weights.
        r=projection([method('median',100,100,14,(14,15,16)),method('stats',150,50,14,(14,15,16))],14)
        self.assertAlmostEqual(r['error_pct'],25)
    def test_single_method_does_not_create_checked_range(self):
        r=projection([method('median')],7)
        self.assertFalse(r['checked']);self.assertIsNone(r['low'])
    def test_nonmatching_validation_dates_cannot_be_pooled(self):
        r=projection([method('median'),method('stats',origins=(15,26,37))],7)
        self.assertFalse(r['checked']);self.assertEqual(r['validation_windows'],0)
    def test_legacy_summary_without_observations_is_not_fabricated_validation(self):
        m=method('median');n=method('stats')
        for x in (m,n):x['validation']['7']={'windows':12,'wape':1}
        self.assertFalse(projection([m,n],7)['checked'])
    def test_unchecked_distant_horizon_keeps_estimate_without_range(self):
        r=projection([method('median'),method('stats')],90)
        self.assertEqual(r['price'],100);self.assertFalse(r['checked']);self.assertIsNone(r['low'])
    def test_invalid_prices_are_excluded(self):
        for bad in (-1,0,float('nan'),float('inf')):
            self.assertIsNone(projection([method('bad',bad)],7))
    def test_forecast_does_not_modify_input(self):
        methods=[method('median'),method('stats')];before=deepcopy(methods)
        projection(methods,7);self.assertEqual(methods,before)
    def test_different_observed_answers_on_same_date_are_not_paired(self):
        a,b=method('median'),method('stats');b['validation']['7']['actual']=[200]*5
        self.assertFalse(projection([a,b],7)['checked'])


class PlanAndBriefingTests(unittest.TestCase):
    def test_main_plan_cards_and_assessment_share_forecast_target(self):
        r=finish_report(report());p=r['forecast_plan'];f=r['future_prices'][0]
        self.assertEqual(p['target'],f['price']);self.assertEqual(p['entry'],f['entry'])
        self.assertEqual(r['current_assessment']['target'],p['target'])
        self.assertEqual(p['entry'],int(f['low']*.95/1.1))
        self.assertEqual(p['holding_days'],7)
        self.assertAlmostEqual(p['net_profit_at_entry'],p['target']*.95-p['entry'])
    def test_nearest_validated_horizon_wins_over_more_profitable_later_one(self):
        r=report()
        for m in r['methods']:
            m['validation']['14']=deepcopy(m['validation']['7']);m['forecast']['point'][14]=1000
        self.assertEqual(finish_report(r)['forecast_plan']['holding_days'],7)
    def test_absent_history_keeps_historical_plan_label(self):
        r=report();r['methods']=[];r=finish_report(r)
        self.assertNotIn('forecast_plan',r);self.assertEqual(r['briefing']['source'],'observed_sales')
        self.assertIn('нет проверки',r['briefing']['risk'])
    def test_stale_snapshot_demands_refresh_instead_of_buying(self):
        r=report();r['downloaded']=(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()
        self.assertEqual(finish_report(r)['briefing']['verdict'],'refresh')
    def test_less_than_three_lots_does_not_claim_current_price_advantage(self):
        r=report();r['lots']=r['lots'][:1]
        self.assertEqual(finish_report(r)['briefing']['verdict'],'insufficient_lots')
    def test_weekly_change_is_equal_day_median_not_trade_count(self):
        r=finish_report(report());self.assertAlmostEqual(r['briefing']['trend_pct'],10)
        self.assertIn('70 сделок',r['briefing']['why'])


class AIExplanationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.client=Pollinations(self.tmp.name)
        p=Path(self.tmp.name)/'config/pollinations.key';p.parent.mkdir();p.write_bytes(b'fixture')
        self.report=finish_report(report());self.before=deepcopy(self.report)
        self.reply={'verdict':self.report['briefing']['verdict'], 'observations':'sample', 'risks':'unknown_duration'}
    def tearDown(self):self.tmp.cleanup()
    def explain(self):
        self.client.opener=Opener({'choices':[{'message':{'content':json.dumps(self.reply)}}]})
        with patch('pollinations_client._crypt',return_value=b'sk_TEST_ONLY_NOT_REAL'):
            return self.client.explain(self.report,threading.Event())
    def test_numeric_explanation_uses_exact_trusted_values_and_keeps_reasons(self):
        r=self.explain();self.assertEqual(r['status'],'ok')
        self.assertIn(money(self.report['forecast_plan']['entry']),r['sections']['buy'])
        self.assertTrue(any(c.isdigit() for c in r['sections']['sell']))
        self.assertEqual(self.report,self.before)
    def test_model_cannot_replace_wait_with_buy(self):
        self.reply['verdict']='buy_now';self.assertEqual(self.explain()['status'],'error')
    def test_unknown_reason_code_is_rejected(self):
        self.reply['observations']='imaginary_price';self.assertEqual(self.explain()['status'],'error')
    def test_arbitrary_numeric_claim_is_rejected(self):
        self.reply['observations']='Цель 999999, {target}.';self.assertEqual(self.explain()['status'],'error')
    def test_ai_receives_daily_history_without_player_or_credentials(self):
        r=self.report;r['daily'][0]['sellerName']='PRIVATE_PLAYER';r['daily'][0]['secret']='PRIVATE_SECRET'
        data=commentary_input(r)
        self.assertEqual(len(data['daily_history']),14);self.assertNotIn('PRIVATE',json.dumps(data))
        self.assertIn('sale_timing',data);self.assertIn('forecast_plan',data)


if __name__=='__main__':unittest.main()
