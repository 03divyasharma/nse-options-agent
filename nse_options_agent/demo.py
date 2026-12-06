"""Demo data source: lets the dashboard and autopilot run with no internet
(sample NIFTY chain in NSE's CSV format + a synthetic BANKNIFTY chain).
SYNTHETIC numbers, not market prices."""
from __future__ import annotations

import math
import os
import random
from datetime import date, datetime

from . import greeks as g
from .data_csv import load_nse_csv
from .models import Leg, OptionChain, StrikeRow

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = next((d for d in (os.path.join(os.path.dirname(HERE), "samples"),
                             os.path.join(os.path.dirname(os.path.dirname(HERE)), "samples"))
                if os.path.isdir(d)), os.path.join(os.path.dirname(HERE), "samples"))
DEMO_NOW = datetime(2026, 12, 7, 11, 0)
DEMO_EXPIRY = date(2026, 12, 15)
DEMO_WATCHLIST = ["NIFTY", "BANKNIFTY"]


def synthetic_chain(symbol: str, spot: float, step: float, expiry: date, now: datetime, seed: int = 3) -> OptionChain:
    """Balanced OI on both sides: a range-bound, no-edge market."""
    t = (datetime.combine(expiry, datetime.min.time()).replace(hour=15, minute=30) - now).total_seconds() / 86400 / 365
    r = 0.065
    f = spot * math.exp(r * t)
    rnd = random.Random(seed)
    atm = round(spot / step) * step
    rows = []
    for i in range(-30, 31):
        k = atm + i * step
        m = math.log(k / f)
        iv = 0.13 - 0.3 * m + 1.0 * m * m
        oi_c = 20000 + 90000 * math.exp(-((k - (atm + 6 * step)) / (4 * step)) ** 2)
        oi_p = 20000 + 90000 * math.exp(-((k - (atm - 6 * step)) / (4 * step)) ** 2)

        def leg(kind, oi):
            p = max(g.price(kind, f, k, t, r, iv), 0.05)
            sp = max(0.05, round(p * 0.004, 2))
            return Leg(ltp=round(p, 2), oi=int(oi), chg_oi=int(rnd.uniform(-4000, 4000)), volume=int(oi * rnd.uniform(2, 5)),
                       iv=round(iv * 100, 2), change=round(rnd.uniform(-2, 2), 2), bid=round(p - sp, 2), ask=round(p + sp, 2))
        rows.append(StrikeRow(k, leg("CE", oi_c), leg("PE", oi_p)))
    return OptionChain(symbol=symbol, spot=spot, expiry=expiry, rows=rows, source="DEMO synthetic data")


class DemoSource:
    def expiries(self, symbol, today=None):
        return [DEMO_EXPIRY]

    def chain(self, symbol, expiry, is_index=True):
        if symbol.upper() == "NIFTY":
            ch = load_nse_csv(os.path.join(SAMPLES, "NIFTY_option_chain_sample.csv"), "NIFTY", DEMO_EXPIRY, 26150.0)
            ch.source = "DEMO sample data"
            return ch
        return synthetic_chain(symbol.upper(), 59400.0, 100, DEMO_EXPIRY, DEMO_NOW)


def demo_kw(symbol: str) -> dict:
    kw = {"vix_csv": os.path.join(SAMPLES, "INDIAVIX_daily_sample.csv"), "offline": True}
    if symbol.upper() == "NIFTY":
        kw["history_csv"] = os.path.join(SAMPLES, "NIFTY_daily_sample.csv")
    return kw


def demo_cfg(cfg: dict, tmpdir: str) -> dict:
    import copy
    c = copy.deepcopy(cfg)
    c["data_dir"] = tmpdir
    c["capital"] = max(float(c["capital"]), 300000.0)   # the sample trade needs about Rs 1.8 lakh at 2% risk
    c["data_sources"] = ["nse"]
    c["autopilot"]["watchlist"] = list(DEMO_WATCHLIST)
    return c
