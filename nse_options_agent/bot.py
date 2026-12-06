"""Telegram ALERT bot: the autopilot's scans pushed to your phone, plus commands.

It NEVER places orders. You read the alert and decide; place the order
yourself in your broker app. (SEBI's retail-algo rules from 1 Apr 2026 need
broker-registered algos, static IP and exchange algo-IDs for automated
API orders - out of scope for a personal tool.)

Commands in Telegram:
  /signal NIFTY            fresh signal
  /review NIFTY BUY 26200 CE @ 140 x 1     should I exit?
  /paper                   open paper trades     /stats   paper results
  /help
"""
from __future__ import annotations

import os
import time
import traceback

from . import journal, report
from .config import data_dir, load_secrets
from .runner import ist_now, run_review, run_signal


def _tg(cfg):
    s = load_secrets(cfg)
    return s.get("TELEGRAM_BOT_TOKEN", ""), s.get("TELEGRAM_CHAT_ID", "")


def send(cfg: dict, text: str) -> bool:
    token, chat = _tg(cfg)
    if not token or not chat:
        print(text + "\n")
        return False
    import requests
    ok = True
    for i in range(0, len(text), 3900):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                              json={"chat_id": chat, "text": text[i:i + 3900]}, timeout=15)
            ok = ok and r.ok
        except Exception as e:
            print(f"Telegram send failed: {e}")
            ok = False
    return ok


def mark_paper_trades(cfg: dict, symbol: str, **kw) -> list[str]:
    ddir = data_dir(cfg)
    msgs = []
    now = kw.get("now") or ist_now()
    for t in journal.open_trades(ddir, symbol):
        pos = "; ".join(f"{l['action']} {l['strike']:g} {l['opt_type']} @ {l['price']} x {l['lots']}" for l in t["legs"])
        args = dict(kw)
        args["expiry"] = args.get("expiry") or t["expiry"]
        try:
            rev, sig = run_review(cfg, t["symbol"], pos, **args)
        except Exception as e:
            msgs.append(f"{t['id']}: could not review ({e})")
            continue
        when = now.isoformat(timespec="minutes")
        if rev["action"] == "EXIT":
            journal.close_trade(ddir, t["id"], rev, when)
            msgs.append(f"PAPER {t['id']} CLOSED\n" + report.format_review(rev, sig))
        else:
            journal.update_mark(ddir, t["id"], rev, when)
            msgs.append(f"PAPER {t['id']}\n" + report.format_review(rev, sig))
    return msgs


def scan(cfg: dict) -> list[str]:
    """One autopilot pass over the watchlist; returns the alert texts."""
    from .autopilot import Autopilot
    ap = Autopilot(cfg)
    ap.cycle()
    return [e["text"] for e in reversed(ap.events) if e["kind"] in ("trade", "exit", "review", "error")]


def handle(cfg: dict, text: str) -> str:
    parts = text.strip().split(maxsplit=2)
    cmd = parts[0].split("@")[0].lower()
    try:
        if cmd == "/signal":
            sym = parts[1] if len(parts) > 1 else cfg["autopilot"]["watchlist"][0]
            return report.format_signal(run_signal(cfg, sym), short=True)
        if cmd == "/review":
            if len(parts) < 3:
                return "Usage: /review NIFTY BUY 26200 CE @ 140 x 1"
            rev, sig = run_review(cfg, parts[1], parts[2])
            return report.format_review(rev, sig)
        if cmd == "/paper":
            ts = journal.open_trades(data_dir(cfg))
            return "\n".join(f"{t['id']} {t['symbol']} {t['strategy']} exp {t['expiry']} "
                             f"P&L {t.get('last_mark', {}).get('pnl', '-')}" for t in ts) or "No open paper trades."
        if cmd == "/stats":
            s = journal.stats(data_dir(cfg))
            return "\n".join(f"{k}: {v}" for k, v in s.items())
    except Exception as e:
        return f"Error: {e}"
    return __doc__.split("Commands in Telegram:")[1].strip()


def run_bot(cfg: dict, once: bool = False) -> int:
    if once:
        for m in scan(cfg):
            send(cfg, m)
        return 0
    token, chat = _tg(cfg)
    if not token or not chat:
        print("Telegram is not set up. Run: python -m nse_options_agent setup")
        return 2
    import requests
    from .autopilot import Autopilot
    pilot = Autopilot(cfg, notify=send)
    pilot.start()
    send(cfg, "NSE options autopilot started: scans every "
         f"{cfg['autopilot']['interval_min']} min in market hours. Alerts only - it never places orders. /help")
    offset = None
    while True:
        try:
            r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                             params={"timeout": 25, "offset": offset}, timeout=35).json()
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                if str(msg.get("chat", {}).get("id")) != str(chat):
                    continue   # ignore strangers
                if (msg.get("text") or "").startswith("/"):
                    send(cfg, handle(cfg, msg["text"]))
        except KeyboardInterrupt:
            pilot.stop()
            return 0
        except Exception:
            traceback.print_exc()
            time.sleep(10)
