#!/usr/bin/env python3
"""Serve the BTC regime page and keep its data fresh. Standard library only.

A background thread runs fetch.py on the widget's schedule and backfill.py
when days are missing. Requests only ever read the files those leave behind,
apart from POST /api/refresh, which is limited for everyone together.
"""

import gzip
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backfill as b

f = b.f
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
SECURITY = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def env_int(name, default, low, high):
    try:
        return min(high, max(low, int(os.environ.get(name, default))))
    except ValueError:
        return default


def public_history(history, backfilled):
    """One row a day. A full reading beats a rebuilt day, which beats a partial reading."""
    readings, rebuilt = b.read_records(history), b.read_records(backfilled)
    rows = []
    for date in sorted(readings.keys() | rebuilt.keys()):
        real, made = readings.get(date), rebuilt.get(date)
        record = real if real and (not made or real["scored"] >= made["scored"]) else made
        full = record["scored"] == len(f.SIGNALS)
        rows.append({
            "date": date, "price": record.get("price"), "score": record.get("score") if full else None,
            "regime": record.get("regime"), "signals": record["signals"], "values": record.get("values") or {},
            "rebuilt": record is made,
        })
    return rows


class App:
    def __init__(self):
        self.cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / f.APP
        self.config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / f.APP / "config.json"
        self.days = env_int("BACKFILL_DAYS", 365, 0, b.MAX_DAYS)
        self.cooldown = env_int("REFRESH_COOLDOWN_SECONDS", 300, 60, 86400)
        self.fetching = threading.Lock()
        self.refresh_guard = threading.Lock()
        self.next_refresh = 0.0
        self.next_try = 0.0
        self.fetch_failed = False
        self.backfilling = False
        self.history_guard = threading.Lock()
        self.history_key, self.history_rows = None, []

    # -- jobs

    def run(self, script, args, timeout):
        try:
            code = subprocess.run([sys.executable, "-B", str(script), *args], timeout=timeout).returncode
        except (OSError, subprocess.TimeoutExpired) as error:
            print("%s: %s" % (Path(script).name, type(error).__name__), file=sys.stderr, flush=True)
            return False
        return code == 0

    def fetch(self, *args):
        with self.fetching:
            self.fetch_failed = not self.run(HERE.parent / "fetch.py", args, 150)

    def fetch_due(self, now):
        state = f.read_json(self.cache / "state.json")
        checked, minutes = state.get("checked_at"), state.get("refresh_minutes")
        if not isinstance(checked, int) or not isinstance(minutes, int) or checked > now + 60:
            return True
        return minutes > 0 and now - checked >= minutes * 60

    def backfill_once(self, now):
        folder = b.state_dir()
        todo = b.plan(f.read_json(folder / "backfill-meta.json"), b.complete_dates(folder), b.to_date(now), self.days, now)
        if not todo:
            return
        self.backfilling = True
        try:
            if self.run(HERE / "backfill.py", ["--days", str(self.days), "--since", todo[0]], 1800):
                self.fetch()  # the regime and weekly trend can now use those days
        finally:
            self.backfilling = False

    def schedule(self, step, seconds):
        def loop():
            while True:
                try:
                    step(time.time())
                except Exception as error:  # the page must outlive one bad round
                    print("scheduler: %r" % error, file=sys.stderr, flush=True)
                time.sleep(seconds)
        threading.Thread(target=loop, daemon=True).start()

    def fetch_step(self, now):
        # A fetcher that keeps failing leaves no fresh state: do not hammer.
        if now >= self.next_try and self.fetch_due(now):
            self.fetch()
            self.next_try = now + 300 if self.fetch_failed else 0

    def start(self):
        self.schedule(self.fetch_step, 60)
        if self.days:
            self.schedule(self.backfill_once, 600)

    # -- answers

    def refresh(self):
        """Seconds until the next refresh is allowed; 0 when one was started."""
        with self.refresh_guard:
            wait = self.next_refresh - time.monotonic()
            if wait > 0:
                return math.ceil(wait)
            if self.fetching.locked():
                return 5
            self.next_refresh = time.monotonic() + self.cooldown
        threading.Thread(target=self.fetch, args=("--live",), daemon=True).start()
        return 0

    def state(self):
        return {"state": f.read_json(self.cache / "state.json") or None, "now": int(time.time()),
                "fetching": self.fetching.locked(), "fetch_failed": self.fetch_failed}

    def history(self):
        folder = b.state_dir()
        paths = [folder / "history.jsonl", folder / "backfill.jsonl"]
        with self.history_guard:
            key = [(p.stat().st_mtime_ns, p.stat().st_size) if p.exists() else None for p in paths]
            if key != self.history_key:
                self.history_rows, self.history_key = public_history(*(b.read_text(p) for p in paths)), key
        try:  # load_config would create the file; a request should not
            score = f.merge_config(f.DEFAULTS, json.loads(self.config.read_text()))["score"]
        except (OSError, ValueError):
            score = f.DEFAULTS["score"]
        return {"days": self.history_rows, "backfilling": self.backfilling,
                "backfill_errors": f.read_json(folder / "backfill-meta.json").get("errors") or [],
                "yellow_min": score["yellow_min"], "green_min": score["green_min"]}

    def healthy(self):
        """Fails only when the scheduler has stopped, not when a source has."""
        state = f.read_json(self.cache / "state.json")
        minutes = state.get("refresh_minutes")
        return not minutes or time.time() - state.get("checked_at", 0) < max(1800, minutes * 180)


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "btc-regime", ""
    timeout = 15
    app = None

    def reply(self, code, body, kind, headers=()):
        extra = dict(headers)
        if len(body) > 1000 and "gzip" in self.headers.get("Accept-Encoding", ""):
            body, extra["Content-Encoding"] = gzip.compress(body, 6), "gzip"
        self.send_response(code)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), "Vary": "Accept-Encoding",
                            "Cache-Control": "no-cache", **SECURITY, **extra}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def reply_json(self, code, value, headers=()):
        self.reply(code, json.dumps(value, ensure_ascii=False).encode(), "application/json", headers)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            name, kind = STATIC[path]
            self.reply(200, (HERE / "static" / name).read_bytes(), kind)
        elif path == "/api/state":
            self.reply_json(200, self.app.state())
        elif path == "/api/history":
            self.reply_json(200, self.app.history())
        elif path == "/healthz":
            ok = self.app.healthy()
            self.reply_json(200 if ok else 503, {"ok": ok})
        else:
            self.reply_json(404, {"error": "not found"})

    do_HEAD = do_GET

    def do_POST(self):
        if self.path != "/api/refresh":
            return self.reply_json(404, {"error": "not found"})
        wait = self.app.refresh()
        if wait:
            self.reply_json(429, {"retry_after": wait}, {"Retry-After": str(wait)})
        else:
            self.reply_json(202, {"started": True})

    def log_message(self, *args):
        pass  # the reverse proxy keeps the access log


def main():
    Handler.app = App()
    Handler.app.start()
    port = env_int("PORT", 8787, 1, 65535)
    server = ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), port), Handler)
    # As a container's first process, Python would otherwise ignore docker stop.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print("Listening on port %d" % port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
