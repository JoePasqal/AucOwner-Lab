"""Synthetic API/cache fixtures; no game API or credentials are used."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from market import API_BASES, UTC, Auction, Catalog, LabError, prepare_series
from storage import HistoryArchive, MarketEvidence, binding_blocks_auction, covered_day, live_lot_evidence
from app import State


NOW = datetime.now(UTC)


def record(days_ago, price=100, amount=1):
    date = (NOW - timedelta(days=days_ago)).replace(microsecond=0)
    return {"time": date.isoformat(), "price": price, "amount": amount, "additional": {}}


class ScriptedAuction(Auction):
    def __init__(self, script, budget=100):
        super().__init__('synthetic-id', 'synthetic-not-real-secret', budget=budget)
        self.script, self.requests = script, []

    def get(self, region, item_id, kind, **params):
        if self.calls >= self.budget:
            raise LabError('Достигнут лимит запросов этого запуска.')
        self.calls += 1
        self.requests.append(params)
        return self.script(params)


class PaginationTests(unittest.TestCase):
    def test_short_page_uses_actual_offset_not_requested_limit(self):
        data = [record(i) for i in range(1,5)]
        api = ScriptedAuction(lambda p: {'total':4, 'prices':data[p['offset']:p['offset']+2]})
        result = api.history('RU','test',90,5)
        self.assertEqual([x['offset'] for x in api.requests], [0,2])
        self.assertEqual(len(result['rows']), 4)
        self.assertTrue(result['all_history_complete'])

    def test_refresh_request_can_recover_a_repeated_page(self):
        data = [record(i) for i in range(1,5)]
        def script(p):
            return {'total':4,'prices':data[p['offset']:p['offset']+2] if p.get('_fresh') or p['offset']==0 else data[:2]}
        api = ScriptedAuction(script)
        result = api.history('RU','test',90,5)
        self.assertTrue(result['all_history_complete'])
        self.assertEqual(len(result['rows']),4)
        self.assertTrue(api.requests[-1]['_fresh'])
        self.assertEqual(len(api.requests),3)

    def test_second_official_host_can_return_deeper_history(self):
        data = [record(i) for i in range(1,7)]
        def script(p):
            rows = data[:2] if p['_base']==API_BASES[0] else data[p['offset']:p['offset']+2]
            return {'total':6,'prices':rows}
        api = ScriptedAuction(script)
        result = api.history('RU','test',90,5)
        self.assertEqual(result['source_base'],API_BASES[1])
        self.assertEqual(len(result['rows']),6)
        self.assertTrue(result['all_history_complete'])

    def test_both_hosts_repeating_are_bounded_and_not_doubled(self):
        api = ScriptedAuction(lambda p: {'total':1000,'prices':[record(1),record(2)]})
        result=api.history('RU','test',90,100)
        self.assertEqual(api.calls,6)
        self.assertEqual(len(result['rows']),2)
        self.assertEqual(result['stop_reason'],'repeated_page')
        self.assertFalse(result['all_history_complete'])

    def test_rate_limit_does_not_trigger_fallback_or_retries(self):
        def script(p):
            raise LabError('Лимит API (429).')
        api=ScriptedAuction(script)
        with self.assertRaises(LabError):api.history('RU','test',90,100)
        self.assertEqual(api.calls,1)

    def test_total_budget_is_shared_across_hosts(self):
        api=ScriptedAuction(lambda p: {'total':1000,'prices':[record(1),record(2)]},budget=4)
        result=api.history('RU','test',90,100)
        self.assertEqual(api.calls,4)
        self.assertEqual(len(result['rows']),2)

    def test_fallback_auth_failure_preserves_valid_first_host_prefix(self):
        def script(p):
            if p['_base']==API_BASES[1]:raise LabError('API запретило доступ (403).')
            return {'total':1000,'prices':[record(1),record(2)]}
        api=ScriptedAuction(script)
        result=api.history('RU','test',90,100)
        self.assertEqual(len(result['rows']),2)
        self.assertTrue(any('403' in note for note in result['notes']))

    def test_fresh_headers_are_sent_but_secret_not_in_diagnostics(self):
        class Response:
            headers={'CF-Cache-Status':'HIT','Age':'123'}
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,*args):return json.dumps({'total':1,'prices':[record(1)]}).encode()
        class Opener:
            def open(self,req,**kwargs):
                self.req=req
                return Response()
        api=Auction('1234','sentinel-never-in-diagnostics')
        api.opener=Opener()
        api.get('RU','test','history',_fresh=True,limit=200,offset=0)
        self.assertIn('no-cache',api.opener.req.get_header('Cache-control'))
        self.assertEqual(api.responses[0]['headers']['Age'],'123')
        self.assertNotIn('sentinel-never-in-diagnostics',json.dumps(api.responses))


class ArchiveTests(unittest.TestCase):
    def setUp(self):self.temp=tempfile.TemporaryDirectory()
    def tearDown(self):self.temp.cleanup()
    def snapshot(self,rows):return {'rows':rows,'downloaded':NOW.isoformat(),'all_history_complete':False,'notes':[]}

    def test_repeated_snapshots_do_not_multiply_records(self):
        archive=HistoryArchive(self.temp.name,'RU','test')
        snapshot=self.snapshot([record(1),record(1),record(2)])
        self.assertEqual(len(archive.merge(snapshot)['rows']),3)
        self.assertEqual(len(archive.merge(snapshot)['rows']),3)
        more=self.snapshot([record(1),record(1),record(1),record(2)])
        self.assertEqual(len(archive.merge(more)['rows']),4)

    def test_overlapping_snapshots_expand_history_and_preserve_counts(self):
        archive=HistoryArchive(self.temp.name,'RU','test')
        archive.merge(self.snapshot([record(2),record(3),record(4),record(5)]))
        result=archive.merge(self.snapshot([record(0),record(1),record(2),record(3)]))
        self.assertEqual(len(result['rows']),6)
        prepared=prepare_series(result,[],{'days':90},NOW)
        self.assertEqual(len(prepared['series']),4)

    def test_disconnected_snapshots_never_fill_a_missing_day(self):
        archive=HistoryArchive(self.temp.name,'RU','test')
        archive.merge(self.snapshot([record(4),record(5),record(6)]))
        result=archive.merge(self.snapshot([record(0),record(1),record(2)]))
        prepared=prepare_series(result,[],{'days':90},NOW)
        self.assertEqual(len(prepared['series']),1)
        missing=(NOW-timedelta(days=3)).date().isoformat()
        self.assertFalse(covered_day(missing,result['coverage_intervals']))

    def test_regions_do_not_share_history(self):
        HistoryArchive(self.temp.name,'RU','test').merge(self.snapshot([record(1),record(2)]))
        result=HistoryArchive(self.temp.name,'EU','test').merge(self.snapshot([record(1)]))
        self.assertEqual(len(result['rows']),1)


class CatalogTests(unittest.TestCase):
    def test_same_binding_flag_does_not_prove_tradability(self):
        with tempfile.TemporaryDirectory() as root:
            evidence=MarketEvidence(root,'RU')
            item={'id':'test','status':{'state':'PERSONAL_ON_USE'}}
            self.assertFalse(evidence.confirmed(item))
            evidence.observe('test',sales=True)
            self.assertTrue(evidence.confirmed(item))

    def test_empty_current_market_does_not_hide_historically_traded_item(self):
        with tempfile.TemporaryDirectory() as root:
            evidence=MarketEvidence(root,'RU')
            item={'id':'test','status':{'state':'NONE'}}
            evidence.observe('test',sales=True)
            evidence.observe('test',active=False,sales=False)
            self.assertTrue(evidence.confirmed(item))
            self.assertTrue(MarketEvidence(root,'RU').confirmed(item))
            self.assertFalse(MarketEvidence(root,'EU').confirmed(item))

    def test_personal_on_acquisition_is_excluded_even_with_old_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            evidence=MarketEvidence(root,'RU');evidence.observe('test',sales=True)
            item={'id':'test','status':{'state':'PERSONAL_ON_GET'}}
            self.assertTrue(binding_blocks_auction(item))
            self.assertFalse(evidence.confirmed(item))

    def test_bid_only_active_lot_is_valid_auction_evidence(self):
        end=(NOW+timedelta(days=1)).isoformat()
        self.assertTrue(live_lot_evidence([{'amount':1,'startPrice':100,'endTime':end}],NOW))

    def test_official_listing_supplies_names_and_binding_without_per_item_requests(self):
        listing=[{'data':'/items/armor/combat/test.json','icon':'/icons/armor/combat/test.png','name':{'lines':{'ru':'Тестовая броня'}},'status':{'state':'PERSONAL_ON_USE'}}]
        with tempfile.TemporaryDirectory() as root:
            with patch('market.public_get',return_value=json.dumps(listing).encode()) as fetch:
                data=Catalog(root).index('ru')
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(data['items'][0]['name'],'Тестовая броня')
            self.assertEqual(data['items'][0]['status']['state'],'PERSONAL_ON_USE')

    def test_main_catalog_shows_unconfirmed_entries_without_api_calls(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            items=[{'id':'yes','group':'armor','name':'Подтверждённый'}, {'id':'unknown','group':'armor','name':'Непроверенный'}]
            MarketEvidence(root,'RU').observe('yes',sales=True)
            with patch.object(state.catalog,'index',return_value={'items':items}):
                state.load_catalog({'region':'RU','group':'armor'})
            self.assertEqual({x['id'] for x in state.items},{'unknown','yes'})
            self.assertEqual(state.view()['group_candidates'],2)

    def test_verification_never_primes_broken_cache_with_limit_one(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            item={'id':'test','group':'armor','name':'Тест'}
            state.index={'items':[item]}
            state.active_group='armor'
            state.evidence=MarketEvidence(root,'RU')
            api=ScriptedAuction(lambda p:{'total':2,'lots':[],'prices':[record(1),record(2)]})
            with patch.object(state,'auction',return_value=api):state.verify_catalog({'request_budget':10})
            self.assertTrue(all(req['limit']==200 and req.get('additional')=='true' for req in api.requests))
            self.assertEqual([x['id'] for x in state.items],['test'])


if __name__=='__main__':unittest.main()
