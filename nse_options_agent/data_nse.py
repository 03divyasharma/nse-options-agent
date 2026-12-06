"""Live option chain from the NSE website, and a parser for its JSON.

How it works (learned from VarunS2002/Python-NSE-Option-Chain-Analyzer and
BennyThadikaran/NseIndiaApi):
  1. GET the option-chain web page once to receive cookies.
  2. GET /api/option-chain-contract-info?symbol=X  -> list of expiries.
  3. GET /api/option-chain-v3?type=Indices|Equity&symbol=X&expiry=DD-Mon-YYYY
NSE blocks most cloud/server IPs and changes endpoints often, so every
failure is reported clearly and you can always fall back to the CSV that
the NSE option-chain page lets you download.
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime
from typing import Any, Optional

from .models import Leg, OptionChain, StrikeRow

EXPIRY_FMT = "%d-%b-%Y"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-IN,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}


class NSEError(RuntimeError):
    pass


def parse_expiry(s: str) -> date:
    s = s.strip()
    for fmt in (EXPIRY_FMT, "%d-%B-%Y", "%Y-%m-%d", "%d%b%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised expiry date: {s!r}")


def _num(v: Any) -> float:
    if v in (None, "", "-"):
        return 0.0
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return 0.0


def _leg(d: Optional[dict]) -> Leg:
    if not d:
        return Leg()
    return Leg(
        ltp=_num(d.get("lastPrice")),
        oi=_num(d.get("openInterest")),
        chg_oi=_num(d.get("changeinOpenInterest")),
        volume=_num(d.get("totalTradedVolume")),
        iv=_num(d.get("impliedVolatility")),
        change=_num(d.get("change")),
        bid=_num(d.get("bidprice", d.get("buyPrice1"))),
        ask=_num(d.get("askPrice", d.get("sellPrice1"))),
    )


def parse_chain_json(data: dict, symbol: str, expiry: Optional[date] = None) -> OptionChain:
    """Parse an NSE option-chain JSON (v3, or the older format) into an OptionChain.
    If the JSON holds several expiries, `expiry` picks one (default: nearest)."""
    rec = data.get("records", data)
    rows_raw = rec.get("data") or data.get("filtered", {}).get("data") or []
    if not rows_raw:
        raise NSEError("Option chain JSON has no data rows (NSE may have blocked the request).")

    def row_exp(r):
        e = r.get("expiryDates") or r.get("expiryDate") or (r.get("CE") or r.get("PE") or {}).get("expiryDate")
        return parse_expiry(e) if e else None

    exps = sorted({e for e in (row_exp(r) for r in rows_raw) if e})
    listed = [parse_expiry(e) for e in rec.get("expiryDates", []) if isinstance(e, str)]
    all_exp = sorted(set(exps) | set(listed))
    if expiry is None:
        expiry = exps[0] if exps else (all_exp[0] if all_exp else None)
    if expiry is None:
        raise NSEError("Could not find an expiry date in the option chain JSON.")

    spot = _num(rec.get("underlyingValue"))
    rows: dict[float, StrikeRow] = {}
    for r in rows_raw:
        e = row_exp(r)
        if e is not None and e != expiry:
            continue
        k = _num(r.get("strikePrice"))
        if not spot:
            spot = _num((r.get("PE") or r.get("CE") or {}).get("underlyingValue"))
        rows[k] = StrikeRow(strike=k, ce=_leg(r.get("CE")), pe=_leg(r.get("PE")))
    if not rows:
        raise NSEError(f"No strikes for expiry {expiry} in the JSON.")

    ts = None
    if rec.get("timestamp"):
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
            try:
                ts = datetime.strptime(rec["timestamp"], fmt)
                break
            except ValueError:
                pass
    return OptionChain(symbol=symbol.upper(), spot=spot, expiry=expiry, rows=list(rows.values()),
                       timestamp=ts, source="nse-json", all_expiries=all_exp)


class NSEClient:
    def __init__(self, domains: list[str], timeout: float = 10.0, cache_dir: Optional[str] = None):
        import requests  # only needed for live data
        self.requests = requests
        self.domains = domains
        self.timeout = timeout
        self.cache_dir = cache_dir
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.base: Optional[str] = None

    def _warm(self, base: str) -> None:
        self.session.headers["Referer"] = f"{base}/option-chain"
        self.session.get(f"{base}/option-chain", timeout=self.timeout)

    def _get_json(self, path: str, params: dict) -> dict:
        errors = []
        domains = [self.base] if self.base else self.domains
        for base in domains:
            for attempt in range(2):
                try:
                    if attempt == 0 and self.base != base:
                        self._warm(base)
                    r = self.session.get(f"{base}{path}", params=params, timeout=self.timeout)
                    if r.status_code == 200 and r.text.strip().startswith("{"):
                        self.base = base
                        return r.json()
                    errors.append(f"{base}: HTTP {r.status_code}")
                    self._warm(base)  # refresh cookies, retry once
                    time.sleep(1)
                except Exception as e:  # network / blocked
                    errors.append(f"{base}: {type(e).__name__}: {e}")
                    break
        raise NSEError("NSE request failed. " + " | ".join(errors[-4:]) +
                       ". NSE often blocks cloud servers: run on your own PC/phone, "
                       "or download the option-chain CSV from nseindia and use --csv.")

    def expiries(self, symbol: str) -> list[date]:
        data = self._get_json("/api/option-chain-contract-info", {"symbol": symbol.upper()})
        raw = data.get("expiryDates") or data.get("records", {}).get("expiryDates") or []
        return sorted(parse_expiry(e) for e in raw)

    def chain(self, symbol: str, expiry: Optional[date] = None, is_index: bool = True) -> OptionChain:
        exps = self.expiries(symbol)
        if not exps:
            raise NSEError(f"NSE returned no expiries for {symbol}.")
        expiry = expiry or exps[0]
        data = self._get_json("/api/option-chain-v3", {
            "type": "Indices" if is_index else "Equity",
            "symbol": symbol.upper(),
            "expiry": expiry.strftime(EXPIRY_FMT),
        })
        if self.cache_dir:
            os.makedirs(self.cache_dir, exist_ok=True)
            fn = os.path.join(self.cache_dir, f"{symbol.upper()}_{expiry.isoformat()}_{datetime.now():%Y%m%d_%H%M}.json")
            with open(fn, "w", encoding="utf-8") as f:
                json.dump(data, f)
        ch = parse_chain_json(data, symbol, expiry)
        ch.all_expiries = exps
        ch.source = "nse-live"
        return ch

    def vix_history(self, start: date, end: date) -> list[float]:
        """India VIX daily closes (oldest first), from NSE."""
        data = self._get_json("/api/historicalOR/vixhistory", {
            "from": start.strftime("%d-%m-%Y"), "to": end.strftime("%d-%m-%Y")})
        rows = data.get("data", [])
        rows = sorted(rows, key=lambda r: datetime.strptime(r["EOD_TIMESTAMP"], "%d-%b-%Y"))
        return [float(r["EOD_CLOSE_INDEX_VAL"]) for r in rows]
