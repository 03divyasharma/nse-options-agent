"""Black-76 pricing, Greeks and implied volatility, in pure Python.

Same model OpenAlgo uses for NSE options: price on the forward (synthetic
future from put-call parity), not on spot, so dividends/carry are handled.
Time is in years, volatility as a decimal (0.14 = 14%).
"""
from __future__ import annotations

import math

SQRT2 = math.sqrt(2.0)
SQRT2PI = math.sqrt(2.0 * math.pi)


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT2PI


def _d1d2(F: float, K: float, t: float, sigma: float):
    vs = sigma * math.sqrt(t)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * t) / vs
    return d1, d1 - vs


def price(flag: str, F: float, K: float, t: float, r: float, sigma: float) -> float:
    """flag 'CE'/'c' or 'PE'/'p'. r as decimal."""
    call = flag.upper().startswith("C")
    disc = math.exp(-r * t)
    if t <= 0 or sigma <= 0:
        intrinsic = max(F - K, 0.0) if call else max(K - F, 0.0)
        return disc * intrinsic
    d1, d2 = _d1d2(F, K, t, sigma)
    if call:
        return disc * (F * _ncdf(d1) - K * _ncdf(d2))
    return disc * (K * _ncdf(-d2) - F * _ncdf(-d1))


def greeks(flag: str, F: float, K: float, t: float, r: float, sigma: float) -> dict:
    """delta, gamma, theta (per calendar day), vega (per 1 vol point)."""
    call = flag.upper().startswith("C")
    if t <= 0 or sigma <= 0:
        itm = (F > K) if call else (F < K)
        return {"delta": (1.0 if call else -1.0) if itm else 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    disc = math.exp(-r * t)
    d1, d2 = _d1d2(F, K, t, sigma)
    sq = math.sqrt(t)
    delta = disc * _ncdf(d1) if call else -disc * _ncdf(-d1)
    gamma = disc * _npdf(d1) / (F * sigma * sq)
    vega = disc * F * _npdf(d1) * sq
    p = price(flag, F, K, t, r, sigma)
    theta_year = -disc * F * _npdf(d1) * sigma / (2 * sq) + r * p
    return {
        "delta": delta,
        "gamma": gamma,
        "theta": theta_year / 365.0,
        "vega": vega / 100.0,
    }


def implied_vol(flag: str, premium: float, F: float, K: float, t: float, r: float,
                lo: float = 0.005, hi: float = 3.0) -> float | None:
    """Bisection (robust) refined by Newton. None if no solution."""
    if premium <= 0 or t <= 0 or F <= 0 or K <= 0:
        return None
    disc = math.exp(-r * t)
    call = flag.upper().startswith("C")
    intrinsic = disc * (max(F - K, 0.0) if call else max(K - F, 0.0))
    if premium < intrinsic - 1e-9:
        return None
    if premium <= intrinsic + 1e-9:
        return lo
    p_lo, p_hi = price(flag, F, K, t, r, lo), price(flag, F, K, t, r, hi)
    if not (p_lo <= premium <= p_hi):
        return None
    a, b = lo, hi
    for _ in range(60):
        m = 0.5 * (a + b)
        if price(flag, F, K, t, r, m) < premium:
            a = m
        else:
            b = m
        if b - a < 1e-6:
            break
    sigma = 0.5 * (a + b)
    for _ in range(3):  # polish
        v = greeks(flag, F, K, t, r, sigma)["vega"] * 100
        if v < 1e-8:
            break
        step = (price(flag, F, K, t, r, sigma) - premium) / v
        if abs(step) > 0.05:
            break
        sigma -= step
    return max(sigma, lo)
