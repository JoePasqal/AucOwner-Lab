"""Scenario arithmetic, chronology and forecast presentation using synthetic trades."""
from copy import deepcopy
from datetime import datetime,timedelta
import json
import unittest

from analysis import forecast_summary,finish_report
from explain_facts import build_briefing,explanation_parts
from market import UTC
from pollinations_client import commentary_input
from pricing import build_pricing,evaluate,legacy_target,weighted_quantile
from test_forecast_timing_047 import report,method

NOW=datetime(2026,11,3,18,tzinfo=UTC)
SETTINGS={'fee':5,'min_return':10}

def row(hours,price=100,amount=1):
    t=NOW-timedelta(hours=hours)
    return {'time':t.isoformat(),'day':t.date().isoformat(),'price':price,'amount':amount}

def trades():return [row(h,80 if h%3==0 else 120 if h%3==1 else 100) for h in range(1,49)]

def lots(price=90):return [{'unit_price':price+i,'amount':1} for i in range(3)]

class PriceScenarioTests(unittest.TestCase):
    def test_recent_transactions_outweigh_old_daily_medians(self):
        rows=[row(d*24,100) for d in range(3,15)]+[row(h,200) for h in range(1,21)]
        self.assertEqual(legacy_target(rows),100)
        self.assertEqual(build_pricing(rows,[],SETTINGS,NOW)['target'],200)

    def test_trade_volume_is_not_equal_weight_per_day(self):
        rows=[row(10,100)]+[row(30+i*.01,120) for i in range(100)]
        p=build_pricing(rows,[],SETTINGS,NOW)
        self.assertEqual(p['target'],120);self.assertEqual(p['records'],101)

    def test_recency_moves_price_down_as_well_as_up(self):
        high=[row(h,200) for h in range(1,21)]+[row(40+h*.1,100) for h in range(20)]
        low=[dict(x,price=300-x['price']) for x in high]
        self.assertEqual(build_pricing(high,[],SETTINGS,NOW)['target'],200)
        self.assertEqual(build_pricing(low,[],SETTINGS,NOW)['target'],100)

    def test_one_huge_stack_does_not_replace_many_transactions(self):
        rows=[row(h,100) for h in range(1,21)]+[row(.5,1000,1000)]
        p=build_pricing(rows,[],SETTINGS,NOW)
        self.assertEqual(p['target'],100);self.assertEqual(p['units'],1020)
        self.assertGreater(p['unit_weighted_mean'],900)

    def test_scenario_entries_include_fee_and_required_return(self):
        p=build_pricing(trades(),lots(),SETTINGS,NOW)
        for s in p['scenarios']:
            if not s['available']:continue
            self.assertGreaterEqual(s['net_profit_at_entry']/s['entry'],.10)
            self.assertAlmostEqual(s['net_profit_current'],s['target']*.95-s['current_price'])
        self.assertEqual(p['entry'],p['scenarios'][1]['entry'])

    def test_three_distinct_supported_zones(self):
        p=build_pricing(trades(),[],SETTINGS,NOW)
        a,b,c=p['scenarios'];self.assertTrue(c['available'])
        self.assertLess(a['target'],b['target']);self.assertLess(b['target'],c['target'])
        self.assertGreaterEqual(c['support_records'],5);self.assertGreaterEqual(c['support_hours'],3)

    def test_isolated_high_sale_does_not_create_elevated_target(self):
        p=build_pricing([row(h) for h in range(1,41)]+[row(.5,1000)],[],SETTINGS,NOW)
        self.assertFalse(p['scenarios'][2]['available']);self.assertIsNone(p['scenarios'][2]['target'])

    def test_sales_concentrated_in_one_hour_do_not_confirm_elevated_zone(self):
        rows=[row(h*.001,120 if h%2 else 100) for h in range(1,41)]
        self.assertFalse(build_pricing(rows,[],SETTINGS,NOW)['scenarios'][2]['available'])

    def test_recent_fall_blocks_higher_target(self):
        rows=[row(h,80) for h in range(1,25)]+[row(h,120) for h in range(25,49)]
        p=build_pricing(rows,[],SETTINGS,NOW)
        self.assertLess(p['change_24h_pct'],-5);self.assertFalse(p['scenarios'][2]['available'])

    def test_cheap_competition_caps_quick_scenario_not_regular_sale_evidence(self):
        p=build_pricing(trades(),lots(50),SETTINGS,NOW)
        self.assertEqual(p['scenarios'][0]['target'],51);self.assertEqual(p['target'],100)

    def test_expensive_unsold_listings_do_not_raise_targets(self):
        p=build_pricing(trades(),lots(100000),SETTINGS,NOW)
        self.assertEqual(p['target'],100);self.assertEqual(p['competition']['below_target'],0)

    def test_live_competition_reports_units_separately(self):
        live=[{'unit_price':50,'amount':20} for _ in range(12)]
        p=build_pricing(trades(),live,SETTINGS,NOW)
        self.assertEqual(p['competition']['units_below_target'],240)
        self.assertEqual(p['competition']['below_target'],12);self.assertTrue(p['competition']['pressure'])

    def test_missing_three_lots_does_not_invent_current_profit(self):
        p=build_pricing(trades(),lots()[:1],SETTINGS,NOW)
        self.assertTrue(p['scenarios'][1]['available'])
        self.assertIsNone(p['scenarios'][1]['net_profit_current'])

    def test_sparse_sales_can_use_14_days_if_recent_sales_exist(self):
        rows=[row(d*24) for d in (1,4,7,10,13)]
        p=build_pricing(rows,[],SETTINGS,NOW)
        self.assertEqual(p['window_hours'],336);self.assertEqual(p['target'],100)

    def test_old_history_without_recent_sales_cannot_create_current_target(self):
        p=build_pricing([row(24*d) for d in range(8,30)],[],SETTINGS,NOW)
        self.assertEqual(p['status'],'unavailable')

    def test_sub_ruble_entry_is_not_a_buy_plan(self):
        self.assertEqual(build_pricing([row(h,.1) for h in range(1,21)],[],SETTINGS,NOW)['status'],'unavailable')

    def test_future_sales_are_excluded_from_current_price(self):
        rows=trades()+[row(-1,1000000)]*1000
        p=build_pricing(rows,[],SETTINGS,NOW);self.assertEqual(p['records'],48);self.assertEqual(p['target'],100)

    def test_inputs_are_not_mutated(self):
        rows=trades();live=lots();before=deepcopy((rows,live))
        build_pricing(rows,live,SETTINGS,NOW);self.assertEqual((rows,live),before)

class HistoricalEvaluationTests(unittest.TestCase):
    def history(self):return [row(d*24+h,100+d*3) for d in range(1,25) for h in (1,3,5,7)]
    def test_future_outcome_cannot_change_its_own_prediction(self):
        rows=self.history();original=evaluate(rows,NOW)
        changed=deepcopy(rows);date=original['folds'][-1]['origin'][:10]
        for r in changed:
            if r['day']==date:r['price']*=100
        new=evaluate(changed,NOW)
        a,b=original['folds'][-1],new['folds'][-1]
        self.assertEqual(a['weighted'],b['weighted']);self.assertEqual(a['legacy'],b['legacy'])
        self.assertNotEqual(a['actual'],b['actual'])

    def test_comparison_is_bounded_and_checks_price_not_profit(self):
        result=evaluate(self.history(),NOW)
        self.assertTrue(result['checked']);self.assertLessEqual(result['windows'],12)
        self.assertIn('не проверка скорости',result['basis'])
        self.assertIsInstance(result['weighted_wape'],float);self.assertIsInstance(result['legacy_wape'],float)

    def test_short_history_has_no_claim_of_checked_accuracy(self):
        r=evaluate(trades(),NOW);self.assertFalse(r['checked'])

class ForecastViewTests(unittest.TestCase):
    def test_unchecked_flat_model_is_one_unchecked_baseline(self):
        r=report();r['methods']=[method('median')];r=finish_report(r)
        self.assertEqual(r['forecast_summary']['kind'],'flat');self.assertFalse(r['forecast_summary']['checked'])
        self.assertNotIn('forecast_plan',r)

    def test_historical_prices_are_not_presented_as_long_range_forecasts(self):
        r=report();r['methods']=[]
        self.assertEqual(finish_report(r)['forecast_summary']['kind'],'unavailable')

    def test_only_checked_horizons_are_listed_as_checked(self):
        r=finish_report(report());self.assertEqual(r['forecast_summary']['checked_days'],[7])
        self.assertEqual(r['forecast_summary']['unverified_days'],[14,60,90])

    def test_unchecked_varying_prices_are_not_individual_recommendations(self):
        rows=[{'days':d,'price':100+d,'basis':'models','checked':False} for d in (7,14,60,90)]
        self.assertEqual(forecast_summary(rows)['kind'],'unverified')

    def test_checked_different_horizons_keep_individual_forecasts(self):
        rows=[{'days':d,'price':100+d,'basis':'models','checked':True} for d in (7,14)]
        self.assertEqual(forecast_summary(rows)['kind'],'varying')

class ExplanationEvidenceTests(unittest.TestCase):
    def prepared(self):
        r=finish_report(report());p=build_pricing(trades(),lots(),SETTINGS,NOW)
        r.pop('forecast_plan',None);r['trade_plan']=dict(p,source='observed_sales');r['sale_scenarios']=p['scenarios']
        return r

    def test_ai_gets_price_evidence_and_scenarios_without_extra_fields(self):
        r=self.prepared();r['trade_plan']['competition']['seller']='PRIVATE_PLAYER'
        r['intraday']=[{'time':NOW.isoformat(),'price':100,'sales':10,'secret':'PRIVATE_SECRET'}]
        r['sale_scenarios'][0]['secret']='PRIVATE_SECRET'
        data=commentary_input(r);encoded=json.dumps(data)
        self.assertNotIn('PRIVATE',encoded);self.assertEqual(len(data['sale_scenarios']),3)
        self.assertEqual(data['price_evidence']['half_life_hours'],48)
        self.assertEqual(data['hourly_history'][0]['sales'],10)

    def test_explanation_price_and_basis_follow_local_scenario(self):
        _,sections,_=explanation_parts(self.prepared())
        self.assertIn('100 ₽',sections['sell'])
        self.assertIn('расчёте медианы',sections['sell'])

    def test_verified_forecast_does_not_inherit_observed_price_basis(self):
        r=finish_report(report());r['trade_plan']['half_life_hours']=48
        _,sections,_=explanation_parts(r)
        self.assertIn('по прогнозу на 7 дн.',sections['sell'])
        self.assertNotIn('медианы',sections['sell'])

    def test_worse_retrospective_accuracy_is_not_hidden(self):
        r=self.prepared();r['trade_plan']['validation'].update(checked=True,weighted_wape=20,legacy_wape=10)
        self.assertIn('уступила прежней',build_briefing(r)['risk'])

if __name__=='__main__':unittest.main()
