"""Boost is a price-gap signal for held items, including sparse auction markets."""
import json,unittest
from datetime import timedelta
from inventory_boost import InventoryBoost
import test_boost_sales_0430 as base


class SparseBoostTests(unittest.TestCase):
    setUp=base.SalesBasisTests.setUp
    sample=base.SalesBasisTests.sample
    history=base.SalesBasisTests.history
    confirm=base.SalesBasisTests.confirm

    def test_one_sale_and_one_remaining_expensive_lot_notify(self):
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(1,))),(0,1))
        row,=self.boost.view(self.book,lambda _:True)['alerts']
        self.assertEqual((row['baseline'],row['price'],row['growth'],row['sales_count'],row['offers']),(100000,300000,200,1,1))
        self.notify.assert_called_once();self.assertEqual(self.notify.call_args.kwargs,{'sound_kind':'opportunities'})

    def test_three_sales_and_one_remaining_lot_notify(self):
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(1,2,3))),(0,1))
        self.assertEqual(self.boost.alerts[0]['sales_count'],3)

    def test_four_sales_are_not_blocked(self):
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(1,2,3,4))),(0,1))

    def test_two_sales_use_the_median_per_unit(self):
        history=self.history(ages=(1,2));history['rows'][1]['price']=120000
        self.assertEqual(self.confirm(offers=1,snapshot=history),(0,1))
        self.assertEqual(self.boost.alerts[0]['baseline'],110000)

    def test_one_sale_within_48_hours_can_establish_basis(self):
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(30,))),(0,1))
        self.assertEqual(self.boost.alerts[0]['sales_window_hours'],48)

    def test_missing_sales_or_offer_still_do_not_notify(self):
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=())),(0,0))
        self.assertEqual(self.confirm(offers=0,snapshot=self.history(ages=(1,))),(0,0))
        self.notify.assert_not_called()

    def test_same_snapshot_is_not_two_confirmations(self):
        history=self.history(ages=(1,))
        self.assertEqual(self.sample(300000,0,offers=1,snapshot=history),0)
        self.assertEqual(self.sample(300000,0,offers=1,snapshot=history),0)
        self.notify.assert_not_called()

    def test_remaining_cheap_offer_prevents_gap_signal(self):
        # The minimum remains 100k even when the other offer is 300k.
        end=(self.now+timedelta(hours=1)).isoformat()
        lots=[{'unit_price':100000,'amount':1,'end':end},{'unit_price':300000,'amount':1,'end':end}]
        self.assertEqual(self.confirm(snapshot=self.history(ages=(1,)),lots=lots),(0,0))

    def test_drop_back_before_second_check_prevents_notification(self):
        history=self.history(ages=(1,))
        self.sample(300000,60,offers=1,snapshot=history)
        self.assertEqual(self.sample(100000,0,offers=1,snapshot=history),0)
        self.notify.assert_not_called()

    def test_sparse_data_do_not_bypass_ownership_and_status_checks(self):
        self.book['open'][0]['status']='sold'
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(1,))),(0,0))
        self.book['open']=[]
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(1,))),(0,0))
        self.notify.assert_not_called()

    def test_sparse_data_do_not_bypass_comparability_and_freshness(self):
        for history in (self.history(ages=(1,),additional={'ptn':15}),self.history(ages=(1,),download_age=901),self.history(ages=(49,))):
            self.assertEqual(self.confirm(offers=1,snapshot=history),(0,0))
        self.notify.assert_not_called()

    def test_existing_sales_basis_settings_and_repeat_protection_survive_update(self):
        self.assertEqual(self.confirm(offers=1,snapshot=self.history(ages=(1,))),(0,1))
        self.boost=InventoryBoost(self.root,self.notify)
        self.assertEqual(self.boost.threshold,50)
        self.now+=timedelta(seconds=30)
        self.sample(300000,0,offers=1,snapshot=self.history(ages=(1,)))
        self.assertEqual(self.notify.call_count,1)
        self.assertEqual(json.loads(self.boost.path.read_text())['basis_version'],2)
