"""Single-worker category loop with a deduplicated manual priority queue."""
from collections import deque
from copy import deepcopy
import threading
import time
from market import LabError, Cancelled


class CategoryScanner:
    def __init__(self, scan_one, work_lock, manual_busy, defer_requests=None):
        self.scan_one, self.work_lock, self.manual_busy = scan_one,work_lock,manual_busy
        self.defer_requests=defer_requests or (lambda _:None)
        self.lock=threading.RLock();self.wake=threading.Event();self.closing=threading.Event()
        self.thread=None;self.stop_event=threading.Event();self.generation=0
        self.enabled=False;self.active=False;self.items=[];self.priority=deque();self.covered=set()
        self.base_ids=set();self.cursor=0;self.cycle=1;self.pause_until=0;self.retry_until=0
        self.scope={};self.settings={};self.current=None;self.current_calls=0;self.total_calls=0
        self.message='Автоскан остановлен.';self.failures={};self.cycle_pause=15

    def start(self, items, settings, scope, cycle_pause=15):
        if not items:raise LabError('В категории нет подтверждённых предметов для автоскана.')
        with self.lock:
            if self.enabled or self.active:raise LabError('Автоскан уже запущен или завершает текущий запрос. Нажмите «Стоп» и дождитесь остановки.')
            self.generation+=1;self.items=deepcopy(items);self.base_ids={x['id'] for x in items};self.scope=deepcopy(scope)
            self.settings=dict(settings,pages=1,item_limit=1,request_budget=12)
            self.cycle_pause=cycle_pause;self.cursor=0;self.cycle=1;self.covered=set();self.priority.clear()
            self.pause_until=self.retry_until=0;self.failures={};self.current=None
            self.current_calls=self.total_calls=0;self.enabled=True;self.stop_event=threading.Event()
            self.message='Автоскан запущен. Предметы проверяются последовательно.'
            if self.thread is None or not self.thread.is_alive():
                self.thread=threading.Thread(target=self._run,daemon=True);self.thread.start()
        self.wake.set()

    def enqueue(self, items):
        with self.lock:
            if not self.enabled:raise LabError('Сначала включите автоскан.')
            queued={x['id'] for x in self.priority}
            if self.active and self.current:queued.add(self.current['id'])
            for item in items:
                if item['id'] not in queued:
                    self.priority.append(deepcopy(item));queued.add(item['id'])
            self.message='Предмет добавлен в приоритет. Текущая проверка будет завершена первой.'
        self.wake.set()

    def stop(self, message='Автоскан остановлен.'):
        with self.lock:
            self.enabled=False;self.stop_event.set();self.priority.clear();self.message=message
        self.wake.set()

    def shutdown(self):
        self.stop('Программа завершена.');self.closing.set();self.wake.set()
        if self.thread:self.thread.join(timeout=25)

    def progress(self,message):
        with self.lock:
            if self.enabled:self.message=message

    def requests(self,calls):
        with self.lock:self.current_calls=calls

    def view(self):
        with self.lock:
            return {'enabled':self.enabled,'active':self.active,'scope':deepcopy(self.scope),
                    'current':deepcopy(self.current),'done':len(self.covered),'total':len(self.items),
                    'cycle':self.cycle,'queued':len(self.priority),'message':self.message,
                    'calls':self.total_calls+self.current_calls,
                    'retry_at':self.retry_until or None,'cycle_pause':self.cycle_pause}

    def _pick(self):
        # Called under our lock, only after obtaining the shared work lock.
        if self.priority:return self.priority.popleft(),True
        while self.cursor<len(self.items) and self.items[self.cursor]['id'] in self.covered:self.cursor+=1
        if self.cursor>=len(self.items):
            self.cycle+=1;self.cursor=0;self.covered.clear();self.pause_until=time.time()+self.cycle_pause
            self.message='Круг завершён. Следующий начнётся после паузы.'
            return None,False
        if time.time()<self.pause_until:return None,False
        return self.items[self.cursor],False

    def _run(self):
        while not self.closing.is_set():
            with self.lock:ready=self.enabled and time.time()>=self.retry_until
            if not ready or self.manual_busy() or not self.work_lock.acquire(blocking=False):
                self.wake.wait(.2);self.wake.clear();continue
            task=None
            try:
                with self.lock:
                    if not self.enabled or self.manual_busy():continue
                    task,priority=self._pick()
                    if task is None:continue
                    generation=self.generation;stop=self.stop_event;settings=dict(self.settings)
                    self.active=True;self.current=deepcopy(task);self.current_calls=0
                    self.message=('Приоритет: ' if priority else 'Автоскан: ')+task['name']
                retry=False
                try:
                    self.scan_one(task['id'],settings,stop)
                except Cancelled:
                    retry=True
                except LabError as exc:
                    message=str(exc)
                    with self.lock:
                        count=self.failures.get(task['id'],0)+1;self.failures[task['id']]=count
                    if '401' in message or '403' in message:
                        self.stop('Игровой API отказал в доступе. Проверьте ключ и включите автоскан снова.')
                        retry=True
                    elif '429' in message:
                        delay=min(300,60*2**min(count-1,3));self.defer_requests(delay)
                        with self.lock:self.retry_until=time.time()+delay;self.message='Лимит API: общая пауза перед повтором.'
                        retry=True
                    else:
                        retry=count<3
                        with self.lock:
                            if retry:self.retry_until=time.time()+min(30,5*count)
                            self.message=('Временная ошибка; повторим предмет. ' if retry else 'Предмет пропущен после ошибок. ')+message
                except Exception as exc:
                    self.stop('Автоскан приостановлен: '+type(exc).__name__+'. Сохранённые данные остаются доступны.')
                    retry=True
                finally:
                    with self.lock:
                        self.total_calls+=self.current_calls;self.current_calls=0;self.active=False
                        if generation==self.generation and self.enabled:
                            if retry:
                                if priority:self.priority.appendleft(task)
                            else:
                                self.failures.pop(task['id'],None);self.retry_until=0
                                if task['id'] in self.base_ids:self.covered.add(task['id'])
                                if not priority:self.cursor+=1
            finally:
                self.work_lock.release()
                self.wake.wait(.05);self.wake.clear()
