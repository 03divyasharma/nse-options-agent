"""Glue: load data -> analyse -> decide. Used by the CLI, the bot and the skill."""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from . import analytics, engine, history, journal
from .config import data_dir, symbol_spec
from .data_csv import load_nse_csv
from .data_nse import NSEClient, parse_chain_json, parse_expiry
from .models import OptionChain
from .review import parse_position, review_position


def ist_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    except Exception:
        return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).replace(tzinfo=None)


def _to_date(x) -> Optional[date]:
    if x is None or isinstance(x, date):
        return x
    return parse_expiry(str(x))


def load_chain(cfg: dict, symbol: str, *, csv: Optional[str] = None, json_path: Optional[str] = None,
               expiry=None, spot: Optional[float] = None, now: Optional[datetime] = None,
               client: Optional[NSEClient] = None) -> tuple[OptionChain, list[str]]:
    now = now or ist_now()
    expiry = _to_date(expiry)
    notes: list[str] = []
    spec = symbol_spec(cfg, symbol)
    if csv:
        if not expiry:
            raise ValueError("--expiry is required with --csv (the NSE CSV has no expiry date in it)")
        ch = load_nse_csv(csv, symbol, expiry, spot)
    elif json_path:
        with open(json_path, encoding="utf-8") as f:
            ch = parse_chain_json(json.load(f), symbol, expiry)
        if spot:
            ch.spot = spot
    else:
        client = client or NSEClient(cfg["nse_domains"], cache_dir=os.path.join(data_dir(cfg), "chains"))
        if not expiry:
            exps = client.expiries(symbol)
            ok = [e for e in exps if analytics.time_to_expiry(e, now)[1] >= cfg["min_dte_buy"]]
            expiry = ok[0] if ok else exps[0]
            if exps and expiry != exps[0]:
                notes.append(f"Skipped nearest expiry {exps[0]} (< {cfg['min_dte_buy']} days left); using {expiry}.")
        ch = client.chain(symbol, expiry, is_index=spec["is_index"])
    if len(ch.rows) < 5:
        raise ValueError(f"Option chain has only {len(ch.rows)} strike(s) - data incomplete, cannot analyse.")
    if not ch.spot:
        raise ValueError("Spot price unknown - pass --spot")
    if "estimated" in ch.source:
        notes.append(f"Spot estimated at {ch.spot:.1f} from put-call parity (pass --spot for exact).")
    return ch, notes


def load_context(cfg: dict, symbol: str, *, history_csv: Optional[str] = None, vix_csv: Optional[str] = None,
                 offline: bool = False, client=None) -> tuple[dict, list[float], list[str]]:
    from .technicals import trend_view
    spec = symbol_spec(cfg, symbol)
    notes = []
    if offline and not history_csv:
        candles, hn = [], "price history skipped (offline)"
    else:
        candles, hn = history.get_history(None if offline else spec.get("yahoo"), history_csv)
    if offline and not vix_csv:
        vix, vn = [], "VIX skipped (offline)"
    else:
        vix, vn = history.get_vix(vix_csv, None if offline else client)
    notes += [hn, vn]
    return trend_view(candles), vix, notes


def run_signal(cfg: dict, symbol: str, *, csv=None, json_path=None, expiry=None, spot=None,
               history_csv=None, vix_csv=None, now: Optional[datetime] = None, offline=False,
               log: bool = True) -> dict:
    now = now or ist_now()
    symbol = symbol.upper()
    spec = symbol_spec(cfg, symbol)
    ch, n1 = load_chain(cfg, symbol, csv=csv, json_path=json_path, expiry=expiry, spot=spot, now=now)
    trend, vix, n2 = load_context(cfg, symbol, history_csv=history_csv, vix_csv=vix_csv, offline=offline)
    a = analytics.analyse_chain(ch, now, cfg, spec["lot_size"])
    sig = engine.make_signal(ch, a, trend, vix, cfg, spec["lot_size"], now, notes=n1)
    sig["trend"] = trend
    sig["data_notes"] = n2
    sig["_chain"] = ch
    if log:
        try:
            journal.log_signal(data_dir(cfg), sig)
        except OSError:
            pass
    return sig


def run_review(cfg: dict, symbol: str, position: str, **kw) -> tuple[dict, dict]:
    legs = parse_position(position)
    sig = run_signal(cfg, symbol, log=False, **kw)
    rev = review_position(legs, sig["_chain"], sig["analysis"], sig["view"], cfg, sig["lot_size"])
    rev["legs"] = [l.label() + f" x{l.lots}" for l in legs]
    return rev, sig
