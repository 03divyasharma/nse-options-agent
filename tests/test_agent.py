import math
import os
from datetime import datetime

import pytest

from conftest import NOW, ROOT, make_candles, make_chain
from nse_options_agent import analytics, engine, greeks as g, journal
from nse_options_agent.cli import main as cli_main
from nse_options_agent.data_csv import load_nse_csv
from nse_options_agent.data_nse import parse_chain_json
from nse_options_agent.models import Leg, OptionChain, StrikeRow, TradeLeg
from nse_options_agent.review import parse_position, review_position
from nse_options_agent.runner import run_review, run_signal
from nse_options_agent.technicals import trend_view

SAMPLES = os.path.join(ROOT, "samples")


# ---------------------------------------------------------------- greeks
def test_put_call_parity_and_iv_roundtrip():
    F, K, t, r, s = 26000, 26200, 8 / 365, 0.065, 0.13
    c, p = g.price("CE", F, K, t, r, s), g.price("PE", F, K, t, r, s)
    assert c - p == pytest.approx(math.exp(-r * t) * (F - K), abs=1e-6)
    assert g.implied_vol("CE", c, F, K, t, r) == pytest.approx(s, abs=1e-4)
    assert g.implied_vol("PE", p, F, K, t, r) == pytest.approx(s, abs=1e-4)
    gr = g.greeks("CE", F, K, t, r, s)
    assert 0 < gr["delta"] < 0.5 and gr["theta"] < 0 and gr["vega"] > 0


def test_iv_none_below_intrinsic():
    assert g.implied_vol("CE", 10, 26000, 25000, 0.02, 0.0) is None


# ---------------------------------------------------------------- data
def test_csv_and_json_samples_agree():
    from datetime import date
    a = load_nse_csv(os.path.join(SAMPLES, "NIFTY_option_chain_sample.csv"), "NIFTY", date(2026, 12, 15), 26150)
    import json
    b = parse_chain_json(json.load(open(os.path.join(SAMPLES, "NIFTY_option_chain_sample.json"))), "NIFTY")
    assert len(a.rows) == len(b.rows) > 50
    assert b.spot == 26150 and b.expiry == date(2026, 12, 15)
    ra, rb = a.row(26200), b.row(26200)
    assert ra.ce.oi == rb.ce.oi and ra.pe.ltp == rb.pe.ltp and ra.ce.chg_oi == rb.ce.chg_oi
    assert ra.ce.bid > 0 and ra.pe.ask > ra.pe.bid


def test_csv_spot_estimated_from_parity():
    from datetime import date
    ch = load_nse_csv(os.path.join(SAMPLES, "NIFTY_option_chain_sample.csv"), "NIFTY", date(2026, 12, 15))
    assert abs(ch.spot - 26150) < 60  # forward ~ spot + carry
    assert "estimated" in ch.source


def test_json_old_format_with_expiryDate_key():
    data = {"records": {"underlyingValue": 100, "data": [
        {"strikePrice": k, "expiryDate": "28-Dec-2023", "CE": {"openInterest": 1, "lastPrice": 2},
         "PE": {"openInterest": 3, "lastPrice": 4}} for k in (90, 95, 100, 105, 110)]}}
    ch = parse_chain_json(data, "x")
    assert len(ch.rows) == 5 and ch.spot == 100 and str(ch.expiry) == "2023-12-28"


# ---------------------------------------------------------------- analytics
def test_max_pain_simple():
    # writers of the 110 CE and 110 PE lose least if expiry is exactly 110
    rows = [StrikeRow(100, Leg(oi=1), Leg(oi=0)), StrikeRow(110, Leg(oi=10), Leg(oi=10)),
            StrikeRow(120, Leg(oi=0), Leg(oi=1))]
    ch = OptionChain("X", 110, NOW.date(), rows)
    assert analytics.max_pain(ch) == 110


def test_analysis_walls_and_iv(cfg):
    ch = make_chain()
    a = analytics.analyse_chain(ch, NOW, cfg, 65)
    assert a["support"][0] == 26000 and a["resistance"][0] == 26500
    assert a["atm_iv"] == pytest.approx(12, abs=0.01)
    assert 200 < a["one_sd_move"] < 600
    assert a["oi_flow"] > 0.5      # calls up, puts down


def test_iv_solved_when_nse_iv_missing(cfg):
    ch = make_chain(iv=0.15)
    for r in ch.rows:
        r.ce.iv = r.pe.iv = 0
    a = analytics.analyse_chain(ch, NOW, cfg, 65)
    assert a["atm_iv"] == pytest.approx(15, abs=0.3)


def test_trend_view_direction():
    assert trend_view(make_candles(+1))["score"] > 0.5
    assert trend_view(make_candles(-1))["score"] < -0.5
    assert trend_view(make_candles(+1, n=30))["available"] is False


# ---------------------------------------------------------------- engine
def _signal(cfg, ch, candles, vix):
    a = analytics.analyse_chain(ch, NOW, cfg, 65)
    return engine.make_signal(ch, a, trend_view(candles), vix, cfg, 65, NOW)


LOW_VIX = [20 - i * 0.04 for i in range(260)]           # falls to ~9.6 -> IV rank ~0
HIGH_VIX = [10 + i * 0.04 for i in range(260)]          # rises to ~20 -> IV rank ~100
MID_VIX = [10 + 10 * (i % 50) / 50 for i in range(259)] + [15]


def test_bullish_low_vol_buys_call(cfg):
    s = _signal(cfg, make_chain(), make_candles(+1), LOW_VIX)
    assert s["view"]["view"] == "BULLISH" and s["vol"]["label"] == "LOW"
    assert s["decision"] == "TRADE" and s["plan"]["strategy"] == "LONG_CE"
    leg = s["plan"]["legs"][0]
    assert leg.action == "BUY" and leg.opt_type == "CE"
    ex = s["plan"]["exit"]
    assert ex["stop_premium"] < leg.price < ex["target_premium"]
    assert s["size"]["lots"] >= 1


def test_bearish_high_vol_sells_call_spread(cfg):
    ch = make_chain(put_wall=25800, call_wall=26200, fresh="calls", day_move="down")
    s = _signal(cfg, ch, make_candles(-1), HIGH_VIX)
    assert s["view"]["view"] == "BEARISH" and s["vol"]["label"] == "HIGH"
    p = s["plan"]
    assert s["decision"] == "TRADE" and p["strategy"] == "BEAR_CALL_SPREAD"
    short = next(l for l in p["legs"] if l.action == "SELL")
    long_ = next(l for l in p["legs"] if l.action == "BUY")
    assert short.strike > s["forward"] and long_.strike > short.strike     # defined risk
    assert p["max_loss"] == pytest.approx((long_.strike - short.strike) - p["entry"], abs=0.01)


def test_neutral_high_vol_iron_condor_and_neutral_low_vol_waits(cfg):
    flat = make_chain(fresh="none", day_move="flat", put_wall=25700, call_wall=26600)
    from conftest import make_candles as mc
    sideways = [c for c in mc(+1, 200)]
    for i, c in enumerate(sideways):                      # flatten: oscillate around 26150
        px = 26150 + 150 * math.sin(i / 4)
        c.open, c.high, c.low, c.close = px - 10, px + 60, px - 60, px
    s = _signal(cfg, flat, sideways, HIGH_VIX)
    assert s["view"]["view"] == "NEUTRAL"
    assert s["plan"]["strategy"] == "IRON_CONDOR" and len(s["plan"]["legs"]) == 4
    s2 = _signal(cfg, flat, sideways, LOW_VIX)
    assert s2["decision"] == "WAIT" and s2["plan"] is None


def test_buyer_only_never_sells_naked_or_credit(cfg):
    cfg["style"] = "buyer_only"
    ch = make_chain(put_wall=25800, call_wall=26200, fresh="calls", day_move="down")
    s = _signal(cfg, ch, make_candles(-1), HIGH_VIX)
    assert s["plan"]["strategy"] == "BEAR_PUT_SPREAD" and s["plan"]["kind"] == "debit"


def test_no_option_buying_close_to_expiry(cfg):
    from datetime import date
    ch = make_chain(expiry=date(2026, 12, 8))           # ~1.2 days left
    s = _signal(cfg, ch, make_candles(+1), LOW_VIX)
    assert s["decision"] == "WAIT" and any("time decay" in w for w in s["why_wait"])


def test_small_capital_waits_and_says_why(cfg):
    cfg["capital"] = 20000
    s = _signal(cfg, make_chain(), make_candles(+1), LOW_VIX)
    assert s["decision"] == "WAIT" and any("needs capital" in w for w in s["why_wait"])


def test_conflict_lowers_confidence(cfg):
    ch_bear = make_chain(put_wall=25800, call_wall=26200, fresh="calls", day_move="down")
    agree = _signal(cfg, ch_bear, make_candles(-1), MID_VIX)["view"]
    clash = _signal(cfg, ch_bear, make_candles(+1), MID_VIX)["view"]
    assert clash["confidence"] < agree["confidence"]


def test_event_day_blocks_option_selling(cfg):
    cfg["event_dates"] = ["2026-12-08"]
    ch = make_chain(put_wall=25800, call_wall=26200, fresh="calls", day_move="down")
    s = _signal(cfg, ch, make_candles(-1), HIGH_VIX)
    assert s["decision"] == "WAIT" and any("Event" in w for w in s["why_wait"])


def test_illiquid_strike_rejected(cfg):
    ch = make_chain()
    for r in ch.rows:
        r.ce.oi = 10
    s = _signal(cfg, ch, make_candles(+1), LOW_VIX)
    assert s["decision"] == "WAIT" and any("liquidity" in w for w in s["why_wait"])


def test_fees_reasonable(cfg):
    legs = [TradeLeg("BUY", "CE", 26200, 150)]
    fee = engine.estimate_fees(legs, 65, cfg)
    assert 40 < fee < 80    # 2 orders x 20 + GST + STT on 9,750 sell turnover...


# ---------------------------------------------------------------- review (when to sell)
def test_parse_position():
    legs = parse_position("BUY 26200 CE @ 140 x 2; sell 26500ce@50x2")
    assert [(l.action, l.opt_type, l.strike, l.price, l.lots) for l in legs] == [
        ("BUY", "CE", 26200, 140, 2), ("SELL", "CE", 26500, 50, 2)]


def _review(cfg, legs, ch, view="BULLISH", conf=70):
    a = analytics.analyse_chain(ch, NOW, cfg, 65)
    return review_position(legs, ch, a, {"view": view, "confidence": conf}, cfg, 65)


def test_long_call_stop_target_hold(cfg):
    ch = make_chain()
    px = ch.row(26200).ce.bid
    assert _review(cfg, [TradeLeg("BUY", "CE", 26200, px / 0.6)], ch)["action"] == "EXIT"        # down 40%
    assert _review(cfg, [TradeLeg("BUY", "CE", 26200, px / 1.7)], ch)["action"] == "BOOK PARTIAL"  # up 70%
    r = _review(cfg, [TradeLeg("BUY", "CE", 26200, px)], ch)
    assert r["action"] == "HOLD" and r["trail_stop"]
    assert _review(cfg, [TradeLeg("BUY", "CE", 26200, px)], ch, view="BEARISH", conf=80)["action"] == "EXIT"


def test_credit_spread_take_profit_and_breach(cfg):
    ch = make_chain()
    legs = [TradeLeg("SELL", "PE", 25900, 180), TradeLeg("BUY", "PE", 25700, 90)]   # credit 90, costs ~42 now
    r = _review(cfg, legs, ch)
    assert r["kind"] == "credit spread" and r["action"] == "EXIT" and "credit" in r["reasons"][0]
    legs2 = [TradeLeg("SELL", "PE", 26300, 5), TradeLeg("BUY", "PE", 26100, 1)]     # spot below short strike
    r2 = _review(cfg, legs2, ch)
    assert r2["action"] == "EXIT"


# ---------------------------------------------------------------- journal + CLI
def test_paper_journal_roundtrip(cfg, tmp_path):
    s = _signal(cfg, make_chain(), make_candles(+1), LOW_VIX)
    s["time"] = NOW.isoformat()
    t = journal.open_trade(str(tmp_path), s)
    assert journal.open_trades(str(tmp_path))[0]["id"] == t["id"]
    journal.close_trade(str(tmp_path), t["id"], {"current_net": 1, "pnl_total": 500, "reasons": ["tp"]}, "x")
    st = journal.stats(str(tmp_path))
    assert st["closed"] == 1 and st["win_rate"] == 100.0


def test_runner_on_samples_and_review(cfg):
    kw = dict(csv=os.path.join(SAMPLES, "NIFTY_option_chain_sample.csv"), expiry="15-Dec-2026", spot=26150,
              history_csv=os.path.join(SAMPLES, "NIFTY_daily_sample.csv"),
              vix_csv=os.path.join(SAMPLES, "INDIAVIX_daily_sample.csv"), now=NOW, offline=True)
    s = run_signal(cfg, "NIFTY", **kw)
    assert s["decision"] == "TRADE" and s["view"]["view"] == "BULLISH"
    rev, _ = run_review(cfg, "NIFTY", "BUY 26200 CE @ 300 x 1", **kw)
    assert rev["action"] == "EXIT"      # bought at 300, now ~175: stop hit
    assert os.path.isfile(os.path.join(cfg["data_dir"], "signals.jsonl"))


def test_cli_demo_and_json(capsys):
    assert cli_main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "TRADE" in out and "WHEN TO EXIT" in out and "POSITION REVIEW" in out
    assert cli_main(["signal", "NIFTY", "--json", os.path.join(SAMPLES, "NIFTY_option_chain_sample.json"),
                     "--offline", "--now", "2026-12-07 11:00", "--format", "json"]) == 0
    import json
    data = json.loads(capsys.readouterr().out)
    assert data["symbol"] == "NIFTY" and "view" in data


def test_web_dashboard_demo_and_preview(cfg, tmp_path):
    import json
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from nse_options_agent.web import Desk, export_preview, make_handler
    desk = Desk(cfg, demo=True)
    desk.pilot.cycle()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(desk))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path, body, headers=None):
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        req = urllib.request.Request(base + path, json.dumps(body).encode(), h)
        try:
            return json.loads(urllib.request.urlopen(req).read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())
    try:
        assert b"Options helper" in urllib.request.urlopen(base + "/").read()
        st = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert st["watchlist"] == ["NIFTY", "BANKNIFTY"]
        by = {x["symbol"]: x for x in st["signals"]}
        assert by["NIFTY"]["decision"] == "TRADE" and len(by["NIFTY"]["chain_rows"]) > 20
        assert by["BANKNIFTY"]["decision"] == "WAIT"
        assert st["paper"]["open"][0]["symbol"] == "NIFTY"            # opened automatically
        assert any(e["kind"] == "trade" for e in st["events"])
        rev = post("/api/review", {"symbol": "NIFTY", "position": "BUY 26200 CE @ 300 x 1"})
        assert rev["review"]["action"] == "EXIT"
        st2 = post("/api/settings", {"capital": 250000, "interval_min": 3})
        assert st2["settings"]["capital"] == 250000 and st2["settings"]["interval_min"] == 3
        assert "Demo" in post("/api/setup", {"GROWW_TOTP_KEY": "x"})["error"]
        assert post("/api/refresh", {}, {"Origin": "https://evil.example"})["error"] == "forbidden"
        gh = "https://03divyasharma.github.io"
        pre = urllib.request.Request(base + "/api/state", method="OPTIONS", headers={"Origin": gh})
        r = urllib.request.urlopen(pre)
        assert r.status == 204 and r.headers["Access-Control-Allow-Origin"] == gh
        assert r.headers["Access-Control-Allow-Private-Network"] == "true"
        r = urllib.request.urlopen(urllib.request.Request(base + "/api/state", headers={"Origin": gh}))
        assert r.headers["Access-Control-Allow-Origin"] == gh
        assert post("/api/refresh", {}, {"Origin": gh})["ok"] is True
        assert "local page" in post("/api/setup", {"GROWW_TOTP_KEY": "x"}, {"Origin": gh})["error"]
        assert "local page" in post("/api/settings", {"capital": 1}, {"Origin": gh})["error"]
        # DNS rebinding: a request addressed to some other host name is refused
        rb = urllib.request.Request(base + "/api/state", headers={"Host": "evil.example:8765"})
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(rb)
        assert post("/api/refresh", {}, {"Host": "evil.example", "Origin": "http://evil.example"})["error"] == "forbidden"
    finally:
        srv.shutdown()
    out = export_preview(cfg, str(tmp_path / "p.html"))
    html = open(out).read()
    assert "window.DEMO = {" in html and "</script>" in html


# ------------------------------------------------------------- automatic data
def test_totp_matches_rfc6238():
    import base64
    from nse_options_agent.data_groww import totp_now
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert totp_now(secret, at=59, digits=8) == "94287082"
    assert totp_now(secret, at=1111111109, digits=8) == "07081804"


def test_groww_parser_tolerates_schema():
    from datetime import date
    from nse_options_agent.data_groww import parse_chain
    resp = {"status": "SUCCESS", "payload": {"underlying_ltp": 26150.5, "strikes": {
        str(k): {"CE": {"ltp": 100 + i, "open_interest": 5000, "previous_open_interest": 4000, "volume": 9,
                        "greeks": {"iv": 0.12}, "bid_price": 99, "ask_price": 101},
                 "PE": {"last_price": 90, "oi": 7000, "day_change": -2}}
        for i, k in enumerate(range(25900, 26450, 50))}}}
    ch = parse_chain(resp, "nifty", date(2026, 12, 15))
    assert ch.symbol == "NIFTY" and ch.spot == 26150.5 and len(ch.rows) == 11
    r = ch.row(26000)
    assert r.ce.chg_oi == 1000 and abs(r.ce.iv - 12) < 1e-9 and r.ce.bid == 99 and r.pe.oi == 7000 and r.pe.change == -2


class FakeSource:
    def __init__(self, chain=None, fail=None):
        self.ch, self.fail, self.calls = chain, fail, 0

    def expiries(self, symbol, today=None):
        if self.fail:
            raise RuntimeError(self.fail)
        return [self.ch.expiry]

    def chain(self, symbol, expiry, is_index=True):
        self.calls += 1
        return self.ch


def test_auto_chain_falls_back_and_fills_oi_change(cfg):
    from datetime import timedelta
    from nse_options_agent.autodata import auto_chain
    cfg["data_sources"] = ["groww", "nse"]
    ch = make_chain()
    for r in ch.rows:                     # source without change-in-OI
        r.ce.chg_oi = r.pe.chg_oi = 0
        r.ce.change = r.pe.change = 0
    got, notes = auto_chain(cfg, "NIFTY", NOW, clients={"groww": FakeSource(fail="403 no subscription"),
                                                        "nse": FakeSource(ch)})
    assert got is ch and any("groww" in n for n in notes) and any("first snapshot" in n for n in notes)
    ch2 = make_chain()
    for r in ch2.rows:
        r.ce.chg_oi = r.pe.chg_oi = 0
        r.ce.change = r.pe.change = 0
        r.pe.oi += 1000
    got2, notes2 = auto_chain(cfg, "NIFTY", NOW + timedelta(minutes=5), clients={"nse": FakeSource(ch2)})
    assert got2.rows[10].pe.chg_oi == 1000 and any("snapshot" in n for n in notes2)
    # both live sources down -> last good copy, clearly marked stale
    dead = {"groww": FakeSource(fail="down"), "nse": FakeSource(fail="blocked")}
    stale, n3 = auto_chain(cfg, "NIFTY", NOW + timedelta(minutes=10), clients=dead)
    assert stale.source.startswith("STALE") and any("last good copy" in n for n in n3)
    cfg["data_dir"] = cfg["data_dir"] + "/empty"
    with pytest.raises(RuntimeError):
        auto_chain(cfg, "NIFTY", NOW, clients=dead)


def test_autopilot_opens_and_closes_paper_trades(cfg):
    from datetime import timedelta
    from nse_options_agent.autopilot import Autopilot, in_session
    from nse_options_agent.demo import DEMO_NOW, DemoSource, demo_kw
    cfg["autopilot"]["watchlist"] = ["NIFTY"]
    sent = []
    src = DemoSource()
    pilot = Autopilot(cfg, clients={"nse": src}, notify=lambda c, t: sent.append(t), clock=lambda: DEMO_NOW,
                      extra_kw=demo_kw)
    cfg["data_sources"] = ["nse"]
    st = pilot.cycle(DEMO_NOW)
    assert st["signals"][0]["decision"] == "TRADE"
    opened = journal.open_trades(cfg["data_dir"], "NIFTY")
    assert len(opened) == 1 and len(sent) == 1
    pilot.cycle(DEMO_NOW + timedelta(minutes=5))           # same signal: no duplicate trade or alert
    assert len(journal.open_trades(cfg["data_dir"], "NIFTY")) == 1 and len(sent) == 1
    # market crashes: spot far below -> the bull trade must be closed by itself
    crash = make_chain(spot=25300, put_wall=25000, call_wall=25500, fresh="calls", day_move="down")

    class Crash(DemoSource):
        def chain(self, symbol, expiry, is_index=True):
            return crash
    pilot.clients = {"nse": Crash()}
    pilot.cycle(DEMO_NOW + timedelta(minutes=10))
    assert not journal.open_trades(cfg["data_dir"], "NIFTY")
    assert any(e["kind"] == "exit" for e in pilot.events) and any("CLOSED" in t for t in sent)
    assert in_session(cfg, datetime(2026, 12, 7, 10, 0)) and not in_session(cfg, datetime(2026, 12, 6, 10, 0))


# ---------------------------------------------------------------- hosted page (GitHub publish)
def test_publish_due_only_in_market_hours_plus_one_after_close(cfg):
    from nse_options_agent.publish import due
    mon = datetime(2026, 12, 7)
    assert due(cfg, mon.replace(hour=8, minute=0), None)                       # first ever run
    assert due(cfg, mon.replace(hour=11), "2026-12-07T10:55")                  # in session
    assert not due(cfg, mon.replace(hour=9, minute=0), "2026-12-04T15:30")     # before the open
    assert due(cfg, mon.replace(hour=15, minute=35), "2026-12-07T15:25")       # one run after the close
    assert not due(cfg, mon.replace(hour=15, minute=40), "2026-12-07T15:35")   # ...only one
    assert not due(cfg, datetime(2026, 12, 6, 11, 0), "2026-12-04T15:35")      # Sunday


def test_publish_writes_state_and_keeps_paper_trades_between_runs(tmp_path, cfg):
    import json
    from datetime import timedelta
    from nse_options_agent.demo import DEMO_NOW, DemoSource, demo_kw
    from nse_options_agent.publish import publish
    cfg["autopilot"]["watchlist"] = ["NIFTY"]
    out = str(tmp_path / "site")
    # after the close: prices shown, but no practice trade on closing quotes
    late = DEMO_NOW.replace(hour=15, minute=35)
    res = publish(dict(cfg), out, clients={"nse": DemoSource()}, clock=lambda: late, extra_kw=demo_kw)
    st = json.load(open(os.path.join(out, "state.json")))
    assert res["ran"] and st["hosted"] and st["session"]["start"] == "09:20"
    assert st["signals"][0]["decision"] == "TRADE" and st["paper"]["stats"]["open"] == 0
    assert st["next_run"] == "2026-12-08T09:20" and not st["settings"]["groww"]
    # next morning in session: the same idea now opens a practice trade, kept on disk for the next run
    nxt = DEMO_NOW + timedelta(days=1)
    publish(dict(cfg), out, clients={"nse": DemoSource()}, clock=lambda: nxt, extra_kw=demo_kw)
    st = json.load(open(os.path.join(out, "state.json")))
    assert st["paper"]["stats"]["open"] == 1 and st["in_session"]
    publish(dict(cfg), out, clients={"nse": DemoSource()}, clock=lambda: nxt + timedelta(minutes=5), extra_kw=demo_kw)
    st = json.load(open(os.path.join(out, "state.json")))
    assert st["paper"]["stats"]["open"] == 1 and st["last_run"] == "2026-12-08T11:05"
    # before the open a run changes nothing
    assert publish(dict(cfg), out, clients={"nse": DemoSource()}, clock=lambda: nxt.replace(hour=8),
                   extra_kw=demo_kw)["ran"] is False


def test_publish_refuses_secrets_in_public_folder(tmp_path, cfg):
    from nse_options_agent.publish import publish
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "secrets.json").write_text("{}")
    with pytest.raises(SystemExit):
        publish(cfg, str(tmp_path), force=True)


def test_nse_client_follows_com_to_in_redirect(monkeypatch):
    """Since Dec 2026 www.nseindia.com answers 301 -> www.nseindia.in; the client must still get data."""
    from nse_options_agent import data_nse

    class R:
        def __init__(self, code, text):
            self.status_code, self.text = code, text

        def json(self):
            import json
            return json.loads(self.text)

    calls = []

    class Sess:
        headers, cookies = {}, {}

        def get(self, url, params=None, timeout=None):
            calls.append(url)               # requests follows the 301 itself; model the final answer
            if "contract-info" in url:
                return R(200, '{"expiryDates": ["22-Dec-2026", "29-Dec-2026"]}')
            return R(200, "<html>")

    cl = data_nse.NSEClient(["https://www.nseindia.com", "https://www.nseindia.in"])
    cl.session = Sess()
    from datetime import date
    assert cl.expiries("NIFTY") == [date(2026, 12, 22), date(2026, 12, 29)]
    assert calls[0].endswith("/option-chain")
