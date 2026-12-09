import json,time,tempfile
from datetime import datetime,timedelta
from pathlib import Path
from inventory_boost import InventoryBoost
from market import UTC,stamp,RequestGate,Cancelled
import threading

with tempfile.TemporaryDirectory() as root:
    root=Path(root)
    market=root/'data/market';market.mkdir(parents=True)
    now=datetime.now(UTC)
    old=(now-timedelta(days=30)).isoformat()
    recent=(now-timedelta(hours=1)).isoformat()
    rows=[{'time':old,'amount':1,'price':100000,'additional':{}} for _ in range(19999)]
    rows.append({'time':recent,'amount':1,'price':100000,'additional':{}})
    snapshot={'downloaded':now.isoformat(),'rows':rows,'notes':[]}
    book={'open':[]}
    for index in range(40):
        item={'id':f'bench{index}','name':f'Bench {index}'}
        book['open'].append({'item':item,'region':'RU','quantity':1})
        raw={'item':dict(item,scanned=now.isoformat()),'snapshot':snapshot,'settings':{},
             'lots':[{'unit_price':300000,'amount':1,'end':(now+timedelta(hours=1)).isoformat()}]}
        (market/f"RU-{item['id']}.json").write_text(json.dumps(raw,separators=(',',':')))
    boost=InventoryBoost(root,lambda *a,**k:None)
    boost.configure({'enabled':True})
    durations=[]
    for _ in range(2):
        began=time.perf_counter();boost.monitor(root,book,lambda _:True,now);durations.append(time.perf_counter()-began)
    print(json.dumps({'items':40,'sales_per_item':20000,'first_seconds':round(durations[0],4),'repeat_seconds':round(durations[1],4)}))

gate=RequestGate();gate.defer(4)
a,b=threading.Event(),threading.Event()
def run(stop):
    try:gate.wait(stop)
    except Cancelled:pass
first=threading.Thread(target=run,args=(a,));first.start()
while not gate.lock.locked():time.sleep(.005)
began=time.perf_counter();second=threading.Thread(target=run,args=(b,));second.start()
timer=threading.Timer(.3,b.set);timer.start();second.join(2)
print(json.dumps({'request_gate_cancel_seconds':round(time.perf_counter()-began,4)}))
a.set();first.join();timer.cancel()
