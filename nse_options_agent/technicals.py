"""Trend indicators on daily candles of the underlying (Wilder smoothing)."""
from __future__ import annotations

import math
from typing import Optional

from .models import Candle


def ema(values: list[float], n: int) -> list[float]:
    if not values:
        return []
    k = 2 / (n + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _wilder(values: list[float], n: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    if len(values) < n:
        return out
    s = sum(values[:n]) / n
    out[n - 1] = s
    for i in range(n, len(values)):
        s = (s * (n - 1) + values[i]) / n
        out[i] = s
    return out


def rsi(closes: list[float], n: int = 14) -> Optional[float]:
    if len(closes) <= n:
        return None
    gains = [max(b - a, 0) for a, b in zip(closes, closes[1:])]
    losses = [max(a - b, 0) for a, b in zip(closes, closes[1:])]
    ag, al = _wilder(gains, n)[-1], _wilder(losses, n)[-1]
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def true_ranges(c: list[Candle]) -> list[float]:
    tr = [c[0].high - c[0].low]
    for p, x in zip(c, c[1:]):
        tr.append(max(x.high - x.low, abs(x.high - p.close), abs(x.low - p.close)))
    return tr


def atr(c: list[Candle], n: int = 14) -> Optional[float]:
    if len(c) <= n:
        return None
    return _wilder(true_ranges(c), n)[-1]


def adx(c: list[Candle], n: int = 14) -> Optional[tuple[float, float, float]]:
    """(ADX, +DI, -DI)"""
    if len(c) < 2 * n + 1:
        return None
    pdm, mdm = [0.0], [0.0]
    for p, x in zip(c, c[1:]):
        up, dn = x.high - p.high, p.low - x.low
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    tr = _wilder(true_ranges(c), n)
    sp, sm = _wilder(pdm, n), _wilder(mdm, n)
    dx = []
    pdi = mdi = 0.0
    for t, a, b in zip(tr, sp, sm):
        if t is None or a is None or b is None or t == 0:
            continue
        pdi, mdi = 100 * a / t, 100 * b / t
        dx.append(0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi))
    sm_dx = _wilder(dx, n)
    if not sm_dx or sm_dx[-1] is None:
        return None
    return sm_dx[-1], pdi, mdi


def supertrend(c: list[Candle], n: int = 10, mult: float = 3.0) -> Optional[int]:
    """+1 uptrend, -1 downtrend."""
    if len(c) <= n + 1:
        return None
    a = _wilder(true_ranges(c), n)
    fu = fl = None
    direction = 1
    for i in range(len(c)):
        if a[i] is None:
            continue
        mid = (c[i].high + c[i].low) / 2
        bu, bl = mid + mult * a[i], mid - mult * a[i]
        if fu is None:
            fu, fl = bu, bl
            continue
        prev_close = c[i - 1].close
        fu = bu if (bu < fu or prev_close > fu) else fu
        fl = bl if (bl > fl or prev_close < fl) else fl
        if direction == 1 and c[i].close < fl:
            direction = -1
        elif direction == -1 and c[i].close > fu:
            direction = 1
    return direction


def hist_vol(closes: list[float], n: int = 20) -> Optional[float]:
    """Annualised close-to-close volatility in %."""
    if len(closes) <= n:
        return None
    rets = [math.log(b / a) for a, b in zip(closes[-n - 1:], closes[-n:]) if a > 0 and b > 0]
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252) * 100


def trend_view(c: list[Candle]) -> dict:
    """Score in [-1, 1] from EMA stack, Supertrend and RSI, scaled by ADX strength."""
    if len(c) < 60:
        return {"available": False, "score": 0.0, "notes": ["not enough price history for trend (need 60+ days)"]}
    closes = [x.close for x in c]
    last = closes[-1]
    e20, e50 = ema(closes, 20)[-1], ema(closes, 50)[-1]
    r = rsi(closes)
    st = supertrend(c)
    ax = adx(c)
    parts, notes = [], []

    ema_s = 0.0
    if last > e20 > e50:
        ema_s = 1.0
    elif last < e20 < e50:
        ema_s = -1.0
    elif last > e50:
        ema_s = 0.4
    elif last < e50:
        ema_s = -0.4
    parts.append(ema_s)
    notes.append(f"price {last:.0f} vs EMA20 {e20:.0f} / EMA50 {e50:.0f}")

    if st is not None:
        parts.append(float(st))
        notes.append(f"Supertrend {'up' if st == 1 else 'down'}")
    if r is not None:
        rs = max(-1.0, min(1.0, (r - 50) / 15))
        if r > 75 or r < 25:          # stretched: trend still on but late
            rs *= 0.5
            notes.append(f"RSI {r:.0f} (stretched)")
        else:
            notes.append(f"RSI {r:.0f}")
        parts.append(rs)

    score = sum(parts) / len(parts)
    strength = 1.0
    if ax:
        adx_v, pdi, mdi = ax
        strength = 0.6 if adx_v < 18 else (1.0 if adx_v < 25 else 1.15)
        notes.append(f"ADX {adx_v:.0f} ({'weak' if adx_v < 18 else 'trending'})")
    score = max(-1.0, min(1.0, score * strength))
    return {
        "available": True, "score": score, "notes": notes,
        "ema20": e20, "ema50": e50, "rsi": r, "supertrend": st,
        "adx": ax[0] if ax else None, "atr": atr(c), "hv20": hist_vol(closes),
        "last_close": last,
    }
