import sys
from pathlib import Path
import json
import re
import subprocess
import time
from urllib.request import urlopen, Request

p = subprocess.Popen([sys.executable,'-u',str(Path(__file__).with_name('watch_server.py'))],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
try:
    port = p.stdout.readline().strip()
    assert port.isdigit(), port
    base='http://127.0.0.1:'+port
    html=urlopen(base,timeout=3).read().decode()
    nonce=re.search(r'name="lab-session" content="([^"]+)"',html)[1]
    headers={'X-Lab-Session':nonce,'Content-Type':'application/json'}
    def state():
        return json.load(urlopen(Request(base+'/api/state',headers=headers),timeout=3))
    assert state()['version']=='0.4.37'
    for item,region in [('qatest1','EU'),('qatest1','EU'),('qatest2','NA')]:
        data=json.dumps({'id':item,'region':region,'from_watch':True,'timezone':'Asia/Yekaterinburg'}).encode()
        with urlopen(Request(base+'/api/analyze',data=data,headers=headers),timeout=3) as resp:
            assert resp.status==200,resp.status
        deadline=time.monotonic()+8
        while True:
            current=state()
            if not current['job']['busy']:break
            assert time.monotonic()<deadline,current['job']
            time.sleep(.05)
        report=current['report']
        assert report and report['item']['id']==item and report['region']==region,current['job']
        assert report['processing']['phase']=='done',report['processing']
        assert current['region']=='RU'
    print('HTTP analysis from watch, missing/fresh/stale snapshots and two non-current regions: OK')
finally:
    p.terminate()
    calls, errors = p.communicate(timeout=10)
    print(calls,errors,sep='')
assert calls.splitlines() == ['API EU qatest1 lots', 'API EU qatest1 history', 'API NA qatest2 lots', 'API NA qatest2 history']
