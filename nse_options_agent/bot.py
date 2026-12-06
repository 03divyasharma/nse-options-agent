"""Telegram ALERT bot: scheduled scans + on-demand commands.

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
from datetime import datetime

from . import journal, report
from .config import data_dir
from .runner import ist_now, run_review, run_signal


def _tg(cfg):
    t = cfg["telegram"]
    return os.environ.get(t["token_env"], ""), os.environ.get(t["chat_id_env"], "")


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
    out = []
    for sym in cfg["telegram"]["watchlist"]:
        try:
            sig = run_signal(cfg, sym)
        except Exception as e:
            out.append(f"{sym}: data error - {e}")
            continue
        if sig["decision"] == "TRADE":
            msg = report.format_signal(sig, short=True)
            if cfg["telegram"].get("auto_paper", True):
                t = journal.open_trade(data_dir(cfg), sig)
                msg += f"\n(Logged as paper trade {t['id']})"
            out.append(msg)
        elif cfg["telegram"].get("send_wait_signals"):
            out.append(report.format_signal(sig, short=True))
        try:
            out += [m for m in mark_paper_trades(cfg, sym) if "CLOSED" in m or "BOOK" in m]
        except Exception as e:
            out.append(f"{sym}: paper review error - {e}")
    return out


def handle(cfg: dict, text: str) -> str:
    parts = text.strip().split(maxsplit=2)
    cmd = parts[0].split("@")[0].lower()
    try:
        if cmd == "/signal":
            sym = parts[1] if len(parts) > 1 else cfg["telegram"]["watchlist"][0]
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
        print("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID environment variables first.")
        return 2
    import requests
    send(cfg, "NSE options alert bot started. Alerts only - it never places orders. /help")
    done: set[str] = set()
    offset = None
    while True:
        try:
            now = ist_now()
            key_day = now.strftime("%Y-%m-%d")
            if now.weekday() < 5:
                for hhmm in cfg["telegram"]["alert_times"]:
                    k = f"{key_day} {hhmm}"
                    if k not in done and now.strftime("%H:%M") >= hhmm:
                        done.add(k)
                        if now.strftime("%H:%M") <= _plus(hhmm, 20):   # skip stale slots after a restart
                            for m in scan(cfg):
                                send(cfg, m)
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
            return 0
        except Exception:
            traceback.print_exc()
            time.sleep(10)


def _plus(hhmm: str, minutes: int) -> str:
    h, m = map(int, hhmm.split(":"))
    t = h * 60 + m + minutes
    return f"{t // 60:02d}:{t % 60:02d}"
