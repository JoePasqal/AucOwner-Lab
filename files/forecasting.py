"""Weighted forecasts and prequential errors from real held-out observations."""
import math
import statistics


def positive(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def weights(errors):
    raw = [1 / max(1., e)**2 for e in errors]
    total = sum(raw)
    return [x/total for x in raw]


def projection(methods, horizon):
    usable = []
    for method in methods:
        points = method.get('forecast', {}).get('point', [])
        if 'error' in method or len(points) <= horizon or not positive(points[horizon]):
            continue
        v = method.get('validation', {}).get(str(horizon), {})
        samples = {origin: (a, p) for origin, a, p in zip(v.get('origins', []), v.get('actual', []), v.get('predicted', []))
                   if positive(a) and positive(p)}
        usable.append((method, points[horizon], v, samples))
    if not usable:
        return None
    common = set(usable[0][3])
    for row in usable[1:]:
        common &= set(row[3])
    # A fold's weights use only earlier folds; the held-out answer never chooses its own weight.
    prior = [[] for _ in usable]
    residuals, actuals, guesses, origins = [], [], [], []
    for origin in sorted(common):
        actual = usable[0][3][origin][0]
        if any(abs(row[3][origin][0]-actual) > max(1e-8, actual*1e-8) for row in usable):
            continue
        # Overlapping horizons: an earlier fold's outcome may still be in the future
        # at this origin. Only use outcomes already observed before its training cut.
        matured = [[(a,p) for o,a,p in history if o+horizon+1<=origin] for history in prior]
        errors = [sum(abs(a-p) for a,p in history)/sum(a for a,p in history)*100 if history else 100 for history in matured]
        w = weights(errors)
        guessed = sum(weight*row[3][origin][1] for weight,row in zip(w,usable))
        residuals.append(abs(actual-guessed)/guessed)
        actuals.append(actual); guesses.append(guessed); origins.append(origin)
        for history,row in zip(prior,usable):
            history.append((origin, *row[3][origin]))
    checked = len(usable) >= 2 and len(residuals) >= 3
    if checked:
        errors = [sum(abs(a-p) for _,a,p in history)/sum(a for _,a,p in history)*100 for history in prior]
        w = weights(errors)
    else:
        # No comparable validation: do not invent a preference from unrelated summaries.
        w = [1/len(usable)]*len(usable)
    price = sum(weight*row[1] for weight,row in zip(w,usable))
    low = high = margin = None
    if checked:
        # Empirical 80th percentile of absolute relative errors; not an 80% confidence interval.
        ordered = sorted(residuals)
        margin = max(ordered[min(len(ordered)-1, math.ceil(.8*(len(ordered)+1))-1)],
                     max(abs(row[1]-price)/price for row in usable))
        low = price*(1-margin) if margin < 1 else None
        high = price*(1+margin)
    return {'price':price, 'low':low, 'high':high, 'checked':checked,
            'validation_windows':len(residuals), 'validation_origins':origins,
            'error_pct':sum(abs(a-p) for a,p in zip(actuals,guesses))/sum(actuals)*100 if actuals else None,
            'margin_pct':margin*100 if margin is not None else None,
            'model_min':min(row[1] for row in usable), 'model_max':max(row[1] for row in usable),
            'methods':[row[0].get('name', row[0].get('method')) for row in usable],
            'weights':[{'method':row[0].get('method'), 'weight':weight} for weight,row in zip(w,usable)],
            'basis':'models' if len(usable)>=2 else 'baseline',
            'range_note':'Разброс по прошлым ошибкам и расхождению моделей; вероятность попадания не откалибрована.'}
