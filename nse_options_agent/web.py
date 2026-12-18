"""Local web dashboard: python -m nse_options_agent ui  ->  http://127.0.0.1:8765

Fully automatic: the autopilot fetches option chains itself (Groww API or NSE),
re-scans every few minutes in market hours, logs and closes paper trades.
Nothing to upload. Standard library only; listens on this computer only.
It never places orders.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import journal
from .autopilot import Autopilot, signal_payload, telegram_notifier
from .config import _merge, data_dir, load_secrets, save_secrets
from .data_groww import GrowwClient
from .runner import run_review

HERE = os.path.dirname(os.path.abspath(__file__))
UI_FILE = os.path.join(HERE, "ui", "index.html")
SETTING_KEYS = ("capital", "risk_per_trade_pct", "style")
PILOT_KEYS = ("interval_min", "auto_paper", "watchlist")


def _origins(cfg: dict) -> list:
    return cfg.get("web_origins") or []


def paper_payload(cfg: dict) -> dict:
    ddir = data_dir(cfg)
    trades = journal._load(ddir)
    return {"stats": journal.stats(ddir), "open": [t for t in trades if t["status"] == "OPEN"],
            "closed": [t for t in trades if t["status"] == "CLOSED"][-30:]}


def settings_payload(cfg: dict, demo: bool = False) -> dict:
    s = load_secrets(cfg)
    return {"capital": cfg["capital"], "risk_pct": cfg["risk_per_trade_pct"], "style": cfg["style"],
            "interval_min": cfg["autopilot"]["interval_min"], "auto_paper": cfg["autopilot"].get("auto_paper", True),
            "watchlist": cfg["autopilot"]["watchlist"], "data_sources": cfg.get("data_sources"),
            "groww": GrowwClient.configured(s), "groww_auto_login": bool(s.get("GROWW_TOTP_KEY") and s.get("GROWW_TOTP_SECRET")),
            "telegram": bool(s.get("TELEGRAM_BOT_TOKEN") and s.get("TELEGRAM_CHAT_ID")), "demo": demo}


def apply_settings(cfg: dict, req: dict, persist: bool = True) -> None:
    """Change settings live and save them to the user's config.json."""
    upd: dict = {}
    if req.get("capital") not in (None, ""):
        upd["capital"] = max(1000.0, float(req["capital"]))
    if req.get("risk_pct") not in (None, ""):
        upd["risk_per_trade_pct"] = min(10.0, max(0.1, float(req["risk_pct"])))
    if req.get("style") in ("auto", "buyer_only"):
        upd["style"] = req["style"]
    ap: dict = {}
    if req.get("interval_min") not in (None, ""):
        ap["interval_min"] = min(60, max(1, int(req["interval_min"])))
    if "auto_paper" in req:
        ap["auto_paper"] = bool(req["auto_paper"])
    if req.get("watchlist"):
        wl = req["watchlist"] if isinstance(req["watchlist"], list) else str(req["watchlist"]).replace(",", " ").split()
        ap["watchlist"] = [w.strip().upper() for w in wl if w.strip()][:12]
    if ap:
        upd["autopilot"] = ap
    merged = _merge(cfg, upd)
    cfg.clear()
    cfg.update(merged)
    if not persist:
        return
    path = cfg.get("_config_path") or os.path.join(data_dir(cfg), "config.json")
    cur = {}
    try:
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
    except (OSError, ValueError):
        pass
    with open(path, "w", encoding="utf-8") as f:
        json.dump(_merge(cur, upd), f, indent=2)
    cfg["_config_path"] = path


class Desk:
    """Everything the page needs: the config, the autopilot, demo switches."""

    def __init__(self, cfg: dict, demo: bool = False, pilot: Autopilot | None = None):
        self.demo = demo
        self.lock = threading.Lock()
        if demo:
            from .demo import DEMO_NOW, DemoSource, demo_cfg, demo_kw
            self._tmp = tempfile.TemporaryDirectory()
            self.cfg = demo_cfg(cfg, self._tmp.name)
            self.pilot = pilot or Autopilot(self.cfg, clients={"nse": DemoSource()}, clock=lambda: DEMO_NOW,
                                            extra_kw=demo_kw)
        else:
            self.cfg = cfg
            self.pilot = pilot or Autopilot(cfg, notify=telegram_notifier(cfg))

    def review_kw(self, sym: str) -> dict:
        kw = {"now": self.pilot.clock(), "clients": self.pilot.clients}
        if self.pilot.extra_kw:
            kw.update(self.pilot.extra_kw(sym))
        return kw

    def state(self) -> dict:
        st = self.pilot.state()
        st["paper"] = paper_payload(self.cfg)
        st["settings"] = settings_payload(self.cfg, self.demo)
        return st


def make_handler(desk: Desk):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            o = self.headers.get("Origin")
            if o and o in _origins(desk.cfg):       # the hosted page (GitHub Pages) may read the local desk
                self.send_header("Access-Control-Allow-Origin", o)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def _host_ok(self) -> bool:
            # DNS-rebinding guard: a malicious site can point its own domain at 127.0.0.1,
            # so only requests addressed to this computer by name are answered.
            host = (self.headers.get("Host") or "").lower()
            bound, port = self.server.server_address[:2]
            if bound not in ("127.0.0.1", "localhost", "::1"):
                return True                  # user chose to serve the network (warned at start)
            return host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            if self.path in ("/", "/index.html"):
                with open(UI_FILE, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if self.path == "/api/ping":
                return self._json(200, {"ok": True})
            if self.path == "/api/state":
                return self._json(200, desk.state())
            self._send(404, b"not found", "text/plain")

        def _local_page(self) -> bool:
            origin = self.headers.get("Origin")
            return not origin or origin.split("://", 1)[-1] == self.headers.get("Host", "")

        def _same_origin(self) -> bool:
            # blocks other websites from poking this local server (CSRF); the hosted page is allowed
            if not (self._local_page() or self.headers.get("Origin") in _origins(desk.cfg)):
                return False
            return (self.headers.get("Content-Type") or "").startswith("application/json")

        def do_OPTIONS(self):   # CORS preflight from the hosted page
            o = self.headers.get("Origin")
            if not self._host_ok() or o not in _origins(desk.cfg):
                return self._send(403, b"", "text/plain")
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            if not self._host_ok() or not self._same_origin():
                return self._json(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    raise ValueError("Request too large.")
                req = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/api/refresh":
                    desk.pilot.refresh_now()
                    return self._json(200, {"ok": True})
                if self.path in ("/api/settings", "/api/setup") and not self._local_page():
                    raise ValueError("For safety, settings and keys can be changed only on the local page: http://127.0.0.1:8765")
                if self.path == "/api/settings":
                    with desk.lock:
                        apply_settings(desk.cfg, req, persist=not desk.demo)
                    desk.pilot.refresh_now()
                    return self._json(200, desk.state())
                if self.path == "/api/setup":
                    if not self._local_page():
                        raise ValueError("For safety, keys can be entered only on the local page: http://127.0.0.1:8765/#settings")
                    if desk.demo:
                        raise ValueError("Demo mode: keys are not saved.")
                    keys = {k: str(req.get(k) or "").strip() for k in
                            ("GROWW_TOTP_KEY", "GROWW_TOTP_SECRET", "GROWW_ACCESS_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")}
                    save_secrets(desk.cfg, keys)
                    desk.pilot.notify = telegram_notifier(desk.cfg)
                    desk.pilot.refresh_now()
                    return self._json(200, desk.state())
                if self.path == "/api/review":
                    sym = (req.get("symbol") or "NIFTY").strip().upper()
                    rev, sig = run_review(desk.cfg, sym, req.get("position", ""), **desk.review_kw(sym))
                    return self._json(200, {"review": rev, "signal": signal_payload(sig)})
                self._json(404, {"error": "unknown endpoint"})
            except Exception as e:  # shown to the user in the page
                self._json(400, {"error": str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"})
    return H


def export_preview(cfg: dict, out_path: str) -> str:
    """Write a static copy of the dashboard with a demo autopilot run built in (no server needed)."""
    cfg = copy.deepcopy(cfg)
    cfg["capital"] = 300000
    desk = Desk(cfg, demo=True)
    desk.pilot.cycle()
    nifty = next(s for s in desk.pilot.state()["signals"] if s["symbol"] == "NIFTY")
    legs = (nifty.get("plan") or {}).get("legs") or []
    pos = "; ".join(f"{l['action']} {l['strike']:g} {l['opt_type']} @ {l['price']} x 1" for l in legs) or "BUY 26200 CE @ 140 x 1"
    rev, _ = run_review(desk.cfg, "NIFTY", pos, **desk.review_kw("NIFTY"))
    st = desk.state()
    st["running"] = True
    st["next_run"] = "2026-12-07T11:05"
    demo = {"state": st, "review": rev, "position": pos}
    html = open(UI_FILE, encoding="utf-8").read()
    blob = json.dumps(demo, default=str).replace("</", "<\\/")
    html = html.replace("window.DEMO = null;", f"window.DEMO = {blob};", 1)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    return out_path


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True, demo: bool = False) -> int:
    desk = Desk(cfg, demo=demo)
    desk.pilot.start()
    srv = ThreadingHTTPServer((host, port), make_handler(desk))
    url = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{port}/"
    print(f"NSE options desk running at {url}  (Ctrl+C to stop)")
    print("Autopilot on: " + ", ".join(desk.cfg["autopilot"]["watchlist"])
          + f" every {desk.cfg['autopilot']['interval_min']} min in market hours"
          + (" [DEMO data]" if demo else ""))
    if host not in ("127.0.0.1", "localhost"):
        print("Warning: listening beyond this computer - anyone on your network can open it.")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        desk.pilot.stop()
    return 0
