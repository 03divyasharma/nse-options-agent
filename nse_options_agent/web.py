"""Local web UI: python -m nse_options_agent ui  ->  http://127.0.0.1:8765

Standard library only. Listens on localhost by default, so nobody else on
your network can use it. It never places orders.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import journal
from .config import data_dir
from .models import to_dict
from .runner import run_review, run_signal

HERE = os.path.dirname(os.path.abspath(__file__))
UI_FILE = os.path.join(HERE, "ui", "index.html")
_lock = threading.Lock()


def _samples_dir() -> str:
    for d in (os.path.join(os.path.dirname(HERE), "samples"), os.path.join(os.path.dirname(os.path.dirname(HERE)), "samples")):
        if os.path.isdir(d):
            return d
    raise FileNotFoundError("samples folder not found")


def _cfg_for(base: dict, req: dict) -> dict:
    cfg = copy.deepcopy(base)
    if req.get("capital"):
        cfg["capital"] = float(req["capital"])
    if req.get("risk_pct"):
        cfg["risk_per_trade_pct"] = float(req["risk_pct"])
    if req.get("style") in ("auto", "buyer_only"):
        cfg["style"] = req["style"]
    return cfg


def _data_kwargs(req: dict, tmpdir: str) -> dict:
    src = req.get("source", "live")
    kw: dict = {"expiry": req.get("expiry") or None, "spot": float(req["spot"]) if req.get("spot") else None}
    if src == "demo":
        s = _samples_dir()
        kw.update(csv=os.path.join(s, "NIFTY_option_chain_sample.csv"), expiry="2026-12-15",
                  spot=kw["spot"] or 26150.0, history_csv=os.path.join(s, "NIFTY_daily_sample.csv"),
                  vix_csv=os.path.join(s, "INDIAVIX_daily_sample.csv"), now=datetime(2026, 12, 7, 11, 0), offline=True)
        return kw
    if src in ("csv", "json"):
        text = req.get("file_text") or ""
        if not text.strip():
            raise ValueError("Choose the option-chain file first.")
        path = os.path.join(tmpdir, "chain." + src)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        kw["csv" if src == "csv" else "json_path"] = path
    kw["offline"] = bool(req.get("offline"))
    return kw


def _chain_rows(sig: dict, around: int = 14) -> list[dict]:
    ch = sig["_chain"]
    atm = sig["analysis"]["atm"]
    rows = sorted(ch.rows, key=lambda r: abs(r.strike - atm))[: 2 * around + 1]
    return [{"k": r.strike, "ce_oi": r.ce.oi, "pe_oi": r.pe.oi, "ce_chg": r.ce.chg_oi, "pe_chg": r.pe.chg_oi,
             "ce_ltp": r.ce.ltp, "pe_ltp": r.pe.ltp, "ce_iv": r.ce.iv, "pe_iv": r.pe.iv}
            for r in sorted(rows, key=lambda r: r.strike)]


def signal_payload(sig: dict) -> dict:
    out = to_dict({k: v for k, v in sig.items() if not k.startswith("_")})
    out["chain_rows"] = _chain_rows(sig)
    return out


def paper_payload(cfg: dict) -> dict:
    ddir = data_dir(cfg)
    trades = journal._load(ddir)
    return {"stats": journal.stats(ddir), "open": [t for t in trades if t["status"] == "OPEN"],
            "closed": [t for t in trades if t["status"] == "CLOSED"][-30:]}


def make_handler(base_cfg: dict):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(UI_FILE, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if self.path == "/api/ping":
                return self._json(200, {"ok": True, "capital": base_cfg["capital"],
                                        "risk_pct": base_cfg["risk_per_trade_pct"], "style": base_cfg["style"]})
            if self.path == "/api/paper":
                return self._json(200, paper_payload(base_cfg))
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 20_000_000:
                    raise ValueError("Upload too large.")
                req = json.loads(self.rfile.read(n) or b"{}")
                cfg = _cfg_for(base_cfg, req)
                sym = (req.get("symbol") or "NIFTY").strip().upper()
                if req.get("source") == "demo":
                    sym = "NIFTY"
                with tempfile.TemporaryDirectory() as tmp, _lock:
                    kw = _data_kwargs(req, tmp)
                    if self.path == "/api/signal":
                        sig = run_signal(cfg, sym, **kw)
                        return self._json(200, signal_payload(sig))
                    if self.path == "/api/review":
                        rev, sig = run_review(cfg, sym, req.get("position", ""), **kw)
                        return self._json(200, {"review": rev, "signal": signal_payload(sig)})
                    if self.path == "/api/paper/open":
                        sig = run_signal(cfg, sym, log=False, **kw)
                        if sig["decision"] != "TRADE":
                            raise ValueError("The signal is WAIT now - nothing to log.")
                        t = journal.open_trade(data_dir(cfg), sig)
                        return self._json(200, {"trade": t, "paper": paper_payload(cfg)})
                    if self.path == "/api/paper/mark":
                        from .bot import mark_paper_trades
                        msgs = mark_paper_trades(cfg, sym, **kw)
                        return self._json(200, {"messages": msgs, "paper": paper_payload(cfg)})
                self._json(404, {"error": "unknown endpoint"})
            except Exception as e:  # shown to the user in the page
                self._json(400, {"error": f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else str(e)})
    return H


def export_preview(cfg: dict, out_path: str) -> str:
    """Write a static copy of the UI with sample results built in (no server needed)."""
    cfg = copy.deepcopy(cfg)
    cfg["capital"] = 300000
    with tempfile.TemporaryDirectory() as tmp:
        cfg["data_dir"] = tmp
        kw = _data_kwargs({"source": "demo"}, tmp)
        sig = run_signal(cfg, "NIFTY", log=False, **kw)
        legs = sig["plan"]["legs"] if sig.get("plan") else []
        pos = "; ".join(f"{l.action} {l.strike:g} {l.opt_type} @ {l.price} x 1" for l in legs) or "BUY 26200 CE @ 140 x 1"
        rev, _ = run_review(cfg, "NIFTY", pos, **kw)
        if sig["decision"] == "TRADE":
            journal.open_trade(tmp, sig)
        demo = {"signal": signal_payload(sig), "review": rev, "position": pos, "paper": paper_payload(cfg),
                "capital": cfg["capital"]}
    html = open(UI_FILE, encoding="utf-8").read()
    blob = json.dumps(demo, default=str).replace("</", "<\\/")
    html = html.replace("window.DEMO = null;", f"window.DEMO = {blob};", 1)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return out_path


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    srv = ThreadingHTTPServer((host, port), make_handler(cfg))
    url = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{port}/"
    print(f"NSE options desk running at {url}  (Ctrl+C to stop)")
    if host not in ("127.0.0.1", "localhost"):
        print("Warning: listening beyond this computer - anyone on your network can open it.")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
