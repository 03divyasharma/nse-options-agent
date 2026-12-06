"""Autopilot: scans the watchlist by itself during market hours.

Every `autopilot.interval_min` minutes between `start` and `end` (India time,
Mon-Fri) it fetches each symbol's option chain automatically, decides,
logs a paper trade on a new TRADE signal, checks exits on open paper trades,
and sends a Telegram alert when something changes. It never places real orders.
"""
from __future__ import annotations

import collections
import threading
import traceback
from datetime import datetime, timedelta
from typing import Callable, Optional

from . import journal, report
from .config import data_dir, load_secrets
from .models import to_dict
from .runner import ist_now, run_review, run_signal


def _chain_rows(sig: dict, around: int = 14) -> list[dict]:
    ch = sig["_chain"]
    atm = sig["analysis"]["atm"]
    rows = sorted(ch.rows, key=lambda r: abs(r.strike - atm))[: 2 * around + 1]
    return [{"k": r.strike, "ce_oi": r.ce.oi, "pe_oi": r.pe.oi, "ce_chg": r.ce.chg_oi, "pe_chg": r.pe.chg_oi,
             "ce_ltp": r.ce.ltp, "pe_ltp": r.pe.ltp, "ce_iv": r.ce.iv, "pe_iv": r.pe.iv}
            for r in sorted(rows, key=lambda r: r.strike)]


def signal_payload(sig: dict) -> dict:
    out = to_dict({k: v for k, v in sig.items() if not k.startswith("_")})
    out["chain_rows"] = _chain_rows(sig)
    return out


def _hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


def in_session(cfg: dict, now: datetime) -> bool:
    ap = cfg["autopilot"]
    if now.weekday() >= 5:
        return False
    return _hm(ap["start"]) <= (now.hour, now.minute) <= _hm(ap["end"])


def next_session_start(cfg: dict, now: datetime) -> datetime:
    h, m = _hm(cfg["autopilot"]["start"])
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= now:
        t += timedelta(days=1)
    while t.weekday() >= 5:
        t += timedelta(days=1)
    return t


def _trade_key(sig: dict) -> str:
    if sig.get("decision") != "TRADE" or not sig.get("plan"):
        return "WAIT"
    legs = sig["plan"]["legs"]
    return sig["plan"]["strategy"] + ":" + ",".join(f"{l.action}{l.strike:g}{l.opt_type}" for l in legs)


def _position_text(t: dict) -> str:
    return "; ".join(f"{l['action']} {l['strike']:g} {l['opt_type']} @ {l['price']} x {l['lots']}" for l in t["legs"])


class Autopilot:
    def __init__(self, cfg: dict, clients: Optional[dict] = None,
                 notify: Optional[Callable[[dict, str], object]] = None, clock: Callable[[], datetime] = ist_now,
                 extra_kw: Optional[Callable[[str], dict]] = None):
        self.cfg = cfg
        self.clients = clients
        self.extra_kw = extra_kw
        self.notify = notify
        self.clock = clock
        self.latest: dict[str, dict] = {}          # symbol -> signal payload, or {"error": ...}
        self.events: collections.deque = collections.deque(maxlen=200)
        self.last_run: Optional[str] = None
        self.next_run: Optional[str] = None
        self.busy = False
        self._last_key: dict[str, str] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------ helpers
    def _event(self, now: datetime, kind: str, symbol: str, text: str, alert: bool = False) -> None:
        self.events.appendleft({"t": now.isoformat(timespec="minutes"), "kind": kind, "symbol": symbol, "text": text})
        if alert and self.notify:
            try:
                self.notify(self.cfg, text)
            except Exception:
                traceback.print_exc()

    def _kw(self, now: datetime, sym: str) -> dict:
        kw = {"now": now, "clients": self.clients}
        if self.extra_kw:
            kw.update(self.extra_kw(sym))
        return kw

    # ------------------------------------------------------------- one pass
    def cycle(self, now: Optional[datetime] = None) -> dict:
        with self._lock:
            self.busy = True
            try:
                return self._cycle(now or self.clock())
            finally:
                self.busy = False

    def _cycle(self, now: datetime) -> dict:
        cfg = self.cfg
        ap = cfg["autopilot"]
        ddir = data_dir(cfg)
        for sym in ap["watchlist"]:
            sym = sym.upper()
            try:
                sig = run_signal(cfg, sym, **self._kw(now, sym))
            except Exception as e:
                msg = str(e)[:300]
                if self.latest.get(sym, {}).get("error") != msg:
                    self._event(now, "error", sym, f"{sym}: no data - {msg}")
                self.latest[sym] = {"symbol": sym, "error": msg, "time": now.isoformat(timespec="minutes")}
                continue
            self.latest[sym] = signal_payload(sig)
            key = _trade_key(sig)
            prev = self._last_key.get(sym)
            changed = prev != key
            self._last_key[sym] = key
            if sig["decision"] == "TRADE":
                if changed:
                    text = report.format_signal(sig, short=True)
                    if ap.get("auto_paper", True) and not journal.open_trades(ddir, sym):
                        t = journal.open_trade(ddir, sig)
                        text += f"\n(Paper trade {t['id']} opened automatically)"
                    self._event(now, "trade", sym, text, alert=True)
            elif prev not in (None, "WAIT"):
                self._event(now, "wait", sym, f"{sym}: earlier signal gone, now WAIT - "
                            f"{'; '.join(sig.get('why_wait') or [])[:200]}")
            self._mark(sym, now)
        self.last_run = now.isoformat(timespec="minutes")
        return self.state()

    def _mark(self, sym: str, now: datetime) -> None:
        ddir = data_dir(self.cfg)
        for t in journal.open_trades(ddir, sym):
            try:
                rev, sig = run_review(self.cfg, sym, _position_text(t), expiry=t["expiry"], **self._kw(now, sym))
            except Exception as e:
                self._event(now, "error", sym, f"{t['id']}: exit check failed - {str(e)[:200]}")
                continue
            when = now.isoformat(timespec="minutes")
            prev = (t.get("last_mark") or {}).get("action")
            if rev["action"] == "EXIT":
                journal.close_trade(ddir, t["id"], rev, when)
                self._event(now, "exit", sym, f"PAPER {t['id']} CLOSED (P&L Rs {rev['pnl_total']:,.0f})\n"
                            + report.format_review(rev, sig), alert=True)
            else:
                journal.update_mark(ddir, t["id"], rev, when)
                if rev["action"] != "HOLD" and rev["action"] != prev:
                    self._event(now, "review", sym, f"PAPER {t['id']}: {rev['action']}\n"
                                + report.format_review(rev, sig), alert=True)

    # --------------------------------------------------------- background
    def state(self) -> dict:
        now = self.clock()
        ap = self.cfg["autopilot"]
        return {"now": now.isoformat(timespec="minutes"), "in_session": in_session(self.cfg, now),
                "running": bool(self._thread and self._thread.is_alive()), "busy": self.busy,
                "last_run": self.last_run, "next_run": self.next_run,
                "watchlist": [s.upper() for s in ap["watchlist"]], "interval_min": ap["interval_min"],
                "auto_paper": ap.get("auto_paper", True),
                "signals": [self.latest[s.upper()] for s in ap["watchlist"] if s.upper() in self.latest],
                "events": list(self.events)[:60]}

    def refresh_now(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="autopilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        first = True
        while not self._stop.is_set():
            now = self.clock()
            forced = self._wake.is_set()
            self._wake.clear()
            if first or forced or in_session(self.cfg, now):
                try:
                    self.cycle(now)
                except Exception:
                    traceback.print_exc()
            first = False
            now = self.clock()
            if in_session(self.cfg, now):
                nxt = now + timedelta(minutes=max(1, int(self.cfg["autopilot"]["interval_min"])))
            else:
                nxt = next_session_start(self.cfg, now)
            self.next_run = nxt.isoformat(timespec="minutes")
            self._wake.wait(timeout=max(5.0, (nxt - now).total_seconds()))


def telegram_notifier(cfg: dict) -> Optional[Callable]:
    """Returns a sender if Telegram is set up, else None."""
    s = load_secrets(cfg)
    if not (s.get("TELEGRAM_BOT_TOKEN") and s.get("TELEGRAM_CHAT_ID")):
        return None
    from .bot import send
    return send
