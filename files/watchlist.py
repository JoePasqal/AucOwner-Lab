"""Explicitly started, bounded monitoring of current buyout lots. Never trades."""
from __future__ import annotations
import copy
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from market import Cancelled, LabError, UTC, atomic_json, normalize_lots, number, parse_time, stamp, variant


def limits(payload):
    direction = str(payload.get('price_direction','below'))
    if direction not in ('below','above'):
        raise LabError('Некорректное направление цены.')
    def field(name, default, low, high, integer=False):
        value = number(payload.get(name, default))
        if value is None or not low <= value <= high or (integer and not value.is_integer()):
            raise LabError('Некорректное условие отслеживания: ' + name)
        return int(value) if integer else value
    result = {'lot_alert': bool(payload.get('lot_alert', True)), 'minimum_alert_price': field('minimum_alert_price', 0, 0, 1e15),
              'price_direction':direction, 'max_unit': field('max_unit', 0, 0, 1e15), 'max_total': field('max_total', 0, 0, 1e15),
              'min_amount': field('min_amount', 1, 1, 1e9, True),
              'max_amount': field('max_amount', 1e9, 1, 1e9, True),
              'interval': field('interval', 60, 15, 3600, True),
              'pages': field('pages', 3, 1, 5, True), 'use_variant': bool(payload.get('use_variant', False))}
    linked=payload.get('max_total_linked','max_total' not in payload or number(payload.get('max_total'))==number(payload.get('max_unit',0)))
    if not isinstance(linked,bool):raise LabError('Некорректная связь стоимости лота с порогом.')
    result['max_total_linked']=linked
    if linked:result['max_total']=result['max_unit']
    if result['min_amount'] > result['max_amount']:
        raise LabError('Минимальное количество больше максимального.')
    if not result['lot_alert'] and not result['minimum_alert_price']:
        raise LabError('Включите сигнал о новых лотах или задайте порог минимума больше нуля.')
    return result


def lot_key(row, clean):
    ident = row.get('id', row.get('lotId'))
    value = {'id': str(ident)} if ident is not None else clean
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def matching_lots(rows, rule, now=None):
    now = now or datetime.now(UTC)
    result = {}
    for row in rows:
        normalized = normalize_lots([row], now)
        if not normalized: continue
        lot = normalized[0]
        p = rule['params']
        if not p['min_amount'] <= lot['amount'] <= p['max_amount']: continue
        if p['max_unit'] and ((p.get('price_direction','below')=='below' and lot['unit_price'] > p['max_unit']) or
                              (p.get('price_direction')=='above' and lot['unit_price'] < p['max_unit'])): continue
        if p['max_total'] and lot['total_price'] > p['max_total']: continue
        if p['use_variant'] and lot['variant'] != rule.get('variant'): continue
        # No seller/buyer names or raw additional metadata are persisted or shown.
        clean = {k: lot[k] for k in ('amount', 'total_price', 'unit_price', 'end', 'start', 'variant')}
        key = lot_key(row, clean)
        result[key] = dict(clean, fingerprint=key)
    return sorted(result.values(), key=lambda x: x['unit_price'])


class Watchlist:
    def __init__(self, root, api_factory, allowed, work_lock, notifier, manual_busy=None, hidden=None):
        self.path = Path(root) / 'data' / 'watchlist.json'
        self.api_factory, self.allowed, self.work_lock, self.notifier = api_factory, allowed, work_lock, notifier
        self.manual_busy = manual_busy or (lambda: False)
        self.hidden = hidden or (lambda item:False)
        self.lock = threading.RLock()
        self.wake, self.closing = threading.Event(), threading.Event()
        self.thread = None
        self.backoff_until, self.retry_at = 0, None
        self.current_key, self.request_stop = None, None
        self.rules, self.alerts = {}, []
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                self.alerts = saved.get('alerts', [])[-100:]
                saved_rules = saved.get('rules', [])
                if len(saved_rules)>500:
                    raise LabError('Слишком большой список отслеживания; исходный файл сохранён.')
                for raw in saved_rules:
                    key = self.key(raw['region'], raw['item']['id'])
                    raw['params'] = limits(raw['params']) if raw.get('params') else None
                    raw.update(key=key, enabled=False, status='Остановлено после перезапуска. Нажмите «Отслеживать».', next_due=0)
                    self.rules[key] = raw
            except (OSError, ValueError, KeyError, TypeError, LabError):
                # Preserve a malformed file rather than silently overwriting it.
                self.load_error = 'Не удалось прочитать список. Исходный файл сохранён; проверьте data/watchlist.json.'
                return
        self.load_error = ''

    @staticmethod
    def key(region, item_id):
        if region not in ('RU', 'EU', 'NA', 'SEA') or not re.fullmatch(r'[A-Za-z0-9]{1,80}', str(item_id)):
            raise LabError('Некорректный регион или ID отслеживаемого предмета.')
        return region + '-' + item_id

    def _save(self):
        if self.load_error: raise LabError(self.load_error)
        try:
            atomic_json(self.path, {'schema': 1, 'rules': list(self.rules.values()), 'alerts': self.alerts[-100:]})
        except OSError:
            raise LabError('Не удалось сохранить отслеживание. Проверьте доступ и свободное место в папке эксперимента.') from None

    def view(self):
        with self.lock:
            rules = [dict((k, copy.deepcopy(v)) for k, v in r.items() if k not in ('seen', 'next_due', 'minimum_reached'))
                     for r in self.rules.values() if not self.hidden(r['item'])]
            visible_alerts = [x for x in self.alerts if not self.hidden(x.get('item',{}))]
            return {'rules': rules, 'alerts': copy.deepcopy(visible_alerts[-50:]),
                    'active': sum(r['enabled'] for r in rules),
                    'retry_at': self.retry_at if time.monotonic() < self.backoff_until else None,
                    'error': self.load_error, 'notifications': self.notifier.status()}

    def add(self, item, region, selected_variant=None, suggested_price=None):
        key = self.key(region, item['id'])
        if not self.allowed(item): raise LabError('Этот предмет исключён из отслеживания.')
        with self.lock:
            if self.load_error: raise LabError(self.load_error)
            if key not in self.rules:
                if sum(not self.hidden(r['item']) for r in self.rules.values()) >= 20: raise LabError('В списке максимум двадцать предметов. Удалите ненужный.')
                safe_item = {k: item[k] for k in ('id', 'name', 'group', 'status', 'color', 'realm', 'path', 'icon_path', 'stack_prices', 'catalog_listed') if k in item}
                self.rules[key] = {'key': key, 'item': safe_item, 'region': region, 'enabled': False,
                    'params': None, 'variant': selected_variant, 'suggested_price': suggested_price,
                    'status': 'Задайте условия и нажмите «Отслеживать».', 'seen': {},
                    'matches': [], 'checked': None, 'next_check': None, 'next_due': 0, 'calls': 0, 'failures': 0}
                self._save()
            elif selected_variant is not None and self.rules[key].get('variant') != selected_variant:
                self.pause(key, 'Вариант обновлён из разбора. Проверьте условия и нажмите «Отслеживать».')
                self.rules[key].update(variant=selected_variant, suggested_price=suggested_price, seen={},
                                       minimum_reached=False, observed_minimum=None)
                self._save()
        return key

    def add_many(self, items, region):
        """One validated, atomic save. Existing rules and their conditions are preserved."""
        unique = {}
        for item in items:
            key = self.key(region,item['id'])
            if not self.allowed(item):raise LabError('Предмет исключён из отслеживания.')
            unique[key] = item
        with self.lock:
            if self.load_error:raise LabError(self.load_error)
            new = {k:v for k,v in unique.items() if k not in self.rules}
            if sum(not self.hidden(r['item']) for r in self.rules.values())+len(new)>20:
                raise LabError('В отслеживании максимум двадцать предметов. Удалите ненужные или выберите меньше.')
            staged = dict(self.rules)
            for key,item in new.items():
                safe = {k:item[k] for k in ('id','name','group','status','color','realm','path','icon_path','stack_prices','catalog_listed') if k in item}
                staged[key] = {'key':key,'item':safe,'region':region,'enabled':False,'params':None,'variant':None,
                              'suggested_price':None,'status':'Задайте условия и нажмите «Отслеживать».','seen':{},
                              'matches':[],'checked':None,'next_check':None,'next_due':0,'calls':0,'failures':0}
            previous = self.rules
            self.rules = staged
            try:self._save()
            except LabError:
                self.rules = previous
                raise
        return len(new)

    def start(self, key, payload):
        params = limits(payload)
        with self.lock:
            if key not in self.rules: raise LabError('Предмет не найден в отслеживании.')
            rule = self.rules[key]
            if not self.allowed(rule['item']): raise LabError('Предмет исключён из отслеживания.')
            if params['use_variant'] and not rule.get('variant'):
                raise LabError('Для точного варианта добавьте предмет из его разбора.')
            # Validate credentials before enabling a long-running loop; no request yet.
            self.api_factory(threading.Event(), 1)
            old = rule.get('params') or {}
            if any(old.get(k) != v for k, v in params.items() if k not in ('minimum_alert_price','max_total_linked')):
                rule['seen'] = {}
            if any(old.get(k) != params[k] for k in ('minimum_alert_price', 'use_variant')):
                rule.update(minimum_reached=False, observed_minimum=None)
            rule.update(params=params, enabled=True, status='Ожидает проверки…', failures=0, next_due=0)
            try: self._save()
            except LabError:
                rule.update(enabled=False, status='Не удалось сохранить условия. Отслеживание не запущено.')
                raise
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, daemon=True, name='AucOwner-watch')
                self.thread.start()
        self.wake.set()

    def pause(self, key=None, message='Остановлено пользователем.'):
        with self.lock:
            for rule in self.rules.values():
                if key is None or key == rule['key']:
                    rule.update(enabled=False, status=message, next_check=None)
            if self.request_stop and (key is None or key == self.current_key): self.request_stop.set()
            if not self.load_error and self.rules: self._save()
        self.wake.set()

    def remove(self, key):
        self.pause(key)
        with self.lock:
            self.rules.pop(key, None)
            self._save()

    def refresh_policy(self, region, index):
        known = {x['id']: x for x in index['items']}
        with self.lock:
            for r in self.rules.values():
                if r['region'] == region and r['item']['id'] in known:
                    x = known[r['item']['id']]
                    r['item'] = {k: x[k] for k in ('id', 'name', 'group', 'status', 'color', 'realm', 'path', 'icon_path', 'stack_prices', 'catalog_listed') if k in x}
                if not self.allowed(r['item']):
                    r.update(enabled=False, matches=[], status='Предмет исключён правилами каталога.')
                    if self.current_key == r['key'] and self.request_stop: self.request_stop.set()
            if not self.load_error: self._save()

    def shutdown(self):
        self.closing.set()
        self.pause(message='Программа завершена. Нажмите «Отслеживать» после запуска.')
        self.wake.set()
        if self.thread: self.thread.join(timeout=22)

    def check_due_once(self):
        """Run one due rule; caller owns work_lock. Share the slot with manual refresh."""
        with self.lock:
            if self.closing.is_set() or time.monotonic()<self.backoff_until:return
            due = [r for r in self.rules.values() if r['enabled'] and r.get('next_due',0)<=time.monotonic()]
            key = min(due,key=lambda r:r.get('next_due',0))['key'] if due else None
        if key is not None:
            try:self.check(key)
            except Exception:
                with self.lock:
                    if key in self.rules:
                        self.rules[key].update(status='Ошибка проверки. Повтор через минуту.',next_due=time.monotonic()+60)


    def _loop(self):
        while not self.closing.is_set():
            self.wake.clear()
            with self.lock:
                due = [r['key'] for r in self.rules.values() if r['enabled'] and r.get('next_due', 0) <= time.monotonic()]
            if time.monotonic() < self.backoff_until:
                self.wake.wait(1)
                continue
            if due:
                with self.lock:
                    due = [k for k in due if k in self.rules and self.rules[k]['enabled']]
                    if not due: continue
                    key = min(due, key=lambda k:self.rules[k].get('next_due',0))
                if not self.manual_busy() and self.work_lock.acquire(blocking=False):
                    try: self.check(key)
                    except Exception:
                        with self.lock:
                            if key in self.rules:
                                self.rules[key].update(status='Ошибка проверки. Повтор через минуту.', next_due=time.monotonic()+60)
                    finally: self.work_lock.release()
                else:
                    with self.lock:
                        if key in self.rules: self.rules[key]['status'] = 'Ожидает завершения сканирования или анализа…'
                    self.wake.wait(1)
            else: self.wake.wait(1)

    def check(self, key):
        """One bounded check, also used by synthetic tests without starting a loop."""
        with self.lock:
            if key not in self.rules or not self.rules[key]['enabled']: return
            if not self.allowed(self.rules[key]['item']):
                self.rules[key].update(enabled=False, matches=[], status='Предмет исключён правилами каталога.')
                self._save(); return
            self.current_key, self.request_stop = key, threading.Event()
            rule = copy.deepcopy(self.rules[key])
            self.rules[key]['status'] = 'Проверяются текущие лоты…'
            stop = self.request_stop
        api, rows, page_keys, offset, note, error = None, [], set(), 0, '', None
        try:
            api = self.api_factory(stop, rule['params']['pages'])
            for page in range(rule['params']['pages']):
                reply = api.get(rule['region'], rule['item']['id'], 'lots', limit=200, offset=offset,
                                additional='true', sort='buyout_price', order='asc', _fresh=True)
                batch = reply['lots']
                fingerprint = hashlib.sha256(json.dumps(batch, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if not batch: break
                if fingerprint in page_keys:
                    note = 'API повторило страницу; проверена только полученная часть лотов.'
                    break
                page_keys.add(fingerprint); rows.extend(batch); offset += len(batch)
                total = number(reply.get('total'))
                if total is not None and offset >= total: break
            else:
                note = 'Достигнут лимит страниц; проверена только полученная часть лотов.'
        except Cancelled:
            return
        except LabError as exc:
            error = str(exc)
        finally:
            with self.lock:
                self.current_key, self.request_stop = None, None
        with self.lock:
            current = self.rules.get(key)
            # Ignore responses from an edited/paused/deleted rule.
            if not current or not current['enabled'] or current['params'] != rule['params'] or stop.is_set(): return
            calls = api.calls if api else 0
            current['calls'] += calls
            current['checked'] = stamp()
            if error:
                current['failures'] += 1
                delay = min(3600, max(60, current['params']['interval']) * 2 ** min(current['failures']-1, 5))
                current.update(status=error, next_due=time.monotonic()+delay,
                               next_check=(datetime.now(UTC)+timedelta(seconds=delay)).isoformat())
                if '429' in error:
                    self.backoff_until, self.retry_at = time.monotonic()+delay, current['next_check']
                if '401' in error or '403' in error:
                    for r in self.rules.values(): r.update(enabled=False, status='API отклонило доступ. Введите игровой ключ и запустите отслеживание снова.', next_check=None)
                self._save(); return
            params = current['params']
            now = datetime.now(UTC)
            matches = matching_lots(rows, current, now) if params['lot_alert'] else []
            cutoff = datetime.now(UTC)-timedelta(days=7)
            seen = {k:v for k,v in current.get('seen', {}).items() if parse_time(v) and parse_time(v)>cutoff}
            new = [x for x in matches if x['fingerprint'] not in seen]
            for lot in matches: seen[lot['fingerprint']] = current['checked']
            current['seen'] = dict(sorted(seen.items(), key=lambda x:x[1])[-2000:])
            status = 'Подходящих лотов: '+str(len(matches))+'.' if params['lot_alert'] else 'Проверка минимума завершена.'
            current.update(matches=matches[:10], matching_count=len(matches), received=len(rows), note=note,
                           failures=0, status=status,
                           next_due=time.monotonic()+current['params']['interval'],
                           next_check=(datetime.now(UTC)+timedelta(seconds=current['params']['interval'])).isoformat())
            alerts = []
            context = {'time': current['checked'], 'region': current['region'], 'item': current['item']}
            if new:
                alerts.append(dict(context, kind='new_lots', lot=new[0], new_count=len(new)))
            threshold = params['minimum_alert_price']
            if threshold:
                cheapest = next((lot for lot in normalize_lots(rows, now)
                                 if not params['use_variant'] or lot['variant'] == current.get('variant')), None)
                price = cheapest['unit_price'] if cheapest else None
                current['observed_minimum'] = price
                if price is not None and price <= threshold:
                    if not current.get('minimum_reached'):
                        lot = {k: cheapest[k] for k in ('amount', 'total_price', 'unit_price')}
                        alerts.append(dict(context, kind='minimum_price', lot=lot, threshold=threshold))
                    current['minimum_reached'] = True
                elif not note:
                    current['minimum_reached'] = False
            self.alerts = (self.alerts + alerts)[-100:]
            self._save()
        if not alerts: return
        first = alerts[0]
        lot = first['lot']
        money = lambda v: f'{v:,.0f}'.replace(',', ' ')
        lines = [f"{money(lot['unit_price'])} ₽/шт. · {int(lot['amount'])} шт.",
                 f"Всего {money(lot['total_price'])} ₽ · {first['region']}"]
        if new:
            lines.append(f"Новых лотов: {len(new)}.")
        if alerts[-1]['kind'] == 'minimum_price':
            minimum = alerts[-1]
            lines.append(f"Минимум {money(minimum['lot']['unit_price'])} ₽/шт. · порог {money(minimum['threshold'])} ₽/шт.")
        lines.append(f"Проверено {datetime.now().strftime('%H:%M:%S')}.")
        with self.lock:
            active = self.rules.get(key, {})
            if self.closing.is_set() or not active.get('enabled') or active['params'] != rule['params'] or stop.is_set(): return
            accepted = self.notifier.notify('AucOwner: ' + first['item']['name'], '\n'.join(lines))
            for alert in alerts:
                alert['windows_accepted'] = accepted
            self._save()
