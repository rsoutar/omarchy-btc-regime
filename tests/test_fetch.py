import copy
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

sys.dont_write_bytecode = True  # a __pycache__ here would reload the plugin
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fetch as f

C = f.DEFAULTS
NOW = 1798118894  # 2026-12-24 UTC
TODAY = "2026-12-24"


def rows(values, end="2026-12-23"):
    last = f.datetime.strptime(end, "%Y-%m-%d")
    n = len(values)
    return [[(last - f.timedelta(days=n - 1 - i)).strftime("%Y-%m-%d"), v] for i, v in enumerate(values)]


def series(values):
    return {"rows": rows(values)}


def candles(closes, lows=None):
    lows = lows or [c - 1 for c in closes]
    return {"rows": [[d, c + 1, low, c] for (d, c), low in zip(rows(closes), lows)]}


RISING = [2 + i / 100 for i in range(40)]
FALLING = RISING[::-1]


class Signals(unittest.TestCase):
    def macro(self, y, d):
        return f.macro_signal(series(y), series(d), C["macro"])[0]

    def test_macro(self):
        self.assertEqual(self.macro(FALLING, FALLING), "green")
        self.assertEqual(self.macro(FALLING, RISING), "yellow")
        self.assertEqual(self.macro(RISING, FALLING), "red")
        self.assertEqual(self.macro([2.0] * 40, FALLING), "yellow")
        # Above its average but already turning down is mixed, not red.
        self.assertEqual(self.macro([2.0] * 30 + [3.0] * 6 + [2.9] * 4, FALLING), "yellow")

    def test_etf(self):
        def status(v): return f.etf_signal(series(v), C["etf"])[0]
        self.assertEqual(status([-50.0] * 5 + [100.0] * 5), "green")
        self.assertEqual(status([-100.0] * 10), "red")
        # One big day does not make a majority.
        self.assertEqual(status([-10.0] * 5 + [-10.0, -10.0, -10.0, -10.0, 900.0]), "yellow")
        # A bad week after a strong one is not yet sustained.
        self.assertEqual(status([500.0] * 5 + [-100.0] * 5), "yellow")

    def test_stablecoins(self):
        def status(now, d7, d30):
            return f.stablecoin_signal({"now": now * 1e9, "d7": d7 * 1e9, "d30": d30 * 1e9}, C["stablecoins"])[0]
        self.assertEqual(status(240, 238, 230), "green")
        self.assertEqual(status(230, 238, 240), "red")
        self.assertEqual(status(238, 240, 230), "yellow")
        self.assertEqual(status(238, 238, 230), "yellow")

    def leverage(self, gap, funding, oi):
        # The live quote disagrees on purpose: only the average is scored.
        premium = {"coinbase": 50000 * (1 - gap / 100), "binance": 50000, "usdt": 1.0,
                   "avg_pct": gap, "avg_raw_pct": 0}
        return f.leverage_signal(premium, {"funding_pct": funding, "oi_change_pct": oi}, C["leverage"])[0]

    def test_leverage(self):
        self.assertEqual(self.leverage(0.05, 0.005, 1), "green")
        self.assertEqual(self.leverage(0.05, 0.01, 1), "green")   # the neutral rate is calm
        self.assertEqual(self.leverage(0.05, -0.01, 1), "green")
        self.assertEqual(self.leverage(-0.05, 0.05, 8), "red")
        self.assertEqual(self.leverage(-0.05, 0.05, 1), "yellow")
        self.assertEqual(self.leverage(-0.05, 0.005, 8), "yellow")
        self.assertEqual(self.leverage(0.05, 0.05, 8), "yellow")
        self.assertEqual(self.leverage(0.0, 0.005, 1), "yellow")

    def test_premium_allows_for_a_tether_discount(self):
        quote = {"coinbase": 49950, "binance": 50000, "usdt": 0.999}
        self.assertAlmostEqual(f.premium_pct(quote, True), 0, places=6)
        self.assertAlmostEqual(f.premium_pct(quote, False), -0.1, places=6)

    def test_premium_average_uses_finished_hours_all_sources_have(self):
        now = NOW // 3600 * 3600 + 600
        hours = [now // 3600 * 3600 - 3600 * i for i in range(30)]
        coinbase = {h: 50050.0 for h in hours}
        coinbase[hours[0]] = 90000.0  # the unfinished hour
        coinbase[hours[25]] = 90000.0  # more than a day ago
        binance, tether = {h: 50000.0 for h in hours}, {h: 1.0 for h in hours}
        del tether[hours[3]]
        self.assertAlmostEqual(f.average_premium(coinbase, binance, tether, now)["avg_pct"], 0.1)
        with self.assertRaises(f.FeedError):
            f.average_premium(coinbase, binance, dict(list(tether.items())[:10]), now)

    def test_price(self):
        def status(price, c): return f.price_signal(price, c, TODAY, C["price"])[0]
        up = candles([100 + i for i in range(110)])
        down = candles([300 - i for i in range(110)])
        self.assertEqual(status(209, up), "green")
        self.assertEqual(status(195, up), "yellow")
        self.assertEqual(status(188, down), "red")
        based = candles([300 - i for i in range(90)] + [215] * 20, [299 - i for i in range(90)] + [214] * 20)
        self.assertEqual(status(214.5, based), "yellow")

    def test_todays_candle_is_not_its_own_swing_high(self):
        c = candles([100.0] * 110)
        c["rows"].append([TODAY, 500, 99, 100])
        self.assertIn("high $101", f.price_signal(100, c, TODAY, C["price"])[2])


class Parsing(unittest.TestCase):
    def test_fred_skips_holidays_and_html(self):
        text = "observation_date,DFII10\n" + "\n".join("%s,%s" % tuple(r) for r in rows(RISING)) + "\n2026-12-25,\n"
        self.assertEqual(f.parse_fred(text)[-1][0], "2026-12-23")
        with self.assertRaises(f.FeedError):
            f.parse_fred("<html>blocked</html>")

    def test_flows_drop_holidays(self):
        out = f.clean_flows(rows([5.0] * 12 + [0, None]))
        self.assertEqual(len(out), 12)

    def test_stablecoins_match_ids_not_symbols(self):
        def asset(id, symbol, v):
            return {"id": id, "symbol": symbol, "circulating": {"peggedUSD": v},
                    "circulatingPrevWeek": {"peggedUSD": v}, "circulatingPrevMonth": {"peggedUSD": v}}
        body = {"peggedAssets": [asset("1", "USDT", 2e11), asset("2", "USDC", 1e11), asset("99", "USDT", 5e11)]}
        self.assertEqual(f.parse_stablecoins(body)["now"], 3e11)

    def test_number_rejects_nonsense(self):
        for bad in ("nan", "inf", -1):
            with self.assertRaises(f.FeedError):
                f.number(bad, 0, 10)

    def test_errors_never_carry_remote_text(self):
        error = urllib.error.HTTPError("https://x", 503, "<img src=x>", {}, None)
        self.assertEqual(f.describe_error(error), "HTTP 503")
        self.assertEqual(f.describe_error(KeyError("<b>")), "unexpected response")

    def test_minus_zero(self):
        self.assertEqual(f.signed(-0.0001), "0.00")


def good_entries(now=NOW):
    data = {
        "real_yield": series(FALLING), "dollar": series(FALLING), "etf": series([100.0] * 12),
        "stablecoins": {"now": 2.4e11, "d7": 2.3e11, "d30": 2.2e11}, "spot": {"price": 209},
        "premium": {"coinbase": 50050, "binance": 50000, "usdt": 1, "avg_pct": 0.1, "avg_raw_pct": 0.1}, "perp": {"funding_pct": 0.001, "oi_change_pct": 1},
        "candles": candles([100 + i for i in range(110)]),
    }
    return {k: {"data": v, "fetched_at": now, "attempted_at": now} for k, v in data.items()}


class Snapshot(unittest.TestCase):
    def signal(self, state, name):
        return next(s for s in state["signals"] if s["id"] == name)

    def test_all_green(self):
        state = f.build_state(good_entries(), C, NOW)
        self.assertEqual((state["score"], state["regime"], state["level"], state["notes"]), (5, "SUPPORTIVE", "green", []))

    def test_regime_bands(self):
        self.assertEqual([f.regime(n, C["score"])[1] for n in range(6)],
                         ["red", "red", "yellow", "yellow", "green", "green"])

    def test_one_failure_keeps_last_good_and_the_rest(self):
        def broken(config): raise urllib.error.HTTPError("", 503, "", {}, None)
        fetchers = {**f.FETCHERS, "etf": broken}
        entries = f.refresh(good_entries(NOW - 7200), C, ["etf"], NOW, fetchers)
        state = f.build_state(entries, C, NOW)
        etf = self.signal(state, "etf")
        self.assertEqual((etf["status"], etf["stale"], state["score"]), ("green", True, 5))
        self.assertEqual(state["notes"], ["ETF flows from 2h ago (HTTP 503)"])

    def test_never_fetched_is_unknown_not_red(self):
        entries = good_entries()
        entries["etf"] = {"attempted_at": NOW, "error": "timed out"}
        state = f.build_state(entries, C, NOW)
        self.assertEqual((self.signal(state, "etf")["status"], state["score"], state["scored"]), ("unknown", 4, 4))

    def test_expired_live_data_stops_scoring(self):
        entries = good_entries()
        entries["perp"].update(fetched_at=NOW - 7 * 3600, error="network error")
        self.assertEqual(self.signal(f.build_state(entries, C, NOW), "leverage")["status"], "unknown")

    def test_source_that_stopped_updating_is_noted(self):
        entries = good_entries()
        entries["etf"]["data"] = {"rows": rows([100.0] * 12, "2026-12-08")}
        self.assertIn("ETF flows source last updated 2026-12-08", f.build_state(entries, C, NOW)["notes"])

    def test_no_data_at_all(self):
        state = f.build_state({}, C, NOW)
        self.assertEqual((state["regime"], state["level"], state["price"]), ("NO DATA", "unknown", None))
        json.dumps(state, allow_nan=False)

    def test_malformed_cached_data_costs_one_signal(self):
        entries = good_entries()
        entries["premium"]["data"] = {}
        state = f.build_state(entries, C, NOW)
        self.assertEqual((self.signal(state, "leverage")["status"], state["score"]), ("unknown", 4))


class History(unittest.TestCase):
    def confirmed(self, *scores, days=None):
        days = days or ["2026-12-%02d" % (i + 1) for i in range(len(scores))]
        return f.confirmed_regime(list(zip(days, scores)), C["score"])[1]

    def test_a_new_level_needs_two_days(self):
        self.assertEqual(self.confirmed(4), "green")          # nothing to compare with yet
        self.assertEqual(self.confirmed(1, 4), "red")
        self.assertEqual(self.confirmed(1, 4, 5), "green")    # same level, different score
        self.assertEqual(self.confirmed(1, 1, 4, 1, 4), "red")
        self.assertEqual(self.confirmed(4, 4, 1), "green")
        self.assertEqual(self.confirmed(4, 4, 1, 0), "red")

    def test_a_long_gap_starts_over(self):
        self.assertEqual(self.confirmed(1, 1, 4, days=["2026-11-01", "2026-11-02", "2026-12-01"]), "green")

    def test_confirmation_can_be_turned_off(self):
        self.assertEqual(f.confirmed_regime([("2026-12-01", 1), ("2026-12-02", 4)],
                                            {**C["score"], "confirm_days": 1})[1], "green")

    def test_state_shows_confirmed_regime_pending_change_and_trend(self):
        past = [{"date": "2026-12-17", "score": 1}, {"date": "2026-12-23", "score": 1}]
        state = f.build_state(good_entries(), C, NOW, "", past)
        self.assertEqual((state["score"], state["regime"], state["level"], state["pending"], state["score_week_ago"]),
                         (5, "HEADWIND", "red", "SUPPORTIVE", 1))
        past[-1]["score"] = 4
        state = f.build_state(good_entries(), C, NOW, "", past)
        self.assertEqual((state["regime"], state["pending"]), ("SUPPORTIVE", ""))

    def test_a_missing_signal_neither_confirms_nor_trends(self):
        entries = good_entries()
        del entries["etf"], entries["perp"]
        past = [{"date": "2026-12-17", "score": 5}, {"date": "2026-12-23", "score": 5}]
        state = f.build_state(entries, C, NOW, "", past)
        self.assertEqual((state["score"], state["regime"], state["pending"], state["score_week_ago"]),
                         (3, "SUPPORTIVE", "", None))

    def test_week_ago_allows_a_few_missing_days(self):
        def ago(date): return f.score_a_week_ago([{"date": date, "score": 3}], TODAY)
        self.assertEqual([ago("2026-12-17"), ago("2026-12-14"), ago("2026-12-13"), ago("2026-12-18")], [3, 3, None, None])

    def test_file_keeps_one_line_a_day_and_never_loses_old_ones(self):
        state = f.build_state(good_entries(), C, NOW)
        old = '{"date": "2026-12-22", "score": 1, "scored": 5}\nnot json\n'
        once = f.updated_history(old, state, TODAY)
        self.assertTrue(once.startswith(old))
        twice = f.updated_history(once, {**state, "price": 210}, TODAY)
        self.assertEqual(len(twice.splitlines()), 3)
        self.assertEqual(json.loads(twice.splitlines()[-1])["price"], 210)
        self.assertEqual([r["date"] for r in f.parse_history(twice)], ["2026-12-22", TODAY])

    def test_worse_readings_are_not_recorded(self):
        state = f.build_state(good_entries(), C, NOW)
        full = f.updated_history("", state, TODAY)
        self.assertEqual(f.updated_history(full, {**state, "scored": 3, "score": 2}, TODAY), full)
        self.assertEqual(f.updated_history("", {**state, "price_stale": True}, TODAY), "")

    def test_cache_from_the_first_version_is_refetched(self):
        entries = good_entries()
        del entries["premium"]["data"]["avg_pct"]
        self.assertNotIn("premium", f.valid_entries(entries))
        self.assertIn("premium", f.valid_entries(good_entries()))
        self.assertIn("premium", f.valid_entries({"premium": {"attempted_at": NOW, "error": "x"}}))


class Schedule(unittest.TestCase):
    def test_due(self):
        entry = {"attempted_at": NOW - 900}
        self.assertTrue(f.is_due("spot", entry, C, NOW, False))
        self.assertFalse(f.is_due("etf", entry, C, NOW, False))
        self.assertTrue(f.is_due("etf", entry, C, NOW, True))
        self.assertTrue(f.is_due("etf", {**entry, "attempted_at": NOW - 1800, "error": "x"}, C, NOW, False))
        self.assertTrue(f.is_due("spot", {"attempted_at": NOW + 999}, C, NOW, False))  # the clock went back
        off = copy.deepcopy(C)
        off["refresh"]["live_minutes"] = 0
        self.assertFalse(f.is_due("spot", entry, off, NOW, False))


class Config(unittest.TestCase):
    def test_partial_and_wrong_types(self):
        c = f.merge_config(C, {"macro": {"ma_days": 30}, "etf": {"short_days": "x"}, "price": 3,
                               "refresh": {"live_minutes": 1}})
        self.assertEqual((c["macro"]["ma_days"], c["etf"]["short_days"], c["refresh"]["live_minutes"]), (30, 5, 5))
        self.assertEqual(c["price"], C["price"])

    def test_creates_defaults_and_leaves_a_broken_file_alone(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub" / "config.json"
            self.assertEqual(f.load_config(path), (C, ""))
            self.assertEqual(json.loads(path.read_text()), C)
            path.write_text("{oops")
            self.assertTrue(f.load_config(path)[1])
            self.assertEqual(path.read_text(), "{oops")


if __name__ == "__main__":
    unittest.main()
