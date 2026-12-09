"""Bounded fallback/auth/variant fixtures. No actual EXBO or game requests."""
import json
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from game_oauth import AppTokens, NoTokenRedirect, TOKEN_URL
from market import API_BASES, UTC, Auction, LabError, RestrictedRedirect, prepare_series, variant

NOW = datetime.now(UTC)


def sale(days, extra=None):
    return {'time': (NOW-timedelta(days=days)).isoformat(), 'price': 100, 'amount': 1, 'additional': extra or {}}


class Scripted(Auction):
    def __init__(self, script, budget=100):
        super().__init__('synthetic-id','synthetic-secret',budget=budget)
        self.script=script;self.requests=[]
    def get(self,*args,**params):
        if self.calls>=self.budget:raise LabError('Лимит запросов запуска.')
        self.calls+=1;self.requests.append(params)
        return self.script(params)


class HistoryFallbackTests(unittest.TestCase):
    def test_oauth_can_supply_a_deeper_independent_sequence(self):
        data=[sale(i) for i in range(1,9)]
        def script(p):
            return {'total':8,'prices':data[p['offset']:p['offset']+2] if p['_auth']=='oauth' else data[:2]}
        api=Scripted(script)
        result=api.history('RU','test',90,100,probe_oauth=True)
        self.assertEqual(result['auth'],'oauth');self.assertEqual(len(result['rows']),8)
        self.assertTrue(result['all_history_complete'])
        self.assertEqual(api.calls,10)
        self.assertEqual([p['offset'] for p in api.requests if p['_auth']=='oauth'],[0,2,4,6])

    def test_both_modes_repeating_are_bounded_and_not_merged(self):
        api=Scripted(lambda p:{'total':1000,'prices':[sale(1),sale(2)]})
        result=api.history('RU','test',90,100,probe_oauth=True)
        self.assertEqual(api.calls,12);self.assertEqual(len(result['rows']),2)
        self.assertFalse(result['all_history_complete']);self.assertEqual(result['oauth_probe']['stop_reason'],'repeated_page')

    def test_standard_scan_does_not_request_oauth(self):
        api=Scripted(lambda p:{'total':1000,'prices':[sale(1)]})
        api.history('RU','test',90,100)
        self.assertTrue(all(p['_auth']=='secret' for p in api.requests))

    def test_auth_or_rate_error_does_not_start_another_mode(self):
        for code in (401,403,429):
            def fail(p):raise LabError('HTTP '+str(code))
            api=Scripted(fail)
            with self.assertRaises(LabError):api.history('RU','test',90,100,probe_oauth=True)
            self.assertEqual(api.calls,1)

    def test_token_failure_preserves_initial_history_without_retrying(self):
        def script(p):
            if p['_auth']=='oauth':raise LabError('OAuth EXBO: HTTP 400.')
            return {'total':1000,'prices':[sale(1),sale(2)]}
        api=Scripted(script)
        result=api.history('RU','test',90,100,probe_oauth=True)
        self.assertEqual(api.calls,7);self.assertEqual(len(result['rows']),2)
        self.assertEqual(result['oauth_probe']['status'],'failed')

    def test_rate_error_on_second_host_also_prevents_oauth_probe(self):
        def script(p):
            if p['_base'] != API_BASES[0]:raise LabError('HTTP 429')
            return {'total':1000,'prices':[sale(1),sale(2)]}
        api=Scripted(script)
        result=api.history('RU','test',90,100,probe_oauth=True)
        self.assertEqual(api.calls,4)
        self.assertTrue(result['access_or_rate_limit'])
        self.assertNotIn('oauth_probe',result)
        self.assertEqual(len(result['rows']),2)

    def test_shared_budget_is_never_exceeded_during_fallback(self):
        api=Scripted(lambda p:{'total':1000,'prices':[sale(1),sale(2)]},budget=8)
        result=api.history('RU','test',90,100,probe_oauth=True)
        self.assertEqual(api.calls,8);self.assertEqual(len(result['rows']),2)


class Response:
    headers={}
    def __init__(self,value):self.value=value
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def read(self,*args):return json.dumps(self.value).encode()


class Opener:
    def __init__(self,value):self.value=value;self.requests=[]
    def open(self,req,**kwargs):
        self.requests.append(req)
        if isinstance(self.value,Exception):raise self.value
        return Response(self.value)


class OAuthTests(unittest.TestCase):
    def test_official_application_flow_is_cached_and_uses_form_body(self):
        cache=AppTokens();cache.opener=Opener({'access_token':'SYNTHETIC_TOKEN_12345','expires_in':3600})
        slots=[]
        first=cache.get('1234','PRIVATE_SECRET',lambda:slots.append(1))
        second=cache.get('1234','PRIVATE_SECRET',lambda:slots.append(1))
        self.assertEqual(first,second);self.assertEqual(len(slots),1)
        req=cache.opener.requests[0]
        self.assertEqual(req.full_url,TOKEN_URL);self.assertEqual(req.method,'POST')
        params=urllib.parse.parse_qs(req.data.decode(),keep_blank_values=True)
        self.assertEqual(params['grant_type'],['client_credentials']);self.assertEqual(params['scope'],[''])
        self.assertNotIn('PRIVATE_SECRET',req.full_url)
        cache.clear();self.assertEqual(cache.cached,{})

    def test_bearer_history_request_does_not_send_secret_headers_or_leak_token(self):
        api=Auction('1234','PRIVATE_SECRET')
        api.token_cache=AppTokens();api.token_cache.opener=Opener({'access_token':'SYNTHETIC_TOKEN_12345','expires_in':3600})
        api.opener=Opener({'total':1,'prices':[sale(1)]})
        class Gate:
            def wait(self,stop):pass
        api.gate=Gate()
        api.get('RU','test','history',_auth='oauth',limit=200,offset=0,additional='true')
        req=api.opener.requests[0]
        self.assertEqual(req.get_header('Authorization'),'Bearer SYNTHETIC_TOKEN_12345')
        self.assertIsNone(req.get_header('Client-secret'))
        self.assertNotIn('PRIVATE_SECRET',str(req.header_items()))
        self.assertEqual(api.calls,2)
        diagnostics=json.dumps(api.responses)
        self.assertNotIn('SYNTHETIC_TOKEN_12345',diagnostics);self.assertNotIn('PRIVATE_SECRET',diagnostics)

    def test_oauth_error_body_is_not_exposed(self):
        cache=AppTokens();cache.opener=Opener(urllib.error.HTTPError(TOKEN_URL,401,'PRIVATE_RESPONSE',{},None))
        with self.assertRaises(LabError) as error:cache.get('1234','PRIVATE_SECRET',lambda:None)
        self.assertNotIn('PRIVATE',str(error.exception))

    def test_token_and_market_redirects_cannot_leak_auth(self):
        req=urllib.request.Request(TOKEN_URL)
        for url in ('https://example.org','https://exbo.net/elsewhere'):
            with self.assertRaises(LabError):NoTokenRedirect().redirect_request(req,None,302,'',{},url)
        req=urllib.request.Request('https://eapi.stalzone.com/test')
        with self.assertRaises(LabError):RestrictedRedirect().redirect_request(req,None,302,'',{},'http://eapi.stalzone.com/test')


class VariantSelectionTests(unittest.TestCase):
    def test_frequent_comparable_variant_is_preferred_to_rare_cheapest_lot(self):
        rows=[sale(i,{'ptn':0}) for i in range(1,20)]+[sale(1,{'ptn':15})]
        lots=[{'variant':variant({'ptn':15}),'unit_price':80},{'variant':variant({'ptn':0}),'unit_price':100}]
        result=prepare_series({'rows':rows,'all_history_complete':True},lots,{'days':90},NOW)
        self.assertEqual(result['variant'],variant({'ptn':0}))
        self.assertEqual(len(result['sales']),19);self.assertEqual(len(result['series']),19)
        self.assertEqual(result['variant_audit']['other_variant_records'],1)
        self.assertEqual(result['lots'][0]['unit_price'],100)

    def test_manual_variant_remains_separate_even_if_sparse(self):
        rows=[sale(i,{'ptn':0}) for i in range(1,20)]+[sale(1,{'ptn':15})]
        selected=variant({'ptn':15})
        result=prepare_series({'rows':rows,'all_history_complete':True},[],{'days':90,'variant':selected},NOW)
        self.assertEqual(len(result['sales']),1);self.assertEqual(result['variant_audit']['selection'],'manual')

    def test_audit_separates_period_amount_and_characteristics_without_gap_fill(self):
        rows=[sale(1,{'ptn':0}),sale(3,{'ptn':0}),sale(2,{'ptn':15}),sale(100,{'ptn':0})]
        result=prepare_series({'rows':rows,'all_history_complete':True},[],{'days':90},NOW)
        a=result['variant_audit'];self.assertEqual(a['valid_records'],4);self.assertEqual(a['period_and_amount_records'],3)
        self.assertEqual(a['matching_variant_records'],2);self.assertEqual(a['other_variant_records'],1)
        self.assertEqual(len(result['series']),1)


if __name__=='__main__':unittest.main()
