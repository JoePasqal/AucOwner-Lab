"""Chart samples keep original transactions and exclude unrelated metadata."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from analysis import chart_observations, analyze
from app import State
from market import UTC, stamp
from storage import MarketEvidence
from trades import TradeBook


class ChartSampleTests(unittest.TestCase):
    def rows(self, n):
        now=datetime.now(UTC)-timedelta(days=1)
        return [{'time':(now+timedelta(seconds=i)).isoformat(),'price':100+i,'amount':1,
                 'variant':'{}','seller':'SYNTHETIC_PRIVATE_SELLER'} for i in range(n)]
    def test_small_history_keeps_exact_time_price_and_amount_without_averaging(self):
        source=self.rows(10);source[3]['amount']=7
        result,meta=chart_observations({'sales':source})
        self.assertEqual(result[3],{k:source[3][k] for k in ('time','price','amount')})
        self.assertEqual(meta,{'total':10,'shown':10,'sampled':False,'median':104.5})
        self.assertFalse(any('seller' in row or 'variant' in row for row in result))
    def test_large_sample_is_bounded_and_preserves_endpoints_and_price_extremes(self):
        rows=self.rows(10000);rows[31]['price']=1;rows[9055]['price']=1000000
        result,meta=chart_observations({'sales':rows})
        self.assertLessEqual(len(result),3000);self.assertTrue(meta['sampled'])
        for index in (0,9999,31,9055):self.assertTrue(any(x['time']==rows[index]['time'] for x in result))
        self.assertEqual(result,sorted(result,key=lambda x:x['time']))
        originals={x['time']:x for x in rows}
        for row in result:self.assertEqual(row['price'],originals[row['time']]['price'])
    def test_median_uses_all_trades_before_chart_sampling(self):
        rows=self.rows(7)
        for row, price in zip(rows, [1,100,100,100,100,100,1000]):
            row['price']=price
        displayed, meta=chart_observations({'sales':rows}, limit=4)
        self.assertEqual([row['price'] for row in displayed], [1,1000])
        self.assertEqual(meta['median'], 100)
        self.assertEqual(meta['total'], 7)

    def test_report_keeps_variant_filter_and_original_transaction_time(self):
        now=datetime.now(UTC)
        rows=[{'time':(now-timedelta(days=i)).isoformat(),'price':100,'amount':1,'additional':{'ptn':0}} for i in range(1,12)]
        rows.append({'time':(now-timedelta(days=1)).isoformat(),'price':1000,'amount':1,'additional':{'ptn':15}})
        snapshot={'rows':rows,'downloaded':stamp(),'notes':[], 'all_history_complete':True}
        with patch('analysis.measure_method',return_value={'error':'Synthetic model unavailable'}):
            report=analyze('.',{'id':'fixture','group':'container'},snapshot,[],{'days':90,'fee':5},threading.Event(),lambda _:None)
        self.assertTrue(report['chart_sales'])
        self.assertTrue(all(row['price']==100 for row in report['chart_sales']))
        self.assertEqual(report['chart_sales'][0]['time'],rows[10]['time'])
        self.assertEqual(report['chart_meta']['median'],100)
    def test_empty_history_has_no_fabricated_points(self):
        result,meta=chart_observations({'sales':[]})
        self.assertEqual(result,[]);self.assertEqual(meta['shown'],0)


class RankMetadataTests(unittest.TestCase):
    def test_new_trade_keeps_official_semantic_color(self):
        with tempfile.TemporaryDirectory() as root:
            book=TradeBook(root)
            book.create({'id':'fixture','name':'Test','group':'armor','color':'RANK_MASTER'},'RU',{'quantity':1,'buy_price':10,'planned_price':20,'fee':5})
            self.assertEqual(TradeBook(root).view()['open'][0]['item']['color'],'RANK_MASTER')
    def test_old_trade_without_color_is_enriched_without_changing_saved_money(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            try:
                item={'id':'fixture','name':'Test','group':'armor','color':'RANK_STALKER'}
                state.index={'items':[item]};state.evidence=MarketEvidence(root,'RU')
                state.trades.create({k:v for k,v in item.items() if k!='color'},'RU',{'quantity':1,'buy_price':10,'planned_price':20,'fee':5})
                before=state.trades.path.read_bytes()
                view=state.view()
                self.assertEqual(view['trades']['open'][0]['item']['color'],'RANK_STALKER')
                self.assertEqual(state.trades.path.read_bytes(),before)
            finally:state.close()
    def test_trade_choices_keep_color_without_new_api_requests(self):
        with tempfile.TemporaryDirectory() as root:
            state=State(root)
            try:
                item={'id':'fixture','name':'Test','group':'armor','color':'RANK_VETERAN'}
                state.index={'items':[item]};state.evidence=MarketEvidence(root,'RU');state.evidence.observe('fixture',sales=True)
                self.assertEqual(state.trade_choices('armor')[0]['color'],'RANK_VETERAN')
            finally:state.close()


if __name__=='__main__':unittest.main()
