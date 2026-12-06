"""Generate SYNTHETIC sample data in NSE's real file formats (for demo/tests).

These are NOT market prices. Option premiums are Black-76 prices with a
volatility skew; OI is shaped like a typical bullish week (heavy put writing
under spot, call writing above).

    python samples/make_samples.py
"""
from __future__ import annotations

import csv
import json
import math
import os
import random
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nse_options_agent import greeks as g  # noqa: E402

OUT = os.path.dirname(os.path.abspath(__file__))
SPOT = 26150.0
EXPIRY = date(2026, 12, 15)
NOW = datetime(2026, 12, 7, 11, 0)
R = 0.065


def history(path, start_close, n, drift, vol, seed, end=date(2026, 12, 4), trend_bias=0.0):
    rnd = random.Random(seed)
    days = []
    d = end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    closes = [start_close]
    for _ in days[1:]:
        closes.append(closes[-1] * math.exp(drift + trend_bias + vol * rnd.gauss(0, 1)))
    rows = []
    prev = closes[0]
    for d, c in zip(days, closes):
        o = prev * (1 + rnd.gauss(0, vol / 3))
        hi = max(o, c) * (1 + abs(rnd.gauss(0, vol / 2)))
        lo = min(o, c) * (1 - abs(rnd.gauss(0, vol / 2)))
        rows.append((d.isoformat(), round(o, 2), round(hi, 2), round(lo, 2), round(c, 2), rnd.randint(2_00_000, 4_00_000)))
        prev = c
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Date", "Open", "High", "Low", "Close", "Volume"])
        w.writerows(rows)
    return rows


def scale_to(path, target):
    rows = list(csv.reader(open(path)))
    k = target / float(rows[-1][4])
    out = [rows[0]] + [[r[0]] + [f"{float(x) * k:.2f}" for x in r[1:5]] + [r[5]] for r in rows[1:]]
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(out)


def chain():
    t = ((datetime.combine(EXPIRY, datetime.min.time()).replace(hour=15, minute=30) - NOW).total_seconds()) / 86400 / 365
    F = SPOT * math.exp(R * t)
    rnd = random.Random(7)
    rows = []
    for k in range(24500, 27850, 50):
        m = math.log(k / F)
        iv = 0.115 - 0.35 * m + 1.2 * m * m          # put skew + smile
        ce = g.price("CE", F, k, t, R, iv)
        pe = g.price("PE", F, k, t, R, iv)
        dist = (k - SPOT) / 100
        ce_oi = 30000 + 140000 * math.exp(-((k - 26500) / 220) ** 2) + 80000 * math.exp(-((k - 26300) / 150) ** 2) \
            + (15000 if k % 500 == 0 else 0)
        pe_oi = 30000 + 160000 * math.exp(-((k - 26000) / 220) ** 2) + 90000 * math.exp(-((k - 25800) / 160) ** 2) \
            + (15000 if k % 500 == 0 else 0)
        ce_oi *= 0.3 if k < SPOT - 400 else 1
        pe_oi *= 0.3 if k > SPOT + 400 else 1
        near = math.exp(-(dist / 4) ** 2)
        pe_chg = 40000 * near + rnd.uniform(-3000, 3000)        # fresh put writing near ATM
        ce_chg = 12000 * near * (1 if k > SPOT else -1) + rnd.uniform(-3000, 3000)
        ce_change = 0.35 * ce * near + 0.5     # calls up on the day
        pe_change = -0.3 * pe * near - 0.5     # puts down
        vol_c = int(ce_oi * rnd.uniform(3, 6) * (0.4 + near))
        vol_p = int(pe_oi * rnd.uniform(3, 6) * (0.4 + near))

        def q(p):
            p = max(p, 0.05)
            sp = max(0.05, round(p * 0.004, 2))
            return round(p, 2), round(max(p - sp, 0.05), 2), round(p + sp, 2)
        cl, cb, ca = q(ce)
        pl, pb, pa = q(pe)
        rows.append(dict(k=k, ce=(int(ce_oi), int(ce_chg), vol_c, round(iv * 100, 2), cl, round(ce_change, 2), cb, ca),
                         pe=(int(pe_oi), int(pe_chg), vol_p, round(iv * 100, 2), pl, round(pe_change, 2), pb, pa)))
    return rows


def fmt(x):
    if isinstance(x, int):
        return f"{x:,}"
    return f"{x:,.2f}"


def write_csv(rows, path):
    hdr = ["", "OI", "CHNG IN OI", "VOLUME", "IV", "LTP", "CHNG", "BID QTY", "BID", "ASK", "ASK QTY", "STRIKE",
           "BID QTY", "BID", "ASK", "ASK QTY", "CHNG", "LTP", "IV", "VOLUME", "CHNG IN OI", "OI", ""]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["CALLS", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "PUTS", ""])
        w.writerow(hdr)
        for r in rows:
            c, p = r["ce"], r["pe"]
            w.writerow(["", fmt(c[0]), fmt(c[1]), fmt(c[2]), fmt(c[3]), fmt(c[4]), fmt(c[5]), "1,300", fmt(c[6]), fmt(c[7]), "975",
                        f"{r['k']:,.2f}",
                        "1,040", fmt(p[6]), fmt(p[7]), "1,235", fmt(p[5]), fmt(p[4]), fmt(p[3]), fmt(p[2]), fmt(p[1]), fmt(p[0]), ""])


def write_json(rows, path):
    exp = EXPIRY.strftime("%d-%b-%Y")
    data = []
    for r in rows:
        def leg(v, t):
            return {"strikePrice": r["k"], "expiryDate": exp, "underlying": "NIFTY",
                    "openInterest": v[0], "changeinOpenInterest": v[1], "totalTradedVolume": v[2],
                    "impliedVolatility": v[3], "lastPrice": v[4], "change": v[5],
                    "bidprice": v[6], "askPrice": v[7], "underlyingValue": SPOT}
        data.append({"strikePrice": r["k"], "expiryDates": exp, "CE": leg(r["ce"], "CE"), "PE": leg(r["pe"], "PE")})
    with open(path, "w") as f:
        json.dump({"records": {"timestamp": NOW.strftime("%d-%b-%Y %H:%M:%S"), "underlyingValue": SPOT,
                               "expiryDates": [exp, "22-Dec-2026", "29-Dec-2026"], "data": data}}, f)


if __name__ == "__main__":
    history(os.path.join(OUT, "NIFTY_daily_sample.csv"), 24000, 260, 0.0004, 0.008, 1, trend_bias=0.0)
    scale_to(os.path.join(OUT, "NIFTY_daily_sample.csv"), 26080)
    vix = history(os.path.join(OUT, "INDIAVIX_daily_sample.csv"), 14, 260, 0.0, 0.035, 2)
    scale_to(os.path.join(OUT, "INDIAVIX_daily_sample.csv"), 11.6)
    rows = chain()
    write_csv(rows, os.path.join(OUT, "NIFTY_option_chain_sample.csv"))
    write_json(rows, os.path.join(OUT, "NIFTY_option_chain_sample.json"))
    print("samples written to", OUT)
