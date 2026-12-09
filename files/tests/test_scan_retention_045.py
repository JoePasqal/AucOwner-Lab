"""Persisted card data, complete category views, scan order, and exact deletion."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import State
from market import UTC, LabError, atomic_json, stamp
from scan_results import ScanResults, scan_order
from storage import MarketEvidence
from trades import TradeBook

NOW=datetime.now(UTC)
SETTINGS={'days':90,'fee':5,'min_return':10,'min_amount':1,'max_amount':1000000000}


def item(key,group='armor'):
    return {'id':key,'name':'Name '+key,'group':group,'color':'RANK_STALKER','category':group,'realm':'ru','path':f'ru/items/{group}/{key}.json'}


def quote(price=80):
    return {'amount':1,'unit_price':price,'total_price':price,'variant':'{}','end':(NOW+timedelta(days=1)).isoformat(),'start':NOW.isoformat()}


class CardRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.items=[item('a'),item('b'),item('c','container')]
        self.state.index={'items':self.items,'schema':2,'updated':stamp()};self.state.active_group='armor'
        self.state.evidence=MarketEvidence(self.tmp.name,'RU')
        for row in self.items:self.state.evidence.observe(row['id'],sales=True)
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def remember(self,key='a',price=80,edge=18.75):
        row=next(x for x in self.items if x['id']==key)
        self.state.card_results().remember(dict(row,scanned=stamp(),best=quote(price),has_lots=True,lots_count=1,
            scan_settings=SETTINGS,rank={'net_edge_pct':edge,'recent_median':100},model_days=20))
    def test_refresh_and_category_round_trip_keep_price_and_rank(self):
        self.remember();self.state.refresh_catalog_page()
        self.assertEqual(self.state.items[0]['best']['unit_price'],80)
        self.state.active_group='container';self.state.refresh_catalog_page()
        self.state.active_group='armor';self.state.refresh_catalog_page()
        row=next(x for x in self.state.items if x['id']=='a')
        self.assertEqual(row['rank']['net_edge_pct'],18.75);self.assertEqual(row['best']['unit_price'],80)
    def test_restart_restores_cards_without_game_or_catalog_requests(self):
        self.remember()
        second=State(self.tmp.name)
        try:
            second.index=self.state.index;second.evidence=MarketEvidence(self.tmp.name,'RU');second.active_group='armor'
            with patch('market.public_get',side_effect=AssertionError('No network')):
                second.refresh_catalog_page()
            self.assertEqual(second.items[0]['best']['unit_price'],80)
            self.assertTrue(second.items[0]['scanned'])
        finally:second.close()
    def test_whole_category_over_40_is_returned_even_with_old_offset(self):
        self.state.index={'items':[item('i'+str(i)) for i in range(143)]}
        self.state.evidence.items={x['id']:{'confirmed':True} for x in self.state.index['items']}
        self.state.page_offset=120;self.state.refresh_catalog_page()
        self.assertEqual(len(self.state.items),143);self.assertEqual(self.state.page_offset,0)
    def test_scanned_negative_gain_still_precedes_unscanned_and_missing_gain(self):
        self.remember('a',edge=-10);self.remember('b',edge=0)
        self.state.index['items'].append(item('z'))
        self.state.evidence.items['z']={'confirmed':True}
        self.state.refresh_catalog_page()
        self.assertEqual([x['id'] for x in self.state.items],['b','a','z'])
    def test_old_raw_snapshot_without_rank_is_migrated_at_its_original_date(self):
        old=NOW-timedelta(days=40)
        rows=[{'time':(old-timedelta(days=i)).isoformat(),'price':100,'amount':1} for i in range(1,11)]
        old_quote=dict(quote(),end=(old+timedelta(days=1)).isoformat())
        raw={'item':dict(item('a'),scanned=old.isoformat(),rank=None),'snapshot':{'rows':rows,'downloaded':old.isoformat(),'notes':[],'all_history_complete':True},'lots':[old_quote],'settings':SETTINGS}
        atomic_json(Path(self.tmp.name)/'data/market/RU-a.json',raw)
        self.state.refresh_catalog_page()
        row=next(x for x in self.state.items if x['id']=='a')
        self.assertEqual(row['best']['unit_price'],80)
        self.assertAlmostEqual(row['rank']['net_edge_pct'],18.75)
        self.assertEqual(row['scanned'],old.isoformat())
        self.assertTrue(self.state.card_results().path.exists())
    def test_new_catalog_name_and_color_win_over_old_snapshot_metadata(self):
        self.remember();self.state.index['items'][0].update(name='New official name',color='RANK_MASTER')
        self.state.refresh_catalog_page()
        self.assertEqual(self.state.items[0]['name'],'New official name')
        self.assertEqual(self.state.items[0]['color'],'RANK_MASTER')
    def test_regions_never_share_card_prices(self):
        self.remember()
        eu=ScanResults(self.tmp.name,'EU').restore(item('a'))
        self.assertNotIn('best',eu)
    def test_scanned_empty_market_remains_scanned_after_reload(self):
        self.state.card_results().remember(dict(item('a'),scanned=stamp(),best=None,has_lots=False,lots_count=0,rank={'net_edge_pct':None}))
        self.state.refresh_catalog_page()
        self.assertTrue(self.state.items[0]['scanned']);self.assertIsNone(self.state.items[0]['best'])
    def test_one_invalid_legacy_file_does_not_erase_other_cards(self):
        self.remember('b')
        (Path(self.tmp.name)/'data/market/RU-a.json').write_text('bad')
        self.state.refresh_catalog_page()
        self.assertEqual(self.state.items[0]['id'],'b');self.assertEqual(len(self.state.items),2)
    def test_history_failure_preserves_new_quote_in_durable_cache(self):
        self.state.refresh_catalog_page()
        class Fake:
            calls=1
            def get(self,*args,**kwargs):return {'lots':[{'amount':1,'buyoutPrice':80,'endTime':(NOW+timedelta(days=1)).isoformat()}],'total':1}
            def history(self,*args,**kwargs):raise LabError('Synthetic history failure')
        with patch.object(self.state,'auction',return_value=Fake()):
            with self.assertRaises(LabError):self.state.scan({'ids':['a']})
        self.state.refresh_catalog_page()
        self.assertEqual(self.state.items[0]['best']['unit_price'],80)
        self.assertTrue(ScanResults(self.tmp.name,'RU').restore(item('a'))['scanned'])
    def test_requested_scan_order_is_not_replaced_with_alphabetical_order(self):
        self.state.refresh_catalog_page();seen=[]
        class Fake:
            calls=1
            def get(self,region,key,*args,**kwargs):seen.append(key);return {'lots':[],'total':0}
            def history(self,*args,**kwargs):return {'rows':[],'notes':[],'downloaded':stamp(),'all_history_complete':True}
        with patch.object(self.state,'auction',return_value=Fake()):self.state.scan({'ids':['b','a'],'item_limit':1})
        self.assertEqual(seen,['b'])
    def test_reloading_same_region_catalog_does_not_clear_open_report(self):
        self.state.report={'item':item('a'),'region':'RU'}
        with patch.object(self.state.catalog,'index',return_value=self.state.index):self.state.load_catalog({'region':'RU','group':'container'})
        self.assertIsNotNone(self.state.report)


class DeletionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.book=TradeBook(self.tmp.name)
        self.params={'quantity':2,'buy_price':100,'planned_price':150,'fee':5}
        self.key=self.book.create(item('a'),'RU',self.params)
        self.clone=self.book.clone(self.key)
        self.sold=self.book.create(item('b'),'RU',self.params)
        self.book.sell(self.sold,dict(self.params,sold_price=140))
    def tearDown(self):self.tmp.cleanup()
    def test_delete_requires_explicit_true_confirmation(self):
        for confirmation in (False,None,'true',1):
            with self.assertRaises(LabError):self.book.remove(self.key,confirmation)
        self.assertEqual(len(self.book.view()['open']),2)
    def test_confirmed_delete_removes_only_target_and_survives_restart(self):
        self.book.remove(self.key,True)
        view=TradeBook(self.tmp.name).view()
        self.assertEqual([x['id'] for x in view['open']],[self.clone])
        self.assertEqual([x['id'] for x in view['history']],[self.sold])
        self.assertEqual(view['summary']['realized_profit'],66)
        self.assertEqual(view['summary']['invested'],200)
    def test_open_purchase_deletion_cannot_delete_sold_history(self):
        with self.assertRaises(LabError):self.book.remove(self.sold,True)
        self.assertEqual(len(self.book.view()['history']),1)
    def test_failed_disk_write_keeps_deleted_purchase_in_memory_and_on_disk(self):
        old=self.book.path.read_bytes()
        with patch('trades.atomic_json',side_effect=OSError('Synthetic full disk')):
            with self.assertRaises(LabError):self.book.remove(self.key,True)
        self.assertEqual(self.book.path.read_bytes(),old)
        self.assertIn(self.key,self.book.positions)


if __name__=='__main__':unittest.main()
