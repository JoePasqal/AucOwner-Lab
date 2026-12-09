"""Durable card summaries; price history remains in the existing market archives."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import threading
from market import UTC, LabError, atomic_json, number, parse_time, prepare_series, summary
from catalog_liquidity import catalog_liquidity

SETTING_KEYS = ('days','fee','min_return','min_amount','max_amount','outliers','price_per_unit','variant')
FIELDS = ('scanned','has_lots','lots_count','lots_total_api','best','scan_settings','rank',
          'history_days','model_days','history_notes','market_status','liquidity')


def scan_order(item):
    edge = number((item.get('rank') or {}).get('net_edge_pct'))
    return (not bool(item.get('scanned')), -(edge if edge is not None else float('-inf')),
            str(item.get('name','')).casefold())


def safe_lots(rows):
    result=[]
    for row in rows if isinstance(rows,list) else []:
        if not isinstance(row,dict): continue
        price,total,amount = (number(row.get(k)) for k in ('unit_price','total_price','amount'))
        if price is None or total is None or amount is None or min(price,total,amount)<=0:continue
        result.append({'unit_price':price,'total_price':total,'amount':amount,
                       'variant':str(row.get('variant','{}')),'end':row.get('end'),'start':row.get('start')})
    return sorted(result,key=lambda x:x['unit_price'])


class ScanResults:
    def __init__(self, root, region):
        self.root, self.region = Path(root),region
        self.path=self.root/'data'/f'catalog-scans-{region}.json'
        self.lock=threading.RLock();self.entries={};self.dirty=False
        try:
            data=json.loads(self.path.read_text(encoding='utf-8'))
            if data.get('schema')==1 and data.get('region')==region and isinstance(data.get('items'),dict):
                for key,value in data['items'].items():
                    if isinstance(value,dict) and parse_time(value.get('scanned')):
                        # Ignore any corrupt/non-finite entry and recover it from the raw snapshot later.
                        clean={k:deepcopy(value[k]) for k in FIELDS if k in value}
                        if isinstance(clean.get('scan_settings'),dict):
                            clean['scan_settings']={k:v for k,v in clean['scan_settings'].items() if k in SETTING_KEYS}
                        json.dumps(clean,allow_nan=False)
                        self.entries[key]=clean
        except (OSError,ValueError,TypeError):
            pass

    def remember(self, item, flush=True):
        if not parse_time(item.get('scanned')):return
        cell={k:deepcopy(item[k]) for k in FIELDS if k in item}
        if 'scan_settings' in cell:
            cell['scan_settings']={k:v for k,v in cell['scan_settings'].items() if k in SETTING_KEYS}
        with self.lock:
            self.entries[item['id']]=cell;self.dirty=True
            if flush:self.flush()

    def flush(self):
        with self.lock:
            if self.dirty:
                atomic_json(self.path,{'schema':1,'region':self.region,'items':self.entries})
                self.dirty=False

    def restore(self,item):
        with self.lock:
            if item['id'] not in self.entries:self._migrate(item)
            if item['id'] in self.entries and 'liquidity' not in self.entries[item['id']]:
                try:
                    raw=json.loads((self.root/'data'/'market'/f"{self.region}-{item['id']}.json").read_text(encoding='utf-8'))
                    if raw.get('item',{}).get('id') == item['id']:
                        self.entries[item['id']]['liquidity']=catalog_liquidity(raw.get('snapshot',{}),safe_lots(raw.get('lots',[])),
                            raw.get('item',{}).get('scanned'),raw.get('item',{}).get('lots_total_api'),raw.get('settings',{}))
                        self.dirty=True
                except (OSError,ValueError,TypeError,KeyError):
                    pass
            return dict(item,**deepcopy(self.entries.get(item['id'],{})))

    def _migrate(self,item):
        if not str(item.get('id','')).isalnum():return
        path=self.root/'data'/'market'/f"{self.region}-{item['id']}.json"
        try:
            raw=json.loads(path.read_text(encoding='utf-8'))
            if raw.get('item',{}).get('id')!=item['id']:return
            snapshot=raw.get('snapshot',{})
            scanned=raw.get('item',{}).get('scanned') or snapshot.get('downloaded')
            reference=parse_time(snapshot.get('downloaded')) or parse_time(scanned)
            if not reference or not isinstance(snapshot.get('rows'),list):return
            settings={k:v for k,v in raw.get('settings',{}).items() if k in SETTING_KEYS}
            lots=safe_lots(raw.get('lots',[]))
            prepared=prepare_series(snapshot,lots,settings,now=reference)
            info=summary(prepared,snapshot,settings,now=reference)
            restored=dict(item,scanned=scanned,has_lots=bool(lots),lots_count=len(lots),
                          lots_total_api=raw.get('item',{}).get('lots_total_api'),
                          best=lots[0] if lots else None,scan_settings=settings,rank=info,
                          history_days=len(prepared['daily']),model_days=len(prepared['series']),
                          history_notes=snapshot.get('notes',[]))
            self.remember(restored,flush=False)
        except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError,LabError):
            # One malformed old cache must not prevent opening the whole category.
            return
