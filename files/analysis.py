from __future__ import annotations

import json
import math
import os
import statistics
import subprocess
import sys
import time
import uuid
import hashlib
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from market import Cancelled, LabError, atomic_json, prepare_series, summary, stamp

from forecasting import projection

METHOD_NAMES = {"median": "Медиана последних 7 дней", "stats": "StatsForecast · AutoETS"}


def measure_method(root, series, method, stop, progress):
    if stop.is_set():
        raise Cancelled('Расчёт остановлен.')
    worker = Path(__file__).with_name('forecast_worker.py')
    digest = hashlib.sha256(worker.read_bytes()+json.dumps([method,[(x['date'],x['price']) for x in series]],sort_keys=True).encode()).hexdigest()
    cached = Path(root)/'cache'/'forecasts'/f'{digest}.json'
    if cached.exists():
        try:
            result = json.loads(cached.read_text(encoding='utf-8'))
            if result.get('method')==method and 'error' not in result and result.get('forecast'):
                progress(f'Готовый расчёт: {METHOD_NAMES[method]} · история не изменилась')
                result['cache_hit'] = True
                return result
        except (OSError,ValueError):
            pass
    import psutil

    job_id = uuid.uuid4().hex
    work = Path(root) / "temp" / "forecast"
    work.mkdir(parents=True, exist_ok=True)
    source, output, logfile = [work / f"{job_id}{suffix}" for suffix in (".input.json", ".output.json", ".log")]
    atomic_json(source, {"root": str(root), "series": series})
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
    start = time.perf_counter()
    progress(f"Расчёт: {METHOD_NAMES[method]}")
    reason, peak, cpu, returncode = None, 0, 0.0, None
    with logfile.open("w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("forecast_worker.py")), str(source), method, str(output)],
                                   env=env, stdout=log, stderr=subprocess.STDOUT)
        watched = psutil.Process(process.pid)
        try:
            while process.poll() is None:
                try:
                    info = watched.memory_info()
                    peak = max(peak, info.rss, getattr(info, "peak_wset", 0))
                    ct = watched.cpu_times()
                    cpu = max(cpu, ct.user + ct.system)
                except psutil.Error:
                    pass
                if stop.is_set():
                    reason = "Остановлено пользователем."
                elif time.perf_counter() - start > 240:
                    reason = "Превышен лимит 240 секунд на метод."
                elif peak > 3 * 1024 ** 3:
                    reason = "Превышен лимит 3 ГБ памяти на процесс расчёта."
                if reason:
                    process.terminate()
                    break
                time.sleep(0.1)
            try:
                returncode = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    wall = time.perf_counter() - start
    if stop.is_set():
        raise Cancelled("Расчёт остановлен.")
    if reason or not output.exists():
        result = {"method": method, "error": reason or f"Процесс завершился без результата (код {returncode})."}
    else:
        result = json.loads(output.read_text(encoding="utf-8"))
    result["name"] = METHOD_NAMES[method]
    result["resources"] = {"wall_seconds": round(wall, 3), "peak_ram_mb": round(peak / 1024 ** 2, 1),
                           "cpu_seconds_observed": round(cpu, 3),
                           "mean_pc_cpu_pct_observed": round(cpu / max(wall, .001) / (os.cpu_count() or 1) * 100, 1)}
    for file in (source, output, logfile):
        file.unlink(missing_ok=True)
    if 'error' not in result:
        try:atomic_json(cached,result)
        except OSError:pass  # An optional cache must not discard a completed calculation.
    return result


def history_window(prepared, snapshot, now=None):
    """Prefer an actually covered calendar window. Quiet days are not missing prices."""
    from market import parse_time
    from storage import covered_day
    now = now or datetime.now(timezone.utc)
    today = now.date()
    intervals = snapshot.get('coverage_intervals')
    all_rows = snapshot.get('rows', [])
    dates = [parse_time(x.get('time')) for x in all_rows if isinstance(x, dict)]
    dates = [x.date() for x in dates if x is not None]
    earliest = min(dates) if dates else today
    if not snapshot.get('all_history_complete'):
        earliest += timedelta(days=1)
    downloaded = parse_time(snapshot.get('downloaded'))
    def covered(day):
        if intervals is not None:
            return covered_day(day.isoformat(), intervals)
        if snapshot.get('coverage_unreliable'):
            return False
        return bool(downloaded and downloaded.date() >= day + timedelta(days=1) and day >= earliest)
    def records(start):
        return [x for x in prepared['sales'] if start.isoformat() <= x['day'] < today.isoformat()
                and covered(datetime.fromisoformat(x['day']).date())]
    attempts = []
    for days in (90, 30, 14):
        start = today - timedelta(days=days)
        covered_days = sum(covered(start + timedelta(days=i)) for i in range(days))
        sales = records(start)
        observed_days = len({x['day'] for x in sales})
        enough = len(sales) >= 10 and observed_days >= 3
        complete = covered_days == days
        attempts.append({'days': days, 'covered_days': covered_days, 'records': len(sales),
                         'observed_days': observed_days, 'complete': complete, 'enough': enough})
        if complete and enough:
            return {'days': days, 'complete': True, 'start': start.isoformat(),
                    'end': (today-timedelta(days=1)).isoformat(), 'sales': sales, 'attempts': attempts,
                    'covered_days': covered_days, 'observed_days': observed_days}
    # Retain a clearly labelled observed estimate if even 14 days are unavailable.
    start = today - timedelta(days=90)
    sales = records(start)
    actual_days = len({x['day'] for x in sales})
    if len(sales) >= 5 and actual_days >= 2:
        first = min(x['day'] for x in sales)
        span = (today - datetime.fromisoformat(first).date()).days
        return {'days': span, 'complete': False, 'start': first,
                'end': (today-timedelta(days=1)).isoformat(), 'sales': sales, 'attempts': attempts,
                'covered_days': sum(covered(today-timedelta(days=i)) for i in range(1, span+1)),
                'observed_days': actual_days}
    # Completed UTC days are needed by the models, not by a descriptive price sample.
    recent = [x for x in prepared['sales'] if (t:=parse_time(x.get('time'))) and now-timedelta(hours=48)<=t<=now]
    if len(recent)>=10:
        first,last = min(parse_time(x['time']) for x in recent),max(parse_time(x['time']) for x in recent)
        return {'days':None,'complete':False,'recent_sample':True,'window_hours':48,
                'observed_hours':(last-first).total_seconds()/3600,'start':first.date().isoformat(),
                'end':last.date().isoformat(),'first_sale':first.isoformat(),'last_sale':last.isoformat(),
                'sales':recent,'attempts':attempts,'covered_days':0,
                'observed_days':len({x['day'] for x in recent})}
    return {'days': None, 'complete': False, 'sales': [], 'attempts': attempts,
            'reason': 'Недостаточно сопоставимых продаж: нужны хотя бы 10 свежих записей за последние 48 часов либо пять записей за два полных дня.'}


def historical_trade_plan(period, settings, cheapest=None, observed_sales=None, lots=None, now=None):
    from pricing import build_pricing
    from liquidity import observed_turnover
    prices = build_pricing(observed_sales if observed_sales is not None else period.get('sales',[]),
                           lots if lots is not None else ([cheapest] if cheapest else []),settings,now)
    if prices['status']!='estimate':
        return dict(prices, reason=prices.get('reason','Рассчитанный предел покупки меньше одного игрового рубля.'))
    current=cheapest.get('unit_price') if cheapest else None
    return dict(prices,source='observed_sales',history_days=period.get('days'),complete=period.get('complete',False),
                recent_sample=bool(period.get('recent_sample') or not period.get('sales')),
                period_start=period.get('start'),period_end=period.get('end'),
                covered_days=period.get('covered_days',0),coverage_records=len(period.get('sales',[])),
                lower_quartile=prices['q25'],holding_days=None,turnover=observed_turnover(period),
                current_within_entry=current<=prices['entry'] if current else None,
                holding_basis='Ценовые сценарии не определяют срок продажи своего лота.')


def chart_observations(prepared, limit=3000):
    """Only observed trades, with a bounded, time-distributed visual sample."""
    sales = sorted(prepared.get('sales', []), key=lambda x:x['time'])
    indices = set(range(len(sales)))
    if len(sales) > limit:
        n = len(sales)
        indices = {0, n-1, min(range(n), key=lambda i:sales[i]['price']),
                   max(range(n), key=lambda i:sales[i]['price'])}
        for j in range(max(1, limit-4)):
            indices.add(round(j*(n-1)/max(1, limit-5)))
    rows = [{k:sales[i][k] for k in ('time','price','amount')} for i in sorted(indices)]
    return rows, {'total':len(sales), 'shown':len(rows), 'sampled':len(rows)<len(sales),
                  'median':statistics.median(s['price'] for s in sales) if sales else None}


def recent_activity(prepared, snapshot, now=None):
    from market import parse_time
    now = now or datetime.now(timezone.utc)
    rows = [x for x in prepared['sales'] if now-timedelta(hours=48)<=parse_time(x['time'])<=now]
    result = {'hours':48,'records':len(rows),'units':sum(x['amount'] for x in rows),
              'received':snapshot.get('received_count',len(snapshot['rows'])),
              'archive_records':len(snapshot['rows']),'matching_records':len(prepared['sales']),
              'selection':prepared.get('variant_audit',{}).get('selection'),'partial':True}
    buckets = {}
    for x in rows:
        hour=parse_time(x['time']).replace(minute=0,second=0,microsecond=0).isoformat()
        buckets.setdefault(hour,[]).append(x['price'])
    if rows:
        first,last=min(x['time'] for x in rows),max(x['time'] for x in rows)
        result.update(first=first,last=last,observed_hours=(parse_time(last)-parse_time(first)).total_seconds()/3600,
                      median=statistics.median(x['price'] for x in rows),
                      min=min(x['price'] for x in rows),max=max(x['price'] for x in rows))
    return result,[{'time':hour,'price':statistics.median(values),'sales':len(values)} for hour,values in sorted(buckets.items())]


def analyze(root, item, snapshot, lots, settings, stop, progress, publish=None, publish_sales=None):
    prepared = prepare_series(snapshot, lots, dict(settings, days=90))
    period = history_window(prepared, snapshot)
    # Models use the same chosen history window; preserve exact variant selection.
    if period.get('days') in (14, 30, 90):
        prepared = prepare_series(snapshot, lots, dict(settings, days=period['days'], variant=prepared['variant']))
    stats = summary(prepared, snapshot, settings)
    report = {"item": item, "settings": settings, "downloaded": snapshot["downloaded"], "analyzed": stamp(),
              "history_notes": snapshot.get("notes", []), "daily": prepared["daily"],
              "series_days": len(prepared["series"]), "variant": prepared["variant"],
              "removed": prepared["removed"], "invalid": prepared["invalid"],
              "lots": prepared["lots"], "summary": stats, "methods": [], "decisions": []}
    report["history_meta"] = {
        "received_count": snapshot.get("received_count", len(snapshot["rows"])),
        "total_api": snapshot.get("total_api"), "oldest_sale": snapshot.get("oldest_sale"),
        "newest_sale": snapshot.get("newest_sale"), "archive_records": len(snapshot["rows"]),
        "observed_days": len(prepared.get("observed_daily", prepared["daily"])),
        "complete_days": len(prepared["daily"]), "matching_sales": len(prepared["sales"]),
        "source_base": snapshot.get("source_base"), "stop_reason": snapshot.get("stop_reason", "legacy"),
        "diagnostics": snapshot.get("diagnostics", []), "attempts": snapshot.get("attempts", []),
        "archive": snapshot.get("archive"), "requested_days": settings.get("days", 90),
        "auth": snapshot.get("auth", "secret"), "oauth_probe": snapshot.get("oauth_probe"),
        "variant_audit": prepared.get("variant_audit", {}),
    }
    report['chart_sales'], report['chart_meta'] = chart_observations(prepared)
    if publish_sales:
        report['sales_token'] = publish_sales(report, prepared.get('sales', []))
    report['recent_activity'],report['intraday'] = recent_activity(prepared,snapshot)
    report['history_period'] = {k: v for k, v in period.items() if k != 'sales'}
    report['trade_plan'] = historical_trade_plan(period, settings, stats['cheapest'], prepared['sales'], prepared['lots'])
    report['sale_scenarios'] = report['trade_plan'].get('scenarios',[])
    from timing import purchase_timing, sale_timing
    report['purchase_timing'] = purchase_timing(period, settings)
    report['sale_timing'] = sale_timing(period, settings)
    if len(prepared["series"]) < 14:
        report["conclusion"] = "Загруженной полной истории пока недостаточно для сравнения моделей. Это ограничение полученной выборки, а не утверждение, что предмет раньше не продавался. Нажмите «Углубить историю» для проверки большей глубины."
        return finish_report(report)
    report['conclusion'] = 'Цены по загруженным продажам доступны. Модели рассчитываются отдельно; текущие ориентиры предварительные.'
    if publish:
        publish(finish_report(copy.deepcopy(report)))
    for method in ("median", "stats"):
        report["methods"].append(measure_method(root, prepared["series"], method, stop, progress))
        if publish:
            publish(finish_report(copy.deepcopy(report)))
    successful = [m for m in report["methods"] if "error" not in m]
    if not successful:
        report["conclusion"] = "Все методы завершились ошибкой. Прогноз не сформирован."
        return finish_report(report)
    all_methods = len(successful) == 2
    buy = stats["cheapest"]
    fee = float(settings["fee"]) / 100
    desired = float(settings.get("min_return", 10)) / 100
    eligible = []
    for horizon in (1, 7, 14, 30, 60, 90):
        projected = projection(successful, horizon)
        if not projected:
            continue
        target = projected['price']
        spread = (projected['model_max']-projected['model_min']) / target * 100
        enough = projected['checked'] and projected['low'] is not None
        worst_error = projected['error_pct']
        max_entry = math.floor((projected['low'] or 0) * (1-fee) / (1+desired))
        profit = target * (1 - fee) - buy["unit_price"] if buy else None
        roi = profit / buy["unit_price"] * 100 if buy and profit is not None else None
        unknown_variant = prepared["variant"] == "{}" and item.get("group") in ("weapon", "armor", "attachment")
        candidate = bool(all_methods and enough and spread <= 20 and stats["recent_sales"] >= 10 and buy
                         and buy["unit_price"] <= max_entry and not unknown_variant)
        if candidate:
            eligible.append(horizon)
        report["decisions"].append({"days": horizon, "date": (datetime.fromisoformat(prepared["series"][-1]["date"]) + timedelta(days=horizon + 1)).date().isoformat(),
                                    "target": target, "model_min": projected["model_min"], "model_max": projected["model_max"],
                                    "model_spread_pct": spread, "net_profit_unit": profit, "net_roi_pct": roi,
                                    "max_entry_heuristic": max_entry if enough and all_methods and max_entry>=1 else None,
                                    "validated": enough and all_methods, "candidate": candidate,
                                    "worst_wape": worst_error if enough else None})
    if eligible:
        report["conclusion"] = f"Кандидат для дополнительной проверки на сроках: {', '.join(map(str, eligible))} дн. Это условный сигнал по выбранным порогам, без гарантии продажи и роста."
    else:
        report["conclusion"] = "Сильного сигнала на покупку нет: история, проверка точности, сопоставимость вариантов или запас доходности не прошли выбранные условия."
    report["explanations"] = [
        "Цель — прогноз с весами по ошибкам методов на прошлых датах. Без сравнимой проверки веса равные.",
        "Порог покупки — от нижнего ориентира с учётом комиссии и желаемой доходности. Разброс основан на прошлых ошибках и расхождении методов; вероятность попадания не откалибрована.",
        "До 12 прошлых дат на срок, обучение от 14 дней. При проверке веса выбираются только по более ранним датам. Окна могут перекрываться; оценка предварительная.",
        "Рост прогнозной цены не подтверждает, что весь ваш объём можно продать по этой цене. Из истории не выводятся будущие патчи, намерения продавцов и точная причина спроса.",
        "Прогноз строится по полным дням UTC на календарные даты через 1/7/14/30/60/90 дней от сегодняшней даты. «От суток» означает завтрашний дневной уровень, а не точное значение через 24 часа от запуска.",
    ]
    return finish_report(report)


def finish_report(report):
    """Use one projection for price cards, entry thresholds and the short explanation."""
    plan = report.get('trade_plan', {})
    fee = float(report.get('settings', {}).get('fee', 5))/100
    desired = float(report.get('settings', {}).get('min_return', 10))
    today = datetime.fromisoformat(report['analyzed']).date()
    future = []
    for horizon in (7, 14, 30, 60, 90):
        projected = projection(report.get('methods', []), horizon)
        row = dict(projected or {}, days=horizon, date=(today+timedelta(days=horizon)).isoformat())
        if not projected:
            row.update(price=None if plan.get('recent_sample') else plan.get('target'), basis='unavailable' if plan.get('recent_sample') else 'historical_level' if plan.get('target') else 'unavailable',
                       checked=False, validation_windows=0, low=None, high=None, methods=[])
        row['entry'] = math.floor(row['low']*(1-fee)/(1+desired/100)) if row.get('checked') and row.get('low') else None
        if row['entry'] is not None and row['entry'] < 1:
            row['entry'] = None
        row['label'] = ('Проверен на прошлых датах · '+str(row['validation_windows'])+' проверок' if row.get('checked') else
                        'Предварительно: срок не проверен на истории' if projected else
                        'Ориентир по продажам; прогноза роста нет' if row.get('price') else 'Недостаточно данных')
        future.append(row)
    selected = next((x for x in future if x.get('checked') and x.get('entry') and
                     (x['model_max']-x['model_min'])/x['price']<=.2 and
                     report.get('summary',{}).get('recent_sales',0)>=10 and
                     not (report.get('variant')=='{}' and report.get('item',{}).get('group') in ('weapon','armor','attachment'))), None)
    if selected:
        cheapest = report.get('summary',{}).get('cheapest') or {}
        report['forecast_plan'] = dict(plan, recent_sample=False, status='estimate', source='validated_forecast', target=selected['price'],
              entry=selected['entry'], holding_days=selected['days'], date=selected['date'],
              low=selected['low'], high=selected['high'], error_pct=selected['error_pct'],
              validation_windows=selected['validation_windows'],
              net_profit_at_entry=selected['price']*(1-fee)-selected['entry'],
              current_within_entry=cheapest['unit_price']<=selected['entry'] if cheapest.get('unit_price') else None,
              basis='Прогноз с весами по прошлым ошибкам. Покупка — от нижнего ориентира за вычетом комиссии и желаемой доходности.',
              holding_basis='Срок прогноза цены, без гарантии продажи к этой дате.')
    else:
        report.pop('forecast_plan', None)
    active = report.get('forecast_plan') or plan
    target = active.get('target')
    lots = sorted(report.get('lots', []), key=lambda x:x['unit_price'])[:3]
    assessment = {'count':len(lots), 'prices':[x['unit_price'] for x in lots], 'basis':active.get('source','observed_sales')}
    if len(lots) < 3:
        assessment.update(status='unavailable', reason='Нужно три сопоставимых неистёкших лота. Сейчас в снимке их меньше.')
    elif not target or not active.get('entry'):
        assessment.update(status='unavailable', reason='Медиана трёх лотов есть, но продаж недостаточно для цели и оценки выгодности.',
                          current_price=statistics.median(x['unit_price'] for x in lots))
    else:
        current = statistics.median(x['unit_price'] for x in lots)
        profit = target*(1-fee)-current
        roi = profit/current*100
        status = 'favorable' if current <= active['entry'] and roi >= desired else 'borderline' if profit > 0 else 'expensive'
        assessment.update(status=status, current_price=current, target=target, entry=active['entry'],
                          net_profit=profit, net_roi_pct=roi,
                          reason={'favorable':'Цена проходит расчётный порог покупки и заданный запас доходности.',
                                  'borderline':'При цели остаётся прибыль, но цена выше порога или запас ниже желаемого.',
                                  'expensive':'Продажа по ориентиру не покрывает покупку и комиссию.'}[status])
    report['current_assessment'] = assessment
    for row in future:
        row['history_days'] = report.get('series_days',0)
        if row.get('price') and assessment.get('current_price'):
            row['net_profit'] = row['price']*(1-fee)-assessment['current_price']
            row['net_roi_pct'] = row['net_profit']/assessment['current_price']*100
    report['future_prices'] = [x for x in future if x['days'] != 30]
    report['forecast_summary'] = forecast_summary(report['future_prices'])
    from explain_facts import build_briefing
    report['briefing'] = build_briefing(report)
    return report


def forecast_summary(rows):
    numeric=[r for r in rows if isinstance(r.get('price'),(int,float)) and math.isfinite(r['price']) and r['price']>0]
    modeled=[r for r in numeric if r.get('basis') in ('models','baseline')]
    checked=[r for r in modeled if r.get('checked')]
    unverified=[r['days'] for r in rows if not r.get('checked')]
    if not modeled:
        return {'kind':'unavailable','checked_days':[],'unverified_days':unverified,
                'reason':'Доступен ориентир текущих продаж. Прогноз изменения цены по срокам не подтверждён.'}
    shown=checked or modeled
    flat=(len(modeled)>=2 and len({round(r['price']) for r in modeled})==1 or
          len(checked)>=2 and len({round(r['price']) for r in checked})==1)
    if not checked and not flat:
        return {'kind':'unverified','checked_days':[],'unverified_days':unverified,
                'reason':'Модели дали разные оценки по срокам, но сопоставимой проверки на прошлых датах недостаточно.'}
    return {'kind':'flat' if flat else 'varying','price':shown[0]['price'] if flat else None,
            'checked':bool(checked),'checked_days':[r['days'] for r in checked],
            'unverified_days':unverified,
            'reason':'Модели дают одинаковый уровень по показанным срокам; изменение цены по срокам не подтверждено.' if flat else
                     'Показаны сроки с сопоставимой проверкой на прошлых датах. Остальные сроки не подтверждены.'}
