"""Publish the desk as static files, so the hosted page works on any phone.

A scheduled GitHub workflow runs `python -m nse_options_agent publish --out site`
every few minutes. Each run does one autopilot pass (fetch option chains,
decide, paper-trade, check exits) and writes:
  site/state.json   what the dashboard shows (same shape as the local /api/state)
  site/data/        the autopilot's memory between runs: paper trades, last-good
                    option chains, OI snapshots. Public, so it never holds keys.
Outside market hours it does nothing, except one last pass after the close so
the page shows the closing prices. It never places orders, and it uses only the
free NSE website (no Groww keys: secrets must never reach a public repo).
"""
from __future__ import annotations

import collections
import json
import os
from datetime import datetime, timedelta
from typing import Callable, Optional

from .autopilot import Autopilot, in_session, next_session_start
from .runner import ist_now
from .web import paper_payload, settings_payload

STATE = "state.json"
MEMORY = "pilot.json"      # autopilot memory inside data/
KEEP_SIGNAL_LINES = 3000


MARKET_CLOSE = (15, 30)     # NSE closing time, IST


def _close(now: datetime) -> datetime:
    return now.replace(hour=MARKET_CLOSE[0], minute=MARKET_CLOSE[1], second=0, microsecond=0)


def due(cfg: dict, now: datetime, last_run: Optional[str]) -> bool:
    """Run during market hours, plus once after the close (and on the very first run)."""
    if last_run is None or in_session(cfg, now):
        return True
    if now.weekday() >= 5:
        return False
    close = _close(now)
    return now > close and datetime.fromisoformat(last_run) < close


def _read(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, default=str, separators=(",", ":"))
    os.replace(tmp, path)


def _trim_signal_log(ddir: str) -> None:
    p = os.path.join(ddir, "signals.jsonl")
    try:
        with open(p, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    if len(lines) > KEEP_SIGNAL_LINES:
        with open(p, "w", encoding="utf-8") as f:
            f.writelines(lines[-KEEP_SIGNAL_LINES:])


def publish(cfg: dict, out_dir: str, force: bool = False, clients: Optional[dict] = None,
            clock: Callable[[], datetime] = ist_now, extra_kw: Optional[Callable[[str], dict]] = None) -> dict:
    """One autopilot pass written to out_dir. Returns {"ran": bool, "state": dict | None}."""
    ddir = os.path.join(out_dir, "data")
    os.makedirs(ddir, exist_ok=True)
    if os.path.exists(os.path.join(ddir, "secrets.json")):
        raise SystemExit("Refusing to publish: a secrets.json is inside the public folder.")
    cfg["data_dir"] = ddir
    cfg["data_sources"] = ["nse"]          # never Groww here: its keys must not be on a public server
    cfg.pop("telegram", None)

    now = clock()
    mem = _read(os.path.join(ddir, MEMORY), {})
    if not force and not due(cfg, now, mem.get("last_run")):
        return {"ran": False, "state": None}

    pilot = Autopilot(cfg, clients=clients, clock=lambda: now, extra_kw=extra_kw)
    pilot.latest = {s["symbol"]: s for s in mem.get("latest", [])}
    pilot._last_key = dict(mem.get("last_key", {}))
    pilot.events = collections.deque(mem.get("events", []), maxlen=200)
    live = in_session(cfg, now)
    paper = cfg["autopilot"].get("auto_paper", True)
    if not live:   # after the close: show prices, but open no practice trade on closing quotes
        cfg["autopilot"]["auto_paper"] = False
        pilot._mark = lambda sym, now: None
    pilot.cycle(now)
    if not live:
        cfg["autopilot"]["auto_paper"] = paper
        pilot._last_key = dict(mem.get("last_key", {}))   # so the same idea still counts as new at the open

    ap = cfg["autopilot"]
    if in_session(cfg, now):
        nxt = now + timedelta(minutes=max(1, int(ap["interval_min"])))
    else:
        nxt = next_session_start(cfg, now)
    pilot.next_run = nxt.isoformat(timespec="minutes")

    st = pilot.state()
    st["running"] = True
    st["hosted"] = True
    st["session"] = {"start": ap["start"], "end": ap["end"], "tz": "Asia/Kolkata"}
    st["published_at"] = now.isoformat(timespec="seconds")
    st["paper"] = paper_payload(cfg)
    st["settings"] = settings_payload(cfg)

    _write(os.path.join(ddir, MEMORY), {"last_run": pilot.last_run, "latest": list(pilot.latest.values()),
                                        "last_key": pilot._last_key, "events": list(pilot.events)})
    _trim_signal_log(ddir)
    _write(os.path.join(out_dir, STATE), st)
    return {"ran": True, "state": st}
