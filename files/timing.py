"""Observed time-of-day discounts, with paired within-day price comparisons."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import statistics
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from market import parse_time


def clock(settings):
    name = str(settings.get('timezone', ''))
    offset = int(settings.get('utc_offset_minutes', 0))
    fixed = timezone(timedelta(minutes=offset))
    label = 'UTC' + ('+' if offset >= 0 else '-') + f'{abs(offset)//60:02d}:{abs(offset)%60:02d}'
    if name:
        try:
            return ZoneInfo(name), name, False
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return fixed, label, bool(name)


def purchase_timing(period, settings, direction='buy'):
    tz, label, fixed = clock(settings)
    rows = []
    for sale in period.get('sales', []):
        timestamp = parse_time(sale.get('time'))
        if timestamp:
            local = timestamp.astimezone(tz)
            rows.append((local.date().isoformat(), local.hour, sale['price']))
    selling = direction == 'sell'
    base = {'direction': direction, 'timezone': label, 'fixed_offset_fallback': fixed, 'history_days': period.get('days'),
            'records': len(rows), 'days_observed': len({x[0] for x in rows}),
            'basis': 'По времени записей продаж: цены окна сравниваются с остальными часами того же дня; каждый день имеет одинаковый вес. Время появления дешёвого лота история продаж не показывает.'}
    if len(rows) < 60 or base['days_observed'] < 7:
        return dict(base, status='insufficient', reason='Для сравнения часов нужны хотя бы 60 сопоставимых сделок за 7 разных дней.')
    # Test fixed, non-overlapping three-hour slots. Use wider six-hour slots only
    # when no narrower slot has enough paired observations.
    by_day = defaultdict(list)
    for day, hour, price in rows:
        by_day[day].append((hour, price))
    all_slots = []
    for width in (3, 6):
        slots = []
        for start in range(0, 24, width):
            ratios, inside_prices = [], []
            for day, observations in sorted(by_day.items()):
                inside = [price for hour, price in observations if start <= hour < start+width]
                outside = [price for hour, price in observations if not start <= hour < start+width]
                if len(inside) >= 2 and len(outside) >= 3:
                    ratios.append((day, statistics.median(inside)/statistics.median(outside)))
                    inside_prices.extend(inside)
            enough = len(ratios) >= 7 and len(inside_prices) >= 14
            median_ratio = statistics.median(x[1] for x in ratios) if ratios else None
            split = len(ratios)//2
            early = statistics.median(x[1] for x in ratios[:split]) if split else None
            recent = statistics.median(x[1] for x in ratios[split:]) if split else None
            lower_days = sum(ratio < .99 for _, ratio in ratios)
            higher_days = sum(ratio > 1.01 for _, ratio in ratios)
            repeat = (higher_days if selling else lower_days) / len(ratios) if ratios else 0
            candidate = bool(enough and repeat >= .7 and
                             (median_ratio >= 1.03 and early >= 1.03 and recent >= 1.03 if selling else
                              median_ratio <= .97 and early <= .97 and recent <= .97))
            slots.append({'start_hour': start, 'end_hour': start+width, 'width_hours': width,
                          'records': len(inside_prices), 'paired_days': len(ratios),
                          'discount_pct': (1-median_ratio)*100 if median_ratio else None,
                          'premium_pct': (median_ratio-1)*100 if median_ratio else None,
                          'lower_days': lower_days, 'higher_days': higher_days, 'repeat_pct': repeat*100,
                          'early_discount_pct': (1-early)*100 if early is not None else None,
                          'recent_discount_pct': (1-recent)*100 if recent is not None else None,
                          'enough': enough, 'candidate': candidate})
        all_slots = slots
        candidates = [x for x in slots if x['candidate']]
        if candidates:
            best = max(candidates, key=lambda x:(x['premium_pct'] if selling else x['discount_pct'],x['paired_days'],x['records']))
            return dict(base, status='observed', best=best, slots=slots,
                        reason='Окно повторяется в обеих половинах истории; ориентир для проверки рынка, без гарантии повторения.')
        if any(x['enough'] for x in slots):
            break
    enough = any(x['enough'] for x in all_slots)
    return dict(base, status='no_pattern' if enough else 'insufficient', slots=all_slots,
                reason=('Устойчивого дорогого окна по часам не найдено.' if selling else 'Устойчивого дешёвого окна по часам не найдено.') if enough else
                       'Сделки есть, но для сравнения одних и тех же часов между днями данных пока мало.')


def sale_timing(period, settings):
    return purchase_timing(period, settings, 'sell')
