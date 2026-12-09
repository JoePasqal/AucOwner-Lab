"""Compare recent actual sales with current buyouts, only for journal holdings."""
import copy,json,math,statistics,threading,hashlib
from datetime import datetime,timedelta
from pathlib import Path
from market import LabError,UTC,atomic_json,parse_time,normalize_sales,quarantine

STALE_AFTER = timedelta(minutes=10)

class InventoryBoost:
    def __init__(self,root,notify):
        self.path=Path(root)/'config/inventory-boost.json';self.lock=threading.RLock();self.notify=notify
        self.enabled=False;self.threshold=50;self.records={};self.alerts=[];self.alert_count=0;self.error='';self.warning=''
        self.stop_event=threading.Event();self.save_error='';self.runtime_error=''
        self._assessed={}
        self._monitor_lock=threading.Lock()
        try:
            if self.path.exists():
                data=json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(data['enabled'],bool) or not 10<=float(data['threshold'])<=1000:raise ValueError()
                if not isinstance(data['records'],dict) or not isinstance(data['alerts'],list):raise ValueError()
                self.enabled=data['enabled'];self.threshold=int(data['threshold']);self.alert_count=int(data.get('alert_count',len(data['alerts'])))
                # Old minimum-to-minimum observations and alerts are not sales evidence.
                if data.get('basis_version')==2:self.records=data['records'];self.alerts=data['alerts'][-50:]
        except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
            self.enabled=False;self.threshold=50;self.records={};self.alerts=[];self.alert_count=0
            try:
                target=quarantine(self.path)
                self.warning='Настройки буста восстановлены по умолчанию. Старый файл: '+str(target)
            except LabError as exc:
                self.error=str(exc)

    def _save(self):
        try:
            atomic_json(self.path,{'basis_version':2,'enabled':self.enabled,'threshold':self.threshold,'records':self.records,'alerts':self.alerts,'alert_count':self.alert_count})
            self.save_error=''
        except OSError:
            self.save_error='Не удалось сохранить наблюдения буста.'
            raise LabError(self.save_error) from None

    def configure(self,payload):
        enabled=payload.get('enabled',self.enabled);threshold=payload.get('threshold',self.threshold)
        if not isinstance(enabled,bool) or isinstance(threshold,bool):raise LabError('Некорректные настройки буста.')
        try:threshold=float(threshold)
        except (ValueError,TypeError):raise LabError('Укажите целый порог роста от 10 до 1000%.') from None
        if not math.isfinite(threshold) or not threshold.is_integer() or not 10<=threshold<=1000:raise LabError('Укажите целый порог роста от 10 до 1000%.')
        with self.lock:
            if self.error:raise LabError(self.error)
            before=(self.enabled,self.threshold)
            self.enabled=enabled;self.threshold=int(threshold)
            try:self._save()
            except LabError:self.enabled,self.threshold=before;raise
            self.runtime_error=''
            self._assessed.clear()
            self.stop_event.set();self.stop_event=threading.Event()
            if not enabled:self.stop_event.set()

    @staticmethod
    def holdings(book,allowed):
        if book.get('error'):return {}
        result={}
        for row in book.get('open',[]):
            item=row['item'];region=row['region'];key=region+':'+item['id']
            if row.get('status','open')!='open' or region not in ('RU','EU','NA','SEA') or not item['id'].isalnum() or not allowed(item) or row['quantity']<=0:continue
            entry=result.setdefault(key,{'item':copy.deepcopy(item),'region':region,'quantity':0})
            entry['quantity']+=row['quantity']
        return result

    def candidates(self,book,allowed):
        with self.lock:
            if not self.enabled or self.error:return []
        return [dict(v['item'],region=v['region']) for v in self.holdings(book,allowed).values()]

    def view(self,book,allowed):
        held=self.holdings(book,allowed)
        now=datetime.now(UTC)
        with self.lock:
            alerts=[]
            for alert in self.alerts:
                if alert['key'] not in held or not (created:=parse_time(alert.get('time'))) or not timedelta(0)<=now-created<timedelta(days=1):
                    continue
                checked=parse_time(alert.get('checked_at') or alert.get('checked') or alert.get('time'))
                stale=checked is None or now-checked>STALE_AFTER or checked>now
                alerts.append(dict(alert,quantity=held[alert['key']]['quantity'],stale=stale))
            return {'enabled':self.enabled,'running':self.enabled and not self.stop_event.is_set() and not self.error,'threshold':self.threshold,'error':self.error or self.save_error or self.runtime_error,'warning':self.warning,'total':len(held),'observed':sum(bool((r:=self.records.get(key)) and r.get('baseline') and (t:=parse_time(r.get('sales_checked'))) and timedelta(0)<=datetime.now(UTC)-t<timedelta(minutes=15)) for key in held),
                'alert_count':self.alert_count,'alerts':copy.deepcopy(alerts)}

    def assess(self,raw,now):
        """Same current-market rule for new signals and rechecking existing cards."""
        checked=parse_time(raw.get('item',{}).get('scanned'))
        if raw.get('refresh_error') or not checked or not timedelta(0)<=now-checked<=timedelta(minutes=2):
            return {'status':'unknown','reason':'Нет свежего подтверждённого снимка лотов.'}
        settings=raw.get('settings',{})
        if settings.get('max_price') or settings.get('min_amount',1)>1 or settings.get('max_amount',1e9)<1e9:
            return {'status':'unknown','reason':'Снимок ограничен фильтрами лотов.'}
        snapshot=raw.get('snapshot',{});downloaded=parse_time(snapshot.get('downloaded'))
        if not downloaded or not timedelta(0)<=now-downloaded<timedelta(minutes=15) or any(str(n).startswith('История не обновилась') for n in snapshot.get('notes',[])):
            return {'status':'unknown','reason':'Не удалось получить свежую историю продаж.'}
        data={'checked':checked.isoformat(),'sales_checked':downloaded.isoformat()}
        lots=[]
        for lot in raw['lots']:
            end=parse_time(lot.get('end'));price=float(lot.get('unit_price',0));amount=float(lot.get('amount',0))
            if end and end>now and math.isfinite(price) and price>0 and math.isfinite(amount) and amount>0:lots.append(dict(lot,unit_price=price))
        if not lots:return dict(data,status='inactive',baseline=None,reason='Действующих предложений с выкупом больше нет.')
        cheapest=min(lots,key=lambda lot:lot['unit_price']);price=cheapest['unit_price'];signature=cheapest.get('variant','{}')
        recent_rows=[row for row in snapshot.get('rows',[]) if isinstance(row,dict) and
                     (t:=parse_time(row.get('time'))) and now-timedelta(hours=48)<=t<=now]
        sales,_=normalize_sales(recent_rows,settings.get('price_per_unit',False),now)
        matched=[r for r in sales if r['variant']==signature and now-timedelta(hours=48)<=parse_time(r['time'])<=now]
        daily=[r for r in matched if parse_time(r['time'])>=now-timedelta(hours=24)]
        chosen,window=(daily,24) if daily else (matched,48)
        if not chosen:return dict(data,status='inactive',baseline=None,reason='В свежей истории нет сопоставимых продаж за 48 часов.')
        baseline=statistics.median(r['price'] for r in chosen);growth=(price/baseline-1)*100
        offers=sum(lot.get('variant','{}')==signature for lot in lots)
        active=price>=baseline*(1+self.threshold/100) and offers>=1
        return dict(data,status='active' if active else 'inactive',reason='' if active else 'Разрыв цен ниже текущего порога буста.',
            baseline=baseline,price=price,growth=growth,offers=offers,variant=signature,baseline_kind='sales',sales_count=len(chosen),sales_window_hours=window)

    def _commit(self,before):
        try:self._save()
        except LabError:
            self.records,self.alerts,self.alert_count=before
            raise

    @staticmethod
    def _fields(data):
        return {k:v for k,v in data.items() if k not in ('status','reason')}

    def mark_validation_error(self,key,message):
        with self.lock:
            before=copy.deepcopy((self.records,self.alerts,self.alert_count))
            for alert in self.alerts:
                if alert['key']==key:
                    alert.update(validation_error=message,validation_attempt=datetime.now(UTC).isoformat())
                    self._commit(before);break

    def revalidate(self,key,root,book,allowed,now=None):
        """Only refresh or remove existing signals. Never replay their notification."""
        now=now or datetime.now(UTC)
        if book.get('error'):raise LabError('Журнал покупок недоступен. Актуальность буста не проверена.')
        held=self.holdings(book,allowed)
        with self.lock:
            if self.error:raise LabError(self.error)
            before=copy.deepcopy((self.records,self.alerts,self.alert_count))
            alert=next((a for a in self.alerts if a['key']==key),None)
            if not alert:return {'status':'removed','reason':'Карточка уже неактуальна.'}
            if key not in held:
                self.alerts=[a for a in self.alerts if a['key']!=key]
                self.records.get(key,{}).pop('pending',None);self._commit(before)
                return {'status':'removed','reason':'Предмет больше не числится в открытых покупках.'}
            holding=held[key]
            path=Path(root)/'data/market'/f"{holding['region']}-{holding['item']['id']}.json"
            try:data=self.assess(json.loads(path.read_text(encoding='utf-8')),now)
            except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):raise LabError('Не удалось прочитать подтверждённые данные рынка.') from None
            if data['status']=='unknown':raise LabError(data['reason'])
            record=self.records.setdefault(key,{})
            record.update(self._fields(data));record.pop('pending',None)
            same_variant=alert.get('variant','{}')==data.get('variant','{}')
            if data['status']!='active' or not same_variant:
                self.alerts=[a for a in self.alerts if a['key']!=key]
                result={'status':'removed','reason':data['reason'] or 'Сопоставимый вариант рынка изменился.'}
            else:
                alert.update(holding,**self._fields(data),checked_at=data['checked'])
                alert.pop('validation_error',None);alert.pop('validation_attempt',None)
                result={'status':'kept','checked':data['checked']}
            self._commit(before);return result

    def monitor(self, root, book, allowed, now=None, ids=None):
        now = now or datetime.now(UTC)
        held = self.holdings(book, allowed)
        events = []
        with self._monitor_lock:
            with self.lock:
                if not self.enabled or self.error or self.stop_event.is_set() or book.get('error'):
                    return 0
                stop = self.stop_event
                assessed_before = self._assessed.copy()
            # Reading and normalizing large snapshots must not block view()/HTTP state.
            assessments = []
            for key, holding in held.items():
                if stop.is_set():
                    return 0
                if ids is not None and holding['item']['id'] not in ids and key not in ids:
                    continue
                try:
                    path = Path(root) / 'data/market' / f"{holding['region']}-{holding['item']['id']}.json"
                    raw = path.read_bytes()
                    digest = hashlib.blake2b(raw, digest_size=16).digest()
                    if assessed_before.get(key) == digest:
                        continue
                    data = self.assess(json.loads(raw), now)
                    if data['status'] != 'unknown':
                        assessments.append((key, holding, digest, data))
                except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                    continue
            with self.lock:
                if stop is not self.stop_event or stop.is_set() or not self.enabled:
                    return 0
                before = copy.deepcopy((self.records, self.alerts, self.alert_count))
                current = [a for a in self.alerts if a['key'] in held and (t := parse_time(a.get('time')))
                           and timedelta(0) <= now-t < timedelta(days=1)]
                changed = len(current) != len(self.alerts)
                self.alerts = current
                for key, holding, digest, data in assessments:
                    self._assessed[key] = digest
                    checked = parse_time(data['checked'])
                    record = self.records.setdefault(key, {})
                    previous_checked = parse_time(record.get('checked'))
                    if previous_checked and checked <= previous_checked:
                        continue
                    alert = next((a for a in self.alerts if a['key'] == key), None)
                    signature = data.get('variant', '{}')
                    if alert and (data['status'] != 'active' or alert.get('variant', '{}') != signature):
                        self.alerts = [a for a in self.alerts if a['key'] != key]
                        alert = None
                    if data['status'] == 'active' and alert:
                        alert.update(holding, **self._fields(data), checked_at=data['checked'])
                        alert.pop('validation_error', None)
                        alert.pop('validation_attempt', None)
                        record.pop('pending', None)
                    elif data['status'] == 'active':
                        pending = record.get('pending')
                        last = parse_time(record.get('last_alert'))
                        previous = parse_time(pending.get('time')) if pending and pending.get('variant') == signature else None
                        if previous and timedelta(seconds=15) <= checked-previous <= timedelta(minutes=5):
                            alert = dict(holding, key=key, id=key+':'+checked.isoformat(), time=checked.isoformat(),
                                         checked_at=data['checked'], **self._fields(data))
                            self.alerts.append(alert)
                            self.alerts = self.alerts[-50:]
                            if not last or checked-last >= timedelta(hours=24):
                                self.alert_count += 1
                                record['last_alert'] = checked.isoformat()
                                events.append(alert)
                            record.pop('pending', None)
                        elif not previous or checked-previous > timedelta(minutes=5):
                            record['pending'] = {'time':checked.isoformat(), 'variant':signature}
                    else:
                        record.pop('pending', None)
                    record.update(self._fields(data))
                    changed = True
                self._assessed = {key:value for key, value in self._assessed.items() if key in held}
                if changed:
                    self.records = {key:value for key, value in self.records.items() if key in held or
                                    (t := parse_time(value.get('checked'))) and now-t < timedelta(days=1)}
                    try:
                        self._commit(before)
                    except LabError:
                        self._assessed = assessed_before
                        raise
        if events:
            first = events[0]
            self.notify('Возможный буст: '+first['item']['name'],
                        f"Недавние продажи: {first['baseline']:,.0f} ₽/шт. Сейчас выкуп от {first['price']:,.0f} ₽/шт. (+{first['growth']:.0f}%). В запасах {first['quantity']:.0f} шт.".replace(',', ' '),
                        sound_kind='opportunities')
        return len(events)
