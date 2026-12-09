"""Read-only recommendations based on locally saved auction snapshots."""
from datetime import datetime, timedelta
import json
import math
from pathlib import Path

from market import UTC, parse_time, prepare_series
from pricing import sample, weighted_quantile
from scan_results import safe_lots
from trades import totals
from catalog_liquidity import catalog_liquidity

FRESH_FOR = timedelta(minutes=15)
HISTORY_FRESH_FOR = timedelta(hours=24)


def market_snapshot(path, allowed, now):
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if raw.get('refresh_error'):return None
        item, snapshot, settings = raw['item'], raw['snapshot'], raw['settings']
        if not allowed(item) or path.stem.split('-', 1)[1] != item['id']:
            return None
        checked = parse_time(item.get('scanned'))
        downloaded = parse_time(snapshot.get('downloaded'))
        if not checked or not downloaded or not now - FRESH_FOR < checked <= now:
            return None
        if not now - HISTORY_FRESH_FOR < downloaded <= now:
            return None
        if any(note.startswith('История не обновилась') for note in snapshot.get('notes', [])):
            return None
        lots = [lot for lot in safe_lots(raw['lots'])
                if (end := parse_time(lot['end'])) and end > now and lot['amount'].is_integer()]
        prepared = prepare_series(snapshot, lots, settings, now)
        sales, hours = sample(prepared['sales'], now)
        if not sales:
            return None
        recent = [r for r in sales if parse_time(r['time']) >= now-timedelta(hours=48)]
        activity_recent = sum(downloaded-timedelta(hours=48)<=parse_time(r['time'])<=downloaded for r in prepared['sales'])
        history_current = now-downloaded < FRESH_FOR
        history_complete = (catalog_liquidity(snapshot, [], checked.isoformat()) or {}).get('complete',False)
        scope_filtered = bool(settings.get('max_price',0) or settings.get('min_amount',1)>1 or settings.get('max_amount',1e9)<1e9)
        market = {'item': {k:item[k] for k in ('id','name','group','color','realm') if k in item},
                  'checked': checked.isoformat(), 'sales_checked': downloaded.isoformat(),
                  'records': len(sales), 'hours': hours, 'recent': len(recent),
                  'regular': len(recent) >= 10 and len({r['day'] for r in recent}) >= 2,
                  'median': weighted_quantile(sales, .5, now), 'variant': prepared['variant'],
                  'variant_known': all(r['signature'] == '{}' for r in prepared['variant_audit']['options'])
                                   and all(lot['variant'] == '{}' for lot in lots),
                  'lots': prepared['lots'],
                  'history_complete':history_complete,'scope_filtered':scope_filtered,
                  'activity_recent':activity_recent,'history_current':history_current,
                  'expires': min(checked + FRESH_FOR, downloaded + HISTORY_FRESH_FOR)}
        return market
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def opportunities(root, region, allowed, fee, minimum, budget, min_return, now=None):
    now = now or datetime.now(UTC)
    regular, rare = [], []
    for path in (Path(root)/'data'/'market').glob(region+'-*.json'):
        try:
            if path.stat().st_mtime < (now-FRESH_FOR).timestamp():
                continue
        except OSError:
            continue
        market = market_snapshot(path, allowed, now)
        if not market or not market['lots']:
            continue
        lot, *other = market['lots']
        target = math.floor(min(market['median'], other[0]['unit_price']) if other else market['median'])
        profit = round(target * lot['amount'] * (1-fee/100) - lot['total_price'], 2)
        roi = profit / lot['total_price'] * 100
        if profit <= 0 or profit < minimum or roi < min_return or budget and lot['total_price'] > budget:
            continue
        row = {k:market[k] for k in ('item','checked','sales_checked','records','hours','recent','regular','variant')}
        row.update(lot=lot, target=target, profit=profit, roi=round(roi, 2),
                   expires_at=min(market['expires'],parse_time(lot['end'])).isoformat())
        (regular if market['regular'] else rare).append(row)
    for bucket in (regular, rare):
        bucket.sort(key=lambda x:(-x['profit'], -x['recent'], x['item']['id']))
    return {'region':region, 'regular':regular[:8], 'rare':rare[:8]}


def position_advice(row, market):
    advice = {'id':row['id'], 'item':row['item'], 'region':row['region'],
              'quantity':row['quantity'], 'action':'Проверить рынок'}
    if not market:
        return dict(advice, reason='Нужен свежий скан лотов и достаточная история сопоставимых продаж.')
    if not market['variant_known']:
        return dict(advice, reason='В рыночных данных есть характеристики варианта. Сверьте их с купленным предметом в разборе.')
    if not market['lots']:
        return dict(advice, reason='В полученной выборке нет текущих сопоставимых предложений для сравнения.')
    best = market['lots'][0]
    target = math.floor(min(market['median'], best['unit_price']))
    profit = totals(dict(row, planned_price=str(target)))['profit']
    plan = float(row['planned_price'])
    reasons = {
        'competition': f"Самый дешёвый сопоставимый выкуп в выборке — {best['unit_price']:,.0f} ₽/шт.".replace(',', ' '),
        'sales': f"Сопоставимых продаж за последние 48 ч в сохранённой выборке: {market['recent']}.",
    }
    if target <= 0 or profit <= 0:
        reason = 'При рыночном ориентире прибыль после комиссии отсутствует. Проверьте цену перед изменением плана.'
    elif not plan:
        reason = 'Цена продажи в журнале ещё не указана. Сравните её с рыночным ориентиром.'
    elif plan > target * 1.03:
        advice['action'] = 'Рассмотреть снижение'
        reason = 'План выше рыночного ориентира, а при снижении до него остаётся расчётная прибыль.'
    else:
        advice['action'] = 'Держать цену'
        reason = 'План находится в пределах рыночного ориентира с допуском 3%.'
    return dict(advice, reason=reason, target=target, profit=profit, plan=plan,
                checked=market['checked'], sales_checked=market['sales_checked'], recent=market['recent'],
                expires_at=min(market['expires'],parse_time(best['end'])).isoformat(), evidence=reasons,
                competitor=best['unit_price'])


def positions(root, opened, allowed, now=None):
    now = now or datetime.now(UTC)
    markets = {}
    result = []
    for row in opened:
        region, item_id = row['region'], row['item']['id']
        if region not in ('RU','EU','NA','SEA') or not item_id.isalnum() or not allowed(row['item']):
            continue
        key = region, item_id
        if key not in markets:
            path = Path(root)/'data'/'market'/f'{region}-{item_id}.json'
            markets[key] = market_snapshot(path, allowed, now)
        result.append(position_advice(row, markets[key]))
    return result
