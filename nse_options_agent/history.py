"""Daily price history for the underlying and India VIX.

Sources, in order: a CSV you give (Date,Open,High,Low,Close[,Volume]),
then Yahoo Finance through the optional `yfinance` package.
"""
from __future__ import annotations

import csv
from datetime import date, datetime
from typing import Optional

from .models import Candle


def load_csv(path: str) -> list[Candle]:
    out = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            r = {k.strip().lower(): v for k, v in r.items() if k}
            d = r.get("date") or r.get("datetime") or r.get("timestamp")
            day = None
            for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y", "%Y-%m-%d %H:%M:%S"):
                try:
                    day = datetime.strptime(d.strip()[:19], fmt).date()
                    break
                except ValueError:
                    continue
            if day is None:
                continue
            num = lambda k: float(str(r.get(k, "0")).replace(",", "") or 0)
            out.append(Candle(day, num("open"), num("high"), num("low"), num("close"), num("volume")))
    out.sort(key=lambda c: c.day)
    return out


_MEMO: dict = {}     # (ticker, day) -> candles; daily history is fetched once a day, not every scan


def from_yahoo(ticker: str, period: str = "1y") -> list[Candle]:
    key = (ticker, date.today())
    if key in _MEMO:
        return _MEMO[key]
    try:
        import yfinance as yf
    except ImportError as e:
        raise RuntimeError("Install yfinance (pip install yfinance) or pass --history CSV") from e
    df = yf.download(ticker, period=period, interval="1d", progress=False, auto_adjust=False)
    if df is None or df.empty:
        raise RuntimeError(f"No Yahoo data for {ticker}")
    df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
    out = []
    for idx, r in df.iterrows():
        out.append(Candle(idx.date(), float(r["Open"]), float(r["High"]), float(r["Low"]),
                          float(r["Close"]), float(r.get("Volume", 0) or 0)))
    _MEMO[key] = out
    return out


def get_history(ticker: Optional[str], csv_path: Optional[str] = None) -> tuple[list[Candle], str]:
    """Returns (candles, note). Never raises: missing history only weakens the signal."""
    if csv_path:
        return load_csv(csv_path), f"history from {csv_path}"
    if ticker:
        try:
            return from_yahoo(ticker), f"history from Yahoo ({ticker})"
        except Exception as e:
            return [], f"no price history ({e})"
    return [], "no price history"


def get_vix(csv_path: Optional[str] = None, nse_client=None) -> tuple[list[float], str]:
    if csv_path:
        return [c.close for c in load_csv(csv_path)], f"VIX from {csv_path}"
    try:
        return [c.close for c in from_yahoo("^INDIAVIX")], "VIX from Yahoo"
    except Exception as e:
        err = str(e)
    if nse_client is not None:
        try:
            today = date.today()
            return nse_client.vix_history(date(today.year - 1, today.month, min(today.day, 28)), today), "VIX from NSE"
        except Exception as e:
            err += f"; NSE: {e}"
    return [], f"no VIX history ({err})"
