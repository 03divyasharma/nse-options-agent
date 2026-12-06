"""Read the CSV that nseindia.com's option-chain page downloads.

Layout: a 'CALLS ... PUTS' banner row, then a header row such as
  ,OI,CHNG IN OI,VOLUME,IV,LTP,CHNG,BID QTY,BID,ASK,ASK QTY,STRIKE,BID QTY,BID,ASK,ASK QTY,CHNG,LTP,IV,VOLUME,CHNG IN OI,OI,
Columns left of STRIKE are calls, right of STRIKE are puts. Numbers may
contain commas; '-' means empty. The CSV has no spot price or expiry, so
pass them in (spot can be estimated from put-call parity).
"""
from __future__ import annotations

import csv
from datetime import date
from typing import Optional

from .models import Leg, OptionChain, StrikeRow

_ALIASES = {
    "OI": "oi", "OPEN INTEREST": "oi",
    "CHNG IN OI": "chg_oi", "CHANGE IN OI": "chg_oi", "CHNG IN OPEN INTEREST": "chg_oi",
    "VOLUME": "volume", "TRADED VOLUME": "volume",
    "IV": "iv", "IMPLIED VOLATILITY": "iv",
    "LTP": "ltp", "LAST TRADED PRICE": "ltp",
    "CHNG": "change", "NET CHNG": "change", "NET CHANGE": "change",
    "BID": "bid", "BID PRICE": "bid",
    "ASK": "ask", "ASK PRICE": "ask",
}


def _num(s: str) -> float:
    s = (s or "").strip().replace(",", "").replace('"', "")
    if s in ("", "-", "--"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _side_map(headers: list[str]) -> dict[str, int]:
    m: dict[str, int] = {}
    for i, h in enumerate(headers):
        key = _ALIASES.get(h.strip().upper())
        if key and key not in m:
            m[key] = i
    return m


def implied_spot(rows: list[StrikeRow]) -> Optional[float]:
    """Forward/spot estimate from put-call parity at the strike where CE and PE prices are closest."""
    best = None
    for r in rows:
        if r.ce.price > 0 and r.pe.price > 0:
            d = abs(r.ce.price - r.pe.price)
            if best is None or d < best[0]:
                best = (d, r.strike + r.ce.price - r.pe.price)
    return best[1] if best else None


def load_nse_csv(path: str, symbol: str, expiry: date, spot: Optional[float] = None) -> OptionChain:
    with open(path, newline="", encoding="utf-8-sig") as f:
        table = list(csv.reader(f))
    hdr_i = next((i for i, row in enumerate(table) if any(c.strip().upper() in ("STRIKE", "STRIKE PRICE") for c in row)), None)
    if hdr_i is None:
        raise ValueError("No STRIKE column found - is this the NSE option-chain CSV?")
    header = [c.strip() for c in table[hdr_i]]
    k_i = next(i for i, c in enumerate(header) if c.upper() in ("STRIKE", "STRIKE PRICE"))
    call_map = _side_map(header[:k_i])
    put_map = {k: v + k_i + 1 for k, v in _side_map(header[k_i + 1:]).items()}

    def leg(row, m):
        return Leg(**{k: _num(row[i]) if i < len(row) else 0.0 for k, i in m.items()})

    rows = []
    for row in table[hdr_i + 1:]:
        if len(row) <= k_i:
            continue
        k = _num(row[k_i])
        if k <= 0:
            continue
        rows.append(StrikeRow(strike=k, ce=leg(row, call_map), pe=leg(row, put_map)))
    if not rows:
        raise ValueError("CSV had a header but no strike rows.")
    src = "nse-csv"
    if not spot:
        spot = implied_spot(rows)
        src += " (spot estimated from put-call parity)"
    return OptionChain(symbol=symbol.upper(), spot=spot or 0.0, expiry=expiry, rows=rows, source=src)
