"""AucOwner Lab: a Windows local application served only on loopback."""
from __future__ import annotations

import argparse
import copy
import concurrent.futures
import json
import mimetypes
import os
import secrets
import sys
import threading
import traceback
import time
import urllib.parse
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from market import (API_BASES, GROUPS, Auction, Cancelled, Catalog, LabError,
                    atomic_json, normalize_lots, normalize_sales, prepare_series, stamp, summary)
from storage import HistoryArchive, MarketEvidence, binding_blocks_auction, live_lot_evidence
from analysis import analyze
from catalog_rules import catalog_group
from exclusions import Exclusions
from pollinations_client import Pollinations
from explain_facts import explanation_parts
from watchlist import Watchlist
from windows_notifications import WindowsNotifications
from sound_alerts import SoundAlerts
from market import RequestGate
from game_oauth import AppTokens
from trades import TradeBook, decimal_field
import market_assistant
import trade_selection
from scan_results import ScanResults, scan_order
from auto_scan import CategoryScanner
from stack_prices import supports_stacks
from catalog_liquidity import catalog_liquidity, liquidity_view
from market import UTC, parse_time
from market_locks import item_lock, market_task
from api_credentials import load_profiles, save_profiles
from opportunity_scanner import OpportunityScanner
from inventory_boost import InventoryBoost

VERSION = "0.4.37"
WEB = Path(__file__).parent / "web"


class State:
    def __init__(self, root):
        self.root = Path(root).resolve()
        for part in ("data/market", "results/reports", "cache", "temp"):
            (self.root / part).mkdir(parents=True, exist_ok=True)
        self.catalog = Catalog(self.root)
        self.exclusions = Exclusions()
        self.ai = Pollinations(self.root)
        self.assistant_ai_lock = threading.Lock()
        self.trades = TradeBook(self.root)
        self.nonce = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        profiles,self.credential_error=load_profiles(self.root)
        self.credentials = profiles.get('main')
        self.secondary_credentials = profiles.get('secondary')
        self.index = None
        self.evidence = None
        self.active_group = ""
        self.page_offset = 0
        self.items = []
        self.scan_results = {}
        self.report = None
        self.report_revision = 0
        self.reports = []
        self.job = {"busy": False, "message": "Каталог загружается автоматически. Для сканирования подключите API.", "done": 0, "total": 0, "calls": 0}
        self.events = []
        self.region = "RU"
        self.worker = None
        self.market_refresh = {"active":False,"revision":0,"rows":[],"region":None,"scope":None}
        self.work_lock = threading.Lock()
        self.boost_refresh={'active':False,'revision':0,'rows':[]}
        self.secondary_lock=threading.Lock()
        self.secondary_stop=threading.Event();self.secondary_worker=None
        self.secondary_job={'calls':0,'message':''}
        self.secondary_gate=RequestGate();self.secondary_tokens=AppTokens()
        self.secondary_requests=0
        self.api_gate = RequestGate()
        self.oauth_tokens = AppTokens()
        self.sounds = SoundAlerts(self.root, WEB / 'Attent.wav', WEB / 'we-were-attacked.wav')
        self.notifier = WindowsNotifications(sounds=self.sounds)
        self.boost=InventoryBoost(self.root,self.notifier.notify)
        self.watch = Watchlist(self.root, self.watch_api,
                               self.catalog_allowed,
                               self.secondary_lock, self.notifier, manual_busy=lambda: False,
                               hidden=self.exclusions.user_hidden)
        self.auto = CategoryScanner(self.auto_scan_one,self.work_lock,lambda:self.job['busy'],self.api_gate.defer)
        self.fast=OpportunityScanner(self.root,self.secondary_lock,self.fast_refresh_one,self.notify_opportunities,
            self.watch.check_due_once,lambda:self.market_refresh['active'] or self.boost_refresh['active'],self.secondary_rejected,
            inventory_candidates=lambda:self.boost.candidates(self.trades.view(),self.catalog_allowed) if self.secondary_credentials and not self.boost.stop_event.is_set() else [],
            inventory_stop=lambda:self.boost.stop_event)

    def log(self, text):
        with self.lock:
            self.job["message"] = text
            self.events.append({"time": datetime.now().strftime("%H:%M:%S"), "message": text})
            self.events = self.events[-60:]

    def start(self, task, *, exclusive=True):
        with self.lock:
            if self.job["busy"]:
                raise LabError("Уже выполняется задача. Дождитесь окончания или нажмите Стоп.")
            self.stop.clear()
            self.job = {"busy": True, "message": "Запуск…", "done": 0, "total": 0, "calls": 0}
        def work():
            began = time.perf_counter()
            try:
                if self.work_lock.locked():
                    self.log('Ожидаем завершения текущей фоновой проверки…')
                if exclusive:
                    with self.work_lock:
                        task()
                else:
                    task()
                self.log("Готово. " + self.job["message"])
            except (LabError, Cancelled) as exc:
                self.log(str(exc))
            except Exception as exc:
                # Do not log request headers, credentials, or raw HTTP response bodies.
                self.log(f"Ошибка {type(exc).__name__}. Проверьте соединение и формат данных.")
            finally:
                with self.lock:
                    self.job["busy"] = False
                    self.job["elapsed"] = round(time.perf_counter() - began, 1)
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def catalog_allowed(self, item):
        return item.get('catalog_listed', True) and not binding_blocks_auction(item) and not self.exclusions.blocked(item)

    def view(self):
        with self.lock:
            groups, all_possible, confirmed = [], [], []
            if self.index:
                all_possible = [x for x in self.index["items"] if self.catalog_allowed(x)]
                confirmed = [x for x in all_possible if self.evidence.confirmed(x)]
                ordered = list(self.catalog.rules.groups)
                known = {x['id'] for x in ordered}
                ordered += [{'id':k,'name':GROUPS.get(k,k)} for k in sorted({x['group'] for x in all_possible}-known)]
                for group in ordered:
                    key = group['id']
                    groups.append(dict(group, count=sum(x['group']==key for x in all_possible),
                                       candidates=sum(x['group']==key for x in all_possible),
                                       confirmed=sum(x['group']==key for x in confirmed)))
            group_items = [x for x in all_possible if x["group"] == self.active_group]
            trades = self.trades.view()
            colors = {x['id']:x.get('color','') for x in self.index['items']} if self.index else {}
            for row in trades['open'] + trades['history']:
                if row.get('region') == self.region and colors.get(row['item']['id']):
                    row['item']['color'] = colors[row['item']['id']]
            return {"version": VERSION, "boost":self.boost.view(trades,self.catalog_allowed),"boost_refresh":copy.deepcopy(self.boost_refresh), "fast":self.fast.view(),"secondary_connected":self.secondary_credentials is not None,"secondary_requests":self.secondary_requests,"secondary_job":dict(self.secondary_job),"credential_error":self.credential_error,"api_profiles":{name:{"configured":bool(value),"client_id":value[0] if value else ""} for name,value in [("main",self.credentials),("secondary",self.secondary_credentials)]},"market_refresh": copy.deepcopy(self.market_refresh), "sounds": self.sounds.status(), "auto": self.auto.view(), "ai": self.ai.status(), "watch": self.watch.view(),
                    "exclusions": self.exclusions.describe(self.index["items"]) if self.index else {"rules": len(self.exclusions.records)}, "connected": self.credentials is not None, "job": dict(self.job),
                    "groups": groups, "items": [dict(x,liquidity=liquidity_view(x.get('liquidity'))) for x in self.items if self.catalog_allowed(x)], "trades": trades,
                    "report":self.report if self.report and not self.exclusions.user_hidden(self.report['item']) else None,
                    "reports":[x for x in self.reports if not self.exclusions.user_hidden(x)],
                    "events": self.events, "region": self.region, "active_group": self.active_group,
                    "page_offset": self.page_offset, "catalog_ready": self.index is not None,
                    "catalog_total": len(all_possible), "catalog_confirmed": len(confirmed), "catalog_candidates": len(all_possible),
                    "catalog_pending": self.catalog.rules.manifest["pending"],
                    "group_candidates": len(group_items),
                    "group_confirmed": sum(self.evidence.confirmed(x) for x in group_items) if self.evidence else 0,
                    "group_unchecked": sum(not self.evidence.confirmed(x) and not self.evidence.checked_recently(x) for x in group_items) if self.evidence else 0}

    def card_results(self, region=None):
        region = region or self.region
        with self.lock:
            if region not in self.scan_results:self.scan_results[region] = ScanResults(self.root, region)
            return self.scan_results[region]

    def refresh_catalog_page(self):
        candidates = [x for x in self.index['items'] if x['group']==self.active_group
                      and self.catalog_allowed(x)]
        cache = self.card_results()
        restored = [dict(cache.restore(x),auction_evidence=self.evidence.items.get(x['id'],{})) for x in candidates]
        for item in restored:
            item['stack_prices'] = supports_stacks(item,(item.get('best') or {}).get('amount',1))
        cache.flush()
        restored.sort(key=scan_order)
        with self.lock:
            self.page_offset = 0
            self.items = restored

    def load_catalog(self, payload):
        region = valid_region(payload.get("region", "RU"))
        if region!=self.region:self.fast.stop("Регион изменён. Запустите поиск в новом регионе.")
        realm = "ru" if region == "RU" else "global"
        self.log("Загружается официальный список EXBO и подтверждения аукционных продаж…")
        index = self.catalog.index(realm, bool(payload.get("refresh", False)))
        group = catalog_group(str(payload.get("group", "")))
        possible = [x for x in index["items"] if self.catalog_allowed(x)]
        if not possible:
            raise LabError("В каталоге нет кандидатов для этого рынка.")
        if not group:
            group = "armor" if any(x["group"] == "armor" for x in possible) else possible[0]["group"]
        evidence = MarketEvidence(self.root, region)
        known = {x["id"]: x for x in possible}
        # Reuse the user's already downloaded market snapshots, without API calls.
        for file in (self.root / "data" / "market").glob(region + "-*.json"):
            item_id = file.stem[len(region)+1:]
            if item_id in known and not evidence.confirmed(known[item_id]):
                try:
                    old = json.loads(file.read_text(encoding="utf-8"))
                    sales = bool(normalize_sales(old.get("snapshot", {}).get("rows", []))[0])
                    active = bool(normalize_cached_lots(old.get("lots", [])))
                    if sales or active:
                        evidence.observe(item_id, active=active, sales=sales)
                except (ValueError, KeyError, OSError):
                    pass
        with self.lock:
            region_changed = self.region != region
            self.region, self.index, self.evidence = region, index, evidence
            self.active_group = group
            self.page_offset = 0
            if region_changed:
                self.auto.stop('Регион изменён. Выберите категорию и включите автоскан заново.')
                self.report = None
        self.watch.refresh_policy(region, index)
        self.refresh_catalog_page()
        if index.get("offline_cache"):
            self.log("EXBO недоступен: открыт сохранённый каталог. Цены обновляются отдельным сканированием.")
        self.log(f"Весь состав раздела загружен: {len(self.items)} предметов. Цены и наличие обновляются сканированием.")

    def verify_catalog(self, payload):
        if not self.index or not self.evidence:
            raise LabError("Сначала загрузите каталог.")
        settings = valid_settings(payload)
        if valid_region(payload.get("region", self.region)) != self.region:
            raise LabError("Сначала загрузите каталог выбранного региона.")
        api = self.auction(settings)
        candidates = [x for x in self.index["items"] if x["group"] == self.active_group
                      and self.catalog_allowed(x) and not self.evidence.confirmed(x)
                      and (payload.get("recheck", False) or not self.evidence.checked_recently(x))]
        candidates = candidates[:settings["request_budget"] // 2]
        if not candidates:
            raise LabError("Непроверенных позиций в разделе нет, либо проверки были сегодня. Для повторения включите «Перепроверить пустые» в параметрах.")
        self.job.update({"done": 0, "total": len(candidates)})
        try:
            for index, item in enumerate(candidates):
                self.log(f"Состав аукциона {index+1}/{len(candidates)}: {item['name']}")
                # Use full canonical first pages: a broken shared cache must not be
                # primed with limit=1 or without additional metadata.
                reply = api.get(self.region, item["id"], "lots", limit=200, offset=0,
                                additional="true", sort="buyout_price", order="asc")
                active = live_lot_evidence(reply["lots"])
                sales = False
                if not active:
                    snapshot = api.history(self.region, item["id"], settings["days"], 1)
                    sales = bool(normalize_sales(snapshot["rows"])[0])
                    if sales:
                        HistoryArchive(self.root, self.region, item["id"]).merge(snapshot)
                self.evidence.observe(item["id"], active=active, sales=sales)
                self.job.update({"done": index+1, "calls": api.calls})
        finally:
            self.job["calls"] = api.calls
            self.refresh_catalog_page()
        self.log(f"Проверено {len(candidates)} позиций. Показаны только предметы с подтверждёнными лотами или продажами. При необходимости нажмите проверку ещё раз для следующей части раздела.")

    def auction(self, settings, stop=None, background=False):
        if not self.credentials:
            raise LabError("Сначала введите отдельный ключ API.")
        cid, secret, base = self.credentials
        api = Auction(cid, secret, base, stop or self.stop, settings["request_budget"])
        api.gate = self.api_gate
        api.token_cache = self.oauth_tokens
        api.on_request = self.auto.requests if background else lambda calls: self.job.update(calls=calls)
        return api

    def secondary_api(self,settings,stop=None):
        if not self.secondary_credentials:raise LabError('Не подключён второй игровой ключ. Откройте настройки API.')
        cid,secret,base=self.secondary_credentials
        api=Auction(cid,secret,base,stop or self.secondary_stop,settings['request_budget'])
        api.gate=self.secondary_gate;api.token_cache=self.secondary_tokens
        def counted(calls):
            with self.lock:self.secondary_requests+=1
        api.on_request=counted
        return api

    def watch_api(self,stop,budget):
        return self.secondary_api({'request_budget':budget},stop)

    def feed_log(self,message):
        with self.lock:self.secondary_job['message']=message

    def secondary_rejected(self):
        self.watch.pause(message='Второй ключ отклонён API. Проверьте настройки.')
        self.secondary_stop.set();self.boost.stop_event.set()
        self.boost.runtime_error='Второй ключ отклонён API. Проверьте настройки второго ключа.'

    def connect_profile(self,payload):
        profile=payload.get('profile','main')
        if profile not in ('main','secondary'):raise LabError('Неизвестный профиль API.')
        from api_credentials import validate_profile
        value=validate_profile({'client_id':payload.get('client_id'),'client_secret':payload.get('secret'),'base':payload.get('base',API_BASES[0])})
        if profile=='main':
            if self.job['busy']:raise LabError('Дождитесь основной задачи.')
        else:
            if self.market_refresh['active'] or self.boost_refresh['active']:raise LabError('Остановите обновление подборки или проверку буста перед заменой второго ключа.')
        with self.lock:
            profiles={name:key for name,key in [('main',self.credentials),('secondary',self.secondary_credentials)] if key}
            profiles[profile]=value
            if len(profiles)==2 and profiles['main'][0]==profiles['secondary'][0]:raise LabError('Для двух потоков нужны разные Client ID.')
            save_profiles(self.root,profiles)
            if profile=='main':self.credentials=value
            else:self.secondary_credentials=value
            self.credential_error=''
        if profile=='main':
            self.auto.stop('Основной ключ изменён. Запустите автоскан снова.')
            self.oauth_tokens.clear()
        else:
            self.fast.stop('Второй ключ изменён. Запустите поиск снова.');self.watch.pause(message='Второй ключ изменён. Нажмите «Отслеживать».')
            self.secondary_tokens.clear()
            self.boost.runtime_error=''
            if self.boost.enabled:self.boost.stop_event=threading.Event()

    def configure_fast(self,payload,start=False):
        region=valid_region(payload.get('region',self.region))
        f=trade_selection.filters(dict(payload,direction='buy'))
        if region!=self.region:raise LabError('Регион изменился. Обновите страницу.')
        if start:
            if not self.secondary_credentials:raise LabError('Не подключён второй игровой ключ.')
            if not self.index:raise LabError('Дождитесь загрузки каталога.')
        known={x['id'] for x in self.catalog.rules.groups}
        if f['categories'] is not None and not set(f['categories'])<=known:raise LabError('Неизвестная категория поиска.')
        items=[x for x in (self.index or {}).get('items',[]) if self.catalog_allowed(x) and (f['categories'] is None or x['group'] in f['categories'])]
        if start:self.fast.start(items,region,f)
        else:
            replace=items if self.fast.enabled and f['categories']!=self.fast.filters.get('categories') else None
            self.fast.configure(f,region,replace)

    def notify_opportunities(self,region,filters,ids=None):
        self.boost.monitor(self.root,self.trades.view(),self.catalog_allowed,ids=ids)
        if not self.fast.enabled:
            return 0
        result=trade_selection.choose(self.root,region,self.catalog_allowed,[],filters,item_ids=ids)
        return self.sounds.opportunities(result)

    def fast_refresh_one(self,item,region,stop,*,force=False,force_history=False):
        """A warm item normally needs one lots request; history is refreshed every ten minutes."""
        key=item['id'];lock=item_lock(self.root,region,key)
        if not lock.acquire(blocking=False):return False
        try:
            self.guard_item(item)
            path=self.root/'data'/'market'/f'{region}-{key}.json'
            raw=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            settings=valid_settings(dict(raw.get('settings',{}),pages=1,request_budget=12,min_amount=1,max_amount=1000000000,max_price=0))
            if raw.get('settings',{}).get('variant') is not None:settings['variant']=raw['settings']['variant']
            old=raw.get('snapshot',{});downloaded=parse_time(old.get('downloaded'));checked=parse_time(raw.get('item',{}).get('scanned'))
            now=datetime.now(UTC)
            history_ok=downloaded and 0<=(now-downloaded).total_seconds()<600 and not any(str(n).startswith('История не обновилась') for n in old.get('notes',[]))
            if force_history:history_ok=False
            oldsettings=raw.get('settings',{})
            unrestricted=not oldsettings.get('max_price') and oldsettings.get('min_amount',1)==1 and oldsettings.get('max_amount',1e9)>=1e9
            if not force and checked and 0<=(now-checked).total_seconds()<15 and history_ok and unrestricted and not raw.get('refresh_error'):return False
            api=self.secondary_api(settings,stop);api.prefer_fresh=set(API_BASES)
            reply=api.get(region,key,'lots',limit=200,offset=0,additional='true',sort='buyout_price',order='asc',_fresh=True)
            lots_time=stamp();lots=normalize_lots(reply['lots'])
            if history_ok:snapshot=copy.deepcopy(old)
            else:
                try:
                    snapshot=api.history(region,key,settings['days'],1,self.feed_log)
                    if stop.is_set():raise Cancelled('Поиск остановлен.')
                    snapshot=HistoryArchive(self.root,region,key).merge(snapshot)
                except Cancelled:raise
                except LabError as exc:
                    if raw:
                        raw['refresh_error']={'time':stamp(),'message':'История не обновилась. Повторим проверку.'};atomic_json(path,raw)
                    raise
            if stop.is_set():raise Cancelled('Поиск остановлен.')
            status=('available' if lots else 'no_buyout' if live_lot_evidence(reply['lots']) else 'absent' if reply.get('total')==0 else 'unconfirmed')
            prepared=prepare_series(snapshot,lots,settings);stats=summary(prepared,snapshot,settings)
            card=dict(item,scanned=lots_time,scan_settings=settings,market_status=status,has_lots=bool(lots),lots_count=len(lots),lots_total_api=reply.get('total'),best=lots[0] if lots else None,rank=stats,history_days=len(prepared['daily']),model_days=len(prepared['series']),history_notes=snapshot.get('notes',[]))
            card['liquidity']=catalog_liquidity(snapshot,lots,lots_time,reply.get('total'));card['stack_prices']=supports_stacks(card,(card.get('best') or {}).get('amount',1))
            atomic_json(path,{'item':card,'snapshot':snapshot,'lots':lots,'settings':settings})
            self.card_results(region).remember(card)
            evidence=self.evidence if self.evidence and region==self.region else MarketEvidence(self.root,region)
            evidence.observe(key,active=live_lot_evidence(reply['lots']),sales=bool(normalize_sales(snapshot['rows'])[0]))
            with self.lock:
                if region==self.region:
                    for visible in self.items:
                        if visible['id']==key:visible.update(card)
            return True
        finally:lock.release()

    def catalog_choices(self, group, confirmed=False):
        group = catalog_group(group)
        with self.lock:
            if not self.index: return []
            return [{k:x[k] for k in ('id','name','group','color','realm','path','icon_path','stack_prices') if k in x}
                    for x in self.index['items'] if x['group'] == group
                    and self.catalog_allowed(x) and (not confirmed or (self.evidence and self.evidence.confirmed(x)))]

    def trade_choices(self, group):
        return self.catalog_choices(group)

    def assistant_view(self, payload):
        mode = payload.get('mode')
        position_id = payload.get('id')
        if mode == 'trade-selection':
            region = valid_region(payload.get('region',self.region))
            selection_filters = trade_selection.filters(payload)
            book = self.trades.view()
            if selection_filters['direction']=='sell' and book.get('error'):
                raise LabError(book['error'])
            result = trade_selection.choose(self.root,region,self.catalog_allowed,book['open'],selection_filters)
            if selection_filters['direction']=='buy':
                result['new_count'] = 0
                mode = 'opportunities'
            elif payload.get('use_ai'):
                raise LabError('Выбор с ИИ доступен для покупки; продажи рассчитаны по вашему журналу.')
            else:
                return result
        elif mode == 'opportunities':
            region = valid_region(payload.get('region', self.region))
            fee = float(decimal_field(payload.get('fee', 5), 'комиссия', 0, 50))
            minimum = float(decimal_field(payload.get('minimum', 100000), 'чистая прибыль', 0, 10**15))
            budget = float(decimal_field(payload.get('budget', 0), 'бюджет', 0, 10**15))
            min_return = float(decimal_field(payload.get('min_return', 10), 'доходность', 0, 1000))
            result = market_assistant.opportunities(self.root, region, self.catalog_allowed, fee,
                                                    minimum, budget, min_return)
            result['new_count'] = 0
        elif mode == 'positions':
            opened = self.trades.view()['open']
            if position_id:
                opened = [row for row in opened if row['id'] == position_id]
            result = {'positions': market_assistant.positions(self.root, opened, self.catalog_allowed)}
        else:
            raise LabError('Неизвестный раздел советника.')
        if payload.get('use_ai') is not True:
            return result
        if not self.assistant_ai_lock.acquire(blocking=False):
            raise LabError('Советник уже ждёт ответ ИИ.')
        try:
            stop = threading.Event()
            if mode == 'opportunities':
                pool = (result.get('items') or result['regular'] or result['rare'])[:8]
                if not pool:
                    raise LabError('Нет свежих возможностей для выбора.')
                options = {str(i): {k:row[k] for k in ('profit','roi','recent','records','hours')}
                           for i, row in enumerate(pool)}
                choice = self.ai.choose_market(mode, {'options': options}, stop)
                pool[int(choice)]['ai_choice'] = True
            else:
                row = next((x for x in result['positions'] if x['id']==position_id and x.get('evidence')), None)
                if not row:
                    raise LabError('Для пояснения нужен свежий сопоставимый рынок.')
                choice = self.ai.choose_market(mode, {
                    'action': row['action'], 'recent_sales': row['recent'],
                    'target': row['target'], 'competitor': row['competitor'],
                    'options': row['evidence'],
                }, stop)
                row['ai_reason'] = row['evidence'][choice]
            return result
        finally:
            self.assistant_ai_lock.release()

    def refresh_position_market(self, payload):
        row = next((r for r in self.trades.view()['open'] if r['id']==payload.get('id')), None)
        if not row:
            raise LabError('Открытая покупка не найдена.')
        self.guard_item(row['item'])
        self.start_market_refresh({'scope':'shown','region':row['region'],'ids':[row['item']['id']]})

    def start_market_refresh(self, payload):
        region = valid_region(payload.get('region',self.region))
        if region != self.region:raise LabError('Регион изменился. Обновите подборку.')
        if not self.secondary_credentials:raise LabError('Сначала подключите второй игровой ключ.')
        scope = payload.get('scope','shown')
        known = {x['id']:x for x in (self.index or {}).get('items',[])}
        book = self.trades.view()
        if scope == 'inventory':
            if book.get('error'):raise LabError(book['error'])
            candidates = [r['item'] for r in book['open'] if r['region']==region and self.catalog_allowed(r['item'])]
        elif scope == 'shown':
            ids = payload.get('ids')
            if not isinstance(ids,list) or not ids or len(ids)>2000 or any(not isinstance(x,str) or not x.isalnum() for x in ids):
                raise LabError('Нужен список показанных предметов (до 2000).')
            for r in book['open']:
                if r['region']==region:known.setdefault(r['item']['id'],r['item'])
            candidates = []
            for key in dict.fromkeys(ids):
                item = known.get(key)
                if not item:
                    path = self.root/'data'/'market'/f'{region}-{key}.json'
                    try:item = json.loads(path.read_text(encoding='utf-8'))['item']
                    except (OSError,ValueError,KeyError):raise LabError('Предмет не найден. Обновите подборку.')
                    if item.get('id')!=key:raise LabError('Некорректный сохранённый предмет.')
                self.guard_item(item)
                candidates.append(item)
        else:raise LabError('Неизвестный режим обновления.')
        unique = {x['id']:copy.deepcopy(x) for x in candidates}
        if not unique:raise LabError('Нет предметов для обновления.')
        with self.lock:
            if self.market_refresh['active'] or self.boost_refresh['active']:raise LabError('Уже выполняется обновление подборки или проверка буста.')
            revision = self.market_refresh['revision']+1
            self.market_refresh = {'active':True,'revision':revision,'region':region,'scope':scope,'started':stamp(),
                'rows':[{'id':x['id'],'name':x['name'],'status':'queued'} for x in unique.values()]}
            self.secondary_stop.clear()
            self.secondary_job={'calls':0,'message':'Запуск обновления вторым ключом…'}
            self.secondary_worker=threading.Thread(target=lambda:self._refresh_market_items(region,unique),daemon=True,name='AucOwner-refresh')
            self.secondary_worker.start()

    def _refresh_market_items(self, region, items):
        rows = self.market_refresh['rows']
        self.secondary_job.update(done=0,total=len(rows))
        try:
            for row in rows:
                while not self.secondary_stop.is_set():
                    if self.secondary_lock.acquire(timeout=.2):break
                else:break
                try:
                    if self.secondary_stop.is_set():break
                    # One due watch rule gets a turn before every refreshed item.
                    # The primary scanner has a different lock and continues independently.
                    self.watch.check_due_once()
                    if self.secondary_stop.is_set():break
                    with self.lock:row.update(status='checking',started=stamp())
                    self.feed_log('Перепроверяем '+row['name'])
                    before_calls=self.secondary_requests
                    try:
                        self.refresh_analysis({'id':row['id'],'region':region},market_only=True,known_item=items[row['id']],strict_refresh=True,channel='secondary',stop=self.secondary_stop,progress=self.feed_log)
                        raw = json.loads((self.root/'data'/'market'/f"{region}-{row['id']}.json").read_text(encoding='utf-8'))
                        with self.lock:row.update(status='updated',checked=raw['item']['scanned'],sales_checked=raw['snapshot']['downloaded'])
                    except Exception as exc:
                        message = str(exc) if isinstance(exc,(LabError,Cancelled)) else 'Ошибка обновления. Проверьте соединение и данные API.'
                        # Preserve old timestamps and prices, but never offer them as a fresh recommendation.
                        path = self.root/'data'/'market'/f"{region}-{row['id']}.json"
                        try:
                            if 'Предмет занят' not in message:
                                with item_lock(self.root,region,row['id']):
                                    raw = json.loads(path.read_text(encoding='utf-8'))
                                    if (parse_time(raw.get('item',{}).get('scanned')) or parse_time(row['started']))<=parse_time(row['started']):
                                        raw['refresh_error'] = {'time':stamp(),'message':message};atomic_json(path,raw)
                        except (OSError,ValueError,TypeError):pass
                        with self.lock:row.update(status='cancelled' if isinstance(exc,Cancelled) else 'error',error=message)
                        if isinstance(exc,Cancelled):break
                        if any(code in message for code in ('401','403','429')):break
                    finally:
                        with self.lock:
                            self.market_refresh['revision'] += 1
                            self.secondary_job['calls'] += self.secondary_requests-before_calls
                            self.secondary_job['done'] = sum(r['status'] in ('updated','error','cancelled') for r in rows)
                finally:self.secondary_lock.release()
        finally:
            with self.lock:
                for row in rows:
                    if row['status']=='queued':row['status']='cancelled'
                self.market_refresh.update(active=False,finished=stamp(),revision=self.market_refresh['revision']+1)
                ok = sum(r['status']=='updated' for r in rows)
                errors = sum(r['status']=='error' for r in rows)
            self.feed_log(f'Обновлено предметов: {ok}/{len(rows)}. Ошибок: {errors}. Основной сканер продолжает работу независимо.')

    def start_boost(self):
        if not self.secondary_credentials:raise LabError('Сначала подключите второй игровой ключ.')
        if self.trades.view().get('error'):raise LabError('Не удалось прочитать журнал покупок.')
        if not self.boost.view(self.trades.view(),self.catalog_allowed)['running']:
            self.boost.configure({'enabled':True})
            with self.fast.lock:self.fast.inventory_due.clear()
        self.fast.launch()

    def stop_boost(self):
        self.boost.configure({'enabled':False})
        self.fast.wake.set()

    def start_boost_recheck(self):
        if not self.secondary_credentials:raise LabError('Сначала подключите второй игровой ключ.')
        book=self.trades.view()
        if book.get('error'):raise LabError('Не удалось прочитать журнал покупок.')
        held=self.boost.holdings(book,self.catalog_allowed)
        alerts=self.boost.view(book,self.catalog_allowed)['alerts']
        targets={a['key']:held[a['key']] for a in alerts if a['key'] in held}
        if not targets:raise LabError('Нет показанных карточек буста для проверки.')
        with self.lock:
            if self.market_refresh['active'] or self.boost_refresh['active']:raise LabError('Дождитесь текущего обновления рынка или проверки буста.')
            self.secondary_stop.clear()
            self.boost_refresh={'active':True,'revision':self.boost_refresh['revision']+1,'started':stamp(),
                'rows':[{'key':key,'id':value['item']['id'],'region':value['region'],'name':value['item']['name'],'status':'queued'} for key,value in targets.items()]}
            self.secondary_job={'calls':0,'message':'Перепроверяем актуальность буста…'}
            self.secondary_worker=threading.Thread(target=lambda:self._recheck_boost_items(targets),daemon=True,name='AucOwner-boost-recheck')
            self.secondary_worker.start()

    def _recheck_boost_items(self,targets):
        rows=self.boost_refresh['rows']
        try:
            for row in rows:
                while not self.secondary_stop.is_set():
                    if self.secondary_lock.acquire(timeout=.2):break
                else:break
                try:
                    if self.secondary_stop.is_set():break
                    self.watch.check_due_once()
                    if self.secondary_stop.is_set():break
                    with self.lock:row['status']='checking'
                    try:
                        book=self.trades.view()
                        if book.get('error'):raise LabError('Журнал покупок недоступен. Проверка не выполнена.')
                        if row['key'] not in self.boost.holdings(book,self.catalog_allowed):
                            result=self.boost.revalidate(row['key'],self.root,book,self.catalog_allowed)
                        else:
                            lock=item_lock(self.root,row['region'],row['id'])
                            if not lock.acquire(blocking=False):raise LabError('Предмет занят основным сканером. Повторите проверку позднее.')
                            try:
                                if not self.fast_refresh_one(targets[row['key']]['item'],row['region'],self.secondary_stop,force=True,force_history=True):
                                    raise LabError('Не удалось получить новый снимок рынка.')
                                if self.secondary_stop.is_set():raise Cancelled('Проверка остановлена.')
                                result=self.boost.revalidate(row['key'],self.root,self.trades.view(),self.catalog_allowed)
                            finally:lock.release()
                        with self.lock:row.update(result)
                    except Cancelled:
                        with self.lock:row.update(status='cancelled',error='Проверка остановлена; результат не подтверждён.')
                        break
                    except Exception as exc:
                        message=str(exc) if isinstance(exc,LabError) else 'Не удалось проверить рынок. Повторите проверку.'
                        try:self.boost.mark_validation_error(row['key'],message)
                        except LabError:message+=' Не удалось сохранить отметку ошибки.'
                        with self.lock:row.update(status='error',error=message)
                        if any(code in message for code in ('401','403')):
                            self.fast.stop('Второй ключ отклонён API.');self.secondary_rejected();break
                        if '429' in message:break
                    finally:
                        with self.lock:self.boost_refresh['revision']+=1
                finally:self.secondary_lock.release()
        finally:
            with self.lock:
                for row in rows:
                    if row['status'] in ('queued','checking'):row['status']='cancelled'
                self.boost_refresh.update(active=False,finished=stamp(),revision=self.boost_refresh['revision']+1)
            self.fast.wake.set()

    @staticmethod
    def market_snapshot_stale(path):
        try:
            raw = json.loads(Path(path).read_text(encoding='utf-8'))
            checked = parse_time(raw.get('item', {}).get('scanned') or raw.get('snapshot', {}).get('downloaded'))
            return checked is None or not 0 <= (datetime.now(UTC)-checked).total_seconds() <= 1800
        except (OSError, ValueError, TypeError, AttributeError):
            return True

    def analysis_or_refresh(self, payload):
        region = valid_region(payload.get('region', self.region))
        item_id = str(payload.get('id', ''))
        if not item_id.isalnum():
            raise LabError('Некорректный ID предмета.')
        path = self.root/'data/market'/f'{region}-{item_id}.json'
        if self.credentials and self.market_snapshot_stale(path):
            item = next((row['item'] for row in self.trades.view()['open']
                         if row['region'] == region and row['item']['id'] == item_id), None)
            return self.refresh_analysis(payload, known_item=item)
        return self.analysis(payload)

    def trade_analysis(self,payload):
        book=self.trades.view()
        if book.get('error'):raise LabError(book['error'])
        row=next((r for r in book['open'] if r['id']==payload.get('purchase_id')),None)
        if not row:raise LabError('Покупка уже закрыта или удалена. Обновите список.')
        item=row['item'];region=row['region'];self.guard_item(item)
        args=dict(payload,id=item['id'],region=region,fetch_history=False)
        path=self.root/'data/market'/f"{region}-{item['id']}.json"
        if path.exists() and (not self.credentials or not self.market_snapshot_stale(path)):self.analysis(args)
        else:self.refresh_analysis(args,known_item=item)

    def trade_create(self, payload):
        item_id = str(payload.get('item_id',''))
        region = valid_region(payload.get('region', self.region))
        with self.lock:
            if payload.get('source')=='report':
                if not self.report or self.report['region']!=region or self.report['item']['id']!=item_id:
                    raise LabError('Разбор изменился. Откройте нужный предмет и снова нажмите «Куплено».')
                item = self.report['item']
            else:
                if not self.index or region != self.region: raise LabError('Дождитесь каталога выбранного региона.')
                item = next((x for x in self.index['items'] if x['id']==item_id), None)
            if not item or not self.catalog_allowed(item):
                raise LabError('Выберите предмет из категории.')
            self.guard_item(item)
            return self.trades.create(item, region, payload)

    def watch_add(self, payload):
        item_id = str(payload.get("id", ""))
        region = valid_region(payload.get("region", self.region))
        selected_variant, price = None, None
        if self.report and self.report["region"] == region and self.report["item"]["id"] == item_id:
            item = self.report["item"]
            selected_variant = self.report.get("variant")
            decisions = [d for d in self.report.get("decisions", []) if d.get("candidate") and d.get("validated")]
            if decisions: price = min(decisions, key=lambda d:d["days"]).get("max_entry_heuristic")
        elif self.index and region == self.region:
            item = next((x for x in self.index["items"] if x["id"] == item_id), None)
        else: item = None
        if not item: raise LabError("Сначала выберите предмет в каталоге или в разборе.")
        self.guard_item(item)
        self.watch.add(item, region, selected_variant, price)

    def watch_add_many(self, payload):
        ids = payload.get('ids', [])
        region = valid_region(payload.get('region',self.region))
        if not isinstance(ids,list) or not ids or len(ids)>20:
            raise LabError('Выберите от одного до двадцати предметов.')
        if not self.index or region!=self.region:
            raise LabError('Дождитесь каталога выбранного региона.')
        known = {x['id']:x for x in self.index['items']}
        items = []
        for key in dict.fromkeys(str(x) for x in ids):
            item = known.get(key)
            if not item or not self.catalog_allowed(item):
                raise LabError('В списке есть недоступный предмет. Обновите каталог.')
            items.append(item)
        return self.watch.add_many(items,region)

    def close(self):
        self.stop.set();self.secondary_stop.set();self.boost.stop_event.set()
        self.fast.shutdown()
        self.auto.shutdown()
        if self.worker and self.worker is not threading.current_thread():self.worker.join(timeout=22)
        self.watch.shutdown()
        if self.secondary_worker:self.secondary_worker.join(timeout=22)
        self.notifier.close()
        self.sounds.close()

    def auto_start(self, payload):
        if self.job['busy']:raise LabError('Дождитесь текущей ручной задачи.')
        if not self.credentials:raise LabError('Сначала подключите игровой API.')
        if not self.index or not self.evidence:raise LabError('Дождитесь загрузки каталога.')
        if valid_region(payload.get('region',self.region))!=self.region:raise LabError('Сначала выберите регион каталога.')
        current={x['id']:x for x in self.items if self.catalog_allowed(x)}
        ids=payload.get('order',[])
        if not isinstance(ids,list):raise LabError('Нужен список порядка предметов.')
        ordered=list(dict.fromkeys(str(x) for x in ids if str(x) in current))
        included=set(ordered)
        ordered.extend(x['id'] for x in sorted(current.values(),key=scan_order) if x['id'] not in included)
        items=[{'id':key,'name':current[key]['name']} for key in ordered]
        pause=clamp(payload.get('cycle_pause',15),1,3600)
        self.auto.start(items,valid_settings(payload),{'region':self.region,'group':self.active_group,
                         'name':GROUPS.get(self.active_group,self.active_group)},pause)

    def auto_priority(self, payload):
        if not self.auto.view()['enabled']:raise LabError('Автоскан остановлен.')
        if valid_region(payload.get('region',self.region))!=self.region:raise LabError('Регион изменился. Включите автоскан для нового региона.')
        ids=payload.get('ids',[])
        if not isinstance(ids,list):raise LabError('Нужен список предметов.')
        known={x['id']:x for x in self.index['items'] if not self.exclusions.blocked(x)
               and not binding_blocks_auction(x) and x.get('catalog_listed',True)}
        chosen=[{'id':key,'name':known[key]['name']} for key in dict.fromkeys(str(x) for x in ids[:1000]) if key in known]
        if not chosen:raise LabError('Выберите предметы для приоритетной проверки.')
        self.auto.enqueue(chosen)

    def auto_scan_one(self, item_id, settings, stop):
        if self.exclusions.user_hidden({'id':item_id}):
            self.auto.progress('Предмет скрыт по вашему списку; пропускаем без запроса API.')
            return
        scope=self.auto.view()['scope']
        self.scan(dict(settings,region=scope['region'],ids=[item_id],item_limit=1),_background=True,_stop=stop)

    def scan(self, payload, _background=False, _stop=None):
        settings = valid_settings(payload)
        if valid_region(payload.get("region", self.region)) != self.region:
            raise LabError("После изменения региона сначала загрузите каталог этого региона.")
        requested = payload.get('ids', [])
        if not isinstance(requested,list): raise LabError('Список предметов должен быть массивом.')
        if _background:
            visible={x['id']:x for x in self.items}
            targets=set(str(k) for k in requested)
            allowed={x['id']:visible.get(x['id']) or self.card_results().restore(x)
                     for x in self.index['items'] if not self.exclusions.blocked(x)
                     and not binding_blocks_auction(x) and x.get('catalog_listed',True) and x['id'] in targets}
        else:
            allowed = {x['id']:x for x in self.items if not self.exclusions.blocked(x)}
        if requested:
            ordered = dict.fromkeys(str(x) for x in requested[:10000])
            candidates = [allowed[key] for key in ordered if key in allowed]
        else:
            candidates = sorted(allowed.values(),key=scan_order)
        candidates = candidates[:settings['item_limit']]
        if not candidates:
            raise LabError("Загрузите каталог и выберите предметы.")
        api = self.auction(settings,stop=_stop,background=True) if _background else self.auction(settings)
        progress=self.auto.progress if _background else self.log
        if not _background:self.job.update({"done": 0, "total": len(candidates)})
        for index, item in enumerate(candidates):
            with item_lock(self.root,self.region,item['id']):
                progress(f"{index+1}/{len(candidates)} · {item['name']}: лоты…")
                reply = api.get(self.region, item["id"], "lots", limit=200, offset=0,
                                additional="true", sort="buyout_price", order="asc")
                all_lots = normalize_lots(reply["lots"])
                lots = [x for x in all_lots if settings["min_amount"] <= x["amount"] <= settings["max_amount"]
                        and (not settings["max_price"] or x["total_price"] <= settings["max_price"])]
                if lots:market_status='available'
                elif all_lots:market_status='filtered'
                elif live_lot_evidence(reply['lots']):market_status='no_buyout'
                elif reply.get('total')==0 and not reply['lots']:market_status='absent'
                else:market_status='unconfirmed'
                with self.lock:
                    item.update({"scanned": stamp(), "has_lots": bool(lots), "lots_count": len(lots),
                                 "lots_total_api": reply.get("total"), "best": lots[0] if lots else None,
                                 "scan_settings": settings, "rank": None, "market_status": market_status})
                self.card_results().remember(item)
                progress(f"{item['name']}: история продаж…")
                snapshot = api.history(self.region, item["id"], settings["days"], settings["pages"], progress)
                snapshot = HistoryArchive(self.root, self.region, item["id"]).merge(snapshot)
                self.evidence.observe(item["id"], active=live_lot_evidence(reply["lots"]),
                                      sales=bool(normalize_sales(snapshot["rows"])[0]))
                atomic_json(self.root / "data" / "market" / f"{self.region}-{item['id']}.json",
                            {"item": item, "snapshot": snapshot, "lots": lots, "settings": settings})
                prepared = prepare_series(snapshot, lots, settings)
                info = summary(prepared, snapshot, settings)
                with self.lock:
                    item.update({"rank": info, "history_days": len(prepared["daily"]),
                                 "model_days": len(prepared["series"]), "history_notes": snapshot["notes"],
                                 "liquidity": catalog_liquidity(snapshot,all_lots,item['scanned'],reply.get('total'))})
                self.card_results().remember(item)
                atomic_json(self.root / 'data' / 'market' / f"{self.region}-{item['id']}.json",
                            {'item': item, 'snapshot': snapshot, 'lots': lots, 'settings': settings})
                if not _background:self.job.update({"done": index + 1, "calls": api.calls})
        progress(f"Проверено {len(candidates)} предметов; запросов к игровому API: {api.calls}. Полные прогнозы открываются по кнопке «Анализ» на карточке.")

    @market_task
    def deepen(self, payload):
        item_id = str(payload.get("id", ""))
        if not item_id.isalnum():
            raise LabError("Некорректный ID.")
        file = self.root / "data" / "market" / f"{self.region}-{item_id}.json"
        if not file.exists():
            raise LabError("Сначала просканируйте предмет.")
        raw = json.loads(file.read_text(encoding="utf-8"))
        self.guard_item(raw["item"])
        settings = dict(raw["settings"])
        settings.update(pages=clamp(payload.get("pages", 100), 2, 200),
                        days=clamp(payload.get("days", settings["days"]), 7, 365),
                        request_budget=clamp(payload.get("request_budget", 240), 10, 300))
        api = self.auction(settings)
        self.log(f"Углубляем историю {raw['item']['name']}: до {settings['days']} дней, максимум {settings['pages']} страниц.")
        try:
            snapshot = api.history(self.region, item_id, settings["days"], settings["pages"], self.log, probe_oauth=True)
            snapshot = HistoryArchive(self.root, self.region, item_id).merge(snapshot)
            raw.update(snapshot=snapshot, settings=settings)
            atomic_json(file, raw)
            self.analysis({"id": item_id, "fetch_history": False, **{k:payload[k] for k in ("timezone","utc_offset_minutes") if k in payload}})
        finally:
            self.job["calls"] = api.calls

    @market_task
    def refresh_analysis(self, payload, *, market_only=False, known_item=None, strict_refresh=False,channel="main",stop=None,progress=None):
        cancel=stop or self.stop
        progress=progress or self.log
        region = valid_region(payload.get('region',self.region))
        item_id = str(payload.get('id',''))
        if not item_id.isalnum():raise LabError('Некорректный ID предмета.')
        self.guard_item({'id':item_id})
        path = self.root/'data'/'market'/f'{region}-{item_id}.json'
        old = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        item = old.get('item')
        if not item and self.report and self.report.get('region')==region and self.report['item']['id']==item_id:
            item = self.report['item']
            old.setdefault('settings',self.report.get('settings',{}))
        if not item and self.index and self.region==region:
            item = next((x for x in self.index['items'] if x['id']==item_id),None)
        if not item:
            item = known_item
        if not item:raise LabError('Выберите предмет в каталоге или сохранённом разборе.')
        self.guard_item(item)
        base = dict(old.get('settings',{}))
        base.update({k:payload[k] for k in ('timezone','utc_offset_minutes') if k in payload})
        base.update(pages=clamp(payload.get('pages',5),1,20),request_budget=24)
        settings = valid_settings(base)
        if base.get('variant') is not None:
            if not isinstance(base['variant'],str):raise LabError('Некорректный сохранённый вариант предмета.')
            settings['variant'] = base['variant']
        api = self.secondary_api(settings,cancel) if channel=='secondary' else self.auction(settings)
        api.prefer_fresh = set(API_BASES)
        progress('Обновляем текущие лоты: '+item['name'])
        reply = api.get(region,item_id,'lots',limit=200,offset=0,additional='true',sort='buyout_price',order='asc',_fresh=True)
        lots_time = stamp()
        normalized = normalize_lots(reply['lots'])
        lots = [x for x in normalized if settings['min_amount']<=x['amount']<=settings['max_amount'] and
                (not settings['max_price'] or x['total_price']<=settings['max_price'])]
        progress('Обновляем историю продаж: '+item['name'])
        history_error = None
        try:
            fresh = api.history(region,item_id,settings['days'],settings['pages'],progress)
            if cancel.is_set():raise Cancelled('Обновление остановлено.')
            snapshot = HistoryArchive(self.root,region,item_id).merge(fresh)
            if not fresh.get('rows') and snapshot.get('rows'):
                snapshot['notes'].append('Последний ответ API без продаж; для расчёта сохранены ранее полученные записи архива.')
        except Cancelled:raise
        except LabError as exc:
            if not old.get('snapshot'):raise
            history_error = exc
            snapshot = copy.deepcopy(old['snapshot'])
            snapshot.setdefault('notes',[]).append('История не обновилась; используются прежние записи. '+str(exc))
        if cancel.is_set():raise Cancelled('Обновление остановлено.')
        status = ('available' if lots else 'filtered' if normalized else 'no_buyout' if live_lot_evidence(reply['lots']) else
                  'absent' if reply.get('total')==0 and not reply['lots'] else 'unconfirmed')
        prepared = prepare_series(snapshot,lots,settings)
        stats = summary(prepared,snapshot,settings)
        card = dict(item,scanned=lots_time,scan_settings=settings,market_status=status,has_lots=bool(lots),
                    lots_count=len(lots),lots_total_api=reply.get('total'),best=lots[0] if lots else None,
                    rank=stats,history_days=len(prepared['daily']),model_days=len(prepared['series']),history_notes=snapshot.get('notes',[]))
        card['liquidity'] = catalog_liquidity(snapshot,normalized,lots_time,reply.get('total'))
        card['stack_prices'] = supports_stacks(card,(card.get('best') or {}).get('amount',1))
        updated={'item':card,'snapshot':snapshot,'lots':lots,'settings':settings}
        if history_error:updated['refresh_error']={'time':stamp(),'message':'История не обновилась. Повторите проверку.'}
        atomic_json(path,updated)
        self.card_results(region).remember(card)
        evidence = self.evidence if self.evidence and self.region==region else MarketEvidence(self.root,region)
        evidence.observe(item_id,active=live_lot_evidence(reply['lots']),sales=bool(normalize_sales(snapshot['rows'])[0]))
        if self.region==region:
            with self.lock:
                for visible in self.items:
                    if visible['id']==item_id:visible.update(card)
        if channel=='main':self.job['calls'] = api.calls
        if strict_refresh and history_error:raise history_error
        if market_only:
            progress('Лоты и история продаж обновлены. Подборка пересчитывается.')
            return
        progress('Лоты обновлены. Пересчитываем разбор по полученной истории…')
        self.analysis({'id':item_id,'region':region,'fetch_history':False})

    @market_task
    def analysis(self, payload):
        region = valid_region(payload.get("region", self.region))
        item_id = str(payload.get("id", ""))
        if not item_id.isalnum():
            raise LabError("Некорректный ID предмета.")
        cache = self.root / "data" / "market" / f"{region}-{item_id}.json"
        raw = json.loads(cache.read_text(encoding='utf-8')) if cache.exists() else None
        if payload.get('from_watch') is True:
            cached = raw or {}
            scanned = parse_time(cached.get('item', {}).get('scanned') or cached.get('snapshot', {}).get('downloaded'))
            if scanned is None or (datetime.now(UTC) - scanned).total_seconds() > 1800:
                watch = self.watch.view()
                item = next((row['item'] for row in watch['rules'] + watch['alerts']
                             if row['region'] == region and row['item']['id'] == item_id), None)
                if item is None:
                    raise LabError('Предмет не найден в отслеживании.')
                return self.refresh_analysis(payload, known_item=item)
        if raw is None:
            raise LabError("Сначала просканируйте этот предмет: нужна история и снимок лотов.")
        self.guard_item(raw["item"])
        if 'utc_offset_minutes' in payload or 'timezone' in payload:
            clock_settings = valid_settings(dict(raw['settings'], **{k:payload[k] for k in ('utc_offset_minutes','timezone') if k in payload}))
            raw['settings'].update({k:clock_settings[k] for k in ('utc_offset_minutes','timezone')})
            atomic_json(cache, raw)
        if "variant" in payload:
            selected = payload["variant"]
            if selected == "__auto__":
                raw["settings"].pop("variant", None)
            else:
                signatures = {x["variant"] for x in normalize_sales(raw["snapshot"]["rows"])[0]}
                signatures.update(x["variant"] for x in raw["lots"])
                if not isinstance(selected, str) or selected not in signatures:
                    raise LabError("Этот вариант отсутствует в загруженных данных.")
                raw["settings"]["variant"] = selected
            atomic_json(cache, raw)
        if (datetime.now().astimezone() - datetime.fromisoformat(raw["item"].get("scanned") or raw["snapshot"]["downloaded"])).total_seconds() > 1800:
            raise LabError("Снимок лотов старше 30 минут. Нажмите «Обновить» в разборе или просканируйте предмет.")
        lots_downloaded = raw['item'].get('scanned') or raw['snapshot']['downloaded']
        if payload.get('fetch_history', False) and self.credentials:
            from analysis import history_window
            probe_settings = dict(raw['settings'], days=90)
            probe = prepare_series(raw['snapshot'], normalize_cached_lots(raw['lots']), probe_settings)
            period = history_window(probe, raw['snapshot'])
            if period.get('days') != 90 or not period.get('complete'):
                self.log('Проверяем историю до 90 дней перед расчётом…')
                api = self.auction(dict(raw['settings'], request_budget=240))
                try:
                    fresh = api.history(region, item_id, 90, 100, self.log, probe_oauth=True)
                    raw['snapshot'] = HistoryArchive(self.root, region, item_id).merge(fresh)
                    raw['settings'] = dict(raw['settings'], days=90)
                    atomic_json(cache, raw)
                except Cancelled:
                    raise
                except LabError as exc:
                    self.log('Углубление не завершено. Расчёт по сохранённой истории: ' + str(exc))
                finally:
                    self.job['calls'] = api.calls
        activity = catalog_liquidity(raw['snapshot'], normalize_cached_lots(raw['lots']), lots_downloaded,
                                     raw['item'].get('lots_total_api'), raw['settings'])
        previous_activity = raw['item'].get('liquidity') or {}
        if activity and previous_activity.get('lots_as_of') == lots_downloaded:
            for key in ('buyouts','competition_complete'):
                if key in previous_activity:activity[key] = previous_activity[key]
        raw['item']['liquidity'] = activity
        self.card_results(region).remember(raw['item'])
        if self.region == region:
            with self.lock:
                for card in self.items:
                    if card['id'] == item_id:card['liquidity'] = activity
        atomic_json(cache, raw)
        self.log(f"Анализ: {raw['item']['name']}. Выбираем период 90 → 30 → 14 дней.")
        last_report = None
        def publish(report, phase='models'):
            nonlocal last_report
            data = copy.deepcopy(report)
            data.update(region=region, analysis_version=VERSION, lots_downloaded=lots_downloaded,
                        lot_scope='Первые до 200 лотов API; истёкшие исключены. Цена среди полученных, без гарантии минимума всего рынка.')
            phases = {'models':'Цены по истории доступны. Рассчитываются модели…',
                      'ai':'Прогноз готов. Ожидается короткое объяснение ИИ…',
                      'done':'Разбор готов.', 'stopped':'Расчёт остановлен. Доступны сохранённые результаты.',
                      'error':'Расчёт не завершён. Доступны сохранённые результаты.'}
            data['processing'] = {'phase':phase,'message':phases[phase]}
            if phase in ('models','ai'):
                data['ai'] = {'status':'pending','message':'Пояснение ИИ появится после расчёта; цены уже доступны.'}
            elif phase in ('stopped','error') and data.get('ai',{}).get('status')=='pending':
                data['ai'] = {'status':'disabled','message':'Объяснение не получено. Локальные результаты сохранены.'}
            data['briefing'], data['local_explanation'], _ = explanation_parts(data)
            with self.lock:
                self.report_revision += 1
                data['revision'] = self.report_revision
            atomic_json(self.root/'results'/'reports'/f'{region}-{item_id}.json',data)
            with self.lock:
                self.report = data
                self.reports = [x for x in self.reports if not (x['id']==item_id and x['region']==region)]
                self.reports.append({'id':item_id,'region':region,'name':data['item']['name'],'analyzed':data['analyzed']})
            last_report = data
            return data
        try:
            def publish_sales(report, rows):
                token = secrets.token_hex(24)
                atomic_json(self.root/'results'/'report-sales'/f'{region}-{item_id}.json',
                            {'token':token,'item':raw['item'],'region':region,
                             'rows':[{k:r[k] for k in ('time','price','amount')} for r in rows]})
                return token
            report = analyze(self.root, raw['item'], raw['snapshot'], normalize_cached_lots(raw['lots']),
                             raw['settings'], self.stop, self.log, publish=publish, publish_sales=publish_sales)
            report = publish(report,'ai')
            if self.stop.is_set():raise Cancelled('Локальные результаты сохранены; расчёт остановлен.')
            self.log('Цены и прогноз доступны. Pollinations: короткое объяснение…')
            report['ai'] = self.ai.explain(report,self.stop)
            publish(report,'done')
        except Cancelled:
            if last_report:publish(last_report,'stopped')
            raise
        except Exception:
            if last_report:publish(last_report,'error')
            raise
        self.log('Анализ сохранён. Откройте вкладку «Разбор».')

    def batch_analysis(self, payload):
        requested = [str(x) for x in payload.get("ids", [])[:40]]
        limit = clamp(payload.get("forecast_limit", 3), 1, 10)
        known = {x["id"] for x in self.items if x.get("rank") and self.catalog_allowed(x)}
        ids = list(dict.fromkeys(x for x in requested if x in known))[:limit]
        if not ids:
            raise LabError("Нет просканированных предметов с историей в текущем отборе.")
        self.job.update({"done": 0, "total": len(ids)})
        for index, item_id in enumerate(ids):
            if self.stop.is_set():
                raise Cancelled("Пакетный анализ остановлен. Уже готовые отчёты сохранены.")
            self.analysis({"id": item_id, "fetch_history": False, **{k:payload[k] for k in ("timezone","utc_offset_minutes") if k in payload}})
            self.job["done"] = index + 1
        self.log(f"Проанализировано {len(ids)} предметов. Переключайте готовые разборы в списке над отчётом.")

    def show_report(self, payload):
        item_id = str(payload.get("id", ""))
        region = valid_region(payload.get("region", self.region))
        if not item_id.isalnum():
            raise LabError("Некорректный предмет.")
        path = self.root / "results" / "reports" / f"{region}-{item_id}.json"
        if not path.exists():
            raise LabError("Отчёт не найден.")
        report = json.loads(path.read_text(encoding="utf-8"))
        self.guard_item(report["item"])
        if not report.get('analysis_version') and not report.get('forecast_plan') and report.get('trade_plan',{}).get('holding_days') is not None:
            report['ai'] = {'status':'disabled','message':'Сохранённый текст использовал прежнюю оценку срока. Нажмите «Анализ» для обновления.'}
        if report.get('processing',{}).get('phase') in ('models','ai') and not self.job['busy']:
            report['processing'] = {'phase':'stopped','message':'Сохранён промежуточный разбор. Для завершения нажмите «Анализ».'}
            if report.get('ai',{}).get('status')=='pending':
                report['ai'] = {'status':'disabled','message':'Объяснение не получено. Сохранены промежуточные локальные результаты.'}
        report['briefing'], report['local_explanation'], _ = explanation_parts(report)
        with self.lock:
            self.report = report


    def guard_item(self, item):
        if self.exclusions.user_hidden(item):
            raise LabError('Предмет скрыт по вашему списку исключений.')
        if not self.catalog_allowed(item):
            raise LabError("Предмет скрыт вашими правилами: суффикс (А), бартерный предмет или награда сессионных боёв.")

    def explain_report(self, payload):
        self.show_report(payload)
        report = dict(self.report)
        self.log("Pollinations: повторное объяснение сохранённых данных…")
        report["ai"] = self.ai.explain(report, self.stop)
        region = valid_region(report["region"])
        item_id = report["item"]["id"]
        atomic_json(self.root / "results" / "reports" / f"{region}-{item_id}.json", report)
        with self.lock:
            self.report = report
        self.log("Ответ ИИ получен." if report["ai"]["status"] == "ok" else report["ai"].get("message", "ИИ отключён."))


def normalize_cached_lots(lots):
    from market import parse_time, UTC
    from datetime import datetime
    now = datetime.now(UTC)
    return [lot for lot in lots if parse_time(lot.get("end")) and parse_time(lot["end"]) > now]


def clamp(value, lower, upper):
    try:
        return max(lower, min(upper, int(value)))
    except (ValueError, TypeError, OverflowError):
        return lower


def valid_region(value):
    if value not in ("RU", "EU", "NA", "SEA"):
        raise LabError("Некорректный регион.")
    return value


def valid_settings(payload):
    from market import number
    def bounded(key, default, lo, hi):
        v = number(payload.get(key, default))
        if v is None or not lo <= v <= hi:
            raise LabError(f"Недопустимое значение поля {key}.")
        return v
    result = {"days": int(bounded("days", 90, 7, 365)), "pages": int(bounded("pages", 5, 1, 200)),
              "item_limit": int(bounded("item_limit", 20, 1, 40)),
              "request_budget": int(bounded("request_budget", 120, 1, 300)),
              "fee": bounded("fee", 5, 0, 50), "min_return": bounded("min_return", 10, 0, 1000),
              "max_price": bounded("max_price", 0, 0, 1e15),
              "min_amount": bounded("min_amount", 1, 1, 1e9), "max_amount": bounded("max_amount", 1e9, 1, 1e9),
              "outliers": bool(payload.get("outliers", False)), "price_per_unit": bool(payload.get("price_per_unit", False))}
    result['utc_offset_minutes'] = int(bounded('utc_offset_minutes', 0, -840, 840))
    import re
    name = payload.get('timezone', '')
    if not isinstance(name, str) or (name and not re.fullmatch(r'[A-Za-z0-9_+./-]{1,100}', name)) or '..' in name:
        raise LabError('Некорректный часовой пояс.')
    result['timezone'] = name
    if result["min_amount"] > result["max_amount"]:
        raise LabError("Минимальное количество больше максимального.")
    return result


def acquire_instance_lock(root):
    path = Path(root) / 'temp' / 'app.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if not handle.tell():
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise LabError('Эта папка данных уже открыта другой копией AucOwner. Закройте её перед запуском.') from None
    return handle


class LabServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != 'nt'


class Handler(BaseHTTPRequestHandler):
    server_version = "AucOwnerLocal/0.3"

    @property
    def state(self):
        return self.server.state

    def log_message(self, *_):
        pass

    def authorized_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def reply(self, payload, code=200, content_type="application/json; charset=utf-8"):
        if isinstance(payload, (dict, list)):
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        elif isinstance(payload, str):
            data = payload.encode("utf-8")
        else:
            data = payload
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            self._get()
        except (BrokenPipeError, ConnectionError):
            return
        except Exception:
            self._internal_error()

    def _internal_error(self):
        traceback.print_exc(file=sys.stderr)
        try:
            self.reply({'error':'Внутренняя ошибка программы. Подробности записаны в окно запуска.'}, 500)
        except (BrokenPipeError, ConnectionError):
            return

    def _get(self):
        if not self.authorized_host():
            return self.reply({"error": "Host rejected"}, 403)
        route = urllib.parse.urlsplit(self.path)
        path = route.path
        if path in ("/", "/index.html"):
            html = (WEB / "index.html").read_text(encoding="utf-8").replace("SESSION_NONCE", self.state.nonce)
            return self.reply(html, content_type="text/html; charset=utf-8")
        if path in ("/app.js", "/trade-plan.js", "/watch.js", "/trades.js", "/chart.js", "/market-assistant.js", "/history-ui.js", "/journal-stats.js", "/personal-trades.js", "/style.css"):
            return self.reply((WEB / path[1:]).read_bytes(), content_type="text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
        if path == '/api/report-sales':
            if self.headers.get('X-Lab-Session') != self.state.nonce:
                return self.reply({'error':'Session rejected'},403)
            query = urllib.parse.parse_qs(route.query)
            region, item_id, token = (query.get(k,[''])[0] for k in ('region','id','token'))
            if region not in ('RU','EU','NA','SEA') or not item_id.isalnum() or len(token)!=48 or any(c not in '0123456789abcdef' for c in token):
                return self.reply({'error':'Некорректный запрос истории.'},400)
            try:
                data=json.loads((self.state.root/'results'/'report-sales'/f'{region}-{item_id}.json').read_text(encoding='utf-8'))
                if not self.state.catalog_allowed(data['item']):
                    return self.reply({'error':'Предмет скрыт.'},404)
                if not secrets.compare_digest(data.get('token',''),token):
                    return self.reply({'error':'Разбор уже обновлён. Откройте его заново.'},409)
                return self.reply({'rows':data['rows'],'token':token})
            except (OSError,ValueError,KeyError):
                return self.reply({'error':'Полный список отсутствует. Обновите разбор предмета.'},404)
        if path == '/api/trade-choices':
            if self.headers.get('X-Lab-Session') != self.state.nonce:
                return self.reply({'error':'Session rejected'},403)
            group = urllib.parse.parse_qs(route.query).get('group',[''])[0]
            return self.reply({'items':self.state.trade_choices(group)})
        if path == "/api/state":
            if self.headers.get("X-Lab-Session") != self.state.nonce:
                return self.reply({"error": "Session rejected"}, 403)
            return self.reply(self.state.view())
        if path == '/api/watch-choices':
            if self.headers.get('X-Lab-Session') != self.state.nonce:
                return self.reply({'error':'Session rejected'},403)
            group = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('group',[''])[0]
            return self.reply({'items':self.state.catalog_choices(group)})
        if path.startswith("/image/"):
            item_id = path[len("/image/"):]
            if not item_id.isalnum():
                return self.reply(b"", 404, "image/png")
            realm = urllib.parse.parse_qs(route.query).get('realm',[''])[0]
            if realm not in ('','ru','global'):
                return self.reply(b'',404,'image/png')
            pool = list(self.state.items)
            if self.state.index:pool += self.state.index['items']
            pool += [x['item'] for x in self.state.trades.positions.values()]
            pool += [x['item'] for x in self.state.watch.view()['rules']]
            item = next((x for x in pool if x['id']==item_id and x.get('path') and
                         (not realm or x.get('realm')==realm)),None)
            if item:
                try:
                    with self.state.catalog.lock:
                        return self.reply(self.state.catalog.image(item), content_type='image/png')
                except (LabError,KeyError,OSError,ValueError):
                    pass
            return self.reply((WEB/'item-placeholder.svg').read_bytes(),content_type='image/svg+xml')
        if path.startswith("/export/"):
            name = path[len("/export/"):]
            if not name.endswith(".json") or not name[:-5].replace("-", "").isalnum():
                return self.reply({"error": "Invalid export"}, 400)
            file = self.state.root / "results" / "reports" / name
            if file.exists():
                try:
                    report = json.loads(file.read_text(encoding="utf-8"))
                    self.state.guard_item(report["item"])
                except LabError as exc:
                    return self.reply({"error": str(exc)}, 403)
                return self.reply(report)
        return self.reply({"error": "Not found"}, 404)

    def do_POST(self):
        try:
            self._post()
        except (BrokenPipeError, ConnectionError):
            return
        except Exception:
            self._internal_error()

    def _post(self):
        if not self.authorized_host() or self.headers.get("X-Lab-Session") != self.state.nonce:
            return self.reply({"error": "Session rejected"}, 403)
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"):
            return self.reply({"error": "Origin rejected"}, 403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            limit = 200000 if urllib.parse.urlsplit(self.path).path in ('/api/auto-start','/api/scan','/api/auto-priority') else 20000
            if not 0 < size <= limit:
                return self.reply({"error": "Invalid body size"}, 400)
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError()
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/connect":
                self.state.connect_profile(payload)
            elif path == '/api/trade-create':
                key = self.state.trade_create(payload)
                return self.reply({'ok':True,'id':key})
            elif path == '/api/boost-recheck':
                self.state.start_boost_recheck()
            elif path == '/api/boost-recheck-stop':
                if self.state.boost_refresh['active']:self.state.secondary_stop.set()
            elif path == '/api/boost-start':
                self.state.start_boost()
            elif path == '/api/boost-stop':
                self.state.stop_boost()
            elif path == '/api/boost-settings':
                self.state.boost.configure(payload)
                with self.state.fast.lock:self.state.fast.inventory_due.clear()
                self.state.fast.wake.set()
            elif path == '/api/feed-start':
                self.state.configure_fast(payload,start=True)
            elif path == '/api/feed-settings':
                self.state.configure_fast(payload)
            elif path == '/api/feed-stop':
                self.state.fast.stop()
            elif path == '/api/market-assistant':
                return self.reply(self.state.assistant_view(payload))
            elif path == '/api/selection-refresh':
                self.state.start_market_refresh(payload)
            elif path == '/api/selection-refresh-stop':
                if self.state.market_refresh['active']:self.state.secondary_stop.set()
            elif path == '/api/position-market-refresh':
                self.state.refresh_position_market(payload)
            elif path == '/api/trade-update':
                self.state.trades.update(str(payload.get('id','')), payload)
            elif path == '/api/trade-balance':
                if 'balance' not in payload:
                    raise LabError('Укажите текущий баланс.')
                self.state.trades.set_balance(payload.get('region'), payload['balance'])
            elif path == '/api/trade-clone':
                key = self.state.trades.clone(str(payload.get('id','')))
                return self.reply({'ok':True,'id':key})
            elif path == '/api/trade-delete':
                self.state.trades.remove(str(payload.get('id','')), payload.get('confirmed',False))
            elif path == '/api/trade-sell':
                remaining = self.state.trades.sell(str(payload.get('id','')),payload)
                return self.reply({'ok':True,'remaining':remaining})
            elif path == '/api/watch-add-many':
                added = self.state.watch_add_many(payload)
                return self.reply({'ok':True,'added':added})
            elif path == "/api/watch-add":
                self.state.watch_add(payload)
            elif path == "/api/watch-start":
                self.state.watch.start(str(payload.get("key", "")), payload)
            elif path == "/api/watch-pause":
                self.state.watch.pause(str(payload["key"]) if payload.get("key") else None)
            elif path == "/api/watch-remove":
                self.state.watch.remove(str(payload.get("key", "")))
            elif path == "/api/notification-test":
                ok = self.state.notifier.notify("AucOwner — тест уведомления", "Так будет выглядеть сигнал о подходящем лоте. Нажмите, чтобы открыть отслеживание.")
                if not ok: raise LabError(self.state.notifier.status()["error"] or "Windows не приняла уведомление.")
            elif path == '/api/sound-settings':
                self.state.sounds.configure(payload)
            elif path == '/api/sound-test':
                if not self.state.sounds.play(payload.get('kind','opportunities'), force=True):
                    raise LabError(self.state.sounds.status()['error'])
            elif path == "/api/ai-settings":
                if self.state.job["busy"]:
                    raise LabError("Дождитесь завершения текущей задачи.")
                self.state.ai.configure(payload)
                self.state.log("Настройки Pollinations сохранены. Ключ в интерфейс не передаётся.")
            elif path == "/api/explain":
                self.state.start(lambda: self.state.explain_report(payload))
            elif path == "/api/catalog":
                self.state.start(lambda: self.state.load_catalog(payload))
            elif path == "/api/verify-catalog":
                self.state.start(lambda: self.state.verify_catalog(payload))
            elif path == "/api/deepen":
                self.state.start(lambda: self.state.deepen(payload))
            elif path == '/api/auto-start':
                self.state.auto_start(payload)
            elif path == '/api/auto-stop':
                self.state.auto.stop()
            elif path == '/api/auto-priority':
                self.state.auto_priority(payload)
            elif path == "/api/scan":
                if self.state.auto.view()['enabled']:
                    self.state.auto_priority(payload)
                else:self.state.start(lambda: self.state.scan(payload))
            elif path == '/api/refresh-analysis':
                self.state.start(lambda:self.state.refresh_analysis(payload))
            elif path == "/api/analyze":
                task = self.state.trade_analysis if payload.get('purchase_id') else (
                    self.state.analysis_or_refresh if payload.get('refresh_if_stale') is True else self.state.analysis)
                self.state.start(lambda: task(payload))
            elif path == "/api/analyze-batch":
                self.state.start(lambda: self.state.batch_analysis(payload))
            elif path == "/api/show-report":
                self.state.show_report(payload)
            elif path == "/api/stop":
                self.state.auto.stop()
                self.state.stop.set()
                self.state.log("Остановка запрошена. Ожидаем завершения текущего HTTP-запроса (до 20 с).")
            elif path == "/api/resources":
                import psutil
                totals = {}
                for name in ("app", ".venv", "cache", "data", "results", "temp", "config"):
                    folder = self.state.root / name
                    total = 0
                    if folder.exists():
                        for file in folder.rglob("*"):
                            try:
                                if file.is_file():
                                    total += file.stat().st_size
                            except OSError:
                                pass
                    totals[name] = total
                return self.reply({"folders": totals, "server_ram_mb": round(psutil.Process().memory_info().rss / 1024 ** 2, 1),
                                   "available_ram_gb": round(psutil.virtual_memory().available / 1024 ** 3, 2)})
            elif path == "/api/shutdown":
                self.state.stop.set()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                return self.reply({"error": "Not found"}, 404)
            return self.reply({"ok": True})
        except LabError as exc:
            return self.reply({"error": str(exc)}, 400)
        except (ValueError, TypeError):
            return self.reply({"error": "Некорректные параметры запроса."}, 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=8769)
    args = parser.parse_args()
    instance_lock = None
    state = server = None
    try:
        instance_lock = acquire_instance_lock(args.root)
        state = State(args.root)
        try:
            server = LabServer(("127.0.0.1", args.port), Handler)
        except OSError:
            print(f'Не удалось открыть порт {args.port}. Возможно, он занят другой программой. Укажите другой --port.', file=sys.stderr)
            return 1
        server.state = state
        state.notifier.url = f"http://127.0.0.1:{server.server_port}/?tab=watch"
        print(f"AucOwner Lab {VERSION}\nhttp://127.0.0.1:{server.server_port}\nClose this window to stop. No public hosting.")
        state.fast.launch()
        state.start(lambda: state.load_catalog({"region": "RU"}))
        if not args.no_browser:
            threading.Timer(.7, lambda: webbrowser.open(f"http://127.0.0.1:{server.server_port}")).start()
        server.serve_forever(poll_interval=.2)
    except LabError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    finally:
        if state:
            state.close()
        if server:
            server.server_close()
        if instance_lock:
            instance_lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
