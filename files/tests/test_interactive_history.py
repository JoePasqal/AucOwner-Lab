"""Lazy history exposes only selected observations and requires a local session."""
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from analysis import analyze
from app import Handler, State
from market import UTC, atomic_json


class FullHistoryTests(unittest.TestCase):
    def test_full_history_callback_preserves_trades_without_seller_or_other_variant(self):
        now=datetime.now(UTC)
        rows=[{'time':(now-timedelta(seconds=i+1)).isoformat(),'price':100,'amount':1,
               'additional':{'ptn':0},'seller':'PRIVATE_NAME'} for i in range(3600)]
        rows.append({'time':(now-timedelta(seconds=1)).isoformat(),'price':999,'amount':1,'additional':{'ptn':15}})
        received=[]
        def save(report,sales):
            received.extend({k:r[k] for k in ('time','price','amount')} for r in sales)
            return 'a'*48
        with tempfile.TemporaryDirectory() as root, patch('analysis.measure_method',return_value={'error':'Synthetic unavailable'}):
            report=analyze(root,{'id':'testx','group':'armor'},{'rows':rows,'downloaded':now.isoformat(),'notes':[],'all_history_complete':True},[],
                           {'days':90,'fee':5,'variant':'{"ptn":0}'},threading.Event(),lambda _:None,publish_sales=save)
        self.assertEqual(len(received),3600)
        self.assertLess(len(report['chart_sales']),len(received))
        self.assertTrue(all(r['price']==100 and set(r)=={'time','price','amount'} for r in received))
        self.assertEqual(report['sales_token'],'a'*48)

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=State(self.tmp.name)
        self.handler=type('TestHandler',(Handler,),{'state':self.state})
        self.server=ThreadingHTTPServer(('127.0.0.1',0),self.handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url=f'http://127.0.0.1:{self.server.server_port}'
        atomic_json(Path(self.tmp.name)/'results/report-sales/RU-testx.json',{'token':'a'*48,'item':{'id':'testx'},'region':'RU','rows':[{'time':datetime.now(UTC).isoformat(),'price':100,'amount':1}]})
    def tearDown(self):self.server.shutdown();self.server.server_close();self.state.close();self.tmp.cleanup()
    def request(self,query,nonce=True):
        request=Request(self.url+'/api/report-sales?'+query,headers={'X-Lab-Session':self.state.nonce} if nonce else {})
        try:
            with urlopen(request) as response:return response.status,json.load(response)
        except HTTPError as error:return error.code,json.load(error)
    def test_local_session_required(self):
        self.assertEqual(self.request('region=RU&id=testx&token='+'a'*48,nonce=False)[0],403)
    def test_matching_report_token_returns_only_rows(self):
        code,data=self.request('region=RU&id=testx&token='+'a'*48)
        self.assertEqual(code,200);self.assertEqual(set(data),{'rows','token'})
    def test_old_token_does_not_mix_new_report_rows(self):
        self.assertEqual(self.request('region=RU&id=testx&token='+'b'*48)[0],409)
    def test_invalid_path_and_token_are_rejected(self):
        for query in ['region=OTHER&id=testx&token='+'a'*48,'region=RU&id=../testx&token='+'a'*48,'region=RU&id=testx&token=bad']:
            self.assertEqual(self.request(query)[0],400)
    def test_hidden_item_is_not_exposed(self):
        with patch.object(self.state,'catalog_allowed',return_value=False):
            self.assertEqual(self.request('region=RU&id=testx&token='+'a'*48)[0],404)


if __name__=='__main__':unittest.main()
