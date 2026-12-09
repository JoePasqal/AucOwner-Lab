"""Documented EXBO application OAuth, cached only in this process's memory."""
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

TOKEN_URL = 'https://exbo.net/oauth/token'


class NoTokenRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from market import LabError
        raise LabError('OAuth перенаправил запрос. Секрет приложения на другой адрес не отправлен.')


class AppTokens:
    def __init__(self):
        self.lock = threading.Lock()
        self.cached = {}
        self.opener = urllib.request.build_opener(NoTokenRedirect())

    def clear(self):
        with self.lock: self.cached.clear()

    def get(self, client_id, secret, take_slot):
        from market import LabError, number
        key = hashlib.sha256((client_id + '\0' + secret).encode()).hexdigest()
        with self.lock:
            cached = self.cached.get(key)
            if cached and cached['expires'] > time.monotonic(): return cached['token']
            take_slot()  # Same request budget and cadence as the market requests.
            body = urllib.parse.urlencode({'client_id': client_id, 'client_secret': secret,
                    'grant_type': 'client_credentials', 'scope': ''}).encode()
            req = urllib.request.Request(TOKEN_URL, data=body, method='POST',
                    headers={'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'})
            try:
                with self.opener.open(req, timeout=20) as response:
                    raw = response.read(50001)
                if len(raw) > 50000: raise LabError('Ответ OAuth слишком большой.')
                result = json.loads(raw)
                token = result.get('access_token')
                if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]{10,20000}', token):
                    raise LabError('OAuth не вернул корректный токен приложения.')
                expires = number(result.get('expires_in'))
                if expires is None or expires <= 30: raise LabError('OAuth вернул некорректное время действия токена.')
                self.cached[key] = {'token': token, 'expires': time.monotonic()+min(expires-20, 86400)}
                return token
            except urllib.error.HTTPError as exc:
                raise LabError(f'OAuth EXBO: HTTP {exc.code}. Проверка этого способа остановлена.') from None
            except (urllib.error.URLError, TimeoutError, OSError):
                raise LabError('OAuth EXBO не ответил за отведённое время.') from None
            except (ValueError, TypeError, AttributeError):
                raise LabError('Ответ OAuth EXBO не распознан.') from None
