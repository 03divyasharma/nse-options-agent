import math
import os
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from nse_options_agent import greeks as g  # noqa: E402
from nse_options_agent.config import load_config  # noqa: E402
from nse_options_agent.models import Candle, Leg, OptionChain, StrikeRow  # noqa: E402

NOW = datetime(2026, 12, 7, 11, 0)
EXPIRY = date(2026, 12, 15)


def make_chain(spot=26150.0, iv=0.12, expiry=EXPIRY, now=NOW, put_wall=26000, call_wall=26500,
               fresh="puts", day_move="up", step=50, width=1400):
    """Synthetic chain priced with Black-76. fresh: 'puts' | 'calls' | 'none' writing near ATM."""
    t = ((datetime.combine(expiry, datetime.min.time()).replace(hour=15, minute=30) - now).total_seconds()) / 86400 / 365
    F = spot * math.exp(0.065 * t)
    rows = []
    k0 = int((spot - width) // step * step)
    for k in range(k0, int(spot + width), step):
        ce_p = g.price("CE", F, k, t, 0.065, iv)
        pe_p = g.price("PE", F, k, t, 0.065, iv)
        near = math.exp(-((k - spot) / 300) ** 2)
        ce_oi = 20000 + 150000 * math.exp(-((k - call_wall) / 150) ** 2)
        pe_oi = 20000 + 150000 * math.exp(-((k - put_wall) / 150) ** 2)
        if fresh == "puts":
            pe_chg, ce_chg = 30000 * near, -5000 * near
        elif fresh == "calls":
            pe_chg, ce_chg = -5000 * near, 30000 * near
        else:
            pe_chg = ce_chg = 1000 * near
        sgn = 1 if day_move == "up" else -1 if day_move == "down" else 0
        rows.append(StrikeRow(
            strike=float(k),
            ce=Leg(ltp=round(ce_p, 2), oi=ce_oi, chg_oi=ce_chg, volume=ce_oi * 3, iv=iv * 100,
                   change=sgn * 0.3 * ce_p * near, bid=round(ce_p * 0.998, 2), ask=round(ce_p * 1.002, 2)),
            pe=Leg(ltp=round(pe_p, 2), oi=pe_oi, chg_oi=pe_chg, volume=pe_oi * 3, iv=iv * 100,
                   change=-sgn * 0.3 * pe_p * near, bid=round(pe_p * 0.998, 2), ask=round(pe_p * 1.002, 2)),
        ))
    return OptionChain(symbol="NIFTY", spot=spot, expiry=expiry, rows=rows, source="test")


def make_candles(direction=1, n=200, start=24000.0):
    out = []
    d = date(2026, 3, 2)
    px = start
    i = 0
    while len(out) < n:
        if d.weekday() < 5:
            wiggle = 40 * math.sin(i / 3)
            px = px * (1 + direction * 0.0025) + wiggle * 0.1
            out.append(Candle(d, px - 20, px + 60, px - 60, px + wiggle * 0.2))
            i += 1
        d += timedelta(days=1)
    return out


@pytest.fixture
def cfg(tmp_path):
    c = load_config(os.path.join(ROOT, "config.example.json")) if os.path.isfile(
        os.path.join(ROOT, "config.example.json")) else load_config()
    c["data_dir"] = str(tmp_path)
    c["capital"] = 1000000
    return c
