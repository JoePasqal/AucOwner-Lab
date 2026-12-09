"""Native Windows notification-area messages, using only the standard library."""
import ctypes
import os
import threading
import webbrowser
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
from concurrent.futures import Future, TimeoutError


def short_text(value, limit):
    return str(value).encode('utf-16-le')[:limit * 2].decode('utf-16-le', 'ignore')


class WindowsNotifications:
    def __init__(self, url='http://127.0.0.1:8769/?tab=watch', sounds=None):
        self.url = url
        self.click_url = None
        self.sounds = sounds
        self.lock = threading.Lock()
        self.pending = {}
        self.request_id = 0
        self.ready = threading.Event()
        self.thread = None
        self.hwnd = None
        self.post = None
        self.error = ''
        self.closed = False

    def status(self):
        return {'supported': os.name == 'nt', 'ready': bool(self.hwnd), 'error': self.error}

    def target_url(self,sound_kind):
        # Native messages on the opportunities sound channel currently come from boost.
        parts=urlsplit(self.url);query=dict(parse_qsl(parts.query))
        query['tab']='boost' if sound_kind=='opportunities' else 'watch'
        return urlunsplit((parts.scheme,parts.netloc,parts.path,urlencode(query),parts.fragment))

    def notify(self, title, body, sound_kind='watch'):
        if self.sounds and not self.closed:
            self.sounds.play(sound_kind)
        if os.name != 'nt' or self.closed:
            self.error = 'Системные уведомления доступны только в Windows.'
            return False
        with self.lock:
            if not self.thread or not self.thread.is_alive():
                self.ready.clear()
                self.thread = threading.Thread(target=self._run, daemon=True, name='AucOwner-notifications')
                self.thread.start()
        if not self.ready.wait(4) or not self.hwnd:
            self.error = 'Windows не создала значок уведомлений. Перезапустите программу и проверьте тест уведомления.'
            return False
        response = Future()
        with self.lock:
            if len(self.pending) >= 30:
                self.error = 'Очередь уведомлений заполнена. Находки сохранены во вкладке.'
                return False
            self.request_id += 1
            request_id = self.request_id
            self.pending[request_id] = (short_text(title, 63), short_text(body, 255), response,self.target_url(sound_kind))
            if not self.hwnd or not self.post(self.hwnd, 0x8002, request_id, 0):
                self.pending.pop(request_id, None)
                self.error = 'Не удалось отправить запрос на уведомление Windows.'
                return False
        try:
            accepted = response.result(timeout=4)
        except TimeoutError:
            self.error = 'Не удалось подтвердить приём уведомления Windows.'
            return False
        finally:
            with self.lock:
                self.pending.pop(request_id, None)
        self.error = '' if accepted else 'Windows отклонила уведомление.'
        return accepted

    def _deliver_pending(self, request_id, submit):
        with self.lock:
            request = self.pending.pop(request_id, None)
        if request is None:
            return
        title, body, response, *destination = request
        try:
            accepted = bool(submit(title, body))
        except Exception:
            accepted = False
        if accepted and destination:
            with self.lock:self.click_url=destination[0]
        response.set_result(accepted)

    def close(self):
        self.closed = True
        if self.hwnd and self.post:
            self.post(self.hwnd, 0x0010, 0, 0)
        if self.thread:
            self.thread.join(timeout=2)

    def _run(self):
        from ctypes import wintypes as W
        user = ctypes.WinDLL('user32', use_last_error=True)
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        LRESULT, WPARAM, LPARAM = ctypes.c_ssize_t, ctypes.c_size_t, ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, WPARAM, LPARAM)
        class WindowClass(ctypes.Structure):
            _fields_ = [('style', W.UINT), ('proc', WNDPROC), ('cls_extra', ctypes.c_int),
                        ('wnd_extra', ctypes.c_int), ('instance', W.HINSTANCE), ('icon', W.HANDLE),
                        ('cursor', W.HANDLE), ('background', W.HANDLE), ('menu', W.LPCWSTR), ('name', W.LPCWSTR)]
        class GUID(ctypes.Structure):
            _fields_ = [('data1', W.DWORD), ('data2', W.WORD), ('data3', W.WORD), ('data4', ctypes.c_ubyte * 8)]
        class NotifyData(ctypes.Structure):
            _fields_ = [('size', W.DWORD), ('window', W.HWND), ('id', W.UINT), ('flags', W.UINT),
                        ('callback', W.UINT), ('icon', W.HANDLE), ('tip', W.WCHAR * 128),
                        ('state', W.DWORD), ('state_mask', W.DWORD), ('info', W.WCHAR * 256),
                        ('timeout_or_version', W.UINT), ('title', W.WCHAR * 64), ('info_flags', W.DWORD),
                        ('guid', GUID), ('balloon_icon', W.HANDLE)]
        class Message(ctypes.Structure):
            _fields_ = [('window', W.HWND), ('message', W.UINT), ('wparam', WPARAM), ('lparam', LPARAM),
                        ('time', W.DWORD), ('point', W.POINT), ('private', W.DWORD)]
        user.DefWindowProcW.argtypes = [W.HWND, W.UINT, WPARAM, LPARAM]
        user.DefWindowProcW.restype = LRESULT
        user.RegisterClassW.argtypes = [ctypes.POINTER(WindowClass)]
        user.RegisterClassW.restype = W.WORD
        user.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
        user.CreateWindowExW.restype = W.HWND
        user.PostMessageW.argtypes = [W.HWND, W.UINT, WPARAM, LPARAM]
        user.PostMessageW.restype = W.BOOL
        user.LoadIconW.argtypes = [W.HINSTANCE, ctypes.c_void_p]
        user.LoadIconW.restype = W.HANDLE
        user.GetMessageW.argtypes = [ctypes.POINTER(Message), W.HWND, W.UINT, W.UINT]
        user.GetMessageW.restype = ctypes.c_int
        user.TranslateMessage.argtypes = [ctypes.POINTER(Message)]
        user.DispatchMessageW.argtypes = [ctypes.POINTER(Message)]
        user.DispatchMessageW.restype = LRESULT
        user.DestroyWindow.argtypes = [W.HWND]
        user.PostQuitMessage.argtypes = [ctypes.c_int]
        user.UnregisterClassW.argtypes = [W.LPCWSTR, W.HINSTANCE]
        user.RegisterWindowMessageW.argtypes = [W.LPCWSTR]
        user.RegisterWindowMessageW.restype = W.UINT
        kernel.GetModuleHandleW.argtypes = [W.LPCWSTR]
        kernel.GetModuleHandleW.restype = W.HINSTANCE
        shell.Shell_NotifyIconW.argtypes = [W.DWORD, ctypes.POINTER(NotifyData)]
        shell.Shell_NotifyIconW.restype = W.BOOL
        instance = kernel.GetModuleHandleW(None)
        name = 'AucOwnerLocalNotifications' + str(id(self))
        taskbar_created = user.RegisterWindowMessageW('TaskbarCreated')
        nid = NotifyData()
        nid.size = ctypes.sizeof(nid)
        nid.id, nid.callback = 1, 0x8001
        nid.icon = user.LoadIconW(None, ctypes.c_void_p(32516))
        nid.tip = 'AucOwner Lab — уведомления'
        def add_icon():
            nid.flags = 1 | 2 | 4
            if not shell.Shell_NotifyIconW(0, ctypes.byref(nid)):
                return False
            nid.timeout_or_version = 4
            shell.Shell_NotifyIconW(4, ctypes.byref(nid))
            return True
        def submit(title, body):
            nid.flags, nid.title, nid.info = 0x10, title, body
            nid.info_flags = 1 | (0x10 if self.sounds else 0)
            return shell.Shell_NotifyIconW(1, ctypes.byref(nid))
        @WNDPROC
        def procedure(hwnd, msg, wparam, lparam):
            try:
                if msg == taskbar_created:
                    add_icon()
                    return 0
                if msg == 0x8002:
                    self._deliver_pending(wparam, submit)
                    return 0
                if msg == 0x8001 and (lparam & 0xffff) in (0x0202, 0x0203, 0x0400, 0x0405):
                    threading.Thread(target=webbrowser.open, args=(self.click_url or self.url,), daemon=True).start()
                    return 0
                if msg == 0x0010:
                    shell.Shell_NotifyIconW(2, ctypes.byref(nid))
                    user.DestroyWindow(hwnd)
                    return 0
                if msg == 0x0002:
                    user.PostQuitMessage(0)
                    return 0
            except Exception:
                self.error = 'Не удалось показать уведомление; находка сохранена во вкладке.'
            return user.DefWindowProcW(hwnd, msg, wparam, lparam)
        registered = False
        try:
            wc = WindowClass()
            wc.proc, wc.instance, wc.name = procedure, instance, name
            registered = bool(user.RegisterClassW(ctypes.byref(wc)))
            if not registered: raise OSError()
            self.hwnd = user.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, None, None, instance, None)
            if not self.hwnd: raise OSError()
            nid.window = self.hwnd
            if not add_icon(): raise OSError()
            self.post = user.PostMessageW
            self.error = ''
            self.ready.set()
            message = Message()
            while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user.TranslateMessage(ctypes.byref(message))
                user.DispatchMessageW(ctypes.byref(message))
        except Exception:
            self.error = 'Системные уведомления не удалось запустить. Проверьте тест уведомления на Windows.'
        finally:
            if self.hwnd:
                shell.Shell_NotifyIconW(2, ctypes.byref(nid))
                user.DestroyWindow(self.hwnd)
            self.hwnd = None
            self.ready.set()
            if registered: user.UnregisterClassW(name, instance)
