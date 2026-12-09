"""Explicit screenshot exclusions must win over cached listings and all positive evidence."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app import State
from catalog_rules import CatalogRules
from exclusions import Exclusions
from market import LabError,atomic_json,stamp
from storage import MarketEvidence
from watchlist import Watchlist,limits


def item(key,name='Тестовый предмет',group='weapon'):
    return {'id':key,'name':name,'group':group,'catalog_listed':True,'status':{},
            'path':f'ru/items/weapon/{key}.json','realm':'ru'}


class ScreenshotSelectionTests(unittest.TestCase):
    def setUp(self):self.ex=Exclusions()
    def test_all_29_screenshots_map_to_143_unique_ids_with_one_duplicate(self):
        rows=[x for x in self.ex.hidden.values() if x['group'] in ('armor','weapon')]
        self.assertEqual(len(rows),143)
        self.assertEqual(sum(len(x['screenshots']) for x in rows),144)
        self.assertEqual(len({p for x in rows for p in x['screenshots']}),29)
        self.assertEqual(len(self.ex.hidden['vj447']['screenshots']),2)
        self.assertEqual(sum(x['group']=='weapon' for x in rows),102)
        self.assertEqual(sum(x['group']=='armor' for x in rows),41)
    def test_every_selected_id_is_blocked_even_if_listed_in_the_workbook(self):
        rules=CatalogRules()
        for key in self.ex.hidden:
            self.assertIn(key,rules.members)
            self.assertEqual(self.ex.reason(item(key)),'user_hidden')
    def test_block_is_id_only_in_any_language_or_category(self):
        for group in ('weapon','cosmetics','other','device'):
            self.assertTrue(self.ex.blocked(item('qj2zk','Arbitrary localized name',group)))
    def test_two_priced_items_in_screenshots_are_included_as_requested(self):
        self.assertTrue(self.ex.user_hidden(item('qj2zk','AA-12')))
        self.assertTrue(self.ex.user_hidden(item('j5or6','Glock 18C')))
        for key in ('96npy','zzy6y','g4yw6','zzyjk','96n2l','5lr71'):
            self.assertTrue(self.ex.user_hidden(item(key,group='armor')))
    def test_other_sapper_shovel_variant_with_same_name_is_not_hidden(self):
        self.assertTrue(self.ex.user_hidden(item('g4vvn','Саперная лопата')))
        self.assertFalse(self.ex.blocked(item('qjg24','Саперная лопата')))

    def test_new_screenshot_exclusions_leave_the_priced_svt_rail_visible(self):
        for key in ('kn9vp', '0nok', 'yq90', 'okrno'):
            self.assertTrue(self.ex.user_hidden(item(key)))
        self.assertFalse(self.ex.blocked(item('2o7q6', 'Планка Пикатинни для СВТ', 'attachment')))


class HiddenItemSurfacesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.hidden=item('qj2zk','AA-12');self.visible=item('lyljj','M4 LB')
        self.state.index={'items':[self.hidden,self.visible]};self.state.active_group='weapon'
        self.state.evidence=MarketEvidence(self.tmp.name,'RU')
        self.state.evidence.observe('qj2zk',active=True,sales=True)
        self.state.evidence.observe('lyljj',active=True,sales=True)
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def test_catalog_and_both_pickers_ignore_positive_auction_evidence(self):
        self.state.refresh_catalog_page()
        self.assertEqual([x['id'] for x in self.state.items],['lyljj'])
        self.assertEqual([x['id'] for x in self.state.trade_choices('weapon')],['lyljj'])
        self.assertEqual([x['id'] for x in self.state.catalog_choices('weapon')],['lyljj'])
    def test_stale_in_memory_cards_and_report_registry_are_filtered_from_state(self):
        self.state.items=[self.hidden,self.visible]
        self.state.reports=[{'id':'qj2zk','name':'AA-12'},{'id':'lyljj','name':'M4 LB'}]
        self.state.report={'item':self.hidden}
        v=self.state.view();self.assertEqual([x['id'] for x in v['items']],['lyljj'])
        self.assertEqual([x['id'] for x in v['reports']],['lyljj']);self.assertIsNone(v['report'])
    def test_legacy_manual_scan_selection_cannot_make_game_requests(self):
        self.state.items=[self.hidden,self.visible]
        with patch.object(self.state,'auction',side_effect=AssertionError('No API request')):
            with self.assertRaises(LabError):self.state.scan({'ids':['qj2zk']})
    def test_already_queued_auto_item_is_skipped_without_game_requests(self):
        with patch.object(self.state,'auction',side_effect=AssertionError('No API request')):
            self.state.auto_scan_one('qj2zk',{},threading.Event())
    def test_old_report_and_snapshot_cannot_be_used_to_analyze_or_deepen(self):
        raw=Path(self.tmp.name)/'data/market/RU-qj2zk.json'
        atomic_json(raw,{'item':self.hidden});before=raw.read_bytes()
        saved=Path(self.tmp.name)/'results/reports/RU-qj2zk.json';atomic_json(saved,{'item':self.hidden})
        with patch.object(self.state,'auction',side_effect=AssertionError('No API request')):
            for method in (self.state.analysis,self.state.deepen,self.state.show_report):
                with self.assertRaises(LabError):method({'id':'qj2zk'})
        self.assertEqual(raw.read_bytes(),before);self.assertTrue(saved.exists())
    def test_single_and_bulk_watch_add_and_new_trade_are_rejected(self):
        with self.assertRaises(LabError):self.state.watch_add({'id':'qj2zk'})
        with self.assertRaises(LabError):self.state.watch_add_many({'ids':['lyljj','qj2zk']})
        with self.assertRaises(LabError):self.state.trade_create({'item_id':'qj2zk'})
        self.assertEqual(self.state.watch.view()['rules'],[])
    def test_manual_purchase_and_sold_history_are_preserved(self):
        params={'quantity':1,'buy_price':100,'planned_price':150,'fee':5}
        key=self.state.trades.create(self.hidden,'RU',params)
        self.state.trades.sell(key,dict(params,sold_price=140))
        before=self.state.trades.path.read_bytes()
        self.state.refresh_catalog_page();v=self.state.view()
        self.assertEqual(len(v['trades']['history']),1);self.assertEqual(v['trades']['history'][0]['item']['id'],'qj2zk')
        self.assertEqual(self.state.trades.path.read_bytes(),before)


class HiddenWatchPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.old=State(self.tmp.name)
        # Simulate rules that existed before these IDs were excluded.
        self.old.watch.allowed=lambda x:True;self.old.watch.hidden=lambda x:False
        keys=list(Exclusions().hidden)[:20]
        self.old.watch.add_many([item(k) for k in keys],'RU')
        self.hidden_keys=keys
        self.old.close();self.state=State(self.tmp.name)
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def test_old_rules_are_hidden_disabled_and_remain_in_the_file(self):
        self.assertEqual(self.state.watch.view()['rules'],[])
        self.assertTrue(all(not x['enabled'] for x in self.state.watch.rules.values()))
        self.state.watch._save();saved=json.loads(self.state.watch.path.read_text())
        self.assertEqual(len(saved['rules']),20)
    def test_hidden_rules_do_not_use_the_twenty_visible_slots_or_truncate_restart(self):
        self.state.watch.add_many([item('keep'+str(i)) for i in range(20)],'RU')
        self.assertEqual(len(self.state.watch.view()['rules']),20)
        self.assertEqual(len(self.state.watch.rules),40)
        self.state.close();self.state=State(self.tmp.name)
        self.assertEqual(len(self.state.watch.rules),40)
        self.assertEqual(len(self.state.watch.view()['rules']),20)
    def test_old_alerts_are_hidden_without_deleting_the_stored_records(self):
        self.state.watch.alerts=[{'item':item(self.hidden_keys[0]),'time':stamp()},{'item':item('keep'),'time':stamp()}]
        self.state.watch._save()
        self.assertEqual(len(self.state.watch.view()['alerts']),1)
        self.assertEqual(len(json.loads(self.state.watch.path.read_text())['alerts']),2)
    def test_existing_check_is_cancelled_by_policy_and_cannot_restart(self):
        key='RU-'+self.hidden_keys[0]
        self.state.watch.rules[key].update(enabled=True,params=limits({}))
        self.state.watch.current_key=key;self.state.watch.request_stop=threading.Event()
        self.state.watch.refresh_policy('RU',{'items':[]})
        self.assertTrue(self.state.watch.request_stop.is_set())
        self.assertFalse(self.state.watch.rules[key]['enabled'])
        with patch.object(self.state.watch,'api_factory',side_effect=AssertionError('No API request')):
            with self.assertRaises(LabError):self.state.watch.start(key,{})


if __name__=='__main__':unittest.main()
