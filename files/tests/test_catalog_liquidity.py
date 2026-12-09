"""Market activity must not confuse stacks, old archives or short samples."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from market import UTC, atomic_json
from catalog_liquidity import catalog_liquidity, liquidity_view
from scan_results import ScanResults
from app import State

NOW = datetime.now(UTC)


def sale(hours, amount=1):
    return {'time': (NOW-timedelta(hours=hours)).isoformat(), 'price': 100*amount, 'amount': amount}


def snapshot(rows, **kw):
    return dict(rows=rows, downloaded=NOW.isoformat(), notes=[], **kw)


class CatalogLiquidityTests(unittest.TestCase):
    def test_48h_fixed_denominator_transactions_not_units(self):
        rows = [sale(.1,1000), sale(1), sale(47), sale(48), sale(49), sale(-1)]
        result=catalog_liquidity(snapshot(rows,all_history_complete=True),[],NOW.isoformat(),0)
        self.assertEqual(result['records'],3)
        self.assertEqual(result['sales_per_day'],1.5)
        # Invalid/future records prevent a claim of complete coverage.
        self.assertFalse(result['complete'])

    def test_short_partial_sample_is_never_extrapolated_to_24h(self):
        result=catalog_liquidity(snapshot([sale(i/100) for i in range(200)]),[],NOW.isoformat())
        view=liquidity_view(result,now=NOW)
        self.assertEqual(view['sales_per_day'],100)
        self.assertTrue(view['sortable'])
        self.assertFalse(view['complete'])
        self.assertEqual(view['level'],'sample')

    def test_too_few_partial_records_are_unknown_not_low(self):
        result=catalog_liquidity(snapshot([sale(1)]),[],NOW.isoformat())
        self.assertEqual(liquidity_view(result,now=NOW)['status'],'insufficient')

    def test_complete_quiet_market_can_have_zero_activity(self):
        result=catalog_liquidity(snapshot([sale(100)],all_history_complete=True),[],NOW.isoformat(),0)
        view=liquidity_view(result,now=NOW)
        self.assertTrue(view['sortable'])
        self.assertEqual(view['level'],'low')
        self.assertEqual(view['sales_per_day'],0)

    def test_old_archived_sale_cannot_prove_current_coverage(self):
        result=catalog_liquidity(snapshot([sale(1),sale(100)],archive={'records':2},oldest_sale=sale(1)['time']),[],NOW.isoformat())
        self.assertFalse(result['complete'])

    def test_prefix_reaches_period_and_unreliable_disables_completeness(self):
        for unreliable in (False,True):
            result=catalog_liquidity(snapshot([sale(1),sale(49)],coverage_unreliable=unreliable),[],NOW.isoformat())
            self.assertEqual(result['complete'],not unreliable)

    def test_coverage_archive_gap_is_not_filled(self):
        for end in (sale(10)['time'],sale(1)['time']):
            result=catalog_liquidity(snapshot([sale(1),sale(100)],archive={},newest_sale=sale(1)['time'],
                coverage_intervals=[{'start':sale(100)['time'],'end':end}]),[],NOW.isoformat())
            self.assertEqual(result['complete'],end==sale(1)['time'])

    def test_freshness_checked_again_without_scanning(self):
        result=catalog_liquidity(snapshot([sale(1)],all_history_complete=True),[],NOW.isoformat(),0)
        self.assertTrue(liquidity_view(result,now=NOW)['sortable'])
        self.assertEqual(liquidity_view(result,now=NOW+timedelta(days=2))['status'],'stale')
        self.assertEqual(liquidity_view(result,now=NOW-timedelta(hours=1))['status'],'stale')

    def test_competition_ignores_expired_and_user_filter_is_unknown(self):
        lots=[{'unit_price':100,'amount':1,'end':(NOW+timedelta(hours=1)).isoformat()},
              {'unit_price':100,'amount':1,'end':(NOW-timedelta(hours=1)).isoformat()}]
        value=catalog_liquidity(snapshot([sale(1)]),lots,NOW.isoformat(),200)
        self.assertEqual(value['buyouts'],1)
        self.assertFalse(value['competition_complete'])
        self.assertIsNone(liquidity_view(value,now=NOW+timedelta(hours=1))['buyouts'])
        value=catalog_liquidity(snapshot([sale(1)]),lots,NOW.isoformat(),200,{'max_price':100})
        self.assertIsNone(value['buyouts'])

    def test_legacy_scan_migrates_without_network_or_models_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as root:
            item={'id':'x','name':'Тест','scanned':NOW.isoformat()}
            cache=ScanResults(root,'RU');cache.remember(item)
            atomic_json(Path(root)/'data/market/RU-x.json',{'item':item,'snapshot':snapshot([sale(i) for i in range(8)]),'lots':[]})
            with patch('market.public_get',side_effect=AssertionError('No network')):
                restored=cache.restore(item);cache.flush()
            self.assertEqual(restored['liquidity']['records'],8)
            self.assertEqual(ScanResults(root,'RU').restore(item)['liquidity'],restored['liquidity'])
            self.assertNotIn('liquidity',ScanResults(root,'EU').restore({'id':'x','name':'Тест'}))

    def test_view_ages_cached_metric_without_mutating_persisted_value(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            try:
                result=catalog_liquidity(snapshot([sale(i) for i in range(8)]),[],NOW.isoformat())
                state.items=[{'id':'x','name':'Тест','liquidity':result}]
                first=state.view()['items'][0]['liquidity']
                self.assertTrue(first['sortable'])
                self.assertNotIn('sortable',state.items[0]['liquidity'])
                json.dumps(state.view(),allow_nan=False)
            finally:state.close()

    def test_scan_counts_all_variants_and_unfiltered_competition(self):
        from storage import MarketEvidence
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            item={'id':'x','name':'Тест','group':'armor','realm':'ru'}
            state.index={'items':[item]};state.active_group='armor'
            state.evidence=MarketEvidence(root,'RU');state.refresh_catalog_page()
            class Fake:
                calls=2
                def get(self,*args,**kwargs):
                    return {'lots':[{'amount':1,'buyoutPrice':p,'endTime':(NOW+timedelta(hours=1)).isoformat()} for p in (80,100,120)],'total':3}
                def history(self,*args,**kwargs):
                    rows=[sale(i) for i in range(1,9)]+[sale(49)]
                    rows[0]['additional']={'ptn':15}
                    return snapshot(rows,all_history_complete=True)
            try:
                with patch.object(state,'auction',return_value=Fake()):
                    state.scan({'ids':['x'],'max_price':90})
                card=state.view()['items'][0]
                self.assertEqual(card['lots_count'],1)
                self.assertEqual(card['liquidity']['buyouts'],3)
                self.assertEqual(card['liquidity']['records'],8)
                self.assertEqual(card['liquidity']['sales_per_day'],4)
                self.assertTrue(card['liquidity']['complete'])
                state.refresh_catalog_page()
                self.assertEqual(state.items[0]['liquidity']['buyouts'],3)
            finally:state.close()


if __name__=='__main__':unittest.main()
