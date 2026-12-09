"""Local-only auction client and data preparation. No trading endpoints."""
from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from catalog_rules import CatalogRules
from catalog_additions import is_local_item, local_icon, supplement
from game_oauth import AppTokens

UTC = timezone.utc
API_BASES = ("https://eapi.stalzone.com", "https://eapi.stalcraft.net")
REPO = "EXBO-Studio/stalzone-database"
GROUPS = {
    "cosmetics": "Облики и скины", "armor": "Броня", "weapon": "Оружие", "attachment": "Обвесы и модули",
    "container": "Контейнеры, рюкзаки и сумки", "bullet": "Боеприпасы", "ammo": "Боеприпасы",
    "medicine": "Медицина", "food": "Еда", "drink": "Напитки", "misc": "Разные предметы",
    "grenade": "Гранаты", "device": "Детекторы", "melee": "Холодное оружие",
    "premium":"Премиум", "battlepass":"Боевой пропуск", "parts":"Части и чертежи", "paint":"Краски",
    "other": "Прочее", "consumable": "Расходники", "recipe": "Рецепты",
    "supply": "Расходники", "weapon_modules": "Оружейные модули",
}


class LabError(Exception):
    pass


class TransientAPIError(LabError):
    pass


class Cancelled(LabError):
    pass


def stamp():
    return datetime.now(UTC).isoformat()


def parse_time(value):
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)
    except (ValueError, TypeError):
        return None


def number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def variant(additional):
    """Exact observable variant; do not silently combine upgrade/skin states."""
    if not isinstance(additional, dict):
        return "{}"
    ignored = {"buyer", "seller", "buyerName", "sellerName", "characterName"}
    return json.dumps({k: v for k, v in additional.items() if k not in ignored},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def atomic_json(path, data):
    from market_locks import file_lock
    with file_lock(path):return _atomic_json(path,data)


def quarantine(path):
    """Retain unreadable bytes without replacing an earlier quarantined file."""
    from market_locks import file_lock
    path = Path(path)
    with file_lock(path):
        target = path.with_name(path.name + '.unreadable')
        index = 1
        while target.exists():
            target = path.with_name(path.name + f'.{index}.unreadable')
            index += 1
        try:
            path.rename(target)
        except OSError:
            raise LabError('Не удалось сохранить повреждённый файл отдельно: ' + str(path)) from None
        return target


def _atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open('w', encoding='utf-8') as handle:
        handle.write(json.dumps(data, ensure_ascii=False, allow_nan=False))
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


class RestrictedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the client secret to another origin.
        if urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc or urllib.parse.urlsplit(newurl).scheme != "https":
            raise LabError("API перенаправило запрос на другой домен или небезопасный адрес. Выберите официальный HTTPS-адрес API.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def public_get(url, max_bytes=16_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": "AucOwner-Local-Lab/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise LabError("Публичный файл превысил ограничение размера.")
            return data
    except urllib.error.HTTPError as e:
        raise LabError(f"Каталог EXBO: HTTP {e.code}. Попробуйте позже.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise LabError("Не удалось загрузить каталог EXBO: проверьте доступ к GitHub.") from None


class Catalog:
    def __init__(self, root):
        self.root = Path(root)
        self.cache = self.root / "cache" / "catalog"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.rules = CatalogRules()

    def index(self, realm="ru", refresh=False):
        target = self.cache / f"index-{realm}.json"
        if target.exists() and not refresh:
            cached = json.loads(target.read_text(encoding="utf-8"))
            updated = parse_time(cached.get("updated"))
            if cached.get("schema") == 2 and updated and datetime.now(UTC) - updated < timedelta(days=1):
                return supplement(cached, realm, self.rules)
        try:
            raw = json.loads(public_get(f"https://raw.githubusercontent.com/{REPO}/main/{realm}/listing.json"))
        except (LabError, ValueError):
            if target.exists() and not refresh:
                cached = json.loads(target.read_text(encoding="utf-8"))
                if cached.get('schema') == 2 and isinstance(cached.get('items'), list):
                    return dict(supplement(cached, realm, self.rules), offline_cache=True)
            raise
        if not isinstance(raw, list):
            raise LabError("Неожиданный формат официального listing.json.")
        items = []
        for entry in raw:
            relative = entry.get("data", "")
            if not relative.startswith("/items/") or not relative.endswith(".json") or ".." in relative.split("/"):
                continue
            category = relative[len("/items/"):].rsplit("/", 1)[0]
            if "artefact" in category or "artifact" in category:
                continue
            text = entry.get("name", {})
            name = (text.get("lines", {}).get("ru") or text.get("lines", {}).get("en") or text.get("text")) if isinstance(text, dict) else str(text)
            items.append({"id": Path(relative).stem, "path": realm + relative, "category": category,
                          "group": category.split("/")[0], "realm": realm,
                          "name": name or Path(relative).stem, "status": entry.get("status", {}),
                          "color": entry.get("color", ""), "icon_path": realm + entry.get("icon", "")})
        items.sort(key=lambda x: (x["category"], x["name"].casefold()))
        if not items:
            raise LabError("В официальном каталоге не найдены предметы выбранного региона.")
        result = {"items": items, "schema": 2, "updated": stamp()}
        atomic_json(target, result)
        return supplement(result, realm, self.rules)

    def hydrate(self, item):
        target = self.cache / f"{item['realm']}-{item['id']}.json"
        if target.exists():
            try:
                return json.loads(target.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                pass
        if is_local_item(item):
            result = dict(item, info=[])
            atomic_json(target, result)
            return result
        path = urllib.parse.quote(item["path"], safe="/")
        raw = json.loads(public_get(f"https://raw.githubusercontent.com/{REPO}/main/{path}", 2_000_000))
        name = raw.get("name", {})
        if isinstance(name, dict):
            name = name.get("lines", {}).get("ru") or name.get("lines", {}).get("en") or item["id"]
        result = dict(item, name=str(name), color=raw.get("color", ""), info=raw.get("infoBlocks", []))
        atomic_json(target, result)
        return result

    def image(self, item):
        bundled = local_icon(item)
        if bundled is not None:
            return bundled
        target = self.cache / f"{item['realm']}-{item['id']}.png"
        if not target.exists():
            path = item.get("icon_path") or item["path"].replace("/items/", "/icons/")[:-5] + ".png"
            if not path.startswith(item["realm"]+"/icons/") or ".." in path.split("/"):
                raise LabError("Некорректный путь изображения.")
            data = public_get(f"https://raw.githubusercontent.com/{REPO}/main/{urllib.parse.quote(path, safe='/')}", 2_000_000)
            if not data.startswith(b"\x89PNG"):
                raise LabError("Иконка недоступна.")
            target.write_bytes(data)
        return target.read_bytes()


class RequestGate:
    """One cadence shared by manual scans and background monitoring."""
    def __init__(self, interval=2.1):
        self.lock, self.last, self.interval = threading.Lock(), 0.0, interval
        self.blocked_until = 0.0

    def defer(self, seconds):
        with self.lock:
            self.blocked_until = max(self.blocked_until, time.monotonic()+seconds)

    def wait(self, stop):
        while True:
            if stop.is_set():
                raise Cancelled('Остановлено пользователем.')
            if self.lock.acquire(timeout=.2):
                break
        try:
            pause = max(0, self.interval - (time.monotonic() - self.last), self.blocked_until-time.monotonic())
            if stop.wait(pause): raise Cancelled("Остановлено пользователем.")
            self.last = time.monotonic()
        finally:
            self.lock.release()


class Auction:
    def __init__(self, client_id, secret, base=API_BASES[0], stop=None, budget=120):
        if base not in API_BASES:
            raise LabError("Недопустимый адрес API.")
        self.base, self.client_id, self.secret = base, client_id, secret
        self.stop = stop or threading.Event()
        self.budget = budget
        self.calls = 0
        self.last = 0.0
        self.opener = urllib.request.build_opener(RestrictedRedirect())
        self.responses = []
        self.prefer_fresh = set()
        self.gate = None
        self.on_request = None
        self.token_cache = AppTokens()

    def _take_slot(self):
        if self.stop.is_set(): raise Cancelled("Остановлено пользователем.")
        if self.calls >= self.budget: raise LabError("Достигнут лимит запросов этого запуска. Результат частичный.")
        if self.gate: self.gate.wait(self.stop)
        elif self.stop.wait(max(0, 2.1 - (time.monotonic() - self.last))):
            raise Cancelled("Остановлено пользователем.")
        self.calls += 1
        self.last = time.monotonic()
        if self.on_request: self.on_request(self.calls)

    def get(self, region, item_id, kind, _base=None, _fresh=False, _auth="secret", **params):
        base = _base or self.base
        if base not in API_BASES:
            raise LabError("Недопустимый адрес API.")
        if kind not in ("lots", "history") or region not in ("RU", "EU", "NA", "SEA"):
            raise LabError("Разрешено только чтение лотов и истории выбранного рынка.")
        if _auth not in ("secret", "oauth"):
            raise LabError("Некорректный способ доступа к API.")
        headers = {"Accept": "application/json", "User-Agent": "AucOwner-Local-Lab/0.4.20"}
        if _auth == "oauth":
            def token_slot():
                self._take_slot()
                self.responses.append({"kind": "oauth_token", "base": "https://exbo.net", "auth": "oauth",
                                       "received": 0, "headers": {}, "offset": None, "limit": None})
            token = self.token_cache.get(self.client_id, self.secret, token_slot)
            headers["Authorization"] = "Bearer " + token
        else:
            headers.update({"Client-Id": self.client_id, "Client-Secret": self.secret})
        self._take_slot()
        url = f"{base}/{region}/auction/{urllib.parse.quote(item_id, safe='')}/{kind}?{urllib.parse.urlencode(params)}"
        if _fresh or base in self.prefer_fresh:
            headers.update({"Cache-Control": "no-cache, max-age=0", "Pragma": "no-cache"})
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self.opener.open(req, timeout=20) as r:
                data = r.read(5_000_001)
                response_headers = {k: r.headers.get(k) for k in ("CF-Cache-Status", "Age", "Date", "Cache-Control") if r.headers.get(k) is not None}
            if len(data) > 5_000_000:
                raise LabError("Ответ API слишком большой.")
            result = json.loads(data)
            key = "lots" if kind == "lots" else "prices"
            if not isinstance(result, dict) or not isinstance(result.get(key), list):
                raise LabError("Неожиданный формат ответа API. Нужна проверка схемы.")
            records = result[key]
            times = [parse_time(x.get("time" if kind == "history" else "startTime")) for x in records if isinstance(x, dict)]
            times = [x for x in times if x]
            self.responses.append({"base": base, "kind": kind, "auth": _auth, "offset": params.get("offset", 0),
                                   "limit": params.get("limit"), "received": len(records), "total_api": result.get("total"),
                                   "fresh_requested": _fresh or base in self.prefer_fresh,
                                   "oldest": min(times).isoformat() if times else None,
                                   "newest": max(times).isoformat() if times else None,
                                   "headers": response_headers, "payload_sha256": hashlib.sha256(data).hexdigest()})
            return result
        except urllib.error.HTTPError as e:
            if e.code == 429 and self.gate is not None and hasattr(self.gate,'defer'):
                self.gate.defer(60)
            if e.code == 404:
                return {"total": 0, "lots" if kind == "lots" else "prices": []}
            messages = {401: "API не приняло ключ (401).", 403: "API запретило доступ (403). Проверьте ключ или адрес API.",
                        429: "Лимит API (429). Запуск остановлен; повторите позже."}
            error = TransientAPIError if e.code in (500, 502, 503, 504) else LabError
            raise error(messages.get(e.code, f"Ошибка API: HTTP {e.code}.")) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise TransientAPIError("API не ответило за отведённое время. Повторите позже.") from None
        except ValueError:
            raise LabError("API вернуло ответ, который не является JSON.") from None

    def history(self, region, item_id, days=90, pages=5, progress=None, probe_oauth=False):
        first = self._history_pages(region, item_id, days, pages, progress)
        if not probe_oauth or first.get('access_or_rate_limit') or first['stop_reason'] not in ('repeated_page', 'shifted_pages', 'unordered_page') or self.calls >= self.budget:
            return first
        if progress: progress('Обычная пагинация повторилась. Проверяем официальный OAuth-доступ с тем же лимитом запросов…')
        try:
            second = self._history_pages(region, item_id, days, pages, progress, auth='oauth')
        except Cancelled:
            raise
        except LabError as exc:
            first['notes'].append('OAuth-проверка: ' + str(exc))
            first['oauth_probe'] = {'status': 'failed', 'message': str(exc)}
            first['diagnostics'] = list(self.responses)
            return first
        def depth(result):
            dates = [parse_time(x.get('time')) for x in result['rows']]
            dates = [d for d in dates if d]
            return ((datetime.now(UTC)-min(dates)).total_seconds() if dates else -1, len(result['rows']))
        best = dict(max((first, second), key=depth))
        best['notes'] = list(best['notes'])
        best['notes'].append('Проверены оба официальных способа авторизации. Выбрана одна самая глубокая последовательность; страницы разных способов не смешаны.')
        best['diagnostics'] = first.get('diagnostics', []) + second.get('diagnostics', [])
        best['attempts'] = first.get('attempts', []) + second.get('attempts', [])
        best['oauth_probe'] = {'status': 'checked', 'rows': len(second['rows']), 'stop_reason': second['stop_reason'],
                               'oldest_sale': second.get('oldest_sale'), 'selected_auth': best.get('auth', 'secret')}
        return best

    def _history_pages(self, region, item_id, days=90, pages=5, progress=None, auth="secret"):
        """Bounded pagination, one refresh retry, and a documented-host fallback."""
        cutoff = (datetime.now(UTC) - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
        diagnostic_start = len(self.responses)
        attempts = []
        for base in [self.base] + [x for x in API_BASES if x != self.base]:
            rows, fingerprints, notes = [], set(), []
            coverage_unreliable = False
            offset, complete, reached, reason, total = 0, False, False, "page_limit", None
            for page in range(pages):
                if progress:
                    progress(f"История {item_id}: страница {page+1}/{pages}, {base.split('//')[1]}, получено {len(rows)} записей")
                try:
                    for retry_number in range(3):
                        try:
                            reply = self.get(region, item_id, "history", _base=base, _auth=auth, _fresh=(auth == "oauth" or retry_number > 0), limit=200, offset=offset, additional="true")
                            break
                        except TransientAPIError:
                            if retry_number == 2 or self.calls >= self.budget:
                                raise
                            if progress:
                                progress(f"Временный сбой API: повтор страницы offset={offset}, попытка {retry_number+2}/3…")
                            if self.stop.wait(min(2 ** retry_number, 2)):
                                raise Cancelled("Остановлено пользователем.")
                    batch = reply["prices"]
                    fingerprint = hashlib.sha256(json.dumps(batch, sort_keys=True).encode()).hexdigest()
                    if batch and fingerprint in fingerprints:
                        # HTTP freshness request is a best effort; do not claim it repairs the service.
                        retry = self.get(region, item_id, "history", _base=base, _auth=auth, _fresh=True, limit=200, offset=offset, additional="true")
                        retry_fingerprint = hashlib.sha256(json.dumps(retry["prices"], sort_keys=True).encode()).hexdigest()
                        if retry_fingerprint == fingerprint or retry_fingerprint in fingerprints:
                            reason = "repeated_page"
                            notes.append("API повторило страницу истории даже после запроса свежего ответа. Более старые сделки с этого адреса не получены.")
                            break
                        reply, batch, fingerprint = retry, retry["prices"], retry_fingerprint
                        self.prefer_fresh.add(base)
                except Cancelled:
                    raise
                except LabError as exc:
                    # Authentication and rate-limit failures must never trigger more API requests.
                    if any(x in str(exc) for x in ("401", "403", "429", "OAuth EXBO", "OAuth перенаправил")):
                        if not rows and not attempts:
                            raise
                        notes.append(str(exc))
                        reason = "access_or_rate_limit"
                        break
                    notes.append(str(exc))
                    reason = "request_error"
                    break
                total = reply.get("total")
                times = [parse_time(x.get("time")) for x in batch if isinstance(x, dict)]
                if len(times) != len(batch) or any(x is None for x in times):
                    valid_batch = [x for x in batch if isinstance(x,dict) and parse_time(x.get('time'))]
                    rows.extend(sorted(valid_batch,key=lambda x:parse_time(x['time']),reverse=True))
                    coverage_unreliable = True
                    notes.append('Некорректные даты пропущены; остальные продажи сохранены. Полнота страницы не подтверждена.')
                    reason = "invalid_dates"
                    break
                if times != sorted(times, reverse=True):
                    rows.extend(sorted(batch,key=lambda x:parse_time(x['time']),reverse=True))
                    coverage_unreliable = True
                    notes.append('Порядок продаж в ответе нарушен. Наблюдения сохранены, но полнота и продолжение пагинации не подтверждены.')
                    reason = "unordered_page"
                    break
                if rows and times and max(times) > parse_time(rows[-1]["time"]):
                    notes.append("Во время обхода страницы сместились и перекрылись. Сохранён надёжный префикс; пробуем другой официальный адрес.")
                    reason = "shifted_pages"
                    break
                fingerprints.add(fingerprint)
                rows.extend(batch)
                offset += len(batch)
                if not batch:
                    complete = not isinstance(total, int) or offset >= total
                    reason = "end" if complete else "unexpected_empty_page"
                    break
                if isinstance(total, int) and total >= 0 and offset >= total:
                    complete, reason = True, "end"
                    break
                if times and min(times) < cutoff:
                    reached, reason = True, "requested_period"
                    break
                # A short page alone does NOT prove end-of-history: the cache may ignore limit.
            if reason == "page_limit":
                notes.append(f"Достигнут предел {pages} страниц. Для большей глубины используйте «Углубить историю».")
            if not rows:
                notes.append("С этого адреса API не получены продажи.")
            attempts.append({"rows": rows, "downloaded": stamp(), "all_history_complete": complete,
                             'coverage_unreliable':coverage_unreliable,
                             "reached_cutoff": reached, "requested_days": days, "notes": notes,
                             "stop_reason": reason, "total_api": total, "source_base": base, "auth": auth})
            if complete or reached or reason in ("page_limit", "access_or_rate_limit") or self.calls >= self.budget:
                break
            if progress:
                progress("Проверяем второй официальный адрес API с тем же общим лимитом запросов…")
        def depth(result):
            dates = [parse_time(x.get("time")) for x in result["rows"]]
            dates = [x for x in dates if x]
            return ((datetime.now(UTC) - min(dates)).total_seconds() if dates else -1, len(result["rows"]))
        best = max(attempts, key=depth)
        best['access_or_rate_limit'] = any(a['stop_reason'] == 'access_or_rate_limit' for a in attempts)
        best["diagnostics"] = self.responses[diagnostic_start:]
        best["attempts"] = [{k: v for k, v in a.items() if k != "rows"} for a in attempts]
        if len(attempts) > 1:
            best["notes"].append("Проверены оба официальных адреса. Взята одна наиболее глубокая последовательность; страницы разных адресов не склеивались.")
            for attempt in attempts:
                if attempt is not best:
                    best["notes"].extend(f"{attempt['source_base']}: {note}" for note in attempt["notes"])
        dates = [parse_time(x.get("time")) for x in best["rows"]]
        dates = [x for x in dates if x]
        best["received_count"] = len(best["rows"])
        best["oldest_sale"] = min(dates).isoformat() if dates else None
        best["newest_sale"] = max(dates).isoformat() if dates else None
        return best


def normalize_lots(rows, now=None):
    now = now or datetime.now(UTC)
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        amount, price = number(row.get("amount")), number(row.get("buyoutPrice"))
        end = parse_time(row.get("endTime"))
        if not amount or amount <= 0 or not amount.is_integer() or not price or price <= 0 or (end and end <= now):
            continue
        if not end:
            continue
        unit = price / amount
        if not math.isfinite(unit):
            continue
        result.append({"amount": amount, "total_price": price, "unit_price": unit,
                       "end": end.isoformat(), "start": row.get("startTime"),
                       "variant": variant(row.get("additional")), "additional": row.get("additional", {})})
    return sorted(result, key=lambda x: x["unit_price"])


def normalize_sales(rows, per_unit=False, now=None):
    now = now or datetime.now(UTC)
    result, invalid = [], 0
    for row in rows:
        if not isinstance(row, dict):
            invalid += 1
            continue
        p, a, date = number(row.get("price")), number(row.get("amount")), parse_time(row.get("time"))
        if p is None or a is None or p <= 0 or a <= 0 or not a.is_integer() or not date or date > now:
            invalid += 1
            continue
        unit = p if per_unit else p / a
        if not math.isfinite(unit):
            invalid += 1
            continue
        result.append({"price": unit, "amount": a,
                       "time": date.isoformat(), "day": date.date().isoformat(),
                       "variant": variant(row.get("additional"))})
    return sorted(result, key=lambda x: x["time"]), invalid


def past_only_filter(rows, enabled):
    """Flag candidates using strictly earlier timestamps, never future prices."""
    if not enabled:
        return rows[:], 0
    kept, earlier = [], []
    removed = 0
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["time"]].append(row)
    for timestamp in sorted(grouped):
        batch = grouped[timestamp]
        previous = earlier[-40:]
        logs = [math.log(x["price"]) for x in previous]
        center = statistics.median(logs) if logs else 0
        mad = statistics.median([abs(x - center) for x in logs]) if logs else 0
        for row in batch:
            suspicious = False
            if len(previous) >= 10:
                threshold = max(math.log(4), 6 * 1.4826 * mad)
                suspicious = abs(math.log(row["price"]) - center) > threshold
            if suspicious:
                removed += 1
            else:
                kept.append(row)
        # Keep original earlier observations so a genuine new price level can recover.
        earlier.extend(batch)
    return kept, removed


def prepare_series(snapshot, lots, settings, now=None):
    now = now or datetime.now(UTC)
    sales, invalid = normalize_sales(snapshot["rows"], settings.get("price_per_unit", False), now)
    cutoff = (now - timedelta(days=int(settings.get("days", 90)))).date().isoformat()
    # Conservative: exclude the first possibly partial calendar day of a truncated history.
    dates = [x["day"] for x in sales]
    coverage_start = cutoff
    intervals = snapshot.get("coverage_intervals")
    if intervals is None and dates and not snapshot.get("all_history_complete"):
        coverage_start = max(cutoff, (datetime.fromisoformat(min(dates)) + timedelta(days=1)).date().isoformat())
    eligible = [x for x in sales if x["day"] >= cutoff
                and settings.get("min_amount", 1) <= x["amount"] <= settings.get("max_amount", 1e9)]
    counts = Counter(x["variant"] for x in eligible)
    signature = settings.get("variant")
    selection = "manual"
    if signature is None:
        available = {x["variant"] for x in lots}
        common = [v for v in available if counts[v] > 0]
        if common:
            cheapest_by_variant = {v: min(x.get("unit_price", float("inf")) for x in lots if x["variant"] == v) for v in common}
            signature = min(common, key=lambda v: (-counts[v], cheapest_by_variant[v], v))
            selection = "most_observed_among_received_lots"
        elif counts:
            signature = counts.most_common(1)[0][0]
            selection = 'most_observed_history_without_matching_lots' if lots else 'most_observed_history'
        elif lots:
            signature, selection = lots[0]["variant"], "cheapest_lot_without_matching_sales"
        else:
            signature = counts.most_common(1)[0][0] if counts else "{}"
            selection = "most_observed_history"
    options = [{"signature": v, "sales": count,
                "days": len({x["day"] for x in eligible if x["variant"] == v}),
                "lots": sum(x["variant"] == v for x in lots)} for v, count in counts.most_common(50)]
    if signature not in {x['signature'] for x in options}:
        options.append({"signature": signature, "sales": counts[signature],
                        "days": len({x["day"] for x in eligible if x["variant"] == signature}),
                        "lots": sum(x["variant"] == signature for x in lots)})
    audit = {"raw_records": len(snapshot["rows"]), "valid_records": len(sales),
             "period_and_amount_records": len(eligible), "matching_variant_records": counts[signature],
             "other_variant_records": len(eligible) - counts[signature],
             "selection": selection, "options": options}
    sales = [x for x in sales if x["day"] >= cutoff and x["variant"] == signature
             and settings.get("min_amount", 1) <= x["amount"] <= settings.get("max_amount", 1e9)]
    sales, removed = past_only_filter(sales, settings.get("outliers", False))
    today = now.date().isoformat()
    daily = defaultdict(list)
    for row in sales:
        if coverage_start <= row["day"] < today:
            daily[row["day"]].append(row["price"])
    observed_daily = [{"date": day, "price": statistics.median(values), "sales": len(values)}
                      for day, values in sorted(daily.items())]
    if intervals is not None:
        from storage import covered_day
        daily = [x for x in observed_daily if covered_day(x["date"], intervals)]
    else:
        daily = observed_daily
        if snapshot.get('coverage_unreliable'):
            daily = []
    # The common model input is the contiguous suffix ending yesterday. No gap filling.
    suffix = []
    expected = (now - timedelta(days=1)).date()
    by_day = {x["date"]: x for x in daily}
    while expected.isoformat() in by_day:
        suffix.append(by_day[expected.isoformat()])
        expected -= timedelta(days=1)
    suffix.reverse()
    comparable_lots = [x for x in lots if x["variant"] == signature]
    return {"sales": sales, "daily": daily, "series": suffix, "variant": signature,
            "lots": comparable_lots, "invalid": invalid, "removed": removed,
            "coverage_start": coverage_start, "observed_daily": observed_daily, "variant_audit": audit}


def summary(prepared, snapshot, settings, now=None):
    sales, lots = prepared["sales"], prepared["lots"]
    now = now or datetime.now(UTC)
    recent = [x for x in sales if parse_time(x["time"]) >= now - timedelta(days=7)]
    median = statistics.median(x["price"] for x in recent) if recent else None
    cheapest = lots[0] if lots else None
    fee = float(settings.get("fee", 5)) / 100
    edge = ((median * (1 - fee) / cheapest["unit_price"] - 1) * 100) if median and cheapest else None
    reasons = []
    if median:
        reasons.append(f"Медиана {len(recent)} наблюдаемых продаж за последние 7 дней: {median:,.0f} ₽ за единицу.")
    if cheapest and median:
        reasons.append(f"Самый дешёвый из полученных сопоставимых лотов: {cheapest['unit_price']:,.0f} ₽/шт.; отклонение от медианы {((cheapest['unit_price']/median)-1)*100:+.0f}%.")
    reasons.append(f"Для сравнения моделей доступно {len(prepared['series'])} полных дней подряд до вчерашнего дня (UTC). Пропуски цен не заполнялись.")
    if prepared["removed"]:
        reasons.append(f"Фильтр исключил {prepared['removed']} ценовых выбросов-кандидатов. Это не доказывает ошибочность сделок.")
    if prepared["variant"] == "{}":
        reasons.append("API не передало различающие характеристики этих записей. Отсутствие данных не подтверждает одинаковую заточку/состояние предметов.")
    return {"recent_median": median, "recent_sales": len(recent), "net_edge_pct": edge,
            "cheapest": cheapest, "reasons": reasons,
            "first_sale": sales[0]["time"] if sales else None, "last_sale": sales[-1]["time"] if sales else None}
