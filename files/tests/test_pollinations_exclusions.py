"""Local fixtures only: no real keys and no remote requests."""
import copy
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from app import State, valid_settings
from analysis import analyze
from exclusions import Exclusions, normalize_name
from market import LabError, atomic_json, stamp
from pollinations_client import Pollinations, NoRedirect, commentary_input
from storage import MarketEvidence


def report():
    return {'item': {'id': 'crab', 'name': 'Контейнер «КРАБ-6»'}, 'region': 'RU',
            'downloaded': stamp(), 'analyzed': stamp(), 'series_days': 2,
            'summary': {'recent_median': 100, 'recent_sales': 124,
                        'cheapest': {'unit_price': 90, 'sellerName': 'PRIVATE_SELLER'}},
            'settings': {'fee': 5, 'secret': 'PRIVATE_GAME_SECRET'},
            'lots': [{'buyerName': 'PRIVATE_BUYER'}], 'variant': 'PRIVATE_VARIANT',
            'history_notes': ['Постраничная загрузка остановлена.'],
            'decisions': [], 'methods': [], 'conclusion': 'Истории недостаточно.'}


class Response:
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, *args): return json.dumps(self.payload, ensure_ascii=False).encode()


class Opener:
    def __init__(self, payload=None, error=None):
        self.payload, self.error, self.requests = payload, error, []
    def open(self, request, **kwargs):
        self.requests.append((request, kwargs))
        if self.error: raise self.error
        return Response(self.payload)


class ExclusionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ex = Exclusions()
    def tearDown(self): self.tmp.cleanup()

    def test_all_rows_from_both_sheets_are_blocked_with_distinct_reasons(self):
        self.assertEqual(len(self.ex.records), 429)
        self.assertEqual(sum(x['reason'] == 'barter_attachment' for x in self.ex.records), 172)
        self.assertEqual(sum(x['reason'] == 'barter' for x in self.ex.records), 244)
        self.assertEqual(sum(x['reason'] == 'session_reward' for x in self.ex.records), 13)
        for record in self.ex.records:
            item = {'name': record['name']}
            if record.get('match') == 'id': item['id'] = record['ids'][0]
            self.assertEqual(self.ex.reason(item), record['reason'])

    def test_exact_normalized_match_does_not_remove_related_items(self):
        self.assertEqual(normalize_name('Контейнер «Кега-РС»'), normalize_name('контейнер "КЕГА РС"'))
        self.assertFalse(self.ex.blocked({'name': 'Контейнер «Кега-УЭ»'}))
        self.assertFalse(self.ex.blocked({'name': 'MP-153 Новая модель'}))
        self.assertFalse(self.ex.blocked({'name': 'Контейнер «КРАБ-6»'}))

    def test_aliases_and_ids_cover_localized_names(self):
        self.assertTrue(self.ex.blocked({'name': 'MP-153'}))
        self.assertTrue(self.ex.blocked({'id': 'm0mvk', 'name': 'Localized Smesson'}))
        self.assertEqual(self.ex.reason({'name': '«Большой Билл»'}), 'session_reward')

    def test_catalog_hides_excluded_even_with_positive_auction_evidence(self):
        state = State(self.tmp.name)
        state.evidence = MarketEvidence(self.tmp.name, 'RU')
        banned = {'id': 'm16', 'name': 'M16A1', 'group': 'weapon', 'status': {}}
        allowed = {'id': 'crab', 'name': 'Контейнер «КРАБ-6»', 'group': 'weapon', 'status': {}}
        state.index = {'items': [banned, allowed]}
        state.active_group = 'weapon'
        for x in (banned, allowed): state.evidence.observe(x['id'], sales=True)
        state.refresh_catalog_page()
        self.assertEqual([x['id'] for x in state.items], ['crab'])
        self.assertEqual(state.view()['catalog_candidates'], 1)
        self.assertEqual(state.view()['exclusions']['hidden'], 1)

    def test_excluded_cached_analysis_and_deepening_never_call_api(self):
        state = State(self.tmp.name)
        atomic_json(Path(self.tmp.name) / 'data/market/RU-ban.json', {'item': {'id': 'ban', 'name': 'M16A1'}})
        with patch.object(state, 'auction', side_effect=AssertionError('API must not run')):
            with self.assertRaises(LabError): state.analysis({'id': 'ban'})
            with self.assertRaises(LabError): state.deepen({'id': 'ban'})
        atomic_json(Path(self.tmp.name) / 'results/reports/RU-ban.json', {'item': {'id': 'ban', 'name': 'M16A1'}})
        with self.assertRaises(LabError): state.show_report({'id': 'ban'})


class CatalogPageRegressionTests(unittest.TestCase):
    def test_offset_beyond_last_page_returns_existing_cards(self):
        with tempfile.TemporaryDirectory() as folder:
            state = State(folder)
            state.evidence = MarketEvidence(folder, 'RU')
            item = {'id': 'testbag', 'name': 'Test backpack', 'group': 'backpacks'}
            state.index = {'items': [item]}; state.active_group = 'backpacks'
            state.evidence.observe(item['id'], sales=True)
            state.page_offset = 40
            state.refresh_catalog_page()
            self.assertEqual(state.page_offset, 0)
            self.assertEqual([x['id'] for x in state.items], ['testbag'])

    def test_offset_is_ignored_and_whole_category_is_returned(self):
        with tempfile.TemporaryDirectory() as folder:
            state = State(folder)
            state.evidence = MarketEvidence(folder, 'RU')
            items = [{'id': 'bag'+str(i), 'name': 'Test bag '+str(i), 'group': 'backpacks'} for i in range(41)]
            state.index = {'items': items}; state.active_group = 'backpacks'
            state.evidence.items = {x['id']: {'confirmed': True} for x in items}
            state.page_offset = 400
            state.refresh_catalog_page()
            self.assertEqual(state.page_offset, 0)
            self.assertEqual(len(state.items), 41)


class PollinationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = Pollinations(self.tmp.name)
        self.stop = threading.Event()
        p = Path(self.tmp.name) / 'config/pollinations.key'
        p.parent.mkdir(); p.write_bytes(b'fake-encrypted-test-blob')
        self.sections = {'verdict':'insufficient', 'observations':'sample', 'risks':'thin_history'}
        self.payload = {'choices': [{'message': {'content': json.dumps(self.sections, ensure_ascii=False)}}],
                        'usage': {'total_tokens': 50, 'unsafe': 'never-copy'}}
    def tearDown(self): self.tmp.cleanup()

    def explain(self, opener):
        self.client.opener = opener
        with patch('pollinations_client._crypt', return_value=b'sk_TEST_ONLY_NOT_REAL'):
            return self.client.explain(report(), self.stop)

    def test_success_sends_only_aggregates_and_does_not_change_forecasts(self):
        op = Opener(self.payload)
        original = report(); before = copy.deepcopy(original)
        self.client.opener = op
        with patch('pollinations_client._crypt', return_value=b'sk_TEST_ONLY_NOT_REAL'):
            result = self.client.explain(original, self.stop)
        self.assertEqual(original, before)
        self.assertEqual(result['status'], 'ok')
        self.assertIn('— 124.', result['sections']['observations'])
        self.assertIn('Мало данных', result['sections']['buy'])
        self.assertIn('не определена', result['sections']['sell'])
        req, kwargs = op.requests[0]
        self.assertEqual(req.full_url, 'https://gen.pollinations.ai/v1/chat/completions')
        self.assertEqual(req.get_header('Authorization'), 'Bearer sk_TEST_ONLY_NOT_REAL')
        self.assertEqual(kwargs['timeout'], 20)
        for secret in ('PRIVATE_GAME_SECRET', 'PRIVATE_SELLER', 'PRIVATE_BUYER', 'PRIVATE_VARIANT', 'sk_TEST_ONLY_NOT_REAL'):
            self.assertNotIn(secret, req.data.decode())
            self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(result['usage'], {'total_tokens': 50})

    def test_numeric_claims_are_rejected(self):
        self.sections['buy'] = 'Купите за 100 рублей.'
        self.payload['choices'][0]['message']['content'] = json.dumps(self.sections)
        result = self.explain(Opener(self.payload))
        self.assertEqual(result['status'], 'error')
        self.assertNotIn('sections', result)

    def test_bad_json_and_empty_choices_do_not_break_local_report(self):
        for payload in ({'choices': []}, {'choices': [{'message': {'content': 'not json'}}]}):
            self.assertEqual(self.explain(Opener(payload))['status'], 'error')

    def test_auth_budget_and_rate_errors_are_sanitized_without_retry(self):
        for code in (401, 402, 403, 429, 500):
            op = Opener(error=urllib.error.HTTPError('https://gen.pollinations.ai', code,
                         'sk_TEST_ONLY_NOT_REAL', {}, io.BytesIO(b'PRIVATE_SERVER_BODY')))
            result = self.explain(op)
            self.assertEqual(result['status'], 'error')
            self.assertEqual(len(op.requests), 1)
            self.assertNotIn('sk_TEST_ONLY_NOT_REAL', json.dumps(result))
            self.assertNotIn('PRIVATE_SERVER_BODY', json.dumps(result))

    def test_disabled_or_missing_key_does_not_make_requests(self):
        self.client.configure({'enabled': False})
        op = Opener(error=AssertionError('Must not call'))
        self.assertEqual(self.explain(op)['status'], 'disabled')
        self.client.configure({'enabled': True})
        (Path(self.tmp.name) / 'config/pollinations.key').unlink()
        self.assertEqual(self.explain(op)['status'], 'disabled')
        self.assertEqual(op.requests, [])

    def test_state_and_settings_never_contain_key(self):
        state = State(self.tmp.name)
        result = state.view()
        self.assertTrue(result['ai']['configured'])
        self.assertNotIn('fake-encrypted-test-blob', json.dumps(result))
        self.assertNotIn('api_key', json.dumps(result))

    def test_redirects_never_forward_the_key_even_to_same_host(self):
        req = urllib.request.Request('https://gen.pollinations.ai/v1/chat/completions')
        for url in ('https://example.org', 'http://gen.pollinations.ai/test', 'https://gen.pollinations.ai/test'):
            with self.assertRaises(LabError): NoRedirect().redirect_request(req, None, 302, '', {}, url)

    def test_network_timeout_and_dpapi_error_preserve_safe_error(self):
        self.assertEqual(self.explain(Opener(error=TimeoutError()))['status'], 'error')
        with patch('pollinations_client._crypt', side_effect=LabError('Windows key unavailable')):
            self.assertEqual(self.client.explain(report(), self.stop)['status'], 'error')


class ForecastSelectionTests(unittest.TestCase):
    def test_only_two_local_methods_run_and_both_are_required(self):
        prepared = {'daily': [], 'series': [{'date': '2026-10-30', 'price': 100}] * 14,
                    'variant': '{"upgrade":0}', 'removed': 0, 'invalid': 0, 'lots': [], 'sales': []}
        stats = {'cheapest': {'unit_price': 50}, 'recent_sales': 100}
        def method(*args):
            name = args[2]
            return {'method': name, 'forecast': {'point': [100] * 31},
                    'validation': {str(h): {'windows': 3, 'wape': 0, 'origins':[14,16,18], 'actual':[100]*3, 'predicted':[100]*3} for h in (1, 7, 14, 30)}}
        with patch('analysis.prepare_series', return_value=prepared), patch('analysis.summary', return_value=stats), \
             patch('analysis.measure_method', side_effect=method) as run:
            result = analyze('.', {'name': 'test', 'group': 'container'}, {'downloaded': stamp(), 'rows': []},
                             [], valid_settings({}), threading.Event(), lambda x: None)
        self.assertEqual([call.args[2] for call in run.call_args_list], ['median', 'stats'])
        self.assertTrue(all(x['candidate'] for x in result['decisions']))


if __name__ == '__main__': unittest.main()
