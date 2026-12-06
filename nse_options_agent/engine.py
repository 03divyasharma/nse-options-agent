"""The decision brain: WHEN to buy or sell, WHICH strikes, HOW MUCH, and WHEN to exit.

Design (taken from the researched repos):
  - Several independent "analysts" each give a score in [-1, +1]
    (TradingAgents / ai-hedge-fund pattern), combined with fixed weights.
    Rules, not an LLM, make the call, so every signal is repeatable and testable.
  - A volatility regime decides whether to BUY options (cheap IV) or SELL
    defined-risk spreads (rich IV).
  - A risk layer that the analysts cannot override: lot sizing from a
    max-loss budget, liquidity checks, no naked selling, expiry/event filters
    (ai-hedge-fund "hard limits", DEV_14 risk rules).
"""
from __future__ import annotations

import math
from datetime import datetime, time
from typing import Optional

from .models import OptionChain, TradeLeg

WEIGHTS = {"trend": 0.35, "pcr": 0.15, "fresh_oi": 0.15, "oi_flow": 0.15, "range": 0.10, "max_pain": 0.10}


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


# ---------------------------------------------------------------- analysts
def score_components(a: dict, trend: dict) -> list[dict]:
    comps = []

    def add(name, score, note):
        comps.append({"name": name, "score": round(_clip(score), 3), "weight": WEIGHTS[name], "note": note})

    if trend.get("available"):
        add("trend", trend["score"], "; ".join(trend["notes"]))

    pcr = a.get("pcr_oi")
    if pcr:
        s = _clip((pcr - 1.0) / 0.35)
        note = f"PCR (OI) {pcr:.2f}"
        if pcr > 1.6:
            s, note = 0.3, note + " - very high, puts crowded (bullish but stretched)"
        elif pcr < 0.55:
            s, note = -0.3, note + " - very low, calls crowded (bearish but stretched)"
        add("pcr", s, note)

    ce, pe = a.get("ce_chg_near", 0), a.get("pe_chg_near", 0)
    if ce or pe:
        if ce > 0 and pe > 0:
            s = _clip(math.log(pe / ce) / math.log(2.5))
            note = f"fresh OI near ATM: puts +{pe:,.0f} vs calls +{ce:,.0f}"
        elif pe > 0 >= ce:
            s, note = 1.0, f"puts being written (+{pe:,.0f}) while calls unwind ({ce:,.0f})"
        elif ce > 0 >= pe:
            s, note = -1.0, f"calls being written (+{ce:,.0f}) while puts unwind ({pe:,.0f})"
        else:
            s, note = 0.0, "both sides unwinding near ATM"
        add("fresh_oi", s, note)

    if a.get("buildup_notes"):
        add("oi_flow", a["oi_flow"], "OI build-up: " + ", ".join(a["buildup_notes"]))

    sup, res = (a.get("support") or [None])[0], (a.get("resistance") or [None])[0]
    if sup and res and res > sup:
        pos = (a["spot"] - sup) / (res - sup)
        add("range", 1 - 2 * pos, f"spot {a['spot']:.0f} inside OI range {sup:g} (support) - {res:g} (resistance)")

    mp, sd = a.get("max_pain"), a.get("one_sd_move")
    if mp and sd and a["dte"] <= 3:
        add("max_pain", (mp - a["forward"]) / sd, f"max pain {mp:g} ({a['dte']:.1f} days to expiry, pull matters)")
    return comps


def combine(comps: list[dict], cfg: dict) -> dict:
    wsum = sum(c["weight"] for c in comps)
    score = sum(c["score"] * c["weight"] for c in comps) / wsum if wsum else 0.0
    thr = cfg.get("view_threshold", 0.2)
    view = "BULLISH" if score >= thr else "BEARISH" if score <= -thr else "NEUTRAL"
    trend = next((c["score"] for c in comps if c["name"] == "trend"), None)
    oi = [c for c in comps if c["name"] in ("pcr", "fresh_oi", "oi_flow")]
    oi_score = sum(c["score"] * c["weight"] for c in oi) / sum(c["weight"] for c in oi) if oi else None
    conflict = trend is not None and oi_score is not None and abs(trend) >= 0.4 and abs(oi_score) >= 0.4 \
        and (trend > 0) != (oi_score > 0)
    if view == "NEUTRAL":
        conf = 50 + 40 * (1 - abs(score) / thr)
    else:
        conf = 50 + 50 * abs(score)
        agree = sum(1 for c in comps if c["score"] * score > 0.15)
        conf += 3 * max(0, agree - 2)
    if conflict:
        conf -= 15
    if wsum < 0.5:
        conf -= 10   # thin evidence (e.g. no price history)
    return {"score": round(score, 3), "view": view, "confidence": int(_clip(conf, 0, 95)),
            "conflict": conflict, "trend_score": trend, "oi_score": oi_score, "evidence_weight": round(wsum, 2)}


# --------------------------------------------------------- volatility regime
def vol_regime(a: dict, trend: dict, vix: list[float], cfg: dict) -> dict:
    out = {"label": "NORMAL", "method": "default", "iv_rank": None, "vix": vix[-1] if vix else None}
    if len(vix) >= 100:
        window = vix[-252:]
        lo, hi, now = min(window), max(window), window[-1]
        ivr = (now - lo) / (hi - lo) * 100 if hi > lo else 50
        pct = sum(1 for v in window if v < now) / len(window) * 100
        out.update(iv_rank=round(ivr), iv_percentile=round(pct), method=f"India VIX {now:.1f}, 1-yr range {lo:.1f}-{hi:.1f}")
        out["label"] = "LOW" if ivr < cfg["iv_rank_low"] else "HIGH" if ivr > cfg["iv_rank_high"] else "NORMAL"
    elif a.get("atm_iv") and trend.get("hv20"):
        ratio = a["atm_iv"] / trend["hv20"]
        out.update(method=f"ATM IV {a['atm_iv']:.1f}% vs 20-day realised {trend['hv20']:.1f}% (x{ratio:.2f})")
        out["label"] = "HIGH" if ratio > 1.3 else "LOW" if ratio < 0.95 else "NORMAL"
    elif vix:
        out.update(method=f"India VIX level {vix[-1]:.1f}")
        out["label"] = "LOW" if vix[-1] < cfg["vix_low"] else "HIGH" if vix[-1] > cfg["vix_high"] else "NORMAL"
    elif a.get("atm_iv"):
        iv = a["atm_iv"]
        out.update(method=f"ATM IV level {iv:.1f}% (rough: no VIX/history)")
        out["label"] = "LOW" if iv < cfg["vix_low"] else "HIGH" if iv > cfg["vix_high"] else "NORMAL"
    out["extreme"] = bool(vix and vix[-1] >= cfg["vix_extreme"])
    return out


# ------------------------------------------------------------- strategies
STRATEGY_TEXT = {
    "LONG_CE": "Buy Call (CE)",
    "LONG_PE": "Buy Put (PE)",
    "BULL_CALL_SPREAD": "Bull Call Spread (buy CE, sell higher CE)",
    "BEAR_PUT_SPREAD": "Bear Put Spread (buy PE, sell lower PE)",
    "BULL_PUT_SPREAD": "Bull Put Credit Spread (sell PE, buy lower PE)",
    "BEAR_CALL_SPREAD": "Bear Call Credit Spread (sell CE, buy higher CE)",
    "IRON_CONDOR": "Iron Condor (sell OTM CE + PE, buy wings)",
}


def pick_strategy(view: str, vol: str, cfg: dict) -> Optional[str]:
    buyer_only = cfg.get("style") == "buyer_only"
    if view == "BULLISH":
        if buyer_only:
            return "BULL_CALL_SPREAD" if vol == "HIGH" else "LONG_CE"
        return {"LOW": "LONG_CE", "NORMAL": "BULL_CALL_SPREAD", "HIGH": "BULL_PUT_SPREAD"}[vol]
    if view == "BEARISH":
        if buyer_only:
            return "BEAR_PUT_SPREAD" if vol == "HIGH" else "LONG_PE"
        return {"LOW": "LONG_PE", "NORMAL": "BEAR_PUT_SPREAD", "HIGH": "BEAR_CALL_SPREAD"}[vol]
    if view == "NEUTRAL" and vol == "HIGH" and not buyer_only:
        return "IRON_CONDOR"
    return None


def _fill(ch: OptionChain, k: float, opt: str, action: str) -> Optional[float]:
    """Realistic fill: pay the ask when buying, get the bid when selling (LTP if no quotes)."""
    row = ch.row(k)
    if not row:
        return None
    leg = row.leg(opt)
    if action == "BUY":
        p = leg.ask if leg.ask > 0 else leg.ltp
    else:
        p = leg.bid if leg.bid > 0 else leg.ltp
    return p if p and p > 0 else None


def _liquid(ch: OptionChain, k: float, opt: str, cfg: dict) -> tuple[bool, str]:
    row = ch.row(k)
    if not row:
        return False, f"{k:g} {opt} not in chain"
    leg = row.leg(opt)
    if leg.price <= 0:
        return False, f"{k:g} {opt} has no price"
    if leg.oi < cfg["min_oi"]:
        return False, f"{k:g} {opt} OI {leg.oi:,.0f} < {cfg['min_oi']}"
    sp = leg.spread_pct
    if sp is not None and sp > cfg["max_spread_pct"] and leg.price > 5:
        return False, f"{k:g} {opt} bid-ask spread {sp:.1f}% too wide"
    return True, ""


def _strike_at_or_below(ch, x):
    c = [k for k in ch.strikes if k <= x]
    return max(c) if c else None


def _strike_at_or_above(ch, x):
    c = [k for k in ch.strikes if k >= x]
    return min(c) if c else None


def build_legs(strategy: str, ch: OptionChain, a: dict, cfg: dict) -> tuple[list[tuple], list[str]]:
    """Returns ([(action, type, strike)], notes)."""
    atm, step, F = a["atm"], a["step"], a["forward"]
    sd = a.get("one_sd_move") or step * 4
    W = cfg["spread_width_strikes"] * step
    sup = (a.get("support") or [None])[0]
    res = (a.get("resistance") or [None])[0]
    notes = []

    if strategy == "LONG_CE":
        return [("BUY", "CE", atm)], notes
    if strategy == "LONG_PE":
        return [("BUY", "PE", atm)], notes
    if strategy == "BULL_CALL_SPREAD":
        short = atm + W
        if res and atm + 2 * step <= res <= atm + 2 * W:
            short = res
            notes.append(f"short call at resistance wall {res:g}")
        return [("BUY", "CE", atm), ("SELL", "CE", _strike_at_or_above(ch, short))], notes
    if strategy == "BEAR_PUT_SPREAD":
        short = atm - W
        if sup and atm - 2 * W <= sup <= atm - 2 * step:
            short = sup
            notes.append(f"short put at support wall {sup:g}")
        return [("BUY", "PE", atm), ("SELL", "PE", _strike_at_or_below(ch, short))], notes
    if strategy in ("BULL_PUT_SPREAD", "IRON_CONDOR"):
        target = F - 0.6 * sd
        if sup and sup < F:
            target = min(target, sup)
            notes.append(f"short put at/below support {sup:g} and ~0.6 SD away")
        sp = _strike_at_or_below(ch, target)
        put_legs = [("SELL", "PE", sp), ("BUY", "PE", _strike_at_or_below(ch, sp - W) if sp else None)]
        if strategy == "BULL_PUT_SPREAD":
            return put_legs, notes
    if strategy in ("BEAR_CALL_SPREAD", "IRON_CONDOR"):
        target = F + 0.6 * sd
        if res and res > F:
            target = max(target, res)
            notes.append(f"short call at/above resistance {res:g} and ~0.6 SD away")
        sc = _strike_at_or_above(ch, target)
        call_legs = [("SELL", "CE", sc), ("BUY", "CE", _strike_at_or_above(ch, sc + W) if sc else None)]
        if strategy == "BEAR_CALL_SPREAD":
            return call_legs, notes
        return put_legs + call_legs, notes
    raise ValueError(strategy)


def estimate_fees(legs: list[TradeLeg], qty: int, cfg: dict) -> float:
    """Round trip (open + close at the same prices) for `qty` units per leg."""
    f = cfg["fees"]
    buy_turn = sell_turn = 0.0
    for l in legs:
        t = l.price * qty
        buy_turn += t
        sell_turn += t     # every leg is bought once and sold once over the round trip
    sells_premium = sell_turn
    orders = 2 * len(legs)
    brokerage = f["brokerage_per_order"] * orders
    exch = (buy_turn + sell_turn) * f["exchange_txn_pct"] / 100
    sebi = (buy_turn + sell_turn) * f["sebi_pct"] / 100
    stt = sells_premium * f["stt_sell_pct"] / 100
    stamp = buy_turn * f["stamp_buy_pct"] / 100
    gst = (brokerage + exch + sebi) * f["gst_pct"] / 100
    return round(brokerage + exch + sebi + stt + stamp + gst, 2)


def plan_trade(strategy: str, ch: OptionChain, a: dict, cfg: dict, lot: int, vol: dict) -> dict:
    raw, notes = build_legs(strategy, ch, a, cfg)
    if any(k is None for _, _, k in raw):
        return {"ok": False, "why": "strikes for this strategy are not available in the chain"}
    legs: list[TradeLeg] = []
    for action, opt, k in raw:
        ok, why = _liquid(ch, k, opt, cfg)
        if not ok:
            return {"ok": False, "why": f"liquidity check failed: {why}"}
        p = _fill(ch, k, opt, action)
        legs.append(TradeLeg(action, opt, k, round(p, 2)))

    net = sum(l.price if l.action == "BUY" else -l.price for l in legs)   # + debit / - credit
    step = a["step"]
    plan = {"ok": True, "strategy": strategy, "name": STRATEGY_TEXT[strategy], "legs": legs, "notes": notes}
    sup = (a.get("support") or [None])[0]
    res = (a.get("resistance") or [None])[0]
    F, sd = a["forward"], a.get("one_sd_move") or 0

    if strategy in ("LONG_CE", "LONG_PE"):
        D = legs[0].price
        sl = D * (1 - cfg["long_sl_pct"] / 100)
        tgt = D + (D - sl) * cfg["long_rr"]
        k = legs[0].strike
        if strategy == "LONG_CE":
            inval = sup if sup and F - sd <= sup < F else F - 0.5 * sd
            u_target = res if res and res > F else F + sd
            be = k + D
        else:
            inval = res if res and F < res <= F + sd else F + 0.5 * sd
            u_target = sup if sup and sup < F else F - sd
            be = k - D
        plan.update(kind="debit", entry=round(D, 2), max_loss=round(D, 2), max_profit=None,
                    risk_per_unit=D - sl, breakevens=[round(be, 1)],
                    exit={"stop_premium": round(sl, 2), "target_premium": round(tgt, 2),
                          "underlying_stop": round(inval, 1), "underlying_target": round(u_target, 1),
                          "rules": [f"Exit if premium falls to {sl:.2f} ({cfg['long_sl_pct']:.0f}% loss) "
                                    f"or {ch.symbol} closes {'below' if strategy == 'LONG_CE' else 'above'} {inval:.0f}",
                                    f"Book half at {tgt:.2f} (1:{cfg['long_rr']:g}); trail the rest with stop at cost",
                                    "Do not carry into the last day before expiry: exit by 15:00 the day before expiry"]})
    elif strategy in ("BULL_CALL_SPREAD", "BEAR_PUT_SPREAD"):
        D = net
        Wd = abs(legs[0].strike - legs[1].strike)
        if D <= 0 or D >= Wd * 0.7:
            return {"ok": False, "why": f"spread priced badly (debit {D:.2f} for width {Wd:g})"}
        sl_val = D * (1 - cfg["debit_spread_sl_pct"] / 100)
        tp_val = D + (Wd - D) * cfg["debit_spread_tp_pct"] / 100
        be = legs[0].strike + D if strategy == "BULL_CALL_SPREAD" else legs[0].strike - D
        plan.update(kind="debit", entry=round(D, 2), max_loss=round(D, 2), max_profit=round(Wd - D, 2),
                    risk_per_unit=D - sl_val, breakevens=[round(be, 1)],
                    exit={"stop_value": round(sl_val, 2), "target_value": round(tp_val, 2),
                          "rules": [f"Exit if spread value falls to {sl_val:.2f} (half the debit)",
                                    f"Book profit when spread value reaches {tp_val:.2f} "
                                    f"({cfg['debit_spread_tp_pct']:.0f}% of max profit)",
                                    "Exit on expiry morning if not yet at target"]})
    else:  # credit strategies
        C = -net
        puts = [l for l in legs if l.opt_type == "PE"]
        calls = [l for l in legs if l.opt_type == "CE"]
        Wd = max(abs(p[0].strike - p[1].strike) for p in (puts, calls) if p)
        if C <= 0 or C < 0.15 * Wd:
            return {"ok": False, "why": f"credit {C:.2f} is too small for width {Wd:g} (needs >= 15%)"}
        bes = []
        shorts = [l for l in legs if l.action == "SELL"]
        for s in shorts:
            bes.append(round(s.strike - C if s.opt_type == "PE" else s.strike + C, 1))
        tp_val = C * (1 - cfg["credit_tp_pct"] / 100)
        sl_val = C * cfg["credit_sl_mult"]
        plan.update(kind="credit", entry=round(C, 2), max_loss=round(Wd - C, 2), max_profit=round(C, 2),
                    risk_per_unit=Wd - C, breakevens=sorted(bes),
                    exit={"target_value": round(tp_val, 2), "stop_value": round(sl_val, 2),
                          "short_strikes": [s.strike for s in shorts],
                          "rules": [f"Buy back when spread value drops to {tp_val:.2f} "
                                    f"({cfg['credit_tp_pct']:.0f}% of credit kept)",
                                    f"Exit if spread value rises to {sl_val:.2f} ({cfg['credit_sl_mult']:g}x credit)",
                                    "Exit if the index closes beyond a short strike "
                                    + "/".join(f"{s.strike:g}" for s in shorts),
                                    "Avoid holding through RBI/Budget/major event days"]})
    plan["notes"].append(f"lot size {lot}")
    return plan


def size_position(plan: dict, cfg: dict, lot: int, vol: dict) -> dict:
    budget = cfg["capital"] * cfg["risk_per_trade_pct"] / 100
    if vol.get("extreme"):
        budget /= 2
    risk_lot = plan["risk_per_unit"] * lot
    lots = int(budget // risk_lot) if risk_lot > 0 else 0
    if plan["kind"] == "debit":
        outlay_lot = plan["entry"] * lot
        cap = int((cfg["capital"] * cfg["max_premium_pct"] / 100) // outlay_lot) if outlay_lot else 0
        lots = min(lots, cap)
    lots = min(lots, cfg["max_lots"])
    return {"lots": lots, "risk_budget": round(budget, 0), "risk_per_lot": round(risk_lot, 0),
            "max_loss_total": round(plan["max_loss"] * lot * max(lots, 1), 0),
            "max_profit_total": round(plan["max_profit"] * lot * max(lots, 1), 0) if plan.get("max_profit") else None,
            "premium_total": round(plan["entry"] * lot * max(lots, 1), 0)}


def market_status(now: datetime) -> str:
    if now.weekday() >= 5:
        return "closed (weekend) - plan for the next session and re-check prices at 9:20"
    if now.time() < time(9, 15):
        return "pre-open - prices are from the last session; re-check after 9:20"
    if now.time() > time(15, 30):
        return "closed - prices are from today's close; re-check at next open"
    return "open"


# ------------------------------------------------------------------- main
def make_signal(ch: OptionChain, a: dict, trend: dict, vix: list[float], cfg: dict,
                lot: int, now: datetime, notes: Optional[list[str]] = None) -> dict:
    comps = score_components(a, trend)
    view = combine(comps, cfg)
    vol = vol_regime(a, trend, vix, cfg)
    warnings = list(notes or [])
    sig = {
        "symbol": ch.symbol, "time": now.isoformat(timespec="minutes"), "market": market_status(now),
        "spot": round(ch.spot, 2), "forward": round(a["forward"], 2), "expiry": ch.expiry.isoformat(),
        "dte": round(a["dte"], 2), "lot_size": lot, "source": ch.source,
        "view": view, "components": comps, "vol": vol, "analysis": a,
        "decision": "WAIT", "plan": None, "size": None, "warnings": warnings, "why_wait": [],
    }
    if not trend.get("available"):
        warnings.append("No price history: decision uses option-chain data only (weaker).")
    if view["conflict"]:
        warnings.append("Trend and option-chain positioning disagree - lower confidence.")

    strat = pick_strategy(view["view"], vol["label"], cfg)
    if strat is None:
        sig["why_wait"].append(
            f"View is {view['view']} with {vol['label']} volatility - no edge for a defined-risk trade. Stay out.")
        return sig
    if view["confidence"] < cfg["min_confidence"]:
        sig["why_wait"].append(f"Confidence {view['confidence']} is below {cfg['min_confidence']}.")
    if strat.startswith("LONG") and a["dte"] < cfg["min_dte_buy"]:
        sig["why_wait"].append(f"Only {a['dte']:.1f} days to expiry - time decay is too fast for buying. "
                               f"Use the next expiry's chain.")
    credit = strat in ("BULL_PUT_SPREAD", "BEAR_CALL_SPREAD", "IRON_CONDOR")
    if credit and a["dte"] < cfg["min_dte_sell"]:
        sig["why_wait"].append("Expiry day: gamma risk too high for new short options.")
    today = now.date()
    for d in cfg.get("event_dates", []):
        try:
            ed = datetime.fromisoformat(d).date()
        except ValueError:
            continue
        if credit and 0 <= (ed - today).days <= 1:
            sig["why_wait"].append(f"Event on {d}: no new option selling before it.")
        elif 0 <= (ed - today).days <= 1:
            warnings.append(f"Event on {d}: expect big moves and IV crush after it.")
    if not lot:
        sig["why_wait"].append("Lot size unknown for this symbol - set it in config.json under symbols.")
        return sig

    plan = plan_trade(strat, ch, a, cfg, lot, vol)
    if not plan["ok"]:
        sig["why_wait"].append(plan["why"])
        return sig
    size = size_position(plan, cfg, lot, vol)
    plan["fees_estimate"] = estimate_fees(plan["legs"], lot * max(size["lots"], 1), cfg)
    sig["plan"], sig["size"] = plan, size
    if size["lots"] == 0:
        need = size["risk_per_lot"] / (cfg["risk_per_trade_pct"] / 100)
        sig["why_wait"].append(
            f"1 lot risks about Rs {size['risk_per_lot']:,.0f} (planned stop), more than your per-trade budget of "
            f"Rs {size['risk_budget']:,.0f} ({cfg['risk_per_trade_pct']:g}% of Rs {cfg['capital']:,.0f}). "
            f"This trade needs capital of about Rs {need:,.0f} at your risk %. Skip it - do not oversize.")
    if vol.get("extreme"):
        warnings.append(f"India VIX {vol['vix']:.1f} is extreme - position size halved.")
    if not sig["why_wait"]:
        sig["decision"] = "TRADE"
    return sig
