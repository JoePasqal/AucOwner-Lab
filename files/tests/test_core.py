"""Synthetic fixtures for correctness checks only. Never loaded by the app."""
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from http.server import ThreadingHTTPServer

from market import (Auction, LabError, RestrictedRedirect, normalize_lots,
                    normalize_sales, past_only_filter, prepare_series)
from forecast_worker import run
from app import Handler, State, valid_settings

NOW = datetime(2026, 10, 28, 12, tzinfo=timezone.utc)


def sale(day, price=100, amount=1, extra=None):
    return {"time": f"2026-10-{day:02d}T10:00:00Z", "price": price, "amount": amount, "additional": extra or {}}


class PreparationTests(unittest.TestCase):
    def test_stack_price_is_normalized_once(self):
        rows, invalid = normalize_sales([sale(20, 1000, 10)], now=NOW)
        self.assertEqual(rows[0]["price"], 100)
        rows, _ = normalize_sales([sale(20, 1000, 10)], per_unit=True, now=NOW)
        self.assertEqual(rows[0]["price"], 1000)
        self.assertEqual(invalid, 0)

    def test_identical_real_records_are_not_deduplicated(self):
        rows, _ = normalize_sales([sale(20), sale(20)], now=NOW)
        self.assertEqual(len(rows), 2)

    def test_invalid_and_future_sales_are_excluded(self):
        rows, invalid = normalize_sales([sale(20, -1), sale(20, 20, 0), sale(29), sale(20, float('nan'))], now=NOW)
        self.assertEqual(rows, [])
        self.assertEqual(invalid, 4)

    def test_expired_lots_and_bids_are_not_buyout_offers(self):
        rows = [{"amount": 2, "buyoutPrice": 100, "endTime": "2026-10-29T12:00:00Z"},
                {"amount": 1, "buyoutPrice": 50, "endTime": "2026-10-27T12:00:00Z"},
                {"amount": 1, "startPrice": 1, "endTime": "2026-10-29T12:00:00Z"}]
        lots = normalize_lots(rows, NOW)
        self.assertEqual(len(lots), 1)
        self.assertEqual(lots[0]["unit_price"], 50)

    def test_missing_days_are_not_filled(self):
        snapshot = {"rows": [sale(23), sale(25), sale(26), sale(27)], "all_history_complete": True}
        data = prepare_series(snapshot, [], {"days": 30}, NOW)
        self.assertEqual([x["date"] for x in data["series"]], ['2026-10-25','2026-10-26','2026-10-27'])
        self.assertEqual(len(data["daily"]), 4)

    def test_no_suffix_when_yesterday_missing(self):
        data = prepare_series({"rows": [sale(25), sale(26)], "all_history_complete": True}, [], {"days":30}, NOW)
        self.assertEqual(data["series"], [])

    def test_variants_are_kept_separate(self):
        data = prepare_series({"rows": [sale(27,100,extra={"ptn":0}),sale(27,1000,extra={"ptn":15})], "all_history_complete":True},
                              [{"variant":'{"ptn":0}'}], {"days":30}, NOW)
        self.assertEqual(data["daily"][0]["price"], 100)

    def test_truncated_first_day_is_not_treated_as_complete(self):
        data = prepare_series({"rows":[sale(25),sale(26),sale(27)],"all_history_complete":False}, [], {"days":30}, NOW)
        self.assertEqual(len(data["series"]), 2)

    def test_amount_filter_applies_to_history_too(self):
        data = prepare_series({"rows":[sale(27,100,1),sale(27,1000,10)],"all_history_complete":True}, [], {"days":30,"min_amount":10,"max_amount":10}, NOW)
        self.assertEqual(len(data["sales"]),1)

    def test_outlier_filter_has_no_future_leakage(self):
        rows, _ = normalize_sales([sale(i,100 if i != 20 else 100000) for i in range(1,28)], now=NOW)
        before, _ = past_only_filter(rows[:22], True)
        after, _ = past_only_filter(rows, True)
        self.assertEqual(before, [x for x in after if x['time'] <= rows[21]['time']])
        self.assertNotIn(100000, [x['price'] for x in after])

    def test_repeated_history_page_stops_without_duplicate_rows(self):
        class FakeAuction(Auction):
            def get(self, *args, **kwargs):
                return {"total":5000,"prices":[sale(27)]*200}
        reply = FakeAuction('x','y').history('RU','test',90,4)
        self.assertEqual(len(reply['rows']),200)
        self.assertIn('повторило',reply['notes'][0])
        self.assertFalse(reply['all_history_complete'])

    def test_invalid_settings_rejected(self):
        with self.assertRaises(LabError):
            valid_settings({"fee":float('nan')})
        with self.assertRaises(LabError):
            valid_settings({"min_amount":10,"max_amount":2})

    def test_secret_cannot_follow_cross_origin_redirect(self):
        req=urllib.request.Request('https://eapi.stalzone.com/test',headers={'Client-Secret':'test-only'})
        with self.assertRaises(LabError):
            RestrictedRedirect().redirect_request(req,None,302,'',{},'https://example.org/test')

    def test_baseline_uses_only_training_prefix(self):
        series=[{"date":(NOW-timedelta(days=45-i)).date().isoformat(),"price":100+i} for i in range(45)]
        result=run({"root":".","series":series},'median')
        self.assertEqual(len(result['forecast']['point']),91)
        for horizon in (1,7,14,30):
            v=result['validation'][str(horizon)]
            for origin, predicted, actual in zip(v.get('origins',[]),v.get('predicted',[]),v.get('actual',[])):
                self.assertEqual(predicted,100+origin-4)
                self.assertEqual(actual,100+origin+horizon)


class LocalServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.state=State(cls.tmp.name)
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.server.state=cls.state
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()
        cls.base=f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.tmp.cleanup()

    def test_page_injects_nonce_and_serves_assets(self):
        with urllib.request.urlopen(self.base) as reply:
            html=reply.read().decode()
            self.assertIn(self.state.nonce,html)
            self.assertIn("frame-ancestors 'none'",reply.headers['Content-Security-Policy'])

    def test_post_without_nonce_rejected(self):
        req=urllib.request.Request(self.base+'/api/connect',data=b'{}',headers={'Content-Type':'application/json'})
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        self.assertEqual(err.exception.code,403)

    def test_credentials_are_encrypted_and_not_exposed_in_state(self):
        sentinel='synthetic-secret-for-local-test-only'
        req=urllib.request.Request(self.base+'/api/connect',data=json.dumps({'client_id':'1234','secret':sentinel}).encode(),
                                   headers={'Content-Type':'application/json','X-Lab-Session':self.state.nonce})
        with patch('api_credentials._crypt',return_value=b'ENCRYPTED-FIXTURE'):
            urllib.request.urlopen(req).close()
        self.assertNotIn(sentinel,json.dumps(self.state.view()))
        self.assertTrue((Path(self.tmp.name)/'config/game-api.key').exists())
        self.assertNotIn(sentinel.encode(),(Path(self.tmp.name)/'config/game-api.key').read_bytes())


if __name__ == '__main__':
    unittest.main()
