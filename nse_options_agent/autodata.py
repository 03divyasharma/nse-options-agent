"""Automatic option-chain data: no files to upload.

Order: Groww official API (if set up) -> NSE website -> last good copy (marked stale).
Also fills "change in OI" from our own snapshots when a source does not give it
(base = last snapshot of the previous session, else the first one today).
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from typing import Optional

from . import analytics
from .config import data_dir, load_secrets, symbol_spec
from .data_groww import GrowwClient
from .data_nse import NSEClient
from .models import Leg, OptionChain, StrikeRow

STALE_LIMIT = timedelta(days=4)


def _snap_path(cfg, symbol, expiry) -> str:
    d = os.path.join(data_dir(cfg), "snapshots")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{symbol.upper()}_{expiry.isoformat()}.json")


def _compact(ch: OptionChain, now: datetime) -> dict:
    return {"t": now.isoformat(timespec="minutes"), "spot": ch.spot,
            "rows": {f"{r.strike:g}": [r.ce.oi, r.pe.oi, r.ce.ltp, r.pe.ltp] for r in ch.rows}}


def record_and_fill(cfg: dict, ch: OptionChain, now: datetime) -> Optional[str]:
    """Save a snapshot; if the chain lacks OI change / price change, compute it. Returns a note."""
    p = _snap_path(cfg, ch.symbol, ch.expiry)
    try:
        st = json.load(open(p))
    except (OSError, ValueError):
        st = {}
    snap = _compact(ch, now)
    last = st.get("last")
    if last and last["t"][:10] < snap["t"][:10]:
        st["base"] = last                       # yesterday's close becomes today's base
        st["first_today"] = snap
    st.setdefault("first_today", snap)
    st["last"] = snap
    with open(p, "w") as f:
        json.dump(st, f)

    has_chg = any(r.ce.chg_oi or r.pe.chg_oi for r in ch.rows)
    has_px = any(r.ce.change or r.pe.change for r in ch.rows)
    if has_chg and has_px:
        return None
    base = st.get("base") or (st["first_today"] if st["first_today"]["t"] != snap["t"] else None)
    if not base:
        return "OI change not available yet (first snapshot of the day) - OI-flow analysts are skipped this round."
    for r in ch.rows:
        b = base["rows"].get(f"{r.strike:g}")
        if not b:
            continue
        if not has_chg:
            r.ce.chg_oi, r.pe.chg_oi = r.ce.oi - b[0], r.pe.oi - b[1]
        if not has_px:
            r.ce.change, r.pe.change = r.ce.ltp - b[2], r.pe.ltp - b[3]
    return f"OI change computed against snapshot of {base['t'].replace('T', ' ')}."


def _cache_path(cfg, symbol) -> str:
    d = os.path.join(data_dir(cfg), "cache")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{symbol.upper()}_latest.json")


def save_last_good(cfg, ch: OptionChain, now: datetime) -> None:
    rows = [[r.strike, *[getattr(r.ce, f) for f in Leg.__dataclass_fields__], *[getattr(r.pe, f) for f in Leg.__dataclass_fields__]]
            for r in ch.rows]
    with open(_cache_path(cfg, ch.symbol), "w") as f:
        json.dump({"t": now.isoformat(timespec="minutes"), "symbol": ch.symbol, "spot": ch.spot,
                   "expiry": ch.expiry.isoformat(), "source": ch.source, "rows": rows}, f)


def load_last_good(cfg, symbol: str, now: datetime) -> Optional[OptionChain]:
    try:
        c = json.load(open(_cache_path(cfg, symbol)))
    except (OSError, ValueError):
        return None
    t = datetime.fromisoformat(c["t"])
    exp = date.fromisoformat(c["expiry"])
    if now - t > STALE_LIMIT or exp < now.date():
        return None
    f = list(Leg.__dataclass_fields__)
    n = len(f)
    rows = [StrikeRow(r[0], Leg(*r[1:1 + n]), Leg(*r[1 + n:1 + 2 * n])) for r in c["rows"]]
    return OptionChain(symbol=symbol.upper(), spot=c["spot"], expiry=exp, rows=rows,
                       source=f"STALE copy from {c['t'].replace('T', ' ')} ({c['source']})")


def _pick_expiry(exps: list[date], now: datetime, cfg: dict, notes: list) -> date:
    ok = [e for e in exps if analytics.time_to_expiry(e, now)[1] >= cfg["min_dte_buy"]]
    exp = ok[0] if ok else exps[0]
    if exp != exps[0]:
        notes.append(f"Skipped nearest expiry {exps[0]} (< {cfg['min_dte_buy']} days left); using {exp}.")
    return exp


def auto_chain(cfg: dict, symbol: str, now: datetime, expiry: Optional[date] = None,
               clients: Optional[dict] = None) -> tuple[OptionChain, list[str]]:
    """Fetch automatically. `clients` lets tests inject fake sources."""
    notes: list[str] = []
    errors: list[str] = []
    secrets = load_secrets(cfg)
    clients = clients or {}
    spec = symbol_spec(cfg, symbol)
    for src in cfg.get("data_sources", ["groww", "nse"]):
        try:
            if src == "groww":
                cl = clients.get("groww")
                if cl is None:
                    if not GrowwClient.configured(secrets):
                        continue
                    cl = GrowwClient(secrets, data_dir(cfg))
                exp = expiry or _pick_expiry(cl.expiries(symbol, now.date()), now, cfg, notes)
                ch = cl.chain(symbol, exp)
            elif src == "nse":
                cl = clients.get("nse") or NSEClient(cfg["nse_domains"], cache_dir=None)
                exp = expiry or _pick_expiry(cl.expiries(symbol), now, cfg, notes)
                ch = cl.chain(symbol, exp, is_index=spec["is_index"])
            else:
                continue
            if len(ch.rows) < 5 or not ch.spot:
                raise RuntimeError("incomplete chain")
            n = record_and_fill(cfg, ch, now)
            if n:
                notes.append(n)
            save_last_good(cfg, ch, now)
            if errors:
                notes.append("Fell back after: " + " | ".join(errors))
            return ch, notes
        except Exception as e:
            errors.append(f"{src}: {str(e)[:160]}")
    cached = load_last_good(cfg, symbol, now)
    if cached:
        notes.append("Live sources failed (" + " | ".join(errors) + "). Using the last good copy - "
                     "do not trade on stale prices.")
        return cached, notes
    hint = "" if GrowwClient.configured(secrets) else \
        " Tip: connect Groww's official API (python -m nse_options_agent setup) for reliable data."
    raise RuntimeError("No live option-chain data. " + " | ".join(errors or ["no source configured"]) + "." + hint)
