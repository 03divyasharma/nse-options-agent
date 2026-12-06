"""One-time setup: `python -m nse_options_agent setup`.

Asks for capital/risk and (optionally) Groww API keys and Telegram, saves
config.json and secrets.json (owner-only file) in ~/.nse-options-agent,
then tests the data connection. After this everything is automatic.
"""
from __future__ import annotations

import getpass
import json
import os

from .config import _merge, data_dir, load_secrets, save_secrets


def _ask(prompt: str, default=None, cast=str, secret: bool = False):
    shown = f" [{default}]" if default not in (None, "") and not secret else ""
    while True:
        raw = (getpass.getpass if secret else input)(f"{prompt}{shown}: ").strip()
        if not raw:
            return default
        try:
            return cast(raw)
        except ValueError:
            print("  Please enter a valid value.")


def run_setup(cfg: dict, ask=_ask) -> int:
    print("NSE options agent - one-time setup (press Enter to keep the value in brackets)\n")
    capital = ask("Trading capital in Rs", int(cfg["capital"]), float)
    risk = ask("Max loss per trade, % of capital", cfg["risk_per_trade_pct"], float)
    style = ask("Style: auto (buy or sell spreads) / buyer_only (never sell options)", cfg["style"])
    style = style if style in ("auto", "buyer_only") else "auto"
    wl = ask("Watchlist", " ".join(cfg["autopilot"]["watchlist"]))
    interval = ask("Scan every N minutes in market hours", cfg["autopilot"]["interval_min"], int)

    have = load_secrets(cfg)
    print("\nData source. Best: Groww's official Trade API (needs a Groww account + its Live Data subscription).")
    print("  Groww app/web -> Settings -> Trading APIs -> create a TOTP key; copy the API key and the TOTP secret.")
    print("  Skip both to use the free NSE website (works from a home connection, can be blocked at times).")
    secrets = {
        "GROWW_TOTP_KEY": ask("Groww TOTP API key" + (" (saved - Enter to keep)" if have.get("GROWW_TOTP_KEY") else ""), "", secret=True),
        "GROWW_TOTP_SECRET": ask("Groww TOTP secret" + (" (saved - Enter to keep)" if have.get("GROWW_TOTP_SECRET") else ""), "", secret=True),
    }
    print("\nTelegram alerts (optional): create a bot with @BotFather, then message it once and get your chat id.")
    secrets["TELEGRAM_BOT_TOKEN"] = ask("Telegram bot token" + (" (saved)" if have.get("TELEGRAM_BOT_TOKEN") else ""), "", secret=True)
    secrets["TELEGRAM_CHAT_ID"] = ask("Telegram chat id", have.get("TELEGRAM_CHAT_ID", ""))

    upd = {"capital": capital, "risk_per_trade_pct": risk, "style": style,
           "autopilot": {"watchlist": [w.upper() for w in str(wl).replace(",", " ").split()],
                         "interval_min": max(1, int(interval))}}
    path = cfg.get("_config_path") or os.path.join(data_dir(cfg), "config.json")
    cur = {}
    try:
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
    except (OSError, ValueError):
        pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump(_merge(cur, upd), f, indent=2)
    sp = save_secrets(cfg, secrets)
    print(f"\nSaved settings to {path}\nSaved keys to {sp} (readable only by you)")

    cfg.update(_merge(cfg, upd))
    print("\nTesting data connection for", upd["autopilot"]["watchlist"][0], "...")
    try:
        from .autodata import auto_chain
        from .runner import ist_now
        ch, notes = auto_chain(cfg, upd["autopilot"]["watchlist"][0], ist_now())
        print(f"  OK: {len(ch.rows)} strikes, spot {ch.spot:,.2f}, expiry {ch.expiry} via {ch.source}")
        for n in notes:
            print("  note:", n)
    except Exception as e:
        print("  Could not fetch data now:", e)
        print("  The dashboard will keep retrying by itself.")
    print("\nDone. Start everything with:  python -m nse_options_agent start")
    return 0
