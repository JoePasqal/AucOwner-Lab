"""Read-only buy/sell selection. All prices are estimates from saved snapshots."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import math

from market import UTC, LabError, parse_time
from market_assistant import market_snapshot
from trades import decimal_field, totals


def filters(payload):
    result={
        'direction':payload.get('direction','buy'), 'order':payload.get('order','profit'),
        'quality':payload.get('quality','any'), 'goal_only':payload.get('goal_only',False),
        'query':str(payload.get('query','')).strip()[:200], 'categories':payload.get('categories'),
    }
    if result['direction'] not in ('buy','sell') or result['order'] not in ('profit','roi','activity','per_day') or result['quality'] not in ('any','strict') or not isinstance(result['goal_only'],bool):
        raise LabError('Некорректный режим или фильтр подборки.')
    if result['categories'] is not None and (not isinstance(result['categories'],list) or len(result['categories'])>50 or any(not isinstance(x,str) or not x.replace('_','').isalnum() for x in result['categories'])):
        raise LabError('Некорректный список категорий поиска.')
    for key,default,maximum in [('minimum',100000,10**15),('budget',0,10**15),('min_return',10,1000),('min_activity',0,1000000),('fee',5,50),('undercut',1,10)]:
        result[key]=float(decimal_field(payload.get(key,default),key,0,maximum))
    age=decimal_field(payload.get('max_age',15),'свежесть скана',1,15)
    result['max_age']=float(age)
    return result


def matches(item,query):
    normalize=lambda value:str(value).casefold().replace('ё','е')
    return normalize(query) in normalize(item.get('name','')+' '+item.get('id',''))


def ordered(rows,order):
    def key(row):
        main=row.get('profit_per_day') if order=='per_day' else row['profit'] if order=='profit' else row['activity'] if order=='activity' else row['roi']
        return (main is None, -(main or 0), -row['profit'], -row['activity'],row['item'].get('name','').casefold(),str(row.get('position_id',row['item']['id'])))
    return sorted(rows,key=key)


def quality(market,variant_verified):
    reasons=[]
    if not market['history_complete']:reasons.append('История за 48 ч получена частично')
    if not market['history_current']:reasons.append('История старше 15 минут')
    if market['activity_recent']<10:reasons.append('Меньше 10 сопоставимых сделок за 48 ч')
    if market['scope_filtered']:reasons.append('В сохранённом скане действовали ограничения по лотам')
    if not variant_verified:reasons.append('Характеристики вашей покупки не записаны; сверьте рыночный вариант в разборе')
    return reasons


def eligible(row,f):
    if row['profit']<=0 or row['profit']<f['minimum'] or row['activity']<f['min_activity']:return False
    if f['min_return'] and (row['roi'] is None or row['roi']<f['min_return']):return False
    if f['quality']=='strict' and row['preliminary']:return False
    if f['direction']=='buy' and f['budget'] and row['investment']>f['budget']:return False
    if f['direction']=='sell' and f['goal_only'] and row.get('goal_reached') is not True:return False
    return True


def base_row(market,verified):
    warnings=quality(market,verified)
    return {k:market[k] for k in ('item','checked','sales_checked','records','hours','recent','regular','variant')} | {
        'activity':market['activity_recent']/2,'recent':market['activity_recent'],'history_complete':market['history_complete'],
        'low_resale':not market['regular'] or market['activity_recent']<10,
        'variant_verified':verified,'preliminary':bool(warnings),'warnings':warnings,
        'competition':len(market['lots']), 'expires_at':market['expires'].isoformat(),
    }


def comparable_lots(market):
    return sorted((lot for lot in market['lots'] if lot.get('variant','{}')==market['variant']),
                  key=lambda lot:lot['unit_price'])


def sale_target(median, competitor, undercut):
    if competitor is not None and competitor < median:
        return math.floor(Decimal(str(competitor))*(1-Decimal(str(undercut))/100))
    return math.floor(median)


def sale_pace(row, remaining_lots):
    ahead=sum(lot['unit_price']<row['target'] for lot in remaining_lots)
    days=(ahead+1)/row['activity'] if row['activity']>0 else None
    row.update(lots_ahead=ahead,expected_days=days,
               profit_per_day=row['profit']/days if days is not None else None)


def choose(root,region,allowed,opened,f,now=None,item_ids=None):
    now=now or datetime.now(UTC)
    items=[];unrated=[];checked=0;assessed=0
    age=timedelta(minutes=f['max_age'])
    undercut=f.get('undercut',1)
    if f['direction']=='buy':
        for path in (Path(root)/'data/market').glob(region+'-*.json'):
            try:
                if path.stat().st_mtime < (now-age).timestamp():continue
            except OSError:continue
            if item_ids is not None and path.stem.split('-',1)[1] not in item_ids:continue
            market=market_snapshot(path,allowed,now)
            if not market or not matches(market['item'],f['query']):continue
            if f.get('categories') is not None and market['item'].get('group') not in f['categories']:continue
            checked+=1
            if now-parse_time(market['checked'])>=age or not market['lots']:continue
            lots=comparable_lots(market)
            best=None
            cost=Decimal(0);q=Decimal(0)
            for k,lot in enumerate(lots[:5],start=1):
                if lot['unit_price']>=market['median']:break
                cost+=Decimal(str(lot['total_price']));q+=Decimal(str(lot['amount']))
                competitor=lots[k]['unit_price'] if k<len(lots) else None
                target=sale_target(market['median'],competitor,undercut)
                gross=Decimal(target)*q;commission=gross*Decimal(str(f['fee']))/100
                profit=(gross-commission-cost).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
                if best is None or profit>best['profit']:
                    best={'count':k,'cost':cost,'quantity':q,'target':target,'commission':commission,'profit':profit}
            if best is None:continue
            k=best['count'];cost=best['cost'];q=best['quantity'];target=best['target']
            profit=best['profit'];commission=best['commission']
            roi=float(profit/cost*100)
            row=base_row(dict(market,lots=lots),True)
            expiry=min(market['expires'],*(parse_time(lot['end']) for lot in lots[:k]))
            row.update(lot=lots[0],lots=lots[:k],lots_count=k,target=target,profit=float(profit),profit_unit=float(profit/q),roi=roi,
                       investment=float(cost),quantity=int(q),commission=float(commission),fee=f['fee'],expires_at=expiry.isoformat())
            sale_pace(row,lots[k:])
            assessed+=1
            if eligible(row,f):items.append(row)
    else:
        markets={}
        for purchase in opened:
            if purchase.get('status','open')!='open' or purchase['region']!=region or not allowed(purchase['item']) or not matches(purchase['item'],f['query']):continue
            checked+=1;item_id=purchase['item']['id']
            if not item_id.isalnum():continue
            if item_id not in markets:
                markets[item_id]=market_snapshot(Path(root)/'data/market'/f'{region}-{item_id}.json',allowed,now)
            market=markets[item_id]
            if not market or now-parse_time(market['checked'])>=age:
                unrated.append({'position_id':purchase['id'],'item':purchase['item'],'quantity':purchase['quantity'],
                                'reason':'Нужны свежие лоты и достаточная история сопоставимых продаж. Обновите рынок этой позиции.'})
                continue
            lots=comparable_lots(market)
            target=sale_target(market['median'],lots[0]['unit_price'] if lots else None,undercut)
            result=totals(dict(purchase,planned_price=str(target)))
            row=base_row(dict(market,lots=lots),market['variant_known'])
            plan=Decimal(purchase['planned_price'])
            row.update(position_id=purchase['id'],item=purchase['item'],quantity=purchase['quantity'],bought_at=purchase.get('bought_at'),
                       buy_price=float(purchase['buy_price']),investment=result['spent'],target=target,profit=result['profit'],
                       profit_unit=result['profit']/purchase['quantity'],roi=result['roi_pct'],commission=result['commission'],fee=float(purchase['fee']),
                       plan=float(plan),goal_reached=(Decimal(target)>=plan) if plan>0 and row['variant_verified'] else None)
            if lots:row['expires_at']=min(market['expires'],parse_time(lots[0]['end'])).isoformat()
            sale_pace(row,lots)
            assessed+=1
            if eligible(row,f):items.append(row)
    items=ordered(items,f['order'])
    return {'region':region,'direction':f['direction'],'items':items,'unrated':unrated,
            'regular':[r for r in items if r['regular']] if f['direction']=='buy' else [],
            'rare':[r for r in items if not r['regular']] if f['direction']=='buy' else [],
            'stats':{'checked':checked,'assessed':assessed,'matched':len(items),'unrated':len(unrated),'filtered':assessed-len(items)},
            'filters':f,'generated_at':now.isoformat()}
