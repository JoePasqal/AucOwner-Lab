"""Observed market turnover is not a prediction of one seller's waiting time."""
import statistics
from market import parse_time


def observed_turnover(period):
    rows = period.get('sales',[])
    if period.get('recent_sample'):
        return {'records':len(rows),'observed_hours':period.get('observed_hours'),
                'sales_per_day':None,'units_per_day':None,'own_sale_days':None,
                'note':'Число загруженных завершённых сделок в короткой выборке; дневной темп не экстраполируется.'}
    days = period.get('covered_days') or period.get('days') or 0
    base = {'records':len(rows), 'covered_days':days, 'sales_per_day':len(rows)/days if days else None,
            'units_per_day':sum(x.get('amount',1) for x in rows)/days if days else None,
            'own_sale_days':None}
    dates = sorted(t for row in rows if (t:=parse_time(row.get('time'))))
    # Missing coverage cannot masquerade as a long wait between transactions.
    if len(dates)>=5 and days==period.get('days'):
        gaps = sorted((b-a).total_seconds()/3600 for a,b in zip(dates,dates[1:]))
        base.update(gap_low_hours=gaps[(len(gaps)-1)//4], gap_median_hours=statistics.median(gaps),
                    gap_high_hours=gaps[3*(len(gaps)-1)//4])
    return base
