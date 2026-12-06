"""WHEN TO SELL: checks an open position against the live chain and says
EXIT / BOOK PARTIAL / HOLD, with the reason and a trailing stop."""
from __future__ import annotations

import re
from typing import Optional

from .models import OptionChain, TradeLeg

_LEG_RE = re.compile(
    r"(?P<act>BUY|SELL|B|S)\s+(?P<k>\d+(?:\.\d+)?)\s*(?P<t>CE|PE|C|P)\s*@\s*(?P<p>\d+(?:\.\d+)?)"
    r"(?:\s*[xX*]\s*(?P<lots>\d+))?", re.I)


def parse_position(text: str) -> list[TradeLeg]:
    """'BUY 26000 CE @ 120 x 2; SELL 26300 CE @ 45 x 2'  ->  legs."""
    legs = []
    for m in _LEG_RE.finditer(text):
        act = "BUY" if m["act"].upper().startswith("B") else "SELL"
        t = "CE" if m["t"].upper().startswith("C") else "PE"
        legs.append(TradeLeg(act, t, float(m["k"]), float(m["p"]), int(m["lots"] or 1)))
    if not legs:
        raise ValueError("Could not read the position. Example: 'BUY 26000 CE @ 120 x 1'")
    return legs


def _exit_price(ch: OptionChain, leg: TradeLeg) -> Optional[float]:
    row = ch.row(leg.strike)
    if not row:
        return None
    q = row.leg(leg.opt_type)
    if leg.action == "BUY":      # we would SELL to close -> bid
        p = q.bid if q.bid > 0 else q.ltp
    else:                        # we would BUY back -> ask
        p = q.ask if q.ask > 0 else q.ltp
    return p if p > 0 else None


def review_position(legs: list[TradeLeg], ch: OptionChain, a: dict, view: dict, cfg: dict,
                    lot: int) -> dict:
    cur = []
    for l in legs:
        p = _exit_price(ch, l)
        if p is None:
            return {"action": "CHECK MANUALLY", "reasons": [f"{l.strike:g} {l.opt_type} not found / no price in chain"]}
        cur.append(p)
    lots = legs[0].lots
    entry_net = sum(l.price if l.action == "BUY" else -l.price for l in legs)        # + debit
    now_net = sum(p if l.action == "BUY" else -p for l, p in zip(legs, cur))
    pnl_unit = now_net - entry_net
    pnl_total = pnl_unit * lot * lots
    spot, dte = ch.spot, a["dte"]
    reasons, action, trail = [], "HOLD", None

    longs = [l for l in legs if l.action == "BUY"]
    shorts = [l for l in legs if l.action == "SELL"]
    bias = 0
    if len(legs) == 1 and longs:
        bias = 1 if legs[0].opt_type == "CE" else -1
    elif entry_net > 0 and longs:
        bias = 1 if longs[0].opt_type == "CE" else -1
    elif entry_net < 0 and len({s.opt_type for s in shorts}) == 1:
        bias = 1 if shorts[0].opt_type == "PE" else -1
    against = (view["view"] == "BEARISH" and bias > 0) or (view["view"] == "BULLISH" and bias < 0)
    strong_against = against and view["confidence"] >= cfg["min_confidence"]

    if len(legs) == 1 and longs:                         # plain bought option
        D, V = entry_net, now_net
        pct = (V - D) / D * 100
        sl = D * (1 - cfg["long_sl_pct"] / 100)
        tgt = D * (1 + cfg["long_sl_pct"] / 100 * cfg["long_rr"])
        kind = "long option"
        if V <= sl:
            action = "EXIT"
            reasons.append(f"stop-loss hit: premium {V:.2f} <= {sl:.2f}")
        elif dte < 1:
            action = "EXIT"
            reasons.append("expiry day: time value is collapsing")
        elif dte < 1.5 and pct < 20:
            action = "EXIT"
            reasons.append(f"{dte:.1f} days left and only {pct:+.0f}% - theta will eat it")
        elif strong_against:
            action = "EXIT"
            reasons.append(f"market view turned {view['view']} (confidence {view['confidence']})")
        elif V >= tgt:
            action = "BOOK PARTIAL"
            reasons.append(f"target reached ({V:.2f} >= {tgt:.2f}): book half, trail rest")
            trail = max(D, V * 0.75)
        else:
            reasons.append(f"premium {V:.2f} vs entry {D:.2f} ({pct:+.0f}%): inside stop/target band")
            trail = D if pct >= 50 else sl
            if pct >= 100:
                trail = D * 1.5
        sup = (a.get("support") or [None])[0]
        res = (a.get("resistance") or [None])[0]
        if action == "HOLD":
            if bias > 0 and sup and spot < sup:
                action = "EXIT"
                reasons.append(f"index {spot:.0f} broke below put-OI support {sup:g}")
            if bias < 0 and res and spot > res:
                action = "EXIT"
                reasons.append(f"index {spot:.0f} broke above call-OI resistance {res:g}")
    elif entry_net > 0:                                   # debit spread / other debit
        D, V = entry_net, now_net
        width = abs(legs[0].strike - legs[-1].strike) if len(legs) == 2 else None
        kind = "debit spread"
        sl = D * (1 - cfg["debit_spread_sl_pct"] / 100)
        tp = D + ((width - D) if width else D) * cfg["debit_spread_tp_pct"] / 100
        if V <= sl:
            action = "EXIT"
            reasons.append(f"spread value {V:.2f} <= stop {sl:.2f}")
        elif V >= tp:
            action = "EXIT"
            reasons.append(f"target reached: spread value {V:.2f} >= {tp:.2f}")
        elif dte < 1:
            action = "EXIT"
            reasons.append("expiry day: close before settlement")
        elif strong_against:
            action = "EXIT"
            reasons.append(f"market view turned {view['view']}")
        else:
            reasons.append(f"spread value {V:.2f} (entry {D:.2f}, stop {sl:.2f}, target {tp:.2f})")
            trail = sl
    else:                                                  # credit
        C, cost = -entry_net, -now_net
        kind = "credit spread"
        tp, slv = C * (1 - cfg["credit_tp_pct"] / 100), C * cfg["credit_sl_mult"]
        breached = [s for s in shorts if (s.opt_type == "PE" and spot < s.strike) or (s.opt_type == "CE" and spot > s.strike)]
        if cost <= tp:
            action = "EXIT"
            reasons.append(f"kept {(C - cost) / C * 100:.0f}% of credit - book it ({cost:.2f} <= {tp:.2f})")
        elif cost >= slv:
            action = "EXIT"
            reasons.append(f"stop: cost to close {cost:.2f} >= {slv:.2f} ({cfg['credit_sl_mult']:g}x credit)")
        elif breached:
            action = "EXIT"
            reasons.append("index crossed short strike " + ", ".join(f"{s.strike:g} {s.opt_type}" for s in breached))
        elif dte < 1 and cost < C:
            action = "EXIT"
            reasons.append("expiry day with profit: close, don't risk the last hours")
        elif strong_against:
            action = "EXIT"
            reasons.append(f"market view turned {view['view']} against the short side")
        else:
            reasons.append(f"cost to close {cost:.2f} vs credit {C:.2f} (target {tp:.2f}, stop {slv:.2f})")
    if against and action == "HOLD":
        reasons.append(f"caution: current view {view['view']} ({view['confidence']}) leans against this position")
    return {
        "action": action, "kind": kind, "reasons": reasons,
        "entry_net": round(entry_net, 2), "current_net": round(now_net, 2),
        "pnl_per_unit": round(pnl_unit, 2), "pnl_total": round(pnl_total, 0),
        "current_prices": {f"{l.strike:g}{l.opt_type}": p for l, p in zip(legs, cur)},
        "trail_stop": round(trail, 2) if trail else None, "spot": spot, "dte": round(dte, 2),
    }
