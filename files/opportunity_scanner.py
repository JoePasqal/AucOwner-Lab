"""Second-channel auction checks and server-side opportunity notifications."""
import copy
import json
from pathlib import Path
import threading
import time
from market import LabError, Cancelled, atomic_json, quarantine
import trade_selection


class OpportunityScanner:
    def __init__(self,root,work_lock,refresh,notify,watch_due,manual_busy,credential_error,inventory_candidates=None,inventory_stop=None):
        self.path=Path(root)/'config'/'opportunity-search.json'
        self.inventory_candidates=inventory_candidates or (lambda:[])
        self.inventory_stop=inventory_stop or (lambda:self.stop_event)
        self.inventory_due={};self.prefer_inventory=True
        self.work_lock=work_lock;self.refresh=refresh;self.notify=notify;self.watch_due=watch_due
        self.manual_busy=manual_busy;self.credential_error=credential_error
        self.lock=threading.RLock();self.wake=threading.Event();self.closing=threading.Event();self.stop_event=threading.Event()
        self.thread=None;self.enabled=False;self.active=False;self.items=[];self.cursor=0;self.due={};self.region='RU'
        self.filters=trade_selection.filters({});self.checked=0;self.cycles=0;self.current=None;self.revision=0
        self.message='Быстрый поиск остановлен. Выберите категории и нажмите «Запустить поиск».'
        self.load_error='';self.warning='';self.last_monitor=0;self.new_count=0;self.last_new=None
        try:
            if self.path.exists():
                saved=json.loads(self.path.read_text(encoding='utf-8'))
                if saved.get('region') not in ('RU','EU','NA','SEA'):raise ValueError()
                self.region=saved['region'];self.filters=trade_selection.filters(dict(saved['filters'],direction='buy'))
        except (OSError,ValueError,KeyError,TypeError,AttributeError,LabError):
            self.region='RU';self.filters=trade_selection.filters({})
            try:
                target=quarantine(self.path)
                self.warning='Настройки поиска восстановлены по умолчанию. Старый файл: '+str(target)
            except LabError as exc:
                self.load_error=str(exc)

    def launch(self):
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                self.thread=threading.Thread(target=self._run,daemon=True,name='AucOwner-opportunities');self.thread.start()
        self.wake.set()

    def configure(self,filters,region,items=None):
        with self.lock:
            if self.load_error:raise LabError(self.load_error)
            changed=filters!=self.filters or region!=self.region
            if region!=self.region and self.enabled:self.stop('Регион изменён. Запустите поиск в выбранном регионе.')
            self.filters=copy.deepcopy(filters);self.region=region
            if changed:atomic_json(self.path,{'region':region,'filters':self.filters})
            if items is not None:
                self.stop_event.set();self.stop_event=threading.Event();self.items=copy.deepcopy(items)
                self.due={};self.cursor=0;self.checked=0;self.cycles=0;self.revision+=1
        self.wake.set()

    def start(self,items,region,filters):
        if not items:raise LabError('В выбранных категориях нет доступных предметов.')
        self.configure(filters,region,items)
        with self.lock:self.enabled=True;self.message='Быстрый поиск запущен на втором ключе.'
        self.launch()

    def stop(self,message='Быстрый поиск остановлен. Отслеживание продолжает работать.'):
        with self.lock:self.enabled=False;self.stop_event.set();self.message=message;self.revision+=1
        self.wake.set()

    def view(self):
        with self.lock:return {'enabled':self.enabled,'active':self.active,'region':self.region,'filters':copy.deepcopy(self.filters),
            'checked':self.checked,'total':len(self.items),'cycles':self.cycles,'current':copy.deepcopy(self.current),
            'message':self.load_error or ('Поиск запущен и ждёт завершения ручного обновления рынка.' if self.enabled and self.manual_busy() else self.message),'warning':self.warning,'revision':self.revision,'new_count':self.new_count,'last_new':self.last_new}

    def monitor(self,ids=None):
        with self.lock:region=self.region;filters=copy.deepcopy(self.filters)
        count=self.notify(region,filters,ids)
        if count:
            with self.lock:self.new_count+=count;self.last_new=time.time()
        self.last_monitor=time.monotonic()

    def _run(self):
        while not self.closing.is_set():
            self.wake.clear()
            if time.monotonic()-self.last_monitor>=5:
                try:self.monitor()
                except Exception:pass
            try:inventory=self.inventory_candidates()
            except Exception:inventory=[]
            chosen=None;inventory_key=None
            with self.lock:
                stop=self.stop_event;region=self.region
                if not self.manual_busy():
                    due=next((x for x in inventory if self.inventory_due.get(x['region']+':'+x['id'],0)<=time.monotonic()),None)
                    if due and (self.prefer_inventory or not self.enabled):
                        chosen=copy.deepcopy(due);region=chosen.pop('region');inventory_key=region+':'+chosen['id'];stop=self.inventory_stop()
                    elif self.enabled and self.items:
                        for offset in range(len(self.items)):
                            pos=(self.cursor+offset)%len(self.items);item=self.items[pos]
                            if self.due.get(item['id'],0)<=time.monotonic():chosen=copy.deepcopy(item);self.cursor=(pos+1)%len(self.items);break
                    if chosen is None and due:
                        chosen=copy.deepcopy(due);region=chosen.pop('region');inventory_key=region+':'+chosen['id'];stop=self.inventory_stop()
            if not chosen or not self.work_lock.acquire(blocking=False):self.wake.wait(.2);continue
            try:
                if stop.is_set() or self.manual_busy():continue
                self.watch_due()
                if stop.is_set():continue
                with self.lock:
                    self.active=True;self.current=chosen
                    self.message=('Проверяем буст запасов: ' if inventory_key else 'Проверяем выкупы: ')+chosen['name']
                try:
                    self.refresh(chosen,region,stop)
                    if not stop.is_set():self.monitor({chosen['id']})
                    with self.lock:
                        if inventory_key:self.inventory_due[inventory_key]=time.monotonic()+60
                        elif not stop.is_set():
                            self.checked+=1;self.cycles=self.checked//len(self.items) if self.items else 0
                            self.due[chosen['id']]=time.monotonic()+20
                        self.prefer_inventory=not bool(inventory_key);self.revision+=1
                except Cancelled:pass
                except LabError as exc:
                    if not stop.is_set():
                        message=str(exc)
                        with self.lock:
                            self.message=message
                            if inventory_key:self.inventory_due[inventory_key]=time.monotonic()+60
                            else:self.due[chosen['id']]=time.monotonic()+60
                            self.revision+=1
                        if '401' in message or '403' in message:
                            self.stop('Второй ключ отклонён API. Проверьте настройки второго ключа.');self.credential_error()
                except Exception:
                    with self.lock:
                        self.message='Ошибка проверки предмета. Повторим через минуту.'
                        if inventory_key:self.inventory_due[inventory_key]=time.monotonic()+60
                        else:self.due[chosen['id']]=time.monotonic()+60
            finally:
                with self.lock:self.active=False;self.current=None
                self.work_lock.release()
            self.wake.wait(.05)

    def shutdown(self):
        self.closing.set();self.stop();self.wake.set()
        if self.thread:self.thread.join(timeout=25)
