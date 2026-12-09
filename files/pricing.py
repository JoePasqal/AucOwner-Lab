"""Observed sale scenarios. Prices are per unit; recency weights belong to trades.

The fixed 48-hour half-life is a heuristic, not a fitted market law. Evaluation
compares next-day sample medians, not fill times or attainable trading profit.
"""
from datetime import datetime,timedelta,time
import math
import statistics

from market import UTC,parse_time


def weighted_quantile(rows,q,now):
    ordered=sorted((r['price'],2**(-max(0,(now-parse_time(r['time'])).total_seconds())/172800)) for r in rows)
    threshold=sum(w for _,w in ordered)*q
    accumulated=0
    for price,weight in ordered:
        accumulated+=weight
        if accumulated>=threshold:return price
    return ordered[-1][0]


def sample(sales,now):
    rows=[r for r in sales if (t:=parse_time(r.get('time'))) and now-timedelta(days=14)<=t<now
          and isinstance(r.get('price'),(int,float)) and math.isfinite(r['price']) and r['price']>0
          and isinstance(r.get('amount'),(int,float)) and math.isfinite(r['amount']) and r['amount']>0]
    recent=[r for r in rows if parse_time(r['time'])>=now-timedelta(hours=48)]
    if len(recent)>=10:return recent,48
    week=[r for r in rows if parse_time(r['time'])>=now-timedelta(days=7)]
    if len(week)>=5 and len({parse_time(r['time']).date() for r in week})>=2:return week,168
    if len(rows)>=5 and len(week)>=2 and len({parse_time(r['time']).date() for r in rows})>=2:return rows,336
    return [],None


def legacy_target(rows):
    daily={}
    for r in rows:daily.setdefault(parse_time(r['time']).date(),[]).append(r['price'])
    if not daily:return None
    end=max(daily)
    values=[statistics.median(v) for v in daily.values()]
    recent=[statistics.median(v) for d,v in daily.items() if d>=end-timedelta(days=6)]
    return min(statistics.median(values),statistics.median(recent))


def evaluate(sales,now=None):
    """Every origin sees only earlier trades. Future outcomes never set weights."""
    now=now or datetime.now(UTC)
    valid=[r for r in sales if (t:=parse_time(r.get('time'))) and t<now]
    dates=sorted({parse_time(r['time']).date() for r in valid if parse_time(r['time']).date()<now.date()})[-12:]
    folds=[]
    for day in dates:
        origin=datetime.combine(day,time(),tzinfo=UTC)
        train=[r for r in valid if origin-timedelta(days=90)<=parse_time(r['time'])<origin]
        chosen,_=sample(train,origin)
        outcome=[r['price'] for r in valid if origin<=parse_time(r['time'])<origin+timedelta(days=1)]
        if not chosen or len(outcome)<3:continue
        old=legacy_target(train)
        if old is None:continue
        folds.append({'origin':origin.isoformat(),'actual':statistics.median(outcome),
                      'weighted':weighted_quantile(chosen,.5,origin),'legacy':old,'records':len(outcome)})
    n=len(folds);denominator=sum(x['actual'] for x in folds)
    result={'windows':n,'checked':n>=3,'folds':folds,
            'basis':'Сравнение с медианой полученных продаж следующего полного дня UTC. Это не проверка скорости продажи или прибыли; полнота рынка не гарантирована.'}
    if denominator:
        result.update(weighted_wape=sum(abs(x['weighted']-x['actual']) for x in folds)/denominator*100,
                      legacy_wape=sum(abs(x['legacy']-x['actual']) for x in folds)/denominator*100)
    return result


def build_pricing(sales,lots,settings,now=None):
    now=now or datetime.now(UTC)
    rows,hours=sample(sales,now)
    if not rows:return {'status':'unavailable','reason':'Нужно 10 сопоставимых продаж за 48 часов либо пять за 7–14 дней минимум в двух днях; для редких сделок — хотя бы две продажи за последнюю неделю.'}
    low,center,high=(weighted_quantile(rows,q,now) for q in (.25,.5,.75))
    fee=float(settings.get('fee',5))/100;desired=float(settings.get('min_return',10))/100
    live=sorted((x for x in lots if isinstance(x.get('unit_price'),(int,float)) and math.isfinite(x['unit_price']) and x['unit_price']>0),key=lambda x:x['unit_price'])
    reference=statistics.median(x['unit_price'] for x in live[:3]) if len(live)>=3 else None
    first,last=min(parse_time(r['time']) for r in rows),max(parse_time(r['time']) for r in rows)
    units=sum(r['amount'] for r in rows)
    previous=[r['price'] for r in rows if now-timedelta(hours=48)<=parse_time(r['time'])<now-timedelta(hours=24)]
    recent=[r['price'] for r in rows if parse_time(r['time'])>=now-timedelta(hours=24)]
    change=(statistics.median(recent)/statistics.median(previous)-1)*100 if len(recent)>=5 and len(previous)>=5 else None
    support=[r for r in rows if r['price']>=high]
    support_hours=len({parse_time(r['time']).replace(minute=0,second=0,microsecond=0) for r in support})
    elevated=(hours<=168 and len(rows)>=20 and high>center*1.01 and len(support)>=5 and support_hours>=3
              and (last-first).total_seconds()>=21600 and (change is None or change>=-5))
    scenarios=[]
    for kind,label,target,cap in [('quick','Быстрая продажа',min(low,reference) if reference else low,low),
                                  ('regular','Обычная цена',center,low),('higher','Повышенная цена',high,center)]:
        available=kind!='higher' or elevated
        entry=math.floor(min(cap,target*(1-fee)/(1+desired))) if available else None
        scenarios.append({'kind':kind,'label':label,'available':available and entry>=1 if entry is not None else False,
                          'target':target if available else None,'entry':entry if entry and entry>=1 else None,
                          'net_profit_at_entry':target*(1-fee)-entry if entry and entry>=1 else None,
                          'current_price':reference,'net_profit_current':target*(1-fee)-reference if reference and available else None,
                          'net_roi_current':(target*(1-fee)/reference-1)*100 if reference and available else None,
                          'support_records':len(support) if kind=='higher' else len(rows),
                          'support_hours':support_hours if kind=='higher' else None,
                          'basis':{'quick':'Нижний квартиль свежих цен; при наличии трёх лотов — не выше их дешёвой медианы. Ориентир для меньшей наценки, без обещания срока.',
                                   'regular':'Медиана отдельных сопоставимых продаж с весом по давности.',
                                   'higher':'Верхний квартиль, подтверждённый повторными продажами в разные часы; ожидание может быть дольше.' if elevated else
                                            'Регулярные продажи в отдельной верхней зоне не подтверждены либо свежая цена заметно снижается.'}[kind]})
    regular=scenarios[1]
    competition={'lots':len(live),'units':sum(x.get('amount',1) for x in live),
                 'cheapest':live[0]['unit_price'] if live else None,'cheap_three_median':reference,
                 'below_target':sum(x['unit_price']<center for x in live),
                 'units_below_target':sum(x.get('amount',1) for x in live if x['unit_price']<center)}
    competition['pressure']=competition['below_target']>=10 and competition['below_target']>=len(live)/2
    return {'status':'estimate' if regular['available'] else 'unavailable','target':center,'entry':regular['entry'],
            'net_profit_at_entry':regular['net_profit_at_entry'],'scenarios':scenarios,
            'records':len(rows),'units':units,'window_hours':hours,'observed_hours':(last-first).total_seconds()/3600,
            'first_sale':first.isoformat(),'last_sale':last.isoformat(),'observed_days':len({parse_time(r['time']).date() for r in rows}),
            'median':statistics.median(r['price'] for r in rows),
            'unit_weighted_mean':sum(r['price']*r['amount'] for r in rows)/units,
            'q25':low,'q50':center,'q75':high,'half_life_hours':48,'change_24h_pct':change,
            'competition':competition,'validation':evaluate(sales,now),
            'basis':'Цены за единицу по отдельным сопоставимым сделкам: вес уменьшается вдвое за 48 часов. Окно — 48 часов при 10 продажах, иначе до семи дней; для редких сделок — до 14 дней с двумя продажами за последнюю неделю. Обычная цель — взвешенная медиана; предел покупки — не выше нижнего квартиля и цели после комиссии с заданной доходностью. Объём в штуках показан отдельно; один крупный стак не заменяет множество сделок.'}
