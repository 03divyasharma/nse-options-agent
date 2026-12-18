"""Command line.

  python -m nse_options_agent setup           # one time: capital, Groww API keys, Telegram
  python -m nse_options_agent start           # dashboard + autopilot (fully automatic)
  python -m nse_options_agent signal NIFTY                    # one signal now, data fetched automatically
  python -m nse_options_agent signal NIFTY --csv chain.csv --expiry 2026-12-08 --spot 26150
  python -m nse_options_agent review NIFTY --position "BUY 26200 CE @ 140 x 1"
  python -m nse_options_agent paper list|stats|mark NIFTY
  python -m nse_options_agent bot             # Telegram alerts (signals only)
  python -m nse_options_agent demo            # bundled sample data, no internet
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

from . import journal, report
from .config import data_dir, load_config
from .runner import ist_now, run_review, run_signal

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = next((d for d in (os.path.join(os.path.dirname(HERE), "samples"),               # repo layout
                             os.path.join(os.path.dirname(os.path.dirname(HERE)), "samples"))  # skill layout
                if os.path.isdir(d)), os.path.join(os.path.dirname(HERE), "samples"))


def _data_args(p, symbol_required=True):
    p.add_argument("symbol", nargs=None if symbol_required else "?",
                   help="NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY or an F&O stock")
    p.add_argument("--csv", help="option chain CSV downloaded from nseindia.com")
    p.add_argument("--json", dest="json_path", help="option chain JSON saved from NSE")
    p.add_argument("--expiry", help="expiry date, e.g. 2026-12-08 or 08-Dec-2026")
    p.add_argument("--spot", type=float, help="index/stock price (needed only for CSV if you want it exact)")
    p.add_argument("--history", dest="history_csv", help="daily OHLC CSV of the underlying")
    p.add_argument("--vix", dest="vix_csv", help="daily India VIX CSV")
    p.add_argument("--now", help="pretend time 'YYYY-MM-DD HH:MM' (India time) for testing")
    p.add_argument("--offline", action="store_true", help="do not fetch Yahoo/NSE history")


def _kw(args):
    return dict(csv=args.csv, json_path=args.json_path, expiry=args.expiry, spot=args.spot,
                history_csv=args.history_csv, vix_csv=args.vix_csv, offline=args.offline,
                now=datetime.strptime(args.now, "%Y-%m-%d %H:%M") if args.now else None)


def main(argv=None):
    from .data_nse import NSEError
    try:
        return _main(argv)
    except (NSEError, ValueError, FileNotFoundError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


def _main(argv=None):
    ap = argparse.ArgumentParser(prog="nse-options-agent", description="NSE options: when to buy, when to sell.")
    ap.add_argument("--config", help="path to config.json")
    ap.add_argument("--capital", type=float, help="your trading capital in Rs (overrides config)")
    ap.add_argument("--risk-pct", type=float, help="max loss per trade, %% of capital (default 2)")
    ap.add_argument("--style", choices=["auto", "buyer_only"], help="auto = buy or sell spreads; buyer_only = never sell options")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("signal", help="should I buy/sell options now?")
    _data_args(s)
    s.add_argument("--format", choices=["text", "json", "short"], default="text")
    s.add_argument("--paper", action="store_true", help="if TRADE, open it in the paper journal")

    r = sub.add_parser("review", help="should I exit my open position?")
    _data_args(r)
    r.add_argument("--position", required=True, help="e.g. 'BUY 26200 CE @ 140 x 1; SELL 26500 CE @ 50 x 1'")
    r.add_argument("--format", choices=["text", "json"], default="text")

    pp = sub.add_parser("paper", help="paper-trading journal")
    pp.add_argument("action", choices=["list", "stats", "mark"])
    _data_args(pp, symbol_required=False)

    b = sub.add_parser("bot", help="Telegram alert bot (never places orders)")
    b.add_argument("--once", action="store_true", help="run one scan now and exit")

    sub.add_parser("demo", help="run on bundled sample data")

    sub.add_parser("setup", help="one-time setup: capital, risk, Groww API keys, Telegram")

    u = sub.add_parser("start", aliases=["ui"], help="dashboard + autopilot (local only)")
    u.add_argument("--demo", action="store_true", help="run on bundled sample data (no internet, no keys)")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--host", default="127.0.0.1", help="keep 127.0.0.1 unless you know why")
    u.add_argument("--no-browser", action="store_true")
    u.add_argument("--export-preview", metavar="FILE", help="write a static HTML preview with sample results and exit")

    pb = sub.add_parser("publish", help="one autopilot pass written as static files (for the hosted page)")
    pb.add_argument("--out", required=True, help="folder served by GitHub Pages")
    pb.add_argument("--force", action="store_true", help="run even outside market hours")

    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.capital:
        cfg["capital"] = args.capital
    if args.risk_pct:
        cfg["risk_per_trade_pct"] = args.risk_pct
    if args.style:
        cfg["style"] = args.style

    if args.cmd == "signal":
        sig = run_signal(cfg, args.symbol, **_kw(args))
        if args.format == "json":
            print(report.to_json(sig))
        else:
            print(report.format_signal(sig, short=args.format == "short"))
        if args.paper and sig["decision"] == "TRADE":
            t = journal.open_trade(data_dir(cfg), sig)
            print(f"\nPaper trade {t['id']} opened.")
        return 0

    if args.cmd == "review":
        rev, sig = run_review(cfg, args.symbol, args.position, **_kw(args))
        if args.format == "json":
            import json
            print(json.dumps(rev, indent=2, default=str))
        else:
            print(report.format_review(rev, sig))
        return 0

    if args.cmd == "paper":
        ddir = data_dir(cfg)
        if args.action == "stats":
            import json
            print(json.dumps(journal.stats(ddir), indent=2))
            return 0
        if args.action == "list":
            for t in journal.open_trades(ddir, args.symbol):
                legs = " | ".join(f"{l['action']} {l['strike']:g}{l['opt_type']}@{l['price']}" for l in t["legs"])
                mark = t.get("last_mark", {})
                print(f"{t['id']} {t['symbol']} {t['expiry']} {t['strategy']} x{t['lots']}  {legs}  "
                      f"last P&L {mark.get('pnl', '-')}")
            return 0
        if not args.symbol:
            ap.error("paper mark needs a symbol")
        from .bot import mark_paper_trades
        for msg in mark_paper_trades(cfg, args.symbol, **_kw(args)):
            print(msg + "\n")
        return 0

    if args.cmd == "bot":
        from .bot import run_bot
        return run_bot(cfg, once=args.once)

    if args.cmd in ("start", "ui"):
        from .web import export_preview, serve
        if args.export_preview:
            print("Wrote", export_preview(cfg, args.export_preview))
            return 0
        return serve(cfg, args.host, args.port, open_browser=not args.no_browser, demo=args.demo)

    if args.cmd == "publish":
        from .publish import publish
        res = publish(cfg, args.out, force=args.force)
        if not res["ran"]:
            print("Outside market hours: nothing to do.")
            return 0
        for x in res["state"]["signals"]:
            print(f"{x['symbol']}: " + (f"ERROR {x['error']}" if x.get("error") else
                  f"spot {x['spot']:,.1f} {x['decision']} ({x['source']})"))
        return 0

    if args.cmd == "setup":
        from .setup_wizard import run_setup
        return run_setup(cfg)

    if args.cmd == "demo":
        kw = dict(csv=os.path.join(SAMPLES, "NIFTY_option_chain_sample.csv"), expiry="2026-12-15",
                  spot=26150.0, history_csv=os.path.join(SAMPLES, "NIFTY_daily_sample.csv"),
                  vix_csv=os.path.join(SAMPLES, "INDIAVIX_daily_sample.csv"),
                  now=datetime(2026, 12, 7, 11, 0), offline=True)
        if not args.config and not args.capital:
            cfg["capital"] = 500000
        sig = run_signal(cfg, "NIFTY", log=False, **kw)
        print(f"DEMO on bundled SAMPLE data (not real market prices), capital Rs {cfg['capital']:,.0f}\n")
        print(report.format_signal(sig))
        if sig.get("plan") and sig["plan"].get("ok"):
            pos = "; ".join(f"{l.action} {l.strike:g} {l.opt_type} @ {l.price} x 1" for l in sig["plan"]["legs"])
            rev, s2 = run_review(cfg, "NIFTY", pos, **kw)
            print("\n" + "=" * 70 + "\nDEMO review of that same position right after entry:\n")
            print(report.format_review(rev, s2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
