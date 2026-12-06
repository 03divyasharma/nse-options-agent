"""Everything the option chain itself tells us.

Ideas collected from the researched repos:
  - PCR (OI / volume), max pain, biggest call/put OI as resistance/support
    (VarunS2002 analyzer, NseIndiaApi.compile_option_chain, OpenAlgo oi_tracker)
  - Black-76 IV/Greeks on the synthetic forward (OpenAlgo option_greeks_service)
  - Gamma exposure = gamma x OI x lot size (OpenAlgo gex_service)
  - OI build-up classification (price vs OI change), a standard Indian
    F&O reading: long build-up, short build-up, short covering, long unwinding.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from typing import Optional

from . import greeks as g
from .models import OptionChain

EXPIRY_TIME = time(15, 30)


def time_to_expiry(expiry: date, now: datetime) -> tuple[float, float]:
    """(years, days) until 15:30 on expiry day. `now` is India time."""
    exp_dt = datetime.combine(expiry, EXPIRY_TIME)
    secs = (exp_dt - now).total_seconds()
    days = max(secs / 86400.0, 0.0)
    return max(days / 365.0, 1e-5), days


def synthetic_forward(ch: OptionChain) -> float:
    """F = K + C - P at the strike nearest spot that has both prices."""
    cands = sorted(ch.rows, key=lambda r: abs(r.strike - ch.spot))
    for r in cands[:5]:
        if r.ce.price > 0 and r.pe.price > 0:
            return r.strike + r.ce.price - r.pe.price
    return ch.spot


def leg_iv(ch: OptionChain, strike: float, opt: str, F: float, t: float, r: float) -> Optional[float]:
    """IV in %: NSE's figure when present, else solved with Black-76."""
    row = ch.row(strike)
    if row is None:
        return None
    leg = row.leg(opt)
    if leg.iv and leg.iv > 0:
        return leg.iv
    p = leg.price
    if p <= 0:
        return None
    iv = g.implied_vol(opt, p, F, strike, t, r)
    return iv * 100 if iv else None


def max_pain(ch: OptionChain) -> Optional[float]:
    strikes = ch.strikes
    if not strikes:
        return None
    best, best_pain = None, None
    for K in strikes:
        pain = 0.0
        for r in ch.rows:
            if r.strike < K:
                pain += (K - r.strike) * r.ce.oi
            elif r.strike > K:
                pain += (r.strike - K) * r.pe.oi
        if best_pain is None or pain < best_pain:
            best, best_pain = K, pain
    return best


def _top(rows, key, n=2):
    rows = [r for r in rows if key(r) > 0]
    return sorted(rows, key=key, reverse=True)[:n]


def analyse_chain(ch: OptionChain, now: datetime, cfg: dict, lot_size: Optional[int] = None) -> dict:
    r_rate = cfg.get("risk_free_rate", 6.5) / 100
    t, dte = time_to_expiry(ch.expiry, now)
    F = synthetic_forward(ch)
    atm = ch.atm_strike(F)
    step = ch.strike_step or 1
    atm_row = ch.row(atm)

    ce_iv = leg_iv(ch, atm, "CE", F, t, r_rate)
    pe_iv = leg_iv(ch, atm, "PE", F, t, r_rate)
    ivs = [x for x in (ce_iv, pe_iv) if x]
    atm_iv = sum(ivs) / len(ivs) if ivs else None
    straddle = (atm_row.ce.price + atm_row.pe.price) if atm_row else None
    one_sd = F * (atm_iv / 100) * math.sqrt(t) if atm_iv else (straddle * 1.25 if straddle else None)

    tot_ce_oi = sum(r.ce.oi for r in ch.rows)
    tot_pe_oi = sum(r.pe.oi for r in ch.rows)
    tot_ce_vol = sum(r.ce.volume for r in ch.rows)
    tot_pe_vol = sum(r.pe.volume for r in ch.rows)

    w = cfg.get("near_atm_strikes", 6)
    near = [r for r in ch.rows if abs(r.strike - atm) <= w * step + 1e-6]
    ce_chg = sum(r.ce.chg_oi for r in near)
    pe_chg = sum(r.pe.chg_oi for r in near)

    above = [r for r in ch.rows if r.strike >= ch.spot]
    below = [r for r in ch.rows if r.strike <= ch.spot]
    res = _top(above, lambda r: r.ce.oi)
    sup = _top(below, lambda r: r.pe.oi)
    res_fresh = _top(above, lambda r: r.ce.chg_oi, 1)
    sup_fresh = _top(below, lambda r: r.pe.chg_oi, 1)

    # OI build-up near ATM. Bullish evidence: call long build-up / short covering,
    # put writing / put long unwinding. Weighted by |change in OI|.
    # Call premium rising = bullish (long build-up / short covering);
    # put premium falling = bullish (put writing / long unwinding); and vice versa.
    bull = bear = 0.0
    for r in near:
        for opt, leg in (("CE", r.ce), ("PE", r.pe)):
            if not leg.chg_oi or not leg.change:
                continue
            bullish = (leg.change > 0) if opt == "CE" else (leg.change < 0)
            if bullish:
                bull += abs(leg.chg_oi)
            else:
                bear += abs(leg.chg_oi)
    flow = (bull - bear) / (bull + bear) if bull + bear else 0.0

    def kind(leg):
        if leg.chg_oi > 0:
            return "long build-up" if leg.change > 0 else "short build-up (writing)"
        return "short covering" if leg.change > 0 else "long unwinding"

    buildup_notes = []
    for opt in ("CE", "PE"):
        active = [r for r in near if r.leg(opt).chg_oi and r.leg(opt).change]
        if active:
            top = max(active, key=lambda r: abs(r.leg(opt).chg_oi))
            buildup_notes.append(f"{top.strike:g} {opt}: {kind(top.leg(opt))}")

    # IV skew: put IV ~1 SD below vs call IV ~1 SD above (positive = fear priced in puts)
    skew = None
    if one_sd:
        kd, ku = ch.atm_strike(F - one_sd), ch.atm_strike(F + one_sd)
        piv, civ = leg_iv(ch, kd, "PE", F, t, r_rate), leg_iv(ch, ku, "CE", F, t, r_rate)
        if piv and civ:
            skew = piv - civ

    # Net gamma exposure sign (informational)
    gex = None
    if atm_iv and lot_size:
        gex = 0.0
        for r in ch.rows:
            gm = g.greeks("CE", F, r.strike, t, r_rate, atm_iv / 100)["gamma"]
            gex += gm * (r.ce.oi - r.pe.oi) * lot_size * F * F / 100
    return {
        "spot": ch.spot, "forward": F, "atm": atm, "step": step,
        "dte": dte, "t_years": t,
        "atm_iv": atm_iv, "straddle": straddle, "one_sd_move": one_sd,
        "range_1sd": (F - one_sd, F + one_sd) if one_sd else None,
        "pcr_oi": tot_pe_oi / tot_ce_oi if tot_ce_oi else None,
        "pcr_vol": tot_pe_vol / tot_ce_vol if tot_ce_vol else None,
        "pcr_chg_oi_near": (pe_chg / ce_chg) if ce_chg > 0 else None,
        "ce_chg_near": ce_chg, "pe_chg_near": pe_chg,
        "max_pain": max_pain(ch),
        "resistance": [r.strike for r in res],
        "support": [r.strike for r in sup],
        "fresh_resistance": res_fresh[0].strike if res_fresh else None,
        "fresh_support": sup_fresh[0].strike if sup_fresh else None,
        "oi_flow": flow, "buildup_notes": buildup_notes[:4],
        "iv_skew": skew, "net_gex": gex,
        "total_ce_oi": tot_ce_oi, "total_pe_oi": tot_pe_oi,
    }
