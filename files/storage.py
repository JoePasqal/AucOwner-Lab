"""Regional market evidence and a bounded, multiplicity-aware local history archive."""
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path

from market import UTC, atomic_json, normalize_sales, number, parse_time, stamp, variant, quarantine


def binding_blocks_auction(item):
    # Only explicit personal-on-acquisition states are a hard exclusion.
    # PERSONAL_ON_USE, NONE and NON_DROP do not establish auction eligibility.
    status = item.get("status", {})
    state = status.get("state") if isinstance(status, dict) else None
    return state in ("PERSONAL_ON_GET", "PERSONAL_DROP_ON_GET")


def live_lot_evidence(rows, now=None):
    now = now or datetime.now(UTC)
    for row in rows:
        if not isinstance(row, dict):
            continue
        end, amount = parse_time(row.get("endTime")), number(row.get("amount"))
        if not end or end <= now or amount is None or amount <= 0:
            continue
        if any((number(row.get(k)) or 0) > 0 for k in ("buyoutPrice", "currentPrice", "startPrice")):
            return True
    return False


class MarketEvidence:
    def __init__(self, root, region):
        self.path = Path(root) / "data" / f"auction-items-{region}.json"
        self.region = region
        self.items = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding='utf-8'))
                items = data['items']
                if not isinstance(items, dict) or any(not isinstance(row, dict) for row in items.values()):
                    raise ValueError('Некорректные наблюдения рынка.')
                self.items = items
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                quarantine(self.path)

    def confirmed(self, item):
        return not binding_blocks_auction(item) and self.items.get(item["id"], {}).get("confirmed", False)

    def checked_recently(self, item, now=None):
        date = parse_time(self.items.get(item["id"], {}).get("checked"))
        return date is not None and (now or datetime.now(UTC)) - date < timedelta(days=1)

    def observe(self, item_id, active=False, sales=False):
        from market_locks import file_lock
        with file_lock(self.path):
            try:
                latest=json.loads(self.path.read_text(encoding='utf-8'))
                if latest.get('region')==self.region:self.items.update(latest.get('items',{}))
            except (OSError,ValueError,AttributeError):pass
            previous = self.items.get(item_id, {})
            record = dict(previous, checked=stamp())
            if active or sales:
                record.update(confirmed=True, last_proof=stamp(), proof="active_lots" if active else "sold_history")
            else:
                # A quiet market does not revoke evidence from a previous sale.
                record.setdefault("confirmed", False)
            self.items[item_id] = record
            atomic_json(self.path, {"schema": 1, "region": self.region, "items": self.items})

def merge_intervals(intervals):
    cleaned = []
    for interval in intervals:
        start, end = parse_time(interval.get("start")), parse_time(interval.get("end"))
        if start and end and start <= end:
            cleaned.append((start, end))
    cleaned.sort()
    merged = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return [{"start": a.isoformat(), "end": b.isoformat()} for a, b in merged]


def covered_day(day, intervals):
    start = datetime.fromisoformat(day).replace(tzinfo=UTC)
    end = start + timedelta(days=1)
    for interval in intervals:
        a, b = parse_time(interval.get("start")), parse_time(interval.get("end"))
        if a and b and a <= start and b >= end:
            return True
    return False


def snapshot_interval(snapshot):
    if snapshot.get('coverage_unreliable'):
        return []
    dates = [parse_time(x.get("time")) for x in snapshot.get("rows", []) if isinstance(x, dict)]
    dates = [x for x in dates if x]
    if not dates:
        return []
    start, end = min(dates), max(dates)
    if snapshot.get("all_history_complete"):
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    return [{"start": start.isoformat(), "end": end.isoformat()}]


def canonical_sale(row):
    # No shared sale ID exists: preserve the maximum observed multiplicity per key.
    date = parse_time(row.get("time"))
    key = {"time": date.isoformat(), "amount": row["amount"], "price": row["price"],
           "variant": variant(row.get("additional"))}
    return hashlib.sha256(json.dumps(key, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class HistoryArchive:
    def __init__(self, root, region, item_id):
        self.root = Path(root)
        self.path = self.root / "data" / "history-archive" / f"{region}-{item_id}.json"
        self.legacy = self.root / "data" / "market" / f"{region}-{item_id}.json"
        self.region, self.item_id = region, item_id

    def merge(self, snapshot):
        from market_locks import file_lock
        with file_lock(self.path):return self._merge(snapshot)

    def _merge(self, snapshot):
        stored = None
        recovering = False
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding='utf-8'))
                if stored['schema'] != 1 or not isinstance(stored['entries'], dict) or not isinstance(stored['snapshots'], int):
                    raise ValueError('Некорректный архив.')
                for entry in stored['entries'].values():
                    if not isinstance(entry['count'], int) or entry['count'] <= 0 or not normalize_sales([entry['row']])[0]:
                        raise ValueError('Некорректная запись архива.')
                intervals = stored['intervals']
                if not isinstance(intervals, list) or any(not isinstance(i, dict) or not parse_time(i.get('start')) or not parse_time(i.get('end')) for i in intervals):
                    raise ValueError('Некорректные интервалы архива.')
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                quarantine(self.path)
                stored = None
                recovering = True
        if stored is None:
            stored = {"schema": 1, "entries": {}, "intervals": [], "snapshots": 0}
            # Preserve an already downloaded initial snapshot during migration.
            if self.legacy.exists():
                try:
                    old = json.loads(self.legacy.read_text(encoding='utf-8')).get('snapshot', {})
                    if old.get('rows') and (recovering or not old.get('archive')):
                        self._absorb(stored, old)
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    stored = {"schema": 1, "entries": {}, "intervals": [], "snapshots": 0}
        self._absorb(stored, snapshot)
        # Bound one item's archive to 50,000 distinct observation keys / 365 days.
        cutoff = datetime.now(UTC) - timedelta(days=365)
        previous_keys = len(stored["entries"])
        previous_records = sum(v["count"] for v in stored["entries"].values())
        entries = [(k, v) for k, v in stored["entries"].items() if parse_time(v["row"]["time"]) >= cutoff]
        entries.sort(key=lambda kv: parse_time(kv[1]["row"]["time"]), reverse=True)
        stored["entries"] = dict(entries[:50000])
        remaining = 100000
        for key in list(stored["entries"]):
            if remaining <= 0:
                del stored["entries"][key]
                continue
            stored["entries"][key]["count"] = min(stored["entries"][key]["count"], remaining)
            remaining -= stored["entries"][key]["count"]
        if entries:
            oldest_kept = min(parse_time(v["row"]["time"]) for v in stored["entries"].values())
            intervals = []
            for i in stored["intervals"]:
                if parse_time(i["end"]) >= oldest_kept:
                    lower = max(parse_time(i["start"]), oldest_kept) if len(stored["entries"]) < previous_keys or previous_records > 100000 else parse_time(i["start"])
                    intervals.append({"start": lower.isoformat(), "end": i["end"]})
            stored["intervals"] = merge_intervals(intervals)
        else:
            stored["intervals"] = []
        stored.update(region=self.region, item_id=self.item_id, updated=stamp())
        atomic_json(self.path, stored)
        rows = []
        for entry in stored["entries"].values():
            rows.extend([entry["row"]] * entry["count"])
        rows.sort(key=lambda row: parse_time(row["time"]), reverse=True)
        result = dict(snapshot, rows=rows, coverage_intervals=stored["intervals"],
                      archive={"records": len(rows), "snapshots": stored["snapshots"], "keys": len(stored["entries"]),
                               "note": "Повторы объединены по времени, цене, количеству и варианту с сохранением максимального наблюдаемого количества одинаковых записей. Общего ID сделки API не даёт."})
        result["notes"] = list(snapshot.get("notes", []))
        result["notes"].append(f"Локальный архив: {len(rows)} записей. Пробелы между неперекрывающимися снимками не считаются полной историей.")
        return result

    @staticmethod
    def _absorb(stored, snapshot):
        valid = []
        for row in snapshot.get("rows", []):
            if not isinstance(row, dict):
                continue
            checked, _ = normalize_sales([row])
            if checked:
                valid.append(row)
        counts, originals = Counter(), {}
        for row in valid:
            key = canonical_sale(row)
            counts[key] += 1
            # Usernames are not needed for price analysis or variant comparison.
            safe_row = {"time": parse_time(row["time"]).isoformat(), "amount": row["amount"], "price": row["price"],
                        "additional": json.loads(variant(row.get("additional")))}
            originals[key] = safe_row
        for key, count in counts.items():
            previous = stored["entries"].get(key)
            if previous is None or previous["count"] < count:
                stored["entries"][key] = {"row": originals[key], "count": count}
        stored["intervals"] = merge_intervals(stored["intervals"] + snapshot.get('coverage_intervals', []) + snapshot_interval(dict(snapshot, rows=valid)))
        stored["snapshots"] += 1
