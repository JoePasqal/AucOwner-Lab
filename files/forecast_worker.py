"""One isolated forecasting method per process. Never accesses the game API."""
import json
import os
import sys
from pathlib import Path

for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMBA_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[key] = "2"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def run(payload, method):
    import numpy as np

    root = Path(payload["root"])
    os.environ["NUMBA_CACHE_DIR"] = str(root / "cache" / "numba")
    os.environ["HF_HOME"] = str(root / "cache" / "huggingface")
    values = np.asarray([x["price"] for x in payload["series"]], dtype=np.float64)
    if len(values) < 14 or not np.isfinite(values).all() or np.any(values <= 0):
        raise ValueError("Нужно минимум 14 полных дней подряд с положительными ценами.")

    def predict(train, horizon):
        if method == "median":
            point = np.full(horizon, float(np.median(train[-7:])))
            return {"point": point.tolist(), "low": None, "high": None}
        if method == "stats":
            from statsforecast.models import AutoETS
            model = AutoETS(season_length=1, model="ZZN")
            result = model.forecast(y=train, h=horizon, level=[80])
            point = np.asarray(result["mean"], dtype=float)
            low = np.asarray(result.get("lo-80", point), dtype=float)
            high = np.asarray(result.get("hi-80", point), dtype=float)
        else:
            raise ValueError("Неизвестный метод.")
        if not np.isfinite(point).all() or np.any(point <= 0):
            raise ValueError("Модель вернула неположительную/некорректную цену. Прогноз отклонён.")
        # Do not clip invalid bounds silently into apparently credible prices.
        bounds_valid = bool(np.isfinite(low).all() and np.isfinite(high).all() and np.all(low > 0) and np.all(low <= point) and np.all(high >= point))
        return {"point": point.tolist(), "low": low.tolist() if bounds_valid else None,
                "high": high.tolist() if bounds_valid else None}

    validation, prefixes = {}, {}
    for horizon in (1, 7, 14, 30, 60, 90):
        # Training ends yesterday. A date H days after today is H+1 model steps.
        steps = horizon + 1
        latest_origin = len(values) - steps
        if latest_origin < 14:
            validation[str(horizon)] = {"windows": 0, "reason": "Недостаточно истории для обучения и проверки этого срока."}
            continue
        origins = sorted(set(int(x) for x in np.linspace(14, latest_origin, min(12, latest_origin - 13))))
        actual, predicted = [], []
        for origin in origins:
            if origin not in prefixes:
                prefixes[origin] = predict(values[:origin].copy(), 91)
            result = prefixes[origin]
            actual.append(float(values[origin + steps - 1]))
            predicted.append(float(result["point"][steps-1]))
        errors = np.abs(np.asarray(actual) - np.asarray(predicted))
        validation[str(horizon)] = {"windows": len(origins), "origins": origins,
                                   "mae": float(errors.mean()), "wape": float(errors.sum() / np.sum(actual) * 100),
                                   "actual": actual, "predicted": predicted}
    forecast = predict(values.copy(), 91)
    return {"method": method, "validation": validation, "forecast": forecast,
            "training_days": len(values), "last_day": payload["series"][-1]["date"],
            "interval_note": "Интервал AutoETS, если доступен; покрытие на этом рынке не откалибровано. Это не гарантия."}


if __name__ == "__main__":
    source, method, output = sys.argv[1:4]
    try:
        result = run(json.loads(Path(source).read_text(encoding="utf-8")), method)
    except Exception as exc:
        result = {"method": method, "error": f"{type(exc).__name__}: {str(exc)[:600]}"}
    Path(output).write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
