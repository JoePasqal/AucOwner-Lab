from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import State, Handler
from trades import TradeBook

item = {'id':'qatest3','name':'Проверка баланса'}
params = {'quantity':2,'buy_price':200000,'planned_price':300000,'fee':5}
with TemporaryDirectory() as root:
    state = State(root)
    first = state.trades.create(item,'RU',params)
    second = state.trades.create(item,'RU',dict(params,quantity=1,buy_price=100000,planned_price=150000,fee=10))
    other = state.trades.create(item,'EU',dict(params,quantity=8))
    path=state.trades.path
    previous=json.loads(path.read_text())
    previous.pop('balances',None)
    path.write_text(json.dumps(previous))
    state.trades=TradeBook(root)
    assert state.trades.error is None
    assert state.trades.view()['capital']['RU']==dict(balance=None,invested=500000,proceeds=705000,at_cost=None,potential=None)
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        server.state=state
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        base=f'http://127.0.0.1:{server.server_port}'
        headers={'X-Lab-Session':state.nonce,'Content-Type':'application/json'}
        def request(path, payload=None):
            data=None if payload is None else json.dumps(payload).encode()
            with urlopen(Request(base+path, data=data, headers=headers),timeout=4) as resp:
                return json.load(resp)
        def capital(region='RU'):
            return request('/api/state')['trades']['capital'][region]
        def balance(amount,region='RU'):
            assert request('/api/trade-balance',dict(region=region,balance=amount))=={'ok':True}
        try:
            assert request('/api/state')['version']=='0.4.37'
            assert 'trade-balance-form' in urlopen(base,timeout=4).read().decode()
            balance(1000000)
            balance(50000,'EU')
            assert capital()==dict(balance=1000000,invested=500000,proceeds=705000,at_cost=1500000,potential=1705000)
            assert capital('EU')==dict(balance=50000,invested=1600000,proceeds=2280000,at_cost=1650000,potential=2330000)
            request('/api/trade-update',dict(params,id=first,planned_price=350000))
            assert capital()['potential']==1800000
            request('/api/trade-sell',dict(params,id=first,sold_price=320000))
            assert capital()==dict(balance=1000000,invested=100000,proceeds=135000,at_cost=1100000,potential=1135000)
            assert request('/api/state')['trades']['summary']['realized_profit']==208000
            for bad in [dict(region='RU'),dict(region='RU',balance=True),dict(region='RU',balance=-1),dict(region='RU',balance=1.5),dict(region='WA',balance=0),dict(region='RU',balance=10**15+1)]:
                try:
                    request('/api/trade-balance',bad)
                    raise AssertionError(bad)
                except HTTPError as error:
                    assert error.code==400,bad
            assert capital()['balance']==1000000
            new=TradeBook(root).view()
            assert new['capital']['RU']==capital() and new['capital']['EU']==capital('EU')
            assert len(new['open'])==2 and len(new['history'])==1
            balance(0)
            assert capital()['potential']==135000
            balance(None)
            assert capital()['potential'] is None and capital()['invested']==100000
            request('/api/trade-delete',dict(id=second,confirmed=True))
            assert capital()['invested']==capital()['proceeds']==0
            assert TradeBook(root).view()['capital']['EU']==capital('EU')
        finally:
            server.shutdown()
            thread.join(timeout=3)
            state.close()
print('Legacy journal, balance HTTP, per-region totals, edit/sale/removal, zero/clear, validation, and restart: OK')
