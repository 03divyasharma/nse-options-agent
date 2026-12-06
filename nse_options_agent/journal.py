"""Paper-trading journal and signal log (JSON files in the data dir).

Test every rule on paper for a few weeks before risking money; the stats
show whether the signals actually work for you.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Optional

from .models import TradeLeg, to_dict


def _path(ddir: str, name: str) -> str:
    return os.path.join(ddir, name)


def _load(ddir: str) -> list[dict]:
    p = _path(ddir, "paper_trades.json")
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _save(ddir: str, trades: list[dict]) -> None:
    p = _path(ddir, "paper_trades.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(trades, f, indent=2)
    os.replace(tmp, p)


def log_signal(ddir: str, sig: dict) -> None:
    rec = {k: sig[k] for k in ("symbol", "time", "spot", "expiry", "dte", "decision")}
    rec["view"] = sig["view"]["view"]
    rec["confidence"] = sig["view"]["confidence"]
    rec["vol"] = sig["vol"]["label"]
    if sig.get("plan"):
        rec["strategy"] = sig["plan"]["strategy"]
        rec["legs"] = [l.label() for l in sig["plan"]["legs"]]
    with open(_path(ddir, "signals.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def open_trade(ddir: str, sig: dict) -> dict:
    plan, size = sig["plan"], sig["size"]
    lots = max(size["lots"], 1)
    trades = _load(ddir)
    t = {
        "id": f"P{len(trades) + 1:04d}",
        "symbol": sig["symbol"], "expiry": sig["expiry"], "opened": sig["time"],
        "strategy": plan["strategy"], "lot_size": sig["lot_size"], "lots": lots,
        "legs": [to_dict(TradeLeg(l.action, l.opt_type, l.strike, l.price, lots)) for l in plan["legs"]],
        "entry_net": round(sum(l.price if l.action == "BUY" else -l.price for l in plan["legs"]), 2),
        "exit_rules": plan["exit"]["rules"], "status": "OPEN",
        "spot_at_entry": sig["spot"], "view": sig["view"]["view"], "confidence": sig["view"]["confidence"],
    }
    trades.append(t)
    _save(ddir, trades)
    return t


def open_trades(ddir: str, symbol: Optional[str] = None) -> list[dict]:
    return [t for t in _load(ddir) if t["status"] == "OPEN" and (symbol is None or t["symbol"] == symbol.upper())]


def legs_of(t: dict) -> list[TradeLeg]:
    return [TradeLeg(l["action"], l["opt_type"], float(l["strike"]), float(l["price"]), int(l["lots"])) for l in t["legs"]]


def close_trade(ddir: str, trade_id: str, review: dict, when: str) -> dict:
    trades = _load(ddir)
    for t in trades:
        if t["id"] == trade_id and t["status"] == "OPEN":
            t.update(status="CLOSED", closed=when, exit_net=review["current_net"],
                     pnl=review["pnl_total"], exit_reason="; ".join(review["reasons"]))
            _save(ddir, trades)
            return t
    raise KeyError(trade_id)


def update_mark(ddir: str, trade_id: str, review: dict, when: str) -> None:
    trades = _load(ddir)
    for t in trades:
        if t["id"] == trade_id:
            t["last_mark"] = {"time": when, "pnl": review["pnl_total"], "action": review["action"]}
    _save(ddir, trades)


def stats(ddir: str) -> dict:
    trades = _load(ddir)
    closed = [t for t in trades if t["status"] == "CLOSED"]
    wins = [t for t in closed if t["pnl"] > 0]
    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = -sum(t["pnl"] for t in closed if t["pnl"] <= 0)
    by_strat: dict[str, list[float]] = {}
    for t in closed:
        by_strat.setdefault(t["strategy"], []).append(t["pnl"])
    return {
        "open": len(trades) - len(closed), "closed": len(closed),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "net_pnl": round(sum(t["pnl"] for t in closed), 0),
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "by_strategy": {k: {"trades": len(v), "pnl": round(sum(v), 0)} for k, v in by_strat.items()},
        "note": "Fees not included in paper P&L; subtract ~Rs 100-200 per round trip per spread.",
    }
