"""Sales forecast methods on numpy only: exponential smoothing, calendar regression and the simple references.

Every method receives the past (values and period starts) and returns the next `horizon`
values. `backtest` replays the past: at several moments it forecasts using only what was
known then, and compares with what happened.
"""

from __future__ import annotations

import itertools
from datetime import date, timedelta
from typing import Any, Callable

import numpy as np

T90 = {1: 3.078, 2: 1.886, 3: 1.638, 4: 1.533, 5: 1.476, 6: 1.440, 7: 1.415, 8: 1.397, 9: 1.383, 10: 1.372}  # Student t, two-sided 80%


def last_value(y: np.ndarray, starts: list[date], horizon: int, season: int) -> np.ndarray:
    return np.full(horizon, y[-1])


def seasonal_naive(y: np.ndarray, starts: list[date], horizon: int, season: int) -> np.ndarray:
    if len(y) < season:
        raise ValueError(f"needs {season} periods of history")
    return np.array([y[len(y) - season + h % season] for h in range(horizon)])


def moving_average(y: np.ndarray, starts: list[date], horizon: int, season: int) -> np.ndarray:
    return np.full(horizon, float(np.mean(y[-min(3, len(y)):])))


# --- exponential smoothing (additive error; damped trend; additive or multiplicative season) ---------------
GRID = {"alpha": (0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9), "beta": (0.01, 0.05, 0.1, 0.2), "gamma": (0.01, 0.05, 0.1, 0.3), "phi": (0.9, 0.98)}


def _smooth(y: np.ndarray, horizon: int, season: int, trend: bool, seasonal: str) -> tuple[float, np.ndarray]:
    """(AICc, forecast) of one form; the whole parameter grid runs at once."""
    grid = np.array(list(itertools.product(GRID["alpha"], GRID["beta"] if trend else (0.0,), GRID["gamma"] if seasonal else (0.0,), GRID["phi"] if trend else (1.0,))))
    alpha, beta, gamma, phi = grid.T
    n, m = len(y), season if seasonal else 1
    first = y[:m] if seasonal else y[: min(4, n)]
    level = np.full(len(grid), float(np.mean(first)))
    slope = np.full(len(grid), (float(np.mean(y[m:2 * m])) - float(np.mean(y[:m]))) / m if trend and seasonal else (float(y[min(4, n) - 1] - y[0]) / (min(4, n) - 1) if trend else 0.0))
    if seasonal:
        centre = level[0] + slope[0] * (np.arange(m) - (m - 1) / 2)
        shape = y[:m] - centre if seasonal == "add" else y[:m] / np.where(np.abs(centre) < 1e-9, 1e-9, centre)
        states = np.tile(shape, (len(grid), 1))
        level = level - slope * (m + 1) / 2
    else:
        states = np.zeros((len(grid), 1)) if seasonal != "mul" else np.ones((len(grid), 1))
    sse = np.zeros(len(grid))
    for t in range(n):
        base, s = level + phi * slope, states[:, t % m]
        sse += (y[t] - (base * s if seasonal == "mul" else base + s)) ** 2
        clean = y[t] / np.where(np.abs(s) < 1e-9, 1e-9, s) if seasonal == "mul" else y[t] - s
        new = alpha * clean + (1 - alpha) * base
        slope = beta * (new - level) + (1 - beta) * phi * slope
        level = new
        if seasonal:
            detail = y[t] / np.where(np.abs(new) < 1e-9, 1e-9, new) if seasonal == "mul" else y[t] - new
            states[:, t % m] = gamma * detail + (1 - gamma) * s
    k = 2 + (3 if trend else 0) + (m + 1 if seasonal else 0)
    if n - k - 1 <= 0:
        return float("inf"), np.zeros(horizon)
    best = int(np.argmin(np.where(np.isfinite(sse), sse, np.inf)))
    score = n * np.log(max(float(sse[best]), 1e-12) / n) + 2 * k + 2 * k * (k + 1) / (n - k - 1)
    damp, out = 0.0, []
    for h in range(1, horizon + 1):
        damp += phi[best] ** h
        base = level[best] + damp * slope[best]
        s = states[best, (n + h - 1) % m]
        out.append(base * s if seasonal == "mul" else base + s)
    return float(score), np.array(out)


def exponential_smoothing(y: np.ndarray, starts: list[date], horizon: int, season: int) -> np.ndarray:
    forms = [""] if len(y) < 2 * season else ["", "add", *(["mul"] if np.all(y > 0) else [])]
    fits = [_smooth(y, horizon, season, trend, seasonal) for trend in (False, True) for seasonal in forms]
    score, forecast = min(fits, key=lambda fit: fit[0])
    if not np.isfinite(score):
        raise ValueError("history too short")
    return forecast


# --- calendar regression (ridge): recent periods, trend, time of the year, working days ------------------------
def _calendar(start: date, following: date) -> list[float]:
    days = (following - start).days
    working = sum(1 for d in range(days) if (start + timedelta(days=d)).weekday() < 5)
    angle = 2 * np.pi * start.timetuple().tm_yday / 365.25
    return [np.sin(angle), np.cos(angle), np.sin(2 * angle), np.cos(2 * angle), working]


def _following(start: date, starts: list[date]) -> date:
    monthly = starts[-1].day == 1 and starts[0].day == 1
    return (start + timedelta(days=32)).replace(day=1) if monthly else start + timedelta(days=7)


def calendar_regression(y: np.ndarray, starts: list[date], horizon: int, season: int) -> np.ndarray:
    lags = [1, 2, 3, *([season] if len(y) >= 2 * season else [])]
    begin = max(lags)
    if len(y) - begin < 8:
        raise ValueError("history too short")
    scale = float(np.mean(np.abs(y))) or 1.0
    values, calendar = list(y / scale), list(starts)
    for _ in range(horizon):
        calendar.append(_following(calendar[-1], starts))

    def row(t: int) -> list[float]:
        return [*(values[t - lag] for lag in lags), t / len(y), *_calendar(calendar[t], _following(calendar[t], starts))]

    x, goal = np.array([row(t) for t in range(begin, len(y))]), np.array(values[begin:])
    centre, spread = x.mean(axis=0), x.std(axis=0)
    spread[spread < 1e-9] = 1.0
    z = (x - centre) / spread
    weights = np.linalg.solve(z.T @ z + np.eye(z.shape[1]), z.T @ (goal - goal.mean()))
    for t in range(len(y), len(y) + horizon):
        values.append(float(goal.mean() + (np.array(row(t)) - centre) / spread @ weights))
    return np.array(values[len(y):]) * scale


Method = Callable[[np.ndarray, "list[date]", int, int], np.ndarray]
METHODS: dict[str, Method] = {"last_value": last_value, "seasonal_naive": seasonal_naive, "moving_average": moving_average,
                              "exponential_smoothing": exponential_smoothing, "calendar_regression": calendar_regression}


def forecast(method: str, y: np.ndarray, starts: list[date], horizon: int, season: int) -> np.ndarray:
    out = METHODS[method](y, starts, horizon, season)
    if not np.all(np.isfinite(out)):
        raise ValueError("the forecast is not a finite number")
    return np.maximum(out, 0.0) if np.all(y >= 0) else out  # sales never negative in the past: not negative ahead either


def cutoffs(n: int, horizon: int, min_train: int, max_folds: int, step: int = 0) -> list[int]:
    """How much of the history was known at each moment of the test, oldest first.

    With a step shorter than the horizon the stretches overlap: more moments from the same history."""
    known = (n - horizon - (step or horizon) * k for k in range(max_folds))
    return sorted(k for k in known if k >= min_train)


def backtest(method: str, y: np.ndarray, starts: list[date], horizon: int, season: int, cuts: list[int]) -> np.ndarray:
    """Errors (happened - forecast), one line per moment and one column per step ahead."""
    return np.array([y[c:c + horizon] - forecast(method, y[:c], starts[:c], horizon, season) for c in cuts])


def measures(errors: np.ndarray, actual: np.ndarray) -> dict[str, float]:
    volume = float(np.sum(np.abs(actual)))
    return {"mae": round(float(np.mean(np.abs(errors))), 6), "rmse": round(float(np.sqrt(np.mean(errors ** 2))), 6),
            "wape": round(float(np.sum(np.abs(errors))) / volume, 6) if volume else 0.0}


def half_width(errors: np.ndarray) -> np.ndarray:
    """Half of the 80% range per step ahead, from the errors of the test; it never narrows with the distance."""
    typical = float(np.mean(errors ** 2))
    per_step = np.sqrt((np.mean(errors ** 2, axis=0) + typical) / 2)  # few moments per step: lean on all of them
    return np.maximum.accumulate(per_step) * T90.get(len(errors) - 1, 1.282 if len(errors) > 11 else 3.078)


def coverage(errors: np.ndarray, apart: int = 1) -> float | None:
    """Share of the past inside the range when each moment is judged by a range built from the others.

    Moments closer than `apart` share periods with the one being judged, so they stay out of its range."""
    inside = []
    for i in range(len(errors)):
        others = errors[[j for j in range(len(errors)) if abs(i - j) >= apart]]
        if len(others) >= 2:
            inside.append(np.abs(errors[i]) <= half_width(others))
    return round(float(np.mean(inside)), 4) if inside else None


def describe(errors: np.ndarray, actual: np.ndarray, apart: int = 1) -> dict[str, Any]:
    return {"bias": round(float(np.sum(errors)) / (float(np.sum(np.abs(actual))) or 1.0), 4), "interval_coverage": coverage(errors, apart)}
