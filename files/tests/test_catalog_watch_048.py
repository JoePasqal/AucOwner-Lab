"""Synthetic market data; manifest assertions use the user's actual ID/category mapping."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request, urllib.error
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from app import State,Handler
from catalog_rules import CatalogRules
from exclusions import Exclusions
from market import LabError, atomic_json, stamp
from stack_prices import supports_stacks
from storage import MarketEvidence
from watchlist import Watchlist,limits,matching_lots
from test_watchlist import row


def item(key='wjlrd',group='other',name='Дешевые инструменты',realm='ru'):
    return {'id':key,'group':group,'name':name,'realm':realm,'path':f'{realm}/items/other/{key}.json',
            'icon_path':f'{realm}/icons/other/{key}.png','status':{},'color':'RANK_NEWBIE'}


class WorkbookCategoryTests(unittest.TestCase):
    def setUp(self):self.rules=CatalogRules()
    def test_manifest_uses_unique_ids_in_eleven_sections(self):
        self.assertEqual(len(self.rules.members),1040);self.assertEqual(len(self.rules.groups),11)
        self.assertEqual(self.rules.members['gdj6']['group'],'device')
        self.assertEqual(self.rules.members['wjlrd']['group'],'other')
        self.assertEqual(len([x for x in self.rules.members.values() if x['group']=='weapon']),184)

    def test_merged_section_uses_old_cache_and_serves_both_pickers(self):
        with tempfile.TemporaryDirectory() as root:
            state = State(root)
            try:
                container = item('l362', 'container')
                backpack = item('vyjd', 'backpacks')
                excluded = item('0nok', 'container')
                atomic_json(state.catalog.cache/'index-ru.json', {
                    'schema': 2, 'updated': stamp(), 'items': [container, backpack, excluded],
                })
                with patch('market.public_get', side_effect=AssertionError('No network request')):
                    state.load_catalog({'region': 'RU', 'group': 'backpacks'})
                view = state.view()
                self.assertEqual(view['active_group'], 'container')
                self.assertNotIn('backpacks', [group['id'] for group in view['groups']])
                merged = next(group for group in view['groups'] if group['id'] == 'container')
                self.assertEqual(merged['count'], 2)
                self.assertEqual(merged['name'], 'Контейнеры, рюкзаки и сумки')
                for rows in (view['items'], state.catalog_choices('container'), state.trade_choices('backpacks')):
                    self.assertEqual({row['id']:row['icon_path'] for row in rows},
                                     {'l362':container['icon_path'], 'vyjd':backpack['icon_path']})
            finally:
                state.close()
    def test_every_workbook_id_gets_its_exact_category_without_changing_assets(self):
        source=[item(key) for key in self.rules.members];before=deepcopy(source)
        result=self.rules.classify({'items':source})['items']
        self.assertEqual(source,before)
        for old,new in zip(source,result):
            self.assertEqual(new['group'],self.rules.members[new['id']]['group'])
            self.assertTrue(new['catalog_listed']);self.assertEqual(new['path'],old['path'])
            self.assertEqual(new['icon_path'],old['icon_path'])
    def test_unknown_id_is_hidden_but_a_future_official_pioneer_is_accepted(self):
        r=self.rules.classify({'items':[item('unknown'),item('newp','other','Детектор широкого диапазона PIONEER-3')]})['items']
        self.assertFalse(r[0]['catalog_listed']);self.assertTrue(r[1]['catalog_listed']);self.assertEqual(r[1]['group'],'device')
    def test_missing_pass_ids_are_notes_not_fabricated_api_ids(self):
        self.assertEqual(len(self.rules.manifest['pending']),3)
        self.assertTrue(all('id' not in x for x in self.rules.manifest['pending']))
    def test_latest_manual_exclusion_overrides_workbook_membership(self):
        ex=Exclusions();self.assertEqual(ex.reason(item('ly3w1','armor','Экзоброня «Антарес»')),'user_hidden')
        x=self.rules.classify({'items':[item('ly3w1','armor','Экзоброня «Антарес»')]})['items'][0]
        self.assertTrue(ex.blocked(x));self.assertEqual(ex.reason(x),'user_hidden')
        x['name']+=' (А)';self.assertTrue(ex.blocked(x))


class WholeSectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.state.region='RU';self.state.evidence=MarketEvidence(self.tmp.name,'RU')
        self.items=CatalogRules().classify({'items':[item(),item('qjqw9',name='Стандартные инструменты'),item('unknown')]})['items']
        self.state.index={'items':self.items};self.state.active_group='other'
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def test_whole_section_loads_without_api_and_without_auction_proof(self):
        with patch.object(self.state,'auction',side_effect=AssertionError('No market request')):
            self.state.refresh_catalog_page();v=self.state.view()
        self.assertEqual(len(v['items']),2);self.assertEqual(v['group_confirmed'],0)
        self.assertEqual(len(v['groups']),11);self.assertIn('battlepass',[x['id'] for x in v['groups']])
    def test_unscanned_items_are_available_to_manual_watch_picker(self):
        self.assertEqual(len(self.state.catalog_choices('other')),2)
        self.assertTrue(self.state.catalog_choices('other')[0]['stack_prices'])
    def test_unconfirmed_item_can_be_queued_for_auto_priority(self):
        self.state.refresh_catalog_page()
        with patch.object(self.state.auto,'view',return_value={'enabled':True}),patch.object(self.state.auto,'enqueue') as queue:
            self.state.auto_priority({'ids':['wjlrd']})
        self.assertEqual(queue.call_args.args[0][0]['id'],'wjlrd')
    def test_unknown_bulk_id_rejects_all_before_any_save(self):
        with self.assertRaises(LabError):self.state.watch_add_many({'ids':['wjlrd','unknown']})
        self.assertEqual(self.state.watch.view()['rules'],[])


class BulkWatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
    def tearDown(self):self.state.close();self.tmp.cleanup()
    def test_bulk_add_deduplicates_preserves_images_and_never_starts_api(self):
        with patch.object(self.state,'auction',side_effect=AssertionError('No market request')):
            count=self.state.watch.add_many([item(),item(),item('qjqw9')],'RU')
        self.assertEqual(count,2);rules=self.state.watch.view()['rules']
        self.assertTrue(all(not x['enabled'] for x in rules));self.assertIsNone(self.state.watch.thread)
        self.assertTrue(all(x['item']['path'] and x['item']['icon_path'] for x in rules))
    def test_duplicate_bulk_add_does_not_reset_conditions_or_enabled_state(self):
        key=self.state.watch.add(item(),'RU');r=self.state.watch.rules[key]
        r.update(params=limits({'max_unit':15,'price_direction':'above'}),enabled=True)
        before=deepcopy(r);self.assertEqual(self.state.watch.add_many([item()],'RU'),0)
        self.assertEqual(self.state.watch.rules[key],before)
    def test_capacity_failure_is_atomic(self):
        self.state.watch.add_many([item(str(i)) for i in range(20)],'RU')
        before=self.state.watch.path.read_bytes()
        with self.assertRaises(LabError):self.state.watch.add_many([item('extra')],'RU')
        self.assertEqual(self.state.watch.path.read_bytes(),before);self.assertEqual(len(self.state.watch.rules),20)
    def test_disk_failure_restores_in_memory_rules(self):
        with patch('watchlist.atomic_json',side_effect=OSError('Synthetic disk failure')):
            with self.assertRaises(LabError):self.state.watch.add_many([item()],'RU')
        self.assertEqual(self.state.watch.rules,{})
    def test_saved_images_and_conditions_survive_restart_while_monitoring_stays_off(self):
        self.state.watch.add_many([item()],'RU');key='RU-wjlrd'
        self.state.watch.rules[key].update(params=limits({'max_unit':20,'price_direction':'above'}),enabled=True)
        self.state.watch._save()
        saved=Watchlist(self.tmp.name,lambda *_:None,lambda _:True,threading.Lock(),self.state.notifier)
        try:
            r=saved.view()['rules'][0];self.assertEqual(r['item']['icon_path'],item()['icon_path'])
            self.assertEqual(r['params']['price_direction'],'above');self.assertFalse(r['enabled'])
        finally:saved.shutdown()


class StackAndConditionTests(unittest.TestCase):
    def test_tools_and_multi_item_material_lots_get_quantity_quotes(self):
        self.assertTrue(supports_stacks(item()));self.assertTrue(supports_stacks(item('x',name='Материал'),10))
    def test_equipment_never_gets_quantity_quotes_even_with_wrong_flag_or_quantity(self):
        for group in ('weapon','armor','attachment','container','backpacks','device','cosmetics'):
            x=dict(item(group=group),stack_prices=True)
            self.assertFalse(supports_stacks(x,100),group)
    def test_above_threshold_uses_unit_price_and_honors_quantity_and_total_cap(self):
        rule={'params':limits({'price_direction':'above','max_unit':100,'max_total':1200,'min_amount':2,'max_amount':10})}
        found=matching_lots([row('equal',1000,10),row('below',990,10),row('above',1100,10),row('too-total',1300,10)],rule)
        self.assertEqual([x['unit_price'] for x in found],[100,110])
    def test_legacy_rule_defaults_to_below_and_direction_is_validated(self):
        self.assertEqual(limits({})['price_direction'],'below')
        with self.assertRaises(LabError):limits({'price_direction':'anything'})


class WatchAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.state.index={'items':[item(),item('qjqw9')]};self.state.evidence=MarketEvidence(self.tmp.name,'RU')
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);self.server.state=self.state
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):self.server.shutdown();self.server.server_close();self.state.close();self.tmp.cleanup()
    def request(self,path,payload=None,nonce=True):
        h={'X-Lab-Session':self.state.nonce} if nonce else {}
        if payload is not None:h['Content-Type']='application/json'
        req=urllib.request.Request(self.base+path,data=json.dumps(payload).encode() if payload is not None else None,headers=h)
        with urllib.request.urlopen(req) as r:return json.load(r)
    def test_manual_picker_and_bulk_endpoint_work_without_api_credentials(self):
        self.assertEqual(len(self.request('/api/watch-choices?group=other')['items']),2)
        self.assertEqual(self.request('/api/watch-add-many',{'ids':['wjlrd','qjqw9']})['added'],2)
        self.assertFalse(self.state.credentials);self.assertEqual(len(self.state.watch.rules),2)
    def test_new_endpoints_require_session_nonce(self):
        for path,payload in [('/api/watch-choices?group=other',None),('/api/watch-add-many',{'ids':['wjlrd']})]:
            with self.assertRaises(urllib.error.HTTPError):self.request(path,payload,False)
    def test_watch_image_is_resolved_after_category_or_region_change(self):
        x=item(realm='global');self.state.watch.add_many([x],'EU');self.state.index={'items':[]};self.state.items=[]
        with patch.object(self.state.catalog,'image',return_value=b'PNG_FIXTURE') as fetch:
            with urllib.request.urlopen(self.base+'/image/wjlrd?realm=global') as r:self.assertEqual(r.read(),b'PNG_FIXTURE')
        self.assertEqual(fetch.call_args.args[0]['realm'],'global')


if __name__=='__main__':unittest.main()
