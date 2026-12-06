"""Human-readable output (terminal and Telegram, plain text)."""
from __future__ import annotations

import json

from .models import to_dict

DISCLAIMER = ("Educational tool, not investment advice. Options can lose 100% of premium quickly; "
              "most retail F&O traders lose money (SEBI study). Paper-trade first.")


def _f(x, nd=0):
    if x is None:
        return "-"
    return f"{x:,.{nd}f}"


def format_signal(sig: dict, short: bool = False) -> str:
    a, v, vol = sig["analysis"], sig["view"], sig["vol"]
    L = []
    head = f"{sig['symbol']}  spot {_f(sig['spot'], 1)}  | expiry {sig['expiry']} ({sig['dte']:.1f} days)"
    L.append(head)
    L.append(f"Market: {sig['market']}")
    L.append("")
    L.append(f"VIEW: {v['view']}   confidence {v['confidence']}/100   (score {v['score']:+.2f})")
    L.append(f"VOLATILITY: {vol['label']}  - {vol['method']}"
             + (f", IV rank {vol['iv_rank']}" if vol.get("iv_rank") is not None else ""))

    if sig["decision"] == "TRADE":
        p, s = sig["plan"], sig["size"]
        L.append("")
        L.append(f">>> TRADE: {p['name']}")
        for l in p["legs"]:
            L.append(f"    {l.action:4} {s['lots']} lot {sig['symbol']} {l.strike:g} {l.opt_type} @ ~{l.price:.2f}")
        kind = "debit (you pay)" if p["kind"] == "debit" else "credit (you receive)"
        L.append(f"    Net {kind}: {p['entry']:.2f} per unit  = Rs {_f(s['premium_total'])} total")
        L.append(f"    Max loss Rs {_f(s['max_loss_total'])}"
                 + (f" | Max profit Rs {_f(s['max_profit_total'])}" if s.get("max_profit_total") else " | Profit: open-ended")
                 + f" | Breakeven {', '.join(_f(b, 0) for b in p['breakevens'])}")
        L.append(f"    Charges (round trip, est.): Rs {_f(p['fees_estimate'])}")
        L.append("  WHEN TO EXIT:")
        for r in p["exit"]["rules"]:
            L.append(f"    - {r}")
        if p.get("notes"):
            L.append("  Strike notes: " + "; ".join(p["notes"]))
    else:
        L.append("")
        L.append(">>> WAIT / NO TRADE")
        for w in sig["why_wait"]:
            L.append(f"    - {w}")
        if sig.get("plan") and sig["plan"].get("ok"):
            p = sig["plan"]
            L.append(f"    (setup seen: {p['name']}: " + ", ".join(l.label() for l in p["legs"]) + ")")

    if not short:
        L.append("")
        L.append("WHY (each analyst, -1 bearish .. +1 bullish):")
        for c in sig["components"]:
            L.append(f"    {c['name']:9} {c['score']:+.2f}  x{c['weight']:.2f}  {c['note']}")
        L.append("")
        L.append("OPTION CHAIN:")
        L.append(f"    PCR OI {_f(a['pcr_oi'], 2)} | PCR volume {_f(a['pcr_vol'], 2)} | Max pain {_f(a['max_pain'])}")
        L.append(f"    Support (put OI) {', '.join(_f(x) for x in a['support']) or '-'} | "
                 f"Resistance (call OI) {', '.join(_f(x) for x in a['resistance']) or '-'}")
        if a.get("atm_iv"):
            lo, hi = a["range_1sd"]
            L.append(f"    ATM {a['atm']:g} IV {a['atm_iv']:.1f}% | straddle {_f(a['straddle'], 1)} | "
                     f"1-SD range to expiry {lo:,.0f} - {hi:,.0f}")
        if a.get("iv_skew") is not None:
            L.append(f"    Put-call IV skew {a['iv_skew']:+.1f} pts")
    if sig.get("warnings"):
        L.append("")
        for w in sig["warnings"]:
            L.append(f"! {w}")
    L.append("")
    L.append(DISCLAIMER)
    return "\n".join(L)


def format_review(rev: dict, sig: dict) -> str:
    L = [f"POSITION REVIEW - {sig['symbol']} spot {_f(sig['spot'], 1)} | expiry {sig['expiry']} ({sig['dte']:.1f} days)"]
    if rev.get("legs"):
        L.append("  " + " | ".join(rev["legs"]))
    L.append(f">>> {rev['action']}")
    for r in rev["reasons"]:
        L.append(f"    - {r}")
    if "pnl_total" in rev:
        L.append(f"    P&L now: {rev['pnl_per_unit']:+.2f} per unit = Rs {rev['pnl_total']:+,.0f} "
                 f"({rev['kind']}, entry {rev['entry_net']:.2f}, now {rev['current_net']:.2f})")
    if rev.get("trail_stop"):
        L.append(f"    Trailing stop (premium/spread value): {rev['trail_stop']:.2f}")
    L.append(f"    Market view now: {sig['view']['view']} ({sig['view']['confidence']}/100), "
             f"volatility {sig['vol']['label']}")
    L.append("")
    L.append(DISCLAIMER)
    return "\n".join(L)


def to_json(sig: dict) -> str:
    clean = {k: v for k, v in sig.items() if not k.startswith("_")}
    return json.dumps(to_dict(clean), indent=2, default=str)
