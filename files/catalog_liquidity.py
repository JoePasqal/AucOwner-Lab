"""Comparable, bounded catalog activity estimates; never a promised sale time."""
from datetime import datetime, timedelta
from market import UTC, normalize_sales, number, parse_time


def catalog_liquidity(snapshot, lots, lots_time, total_api=None, settings=None):
    """Count transactions, not units. All items use the same trailing 48h."""
    end = parse_time(snapshot.get('downloaded'))
    if not end:
        return None
    start = end - timedelta(hours=48)
    rows, invalid = normalize_sales(snapshot.get('rows', []), now=end)
    recent = [r for r in rows if parse_time(r['time']) > start]
    # For an archive, oldest_sale belongs to the latest fetched prefix, whereas
    # min(rows) could be an isolated observation from months ago.
    oldest = parse_time(snapshot.get('oldest_sale'))
    if 'archive' not in snapshot and rows:
        oldest = min(parse_time(r['time']) for r in rows)
    reliable = not snapshot.get('coverage_unreliable') and not invalid
    complete = reliable and (bool(snapshot.get('all_history_complete')) or
                             bool(oldest and oldest <= start))
    if reliable and not complete:
        newest = parse_time(snapshot.get('newest_sale'))
        for interval in snapshot.get('coverage_intervals', []):
            a, b = parse_time(interval.get('start')), parse_time(interval.get('end'))
            if newest and a and b and a <= start and b >= newest:
                complete = True
                break
    # Old snapshots may contain only the user's price/amount-filtered buyouts.
    settings = settings or {}
    filtered = (settings.get('max_price', 0) or settings.get('min_amount', 1) > 1 or
                settings.get('max_amount', 1000000000) < 1000000000)
    live = [r for r in lots if (number(r.get('unit_price')) or 0) > 0
            and (number(r.get('amount')) or 0) > 0
            and (not r.get('end') or (parse_time(r.get('end')) or start) > end)]
    count = None if filtered else len(live)
    total = number(total_api)
    return {'as_of': end.isoformat(), 'lots_as_of': lots_time,
            'records': len(recent), 'sales_per_day': len(recent) / 2,
            'window_hours': 48, 'complete': complete,
            'buyouts': count, 'competition_complete': count is not None and total == count,
            'scope': 'all_variants'}


def liquidity_view(value, now=None):
    """Freshness is checked at view time, even when no new scan runs."""
    now = now or datetime.now(UTC)
    value = dict(value) if isinstance(value, dict) else {}
    end = parse_time(value.get('as_of'))
    fresh = bool(end and -60 <= (now-end).total_seconds() <= 86400)
    valid = fresh and (value.get('complete') or value.get('records', 0) >= 5)
    rate = number(value.get('sales_per_day'))
    value['sortable'] = bool(valid and rate is not None and rate >= 0)
    value['status'] = 'ready' if value['sortable'] else 'stale' if end and not fresh else 'insufficient'
    # A partial sample is a lower bound; low observed activity cannot prove low liquidity.
    value['level'] = ('high' if rate >= 10 else 'medium' if rate >= 2 else 'low') if value['sortable'] and value.get('complete') else 'sample'
    lots_end = parse_time(value.get('lots_as_of'))
    value['competition_fresh'] = bool(lots_end and -60 <= (now-lots_end).total_seconds() <= 1800)
    if not value['competition_fresh']:
        value['buyouts'] = None
    return value
