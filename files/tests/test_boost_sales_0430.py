"""Sales-vs-buyout semantics and strict eligibility from current open purchases."""
import json,unittest
from datetime import timedelta
from unittest.mock import Mock
from app import State
from inventory_boost import InventoryBoost
import test_boost_restart_0429 as base


class SalesBasisTests(unittest.TestCase):
    setUp=base.BoostTests.setUp
    sample=base.BoostTests.sample
    def history(self,price=100000,ages=(1,2,3,4,5,6),additional=None,amount=1,download_age=0):
        return {'downloaded':(self.now-timedelta(seconds=download_age)).isoformat(),'notes':[],
            'rows':[{'price':price,'amount':amount,'time':(self.now-timedelta(hours=age)).isoformat(),'additional':additional or {}} for age in ages]}
    def confirm(self,price=300000,**kw):
        first=self.sample(price,60,**kw);second=self.sample(price,0,**kw)
        return first,second
    def test_sales_establish_basis_without_any_older_cheap_auction_snapshot(self):
        self.assertEqual(self.confirm(),(0,1))
        self.assertEqual(self.boost.alerts[0]['baseline_kind'],'sales')
        self.assertEqual(self.boost.alerts[0]['sales_count'],6)
        self.assertEqual(self.boost.alerts[0]['sales_window_hours'],24)
    def test_old_cheap_minimum_does_not_signal_when_real_sales_are_already_expensive(self):
        history=self.history(price=300000)
        self.sample(100000,120,snapshot=history)
        self.assertEqual(self.confirm(snapshot=history),(0,0));self.notify.assert_not_called()
    def test_sales_median_resists_one_outlier(self):
        history=self.history();history['rows'][0]['price']=9000000
        self.assertEqual(self.confirm(snapshot=history),(0,1));self.assertEqual(self.boost.alerts[0]['baseline'],100000)
    def test_exact_threshold_boundary(self):
        self.assertEqual(self.confirm(price=150000),(0,1))
        self.assertEqual(self.boost.alerts[0]['growth'],50)
    def test_missing_stale_and_future_sales_cannot_signal(self):
        samples=[self.history(ages=()),self.history(download_age=901),
            self.history(ages=(49,50,51,52,53)),self.history(ages=(-1,-2,-3,-4,-5))]
        for snapshot in samples:self.assertEqual(self.confirm(snapshot=snapshot),(0,0))
        self.notify.assert_not_called()
    def test_recent_day_is_used_even_with_only_one_sale(self):
        self.assertEqual(self.confirm(snapshot=self.history(ages=(1,25,26,27,28,29))),(0,1))
        self.assertEqual(self.boost.alerts[0]['sales_window_hours'],24)
        self.assertEqual(self.boost.alerts[0]['sales_count'],1)
    def test_48_hour_fallback_when_no_sale_in_last_day(self):
        self.assertEqual(self.confirm(snapshot=self.history(ages=(25,26,27,28,29,30))),(0,1))
        self.assertEqual(self.boost.alerts[0]['sales_window_hours'],48)
    def test_prices_normalized_per_unit(self):
        self.assertEqual(self.confirm(snapshot=self.history(price=1000000,amount=10)),(0,1))
        self.assertEqual(self.boost.alerts[0]['baseline'],100000)
    def test_api_per_unit_price_setting_is_respected(self):
        self.assertEqual(self.confirm(snapshot=self.history(amount=10),settings={'price_per_unit':True}),(0,1))
        self.assertEqual(self.boost.alerts[0]['baseline'],100000)
    def test_different_upgrade_sales_do_not_create_false_boost(self):
        self.assertEqual(self.confirm(snapshot=self.history(additional={'ptn':15})),(0,0))
        self.notify.assert_not_called()
    def test_unowned_item_and_past_sales_in_personal_history_are_excluded(self):
        row=self.book['open'].pop();self.book['history']=[dict(row,status='sold')]
        self.assertEqual(self.confirm(),(0,0));self.assertEqual(self.boost.candidates(self.book,lambda _:True),[])
        self.notify.assert_not_called()
    def test_non_open_status_and_hidden_items_are_excluded(self):
        self.book['open'][0]['status']='sold'
        self.assertEqual(self.confirm(),(0,0))
        self.book['open'][0]['status']='open'
        self.assertFalse(self.boost.candidates(self.book,lambda _:False))
    def test_legacy_minimum_basis_and_alerts_are_discarded_settings_preserved(self):
        old={'enabled':True,'threshold':75,'records':{'RU:boostfixture':{'checked':self.now.isoformat(),'history':[{'price':1,'time':self.now.isoformat()}],'last_alert':self.now.isoformat()}},
            'alerts':[{'key':'RU:boostfixture','baseline':1,'time':self.now.isoformat()}],'alert_count':1}
        self.boost.path.parent.mkdir(parents=True,exist_ok=True);self.boost.path.write_text(json.dumps(old))
        self.boost=InventoryBoost(self.root,self.notify)
        self.assertEqual(self.boost.threshold,75);self.assertFalse(self.boost.records);self.assertFalse(self.boost.alerts)
        self.assertEqual(self.confirm(),(0,1));self.assertEqual(json.loads(self.boost.path.read_text())['basis_version'],2)
    def test_real_journal_sale_and_deletion_remove_eligibility(self):
        state=State(self.root);self.addCleanup(state.close)
        payload={'quantity':1,'buy_price':50000,'planned_price':200000,'fee':5}
        sold=state.trades.create(self.item,'RU',payload)
        deleted=state.trades.create(dict(self.item,id='deletedfixture'),'RU',payload)
        self.assertEqual(len(self.boost.candidates(state.trades.view(),lambda _:True)),2)
        state.trades.sell(sold,dict(payload,sold_price=200000))
        state.trades.remove(deleted,True)
        self.assertEqual(self.boost.candidates(state.trades.view(),lambda _:True),[])
        self.book=state.trades.view();self.assertEqual(self.confirm(),(0,0));self.notify.assert_not_called()
