"""Groww Trade API (official) - option chain, expiries, automatic login.

Learned from the official `growwapi` SDK (v1.5.0) and developerJai/groww-mcp:
  base           https://api.groww.in/v1
  login          POST /token/api/access  {"key_type": "totp", "totp": "123456"}  (Bearer <TOTP API key>)
  expiries       GET  /historical/expiries?exchange=NSE&underlying_symbol=NIFTY&year=2026&month=12
  option chain   GET  /option-chain/exchange/NSE/underlying/NIFTY?expiry_date=2026-12-15
  response       {"status": "SUCCESS", "payload": {"underlying_ltp": ..., "strikes": {"26000": {"CE": {...}, "PE": {...}}}}}
Tokens expire every day at 6 AM IST; with a TOTP key the agent logs in again
by itself, so nothing is manual. The option chain needs Groww's Live Data
subscription (Groww app -> Settings -> Trading APIs).

The response parser accepts small field-name differences, because the
exact schema could not be checked against a live account while building.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Optional

from .models import Leg, OptionChain, StrikeRow

BASE = "https://api.groww.in/v1"


class GrowwError(RuntimeError):
    pass


def totp_now(secret_b32: str, at: Optional[float] = None, step: int = 30, digits: int = 6) -> str:
    """RFC 6238 TOTP (SHA-1), same as authenticator apps."""
    key = base64.b32decode(secret_b32.replace(" ", "").upper() + "=" * (-len(secret_b32.replace(" ", "")) % 8))
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def _headers(token: str) -> dict:
    return {"x-request-id": str(uuid.uuid4()), "Authorization": "Bearer " + token,
            "Content-Type": "application/json", "Accept": "application/json",
            "x-client-id": "growwapi", "x-api-version": "1.0"}


def _num(v: Any) -> float:
    try:
        return float(v) if v not in (None, "", "-") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _first(d: dict, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


def _leg(d: Optional[dict]) -> Leg:
    if not d:
        return Leg()
    gk = d.get("greeks") or {}
    iv = _num(_first(gk, "iv", "implied_volatility") or _first(d, "iv", "implied_volatility"))
    if 0 < iv < 3:          # given as a fraction
        iv *= 100
    oi = _num(_first(d, "open_interest", "oi", "openInterest"))
    prev_oi = _first(d, "previous_open_interest", "prev_open_interest", "prev_oi")
    chg_oi = _num(_first(d, "oi_change", "change_in_oi", "changeinOpenInterest")) or \
        (oi - _num(prev_oi) if prev_oi is not None else 0.0)
    ltp = _num(_first(d, "ltp", "last_price", "lastPrice"))
    change = _num(_first(d, "day_change", "change", "net_change"))
    if not change and _first(d, "close", "prev_close", "close_price") is not None:
        change = ltp - _num(_first(d, "close", "prev_close", "close_price"))
    return Leg(ltp=ltp, oi=oi, chg_oi=chg_oi, volume=_num(_first(d, "volume", "total_traded_volume")), iv=iv,
               change=change, bid=_num(_first(d, "bid_price", "best_bid_price", "bid")),
               ask=_num(_first(d, "ask_price", "offer_price", "best_ask_price", "ask")))


def parse_chain(resp: dict, symbol: str, expiry: date) -> OptionChain:
    p = resp.get("payload", resp) if isinstance(resp, dict) else {}
    spot = _num(_first(p, "underlying_ltp", "underlying_price", "spot_price"))
    strikes = p.get("strikes") or p.get("option_chain") or p.get("data") or {}
    rows = []
    items = strikes.items() if isinstance(strikes, dict) else ((s.get("strike_price") or s.get("strike"), s) for s in strikes)
    for k, v in items:
        k = _num(k)
        if k <= 0 or not isinstance(v, dict):
            continue
        rows.append(StrikeRow(k, ce=_leg(v.get("CE") or v.get("ce") or v.get("call_options")),
                              pe=_leg(v.get("PE") or v.get("pe") or v.get("put_options"))))
    if not rows:
        raise GrowwError("Groww returned an option chain with no strikes (check the Live Data subscription).")
    return OptionChain(symbol=symbol.upper(), spot=spot, expiry=expiry, rows=rows, source="groww-api")


def _dates_in(obj) -> list[date]:
    out = []
    if isinstance(obj, str):
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
            try:
                out.append(datetime.strptime(obj[:11].strip(), fmt).date())
                break
            except ValueError:
                pass
    elif isinstance(obj, dict):
        for v in obj.values():
            out += _dates_in(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _dates_in(v)
    return out


class GrowwClient:
    """Configured when GROWW_TOTP_KEY + GROWW_TOTP_SECRET (best: fully automatic)
    or GROWW_ACCESS_TOKEN (expires 6 AM daily) are set in the environment or secrets file."""

    def __init__(self, secrets: dict, cache_dir: str, timeout: float = 12.0):
        import requests
        self.rq = requests
        self.s = secrets
        self.cache = os.path.join(cache_dir, "groww_token.json")
        self.timeout = timeout
        self._token: Optional[str] = None

    @staticmethod
    def configured(secrets: dict) -> bool:
        return bool((secrets.get("GROWW_TOTP_KEY") and secrets.get("GROWW_TOTP_SECRET")) or secrets.get("GROWW_ACCESS_TOKEN"))

    # ---- auth
    def _fresh_enough(self, created: float) -> bool:
        now = datetime.now()
        # tokens die at 06:00 India time; local clock assumed India time
        cutoff = now.replace(hour=6, minute=0, second=0, microsecond=0)
        if now < cutoff:
            cutoff -= timedelta(days=1)
        return datetime.fromtimestamp(created) > cutoff

    def token(self, force: bool = False) -> str:
        if self._token and not force:
            return self._token
        if not force and os.path.isfile(self.cache):
            try:
                c = json.load(open(self.cache))
                if self._fresh_enough(c["created"]):
                    self._token = c["token"]
                    return self._token
            except (OSError, ValueError, KeyError):
                pass
        if self.s.get("GROWW_TOTP_KEY") and self.s.get("GROWW_TOTP_SECRET"):
            r = self.rq.post(f"{BASE}/token/api/access", headers=_headers(self.s["GROWW_TOTP_KEY"]),
                             json={"key_type": "totp", "totp": totp_now(self.s["GROWW_TOTP_SECRET"])}, timeout=self.timeout)
            if not r.ok:
                raise GrowwError(f"Groww login failed (HTTP {r.status_code}): {r.text[:200]}")
            tok = r.json().get("token")
            if not tok:
                raise GrowwError("Groww login gave no token.")
        elif self.s.get("GROWW_ACCESS_TOKEN"):
            tok = self.s["GROWW_ACCESS_TOKEN"]
        else:
            raise GrowwError("Groww is not set up (run: python -m nse_options_agent setup).")
        self._token = tok
        try:
            with open(self.cache, "w") as f:
                json.dump({"token": tok, "created": time.time()}, f)
            os.chmod(self.cache, 0o600)
        except OSError:
            pass
        return tok

    def _get(self, path: str, params: dict) -> dict:
        for attempt in (0, 1):
            r = self.rq.get(f"{BASE}{path}", headers=_headers(self.token(force=attempt == 1)), params=params, timeout=self.timeout)
            if r.status_code == 401 and attempt == 0 and self.s.get("GROWW_TOTP_KEY"):
                continue    # token expired: log in again
            if r.status_code == 403:
                raise GrowwError("Groww refused live data (HTTP 403): the Live Data subscription is needed for option chains.")
            try:
                j = r.json()
            except ValueError:
                raise GrowwError(f"Groww HTTP {r.status_code}: not JSON")
            if not r.ok or j.get("status") == "FAILURE":
                err = j.get("error") or {}
                raise GrowwError(f"Groww HTTP {r.status_code}: {err.get('message') or err or r.text[:200]}")
            return j
        raise GrowwError("Groww authentication failed twice.")

    def expiries(self, symbol: str, today: date) -> list[date]:
        found: set[date] = set()
        for y, m in {(today.year, today.month), ((today.replace(day=1) + timedelta(days=32)).year,
                                                 (today.replace(day=1) + timedelta(days=32)).month)}:
            j = self._get("/historical/expiries", {"exchange": "NSE", "underlying_symbol": symbol.upper(),
                                                   "year": str(y), "month": str(m)})
            found |= set(_dates_in(j.get("payload", j)))
        return sorted(d for d in found if d >= today)

    def chain(self, symbol: str, expiry: date) -> OptionChain:
        j = self._get(f"/option-chain/exchange/NSE/underlying/{symbol.upper()}", {"expiry_date": expiry.isoformat()})
        return parse_chain(j, symbol, expiry)
