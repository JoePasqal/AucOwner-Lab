"""In-process locks shared by independent API workers writing the same market files."""
from pathlib import Path
import threading

_guard=threading.Lock()
_locks={}

def file_lock(path):
    key=str(Path(path).resolve())
    with _guard:
        return _locks.setdefault(key,threading.RLock())

def item_lock(root,region,item_id):
    return file_lock(Path(root)/'data'/'market'/f'{region}-{item_id}.json')

def market_task(method):
    """Serialize one item's reports/refreshes, without locking unrelated items or channels."""
    def call(self,payload,*args,**kwargs):
        region=payload.get('region',self.region)
        key=str(payload.get('id',''))
        if not key.isalnum():return method(self,payload,*args,**kwargs)
        lock=item_lock(self.root,region,key)
        if kwargs.get('channel')=='secondary':
            if not lock.acquire(blocking=False):
                from market import LabError
                raise LabError('Предмет занят основным сканером. Повторите обновление после его расчёта.')
            try:return method(self,payload,*args,**kwargs)
            finally:lock.release()
        with lock:return method(self,payload,*args,**kwargs)
    return call
