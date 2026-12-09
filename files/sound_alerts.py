"""Windows audio and deduplication for saved-scan opportunities."""
import hashlib
import json
import math
import os
import queue
from pathlib import Path
import threading
import time

from market import LabError, atomic_json, parse_time


class SoundAlerts:
    def __init__(self, root, filename, watch_filename=None):
        self.path = Path(root) / 'config' / 'sound-alerts.json'
        self.filename = Path(filename)
        self.filenames={'opportunities':self.filename,'watch':Path(watch_filename) if watch_filename else self.filename}
        self.audio_queue=queue.Queue(maxsize=8);self.audio_thread=None;self.audio_closed=False
        self.lock = threading.RLock()
        self.enabled = {'watch': True, 'opportunities': True}
        self.seen = {}
        self.error = ''
        self.load_error = ''
        self.save_error = ''
        self.last_play = {'watch':-math.inf,'opportunities':-math.inf}
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                for kind in self.enabled:
                    if not isinstance(saved['enabled'][kind], bool):
                        raise ValueError()
                self.enabled.update({kind: saved['enabled'][kind] for kind in self.enabled})
                self.seen = {key: value for key, value in saved.get('seen', {}).items()
                             if isinstance(key, str) and isinstance(value, (int, float))
                             and math.isfinite(value) and time.time()-86400 < value <= time.time()}
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                self.load_error = 'Не удалось прочитать настройки звука. Проверьте config/sound-alerts.json.'

    def status(self):
        with self.lock:
            return {'enabled': dict(self.enabled), 'supported': os.name == 'nt',
                    'error': self.load_error or self.save_error or self.error,'files':{k:v.name for k,v in self.filenames.items()}}

    def _save(self):
        if self.load_error:
            raise LabError(self.load_error)
        try:
            atomic_json(self.path, {'enabled': self.enabled, 'seen': self.seen})
        except OSError:
            self.save_error = 'Не удалось сохранить настройки звука.'
            raise LabError(self.save_error) from None
        self.save_error = ''

    def configure(self, payload):
        with self.lock:
            previous = dict(self.enabled)
            for kind in self.enabled:
                if kind in payload and not isinstance(payload[kind], bool):
                    raise LabError('Некорректная настройка звука.')
            self.enabled.update({kind: payload[kind] for kind in self.enabled if kind in payload})
            try:
                self._save()
            except LabError:
                self.enabled = previous
                raise

    def play(self,kind,force=False):
        if kind not in self.enabled:raise LabError('Неизвестный тип звукового сигнала.')
        with self.lock:
            if self.audio_closed or (not force and (not self.enabled[kind] or time.monotonic()-self.last_play[kind]<2)):return False
            try:
                if os.name!='nt':raise OSError('Windows required')
                import winsound
                filename=self.filenames[kind]
                if not filename.is_file():raise OSError('Sound file missing')
                # Synchronous playback is confined to this audio worker. Two event types queue,
                # so a watch signal cannot be cancelled by a simultaneous opportunity signal.
                self.audio_queue.put_nowait((winsound,filename))
                if not self.audio_thread or not self.audio_thread.is_alive():
                    self.audio_thread=threading.Thread(target=self._audio_loop,daemon=True,name='AucOwner-audio');self.audio_thread.start()
            except (OSError,RuntimeError,ImportError,queue.Full):
                self.error='Звук не запущен. Проверьте файлы сигналов и вывод звука Windows кнопкой «Проверить звук».'
                return False
            self.last_play[kind]=time.monotonic();self.error='';return True

    def _audio_loop(self):
        while not self.audio_closed or not self.audio_queue.empty():
            try:player,filename=self.audio_queue.get(timeout=.2)
            except queue.Empty:continue
            try:
                player.PlaySound(str(filename),player.SND_FILENAME|player.SND_NODEFAULT)
            except (OSError,RuntimeError):
                with self.lock:self.error='Windows не смогла проиграть звуковой сигнал. Проверьте устройство вывода.'
            finally:self.audio_queue.task_done()

    def close(self):
        self.audio_closed=True
        if self.audio_thread:self.audio_thread.join(timeout=4)

    def opportunities(self, result):
        now = time.time()
        rows = result['regular'] + result['rare']
        keys = set()
        for row in rows:
            end = parse_time(row['expires_at'])
            if not end or end.timestamp() <= now:
                continue
            lot = row['lot']
            identity = [result['region'], row['item']['id'], row.get('variant'),
                        lot.get('fingerprint'), lot['unit_price'], lot['total_price'],
                        lot['amount'], lot.get('start'), lot.get('end')]
            keys.add(hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest())
        with self.lock:
            previous = self.seen
            self.seen = {key: value for key, value in previous.items() if value > now-86400}
            new = keys - self.seen.keys()
            self.seen.update({key: now for key in new})
            self.seen = dict(sorted(self.seen.items(), key=lambda pair: pair[1])[-2000:])
            if self.seen != previous:
                try:
                    self._save()
                except LabError as exc:
                    self.error = str(exc)
            if new:
                self.play('opportunities')
            return len(new)
