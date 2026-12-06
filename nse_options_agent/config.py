"""Settings for the agent.

Every number here can be changed in a `config.json` file (see
config.example.json). Exchange facts (lot sizes, expiry rules, charges)
change from time to time: check NSE circulars and your broker before trading.
"""
from __future__ import annotations

import copy
import json
import os
from typing import Any

# Facts as of Dec 2026 (sources in README):
#  - Lot sizes revised from the Jan 2026 series: NIFTY 65, BANKNIFTY 30,
#    FINNIFTY 60, MIDCPNIFTY 120.
#  - Expiry: NIFTY weekly every Tuesday; BANKNIFTY / FINNIFTY / MIDCPNIFTY
#    monthly on the last Tuesday (previous trading day if Tuesday is a holiday).
#  - STT on option premium (sell side) is 0.15% from 1 Apr 2026.
INDEX_SPECS: dict[str, dict[str, Any]] = {
    "NIFTY": {"lot_size": 65, "strike_step": 50, "yahoo": "^NSEI"},
    "BANKNIFTY": {"lot_size": 30, "strike_step": 100, "yahoo": "^NSEBANK"},
    "FINNIFTY": {"lot_size": 60, "strike_step": 50, "yahoo": "NIFTY_FIN_SERVICE.NS"},
    "MIDCPNIFTY": {"lot_size": 120, "strike_step": 25, "yahoo": "NIFTY_MID_SELECT.NS"},
}

DEFAULTS: dict[str, Any] = {
    # Your money and how much you are willing to lose on one idea.
    "capital": 100000,
    "risk_per_trade_pct": 2.0,        # max loss per trade as % of capital
    "max_premium_pct": 20.0,          # max premium outlay per trade as % of capital
    "max_lots": 10,

    # "auto": buys options when volatility is cheap, sells defined-risk
    #         spreads when it is expensive.
    # "buyer_only": never sells options (debit trades only) - simpler, for beginners.
    "style": "auto",
    "allow_naked_selling": False,     # kept False: unlimited-risk trades are never suggested

    # Signal thresholds
    "min_confidence": 60,             # below this the answer is WAIT
    "view_threshold": 0.20,           # |score| needed for a BULLISH / BEARISH view
    "near_atm_strikes": 6,            # strikes each side of ATM used for OI flow
    "iv_rank_low": 30,
    "iv_rank_high": 60,
    "vix_low": 13.0,                  # used only when no IV history is available
    "vix_high": 18.0,
    "vix_extreme": 25.0,              # above this, position size is halved

    # Expiry choice
    "min_dte_buy": 2,                 # do not buy options with fewer days left
    "min_dte_sell": 1,

    # Exits
    "long_sl_pct": 30.0,              # stop-loss on premium for bought options
    "long_rr": 2.0,                   # target = risk x this
    "debit_spread_sl_pct": 50.0,      # of debit paid
    "debit_spread_tp_pct": 60.0,      # of max profit
    "credit_tp_pct": 50.0,            # buy back after capturing this % of credit
    "credit_sl_mult": 2.0,            # exit if spread costs this x the credit received
    "spread_width_strikes": 4,        # wing width in strikes for spreads / condors

    # Liquidity filters
    "min_oi": 500,                    # contracts
    "max_spread_pct": 5.0,            # bid-ask spread as % of mid

    # Days to avoid opening new option-selling trades (YYYY-MM-DD):
    # RBI policy, Budget, Fed, big results... fill in yourself.
    "event_dates": [],

    # Charges (per executed order / % of premium turnover)
    "fees": {
        "brokerage_per_order": 20.0,
        "stt_sell_pct": 0.15,
        "exchange_txn_pct": 0.03503,
        "sebi_pct": 0.0001,
        "stamp_buy_pct": 0.003,
        "gst_pct": 18.0,
    },

    "risk_free_rate": 6.5,            # % per year, for Greeks
    "symbols": {},                    # overrides for INDEX_SPECS, e.g. {"NIFTY": {"lot_size": 75}}
    "data_dir": "~/.nse-options-agent",

    # Where option-chain data comes from, tried in this order (no files needed).
    # groww = official Groww Trade API (needs its Live Data subscription), nse = NSE website.
    "data_sources": ["groww", "nse"],

    # Autopilot: scans the watchlist on its own during market hours.
    "autopilot": {
        "enabled": True,
        "watchlist": ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"],
        "interval_min": 5,
        "start": "09:20",
        "end": "15:25",
        "auto_paper": True,           # log every TRADE signal as a paper trade and close it on exit rules
    },

    # Hosted copies of the dashboard allowed to talk to the desk running on your PC
    # (GitHub Pages). Keys can still be entered only on the local page.
    "web_origins": ["https://03divyasharma.github.io"],

    # NSE website. NSE has been moving between .com and .in; both are tried.
    "nse_domains": ["https://www.nseindia.com", "https://www.nseindia.in"],

    # Telegram alerts: keys go in secrets.json via `setup` (or env vars
    # TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID). The autopilot decides when to alert.
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | None = None) -> dict[str, Any]:
    """Defaults, overlaid with config.json (explicit path, ./config.json,
    or ~/.nse-options-agent/config.json)."""
    candidates = [path] if path else [
        "config.json",
        os.path.expanduser("~/.nse-options-agent/config.json"),
    ]
    cfg = copy.deepcopy(DEFAULTS)
    for p in candidates:
        if p and os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                cfg = _merge(cfg, json.load(f))
            cfg["_config_path"] = p
            break
    else:
        if path:
            raise FileNotFoundError(path)
    return cfg


def symbol_spec(cfg: dict, symbol: str) -> dict[str, Any]:
    symbol = symbol.upper()
    spec = dict(INDEX_SPECS.get(symbol, {"lot_size": None, "strike_step": None, "yahoo": f"{symbol}.NS"}))
    spec.update(cfg.get("symbols", {}).get(symbol, {}))
    spec["is_index"] = symbol in INDEX_SPECS
    return spec


def data_dir(cfg: dict) -> str:
    d = os.path.expanduser(cfg.get("data_dir", "~/.nse-options-agent"))
    os.makedirs(d, exist_ok=True)
    return d


SECRET_KEYS = ("GROWW_TOTP_KEY", "GROWW_TOTP_SECRET", "GROWW_ACCESS_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


def secrets_path(cfg: dict) -> str:
    return os.path.join(data_dir(cfg), "secrets.json")


def load_secrets(cfg: dict) -> dict:
    """Environment variables win over ~/.nse-options-agent/secrets.json (written by `setup`)."""
    out = {}
    try:
        with open(secrets_path(cfg), encoding="utf-8") as f:
            out.update({k: v for k, v in json.load(f).items() if v})
    except (OSError, ValueError):
        pass
    for k in SECRET_KEYS:
        if os.environ.get(k):
            out[k] = os.environ[k]
    return out


def save_secrets(cfg: dict, values: dict) -> str:
    cur = {}
    try:
        with open(secrets_path(cfg), encoding="utf-8") as f:
            cur = json.load(f)
    except (OSError, ValueError):
        pass
    cur.update({k: v for k, v in values.items() if v})
    p = secrets_path(cfg)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p
