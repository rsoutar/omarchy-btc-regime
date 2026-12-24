import copy
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "web"), str(ROOT / "tests")]
import backfill as b
import server
from fake_sources import Sources

f = b.f
C = f.DEFAULTS
NOW = 1798118894  # 2026-12-24 UTC
START, END = "2026-11-24", "2026-12-23"


def collect(start=START, end=END, down=()):
    sources = Sources(NOW, down)
    with mock.patch.object(urllib.request.OpenerDirector, "open", lambda self, *a, **k: sources.open(*a, **k)), \
            mock.patch.object(b.time, "sleep"), mock.patch("builtins.print"):
        return (*b.collect(start, end), sources)


def dates(start, end):
    return [b.shift(start, i) for i in range(f.days_between(start, end) + 1)]


class Folder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = {"XDG_%s_HOME" % k: temp.name + "/" + k.lower() for k in ("CACHE", "CONFIG", "STATE")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.state = b.state_dir()
        self.state.mkdir(parents=True)


class Rebuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archives, cls.errors, cls.sources = collect()

    def test_every_day_gets_a_full_record(self):
        self.assertEqual(self.errors, [])
        records = b.rebuild(self.archives, C, dates(START, END), [])
        self.assertEqual([r["date"] for r in records], dates(START, END))
        self.assertTrue(all(r["scored"] == 5 and r["backfilled"] for r in records))

    def test_long_ranges_are_paged_without_holes(self):
        archives, errors, _ = collect("2025-12-24", END)
        self.assertEqual(errors, [])
        records = b.rebuild(archives, C, dates("2025-12-24", END), [])
        self.assertEqual((len(records), {r["scored"] for r in records}), (365, {5}))
        self.assertEqual(len(archives["oi"]), 366)

    def test_a_day_only_sees_what_was_published(self):
        entries, now = b.entries_for("2026-12-15", self.archives)  # a Tuesday
        last = {k: entries[k]["data"]["rows"][-1][0] for k in ("real_yield", "dollar", "etf", "candles")}
        self.assertEqual(last, {"real_yield": "2026-12-14", "dollar": "2026-12-11", "etf": "2026-12-14",
                                "candles": "2026-12-15"})
        self.assertEqual(b.to_date(now), "2026-12-15")
        # On Sunday the Fed's last release is still the one from Monday.
        entries, _ = b.entries_for("2026-12-13", self.archives)
        self.assertEqual(entries["dollar"]["data"]["rows"][-1][0], "2026-12-04")

    def test_later_data_does_not_change_an_earlier_day(self):
        cut = copy.deepcopy(self.archives)
        for name in ("candles", "yields", "dollar", "etf"):
            cut[name] = [r for r in cut[name] if r[0] <= "2026-12-15"]
        cut["supply"] = {d: v for d, v in cut["supply"].items() if d <= "2026-12-15"}
        day = ["2026-12-15"]
        self.assertEqual(b.rebuild(cut, C, day, []), b.rebuild(self.archives, C, day, []))

    def test_one_dead_source_costs_one_signal(self):
        archives, errors, _ = collect(down=["stablecoins.llama.fi"])
        self.assertEqual(errors, ["stablecoins: HTTP 503"])
        record = b.rebuild(archives, C, [END], [])[0]
        self.assertEqual((record["scored"], record["signals"]["stablecoins"]), (4, "unknown"))

    def test_fallbacks(self):
        archives, errors, sources = collect(down=["fapi.binance.com", "data-api.binance.vision", "www.coinboss.com"])
        self.assertEqual(errors, [])
        self.assertEqual(b.rebuild(archives, C, [END], [])[0]["scored"], 5)
        self.assertTrue(any("bybit.com/v5/market/funding" in u for u in sources.urls))

    def test_missing_open_interest_does_not_change_the_score(self):
        without = {k: v for k, v in self.archives.items() if k != "oi"}
        scores = [[r["score"] for r in b.rebuild(a, C, dates(START, END), [])] for a in (self.archives, without)]
        self.assertEqual(*scores)

    def test_no_prices_no_records(self):
        archives, errors, _ = collect(down=["api.exchange.coinbase.com", "data-api.binance.vision", "api.binance.com"])
        self.assertEqual((archives, len(errors)), ({}, 1))


class Plan(unittest.TestCase):
    def plan(self, meta, complete, now=NOW):
        return b.plan(meta, set(complete), "2026-12-24", 5, now)

    def test_plan(self):
        week = dates("2026-12-19", "2026-12-23")
        old = NOW - 86400
        self.assertEqual(self.plan({}, []), week)
        self.assertEqual(self.plan({}, week), [])
        done = {"ran_at": old, "days": 5, "through": "2026-12-21", "errors": []}
        self.assertEqual(self.plan(done, week[2:]), [])                 # nobody has those days
        self.assertEqual(self.plan(done, week[:3]), week[3:])           # the server was off
        self.assertEqual(self.plan({**done, "errors": ["x"]}, week[2:]), week[:2])
        self.assertEqual(self.plan({**done, "errors": ["x"], "ran_at": NOW - 60}, week[2:]), [])
        self.assertEqual(self.plan({**done, "days": 3}, week[2:]), week[:2])  # a longer range was asked for


class Run(Folder):
    def run_backfill(self, *args, down=()):
        sources = Sources(NOW, down)
        with mock.patch.object(urllib.request.OpenerDirector, "open", lambda s, *a, **k: sources.open(*a, **k)), \
                mock.patch.object(b.time, "sleep"), mock.patch.object(b.time, "time", return_value=NOW), \
                mock.patch("builtins.print"):
            b.main(["--days", "20", *args])
        return b.read_records((self.state / "backfill.jsonl").read_text())

    def test_real_readings_are_left_alone(self):
        real = json.dumps({"date": "2026-12-20", "score": 1, "scored": 5, "signals": {}, "price": 1}) + "\n"
        (self.state / "history.jsonl").write_text(real)
        records = self.run_backfill()
        self.assertEqual((self.state / "history.jsonl").read_text(), real)
        self.assertEqual(len(records), 19)
        self.assertNotIn("2026-12-20", records)

    def test_a_worse_retry_keeps_the_better_day(self):
        self.run_backfill(down=["stablecoins.llama.fi"])
        records = self.run_backfill(down=["www.coinboss.com", "bitcoin-data.com", "stablecoins.llama.fi"])
        self.assertEqual({r["scored"] for r in records.values()}, {4})
        records = self.run_backfill()
        self.assertEqual({r["scored"] for r in records.values()}, {5})

    def test_fetch_uses_rebuilt_days(self):
        self.run_backfill()
        sources = Sources(NOW)
        with mock.patch.object(urllib.request.OpenerDirector, "open", lambda s, *a, **k: sources.open(*a, **k)), \
                mock.patch.object(f.time, "time", return_value=NOW):
            f.main([])
            state = json.loads((Path(os.environ["XDG_CACHE_HOME"]) / f.APP / "state.json").read_text())
            self.assertEqual(state["scored"], 5)
            self.assertIsNotNone(state["score_week_ago"])
            self.assertEqual(len((self.state / "history.jsonl").read_text().splitlines()), 1)
            # --live leaves the daily feeds, and their request limits, alone.
            sources.urls.clear()
        with mock.patch.object(urllib.request.OpenerDirector, "open", lambda s, *a, **k: sources.open(*a, **k)), \
                mock.patch.object(f.time, "time", return_value=NOW + 120):
            f.main(["--live"])
        hosts = {u.split("/")[2] for u in sources.urls}
        self.assertIn("api.exchange.coinbase.com", hosts)
        self.assertFalse(hosts & {"www.coinboss.com", "fred.stlouisfed.org", "stablecoins.llama.fi"})


class PublicHistory(unittest.TestCase):
    def test_precedence(self):
        def line(date, scored, price):
            return json.dumps({"date": date, "score": 3, "scored": scored, "price": price, "signals": {}}) + "\n"
        rows = server.public_history(line("2026-12-01", 5, 1) + "broken\n" + line("2026-12-02", 4, 1),
                                     line("2026-12-01", 5, 2) + line("2026-12-02", 5, 2) + line("2026-12-03", 4, 2))
        self.assertEqual([(r["price"], r["rebuilt"], r["score"]) for r in rows], [(1, False, 3), (2, True, 3), (2, True, None)])


class Http(Folder):
    def setUp(self):
        super().setUp()
        self.app = server.App()
        handler = type("H", (server.Handler,), {"app": self.app})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def ask(self, path, method="GET"):
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (self.http.server_port, path), method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=5) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def test_pages_and_empty_data(self):
        for path in server.STATIC:
            self.assertEqual(self.ask(path)[0], 200)
        self.assertIsNone(json.loads(self.ask("/api/state")[2])["state"])
        self.assertEqual(json.loads(self.ask("/api/history")[2])["days"], [])
        self.assertEqual(self.ask("/healthz")[0], 200)

    def test_nothing_else_is_served(self):
        self.app.config.parent.mkdir(parents=True)
        self.app.config.write_text('{"etf": {"cryptoetf_api_key": "SECRET"}}')
        for path in ("/../fetch.py", "/server.py", "/static/index.html", "/config.json", "/%2e%2e/fetch.py"):
            self.assertEqual(self.ask(path)[0], 404)
        for path in ("/api/state", "/api/history"):
            self.assertNotIn(b"SECRET", self.ask(path)[2])

    def test_refresh_is_limited_for_everyone(self):
        with mock.patch.object(self.app, "run", return_value=True) as run:
            self.assertEqual(self.ask("/api/refresh", "POST")[0], 202)
            code, headers, _ = self.ask("/api/refresh", "POST")
            self.assertEqual(code, 429)
            self.assertGreater(int(headers["Retry-After"]), 0)
            self.assertEqual(self.ask("/api/refresh")[0], 404)
            with self.app.fetching:
                pass
            self.assertLessEqual(run.call_count, 1)

    def test_health_fails_when_the_scheduler_stops(self):
        self.app.cache.mkdir(parents=True)
        path = self.app.cache / "state.json"
        path.write_text(json.dumps({"checked_at": int(server.time.time()), "refresh_minutes": 15}))
        self.assertEqual(self.ask("/healthz")[0], 200)
        path.write_text(json.dumps({"checked_at": 1, "refresh_minutes": 15}))
        self.assertEqual(self.ask("/healthz")[0], 503)


if __name__ == "__main__":
    unittest.main()
