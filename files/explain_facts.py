"""Compact, auditable facts shared by the UI and optional AI explanation."""
from datetime import datetime, timedelta, timezone
import statistics
from forecasting import positive
from market import number, parse_time


def money(value):
    return f'{value:,.0f}'.replace(',', ' ')+' ₽' if positive(value) else 'не определена'


def time_fact(t):
    if t.get('status') != 'observed':
        return t.get('reason', 'Устойчивое окно по часам не найдено.')
    b = t['best']; selling = t.get('direction') == 'sell'
    effect = b.get('premium_pct' if selling else 'discount_pct',0)
    return (f"{b['start_hour']:02d}:00–{b['end_hour']:02d}:00 {t['timezone']}: "
            f"на {effect:.0f}% {'дороже' if selling else 'дешевле'}, "
            f"повторялось в {b.get('higher_days' if selling else 'lower_days',0)} из {b['paired_days']} сравнимых дней")


def build_briefing(report, now=None):
    plan = report.get('forecast_plan') or report.get('trade_plan', {})
    assessment = report.get('current_assessment', {})
    now = now or datetime.now(timezone.utc)
    downloaded = parse_time(report.get('lots_downloaded') or report.get('downloaded'))
    stale = not downloaded or (now-downloaded).total_seconds() > 1800 or (downloaded-now).total_seconds()>60
    has_plan = positive(plan.get('entry')) and positive(plan.get('target'))
    verdict = ('insufficient' if not has_plan else 'refresh' if stale else
               'insufficient_lots' if assessment.get('status')=='unavailable' else
               'consider' if assessment.get('status')=='favorable' else 'wait')
    labels = {'insufficient':'Мало данных для ценового плана', 'refresh':'Обновить снимок лотов',
              'insufficient_lots':'Мало сопоставимых лотов для оценки входа',
              'consider':'Можно рассмотреть покупку в пределах порога', 'wait':'Ждать снижения цены'}
    today = (parse_time(report.get('analyzed')) or now).date()
    daily = [x for x in report.get('daily', []) if positive(x.get('price')) and isinstance(x.get('date'),str)]
    latest = [x['price'] for x in daily if (today-timedelta(days=7)).isoformat()<=x['date']<today.isoformat()]
    previous = [x['price'] for x in daily if (today-timedelta(days=14)).isoformat()<=x['date']<(today-timedelta(days=7)).isoformat()]
    change = (statistics.median(latest)/statistics.median(previous)-1)*100 if len(latest)>=3 and len(previous)>=3 else None
    trend = (f'Медиана дневных цен за последнюю неделю {"выше" if change>=0 else "ниже"} предыдущей на {abs(change):.0f}%.'
             if change is not None else 'Для сравнения двух недель недостаточно полных дней с продажами.')
    sales = report.get('summary',{}).get('recent_sales',0)
    risk = ('Различия заточки или состояния не подтверждены данными API.' if report.get('variant')=='{}' and report.get('item',{}).get('group') in ('weapon','armor','attachment') else
            'Для этого срока нет проверки на прошлых датах; цель — ориентир по наблюдаемым продажам.' if not report.get('forecast_plan') else
            f"Проверка предварительная: {plan.get('validation_windows',0)} прошлых дат; прогноз не определяет скорость продажи.")
    why = trend+f' За последние 7 дней в выборке {sales} сделок.'
    if plan.get('recent_sample'):
        why = f"В свежем срезе {plan.get('records',0)} сделок / {plan.get('units',0):g} шт.; цены рассчитаны по полученной части последних 48 часов."
        risk = 'Короткая частичная выборка: есть ориентир текущих цен, но прогноз на дни не проверен.'
        if report.get('variant')=='{}' and report.get('item',{}).get('group') in ('weapon','armor','attachment'):
            risk += ' Различия заточки или состояния не подтверждены данными API.'
    observed=report.get('trade_plan',{})
    if observed.get('half_life_hours'):
        if plan.get('source')!='validated_forecast':
            why=f"Ориентир по {observed['records']} сделкам / {observed['units']:g} шт. за полученную часть последних {observed['window_hours']} часов; свежие сделки имеют больший вес."
        change=observed.get('change_24h_pct')
        if change is not None:
            why+=f" Медиана последних суток {'выше' if change>=0 else 'ниже'} предыдущих на {abs(change):.0f}%."
        competition=observed.get('competition',{})
        if competition.get('pressure'):
            risk+=' В снимке много сопоставимых предложений дешевле обычной цели.'
        validation=observed.get('validation',{})
        if validation.get('checked') and validation['weighted_wape']>validation['legacy_wape']:
            risk+=' В доступных проверках новая формула уступила прежней; преимущество по точности не подтверждено.'
        if any(n.startswith('История не обновилась') for n in report.get('history_notes',[])):
            risk='История не обновилась; расчёт по сохранённым продажам. '+risk
    return {'verdict':verdict,'label':labels[verdict], 'stale':stale,
            'entry':plan.get('entry') if has_plan else None, 'target':plan.get('target') if has_plan else None,
            'days':plan.get('holding_days') if plan.get('source')=='validated_forecast' else None, 'source':plan.get('source'),
            'why':why,'profit_at_entry':plan.get('net_profit_at_entry'),
            'profit_current':assessment.get('net_profit'),'roi_current':assessment.get('net_roi_pct'),
            'risk':risk, 'trend_pct':change, 'recent_sales':sales,
            'buy_time':time_fact(report.get('purchase_timing',{})),
            'sell_time':time_fact(report.get('sale_timing',{}))}



EXPLANATION_FORMAT = 2


def explanation_parts(report, now=None):
    """Compose complete sentences locally and offer only relevant facts for selection."""
    briefing = build_briefing(report, now)
    observed = report.get('trade_plan', {})
    plan = report.get('forecast_plan') or observed
    assessment = report.get('current_assessment', {})
    records = observed.get('records')
    hours = observed.get('window_hours')
    if records and hours:
        sample = f'Сделок в выборке за последние {hours} ч. — {records}.'
    else:
        sample = f"Сделок в выборке за последние семь дней — {briefing['recent_sales']}."
    observations = {}
    change = number(observed.get('change_24h_pct'))
    if change is not None:
        if round(abs(change)):
            direction = 'выросла' if change > 0 else 'снизилась'
            percent = f'{abs(change):.0f}'.replace('.', ',')
            observations['recent_change'] = f'{sample} Медиана за сутки {direction} на {percent}% относительно предыдущих суток.'
        else:
            observations['recent_change'] = f'{sample} Медиана за сутки почти не изменилась.'
    observations['sample'] = sample
    competition = observed.get('competition', {})
    if competition.get('below_target'):
        observations['competition'] = (f"Из {competition['lots']} полученных лотов дешевле обычной цели — "
                                       f"{competition['below_target']}.")

    entry = briefing['entry']
    target = briefing['target']
    verdict = briefing['verdict']
    if verdict == 'refresh':
        buy = 'Снимок лотов устарел. Обновите его перед покупкой.'
    elif not entry:
        buy = 'Мало данных для расчёта предела покупки.'
    else:
        buy = f'Ищите выкуп до {money(entry)} за штуку. Комиссия и нужный доход учтены.'
        current = assessment.get('current_price')
        profit = number(assessment.get('net_profit'))
        if verdict == 'insufficient_lots':
            buy += ' Для сравнения с текущим рынком мало сопоставимых лотов.'
        elif positive(current) and profit is not None:
            result = ('около нуля' if round(profit) == 0 else
                      f"{'убыток' if profit < 0 else 'прибыль'} {money(abs(profit))}")
            buy += f' При выкупе за {money(current)} и продаже по цели результат после комиссии — {result} за штуку.'
    if not target:
        sell = 'Целевая цена продажи не определена.'
    elif plan.get('source') == 'validated_forecast':
        sell = f"Ориентир продажи — {money(target)} за штуку по прогнозу на {briefing['days']} дн."
    elif observed.get('half_life_hours'):
        sell = f'Ориентир продажи — {money(target)} за штуку. Свежие сделки имеют больший вес при расчёте медианы.'
    else:
        sell = f'Ориентир продажи — {money(target)} за штуку по сопоставимым продажам.'

    if any(note.startswith('История не обновилась') for note in report.get('history_notes', [])):
        risks = {'old_history': 'История не обновилась. Ориентир рассчитан по сохранённым продажам.'}
    elif report.get('variant') == '{}' and report.get('item', {}).get('group') in ('weapon', 'armor', 'attachment'):
        risks = {'unknown_variant': 'API не подтвердило одинаковую заточку или состояние предметов.'}
    elif not target:
        risks = {'thin_history': 'Сопоставимых продаж недостаточно для ценового ориентира.'}
    else:
        risks = {}
        if competition.get('pressure'):
            risks['competition'] = 'В снимке много предложений дешевле обычной цели. По этой цене может потребоваться больше времени на продажу.'
        validation = observed.get('validation', {})
        if validation.get('checked') and validation['weighted_wape'] > validation['legacy_wape']:
            risks['price_error'] = 'На доступных прошлых датах новая формула дала большую ошибку цены, чем прежняя.'
        risks['unknown_duration'] = ('Проверка прогноза относится к цене. Срок продажи своего лота неизвестен.'
                                     if briefing['days'] else 'Цена основана на полученной выборке. Срок перепродажи неизвестен.')
    choices = {'observations': observations, 'risks': risks}
    sections = {'observations': next(iter(observations.values())), 'buy': buy,
                'sell': sell, 'risks': next(iter(risks.values()))}
    return briefing, sections, choices
