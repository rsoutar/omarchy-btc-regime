#!/usr/bin/env python3
"""Rebuild past daily scores from the sources' own archives.

  backfill.py [--days N]    rebuild the last N days that have no reading

Writes backfill.jsonl next to history.jsonl and never touches the latter. Each
day is scored by fetch.py's own code on the data that had been published by the
end of that UTC day. The result is close to, not the same as, what a live
reading would have been: sources revise their figures, publication times are
approximated, and funding is the last settled rate.
"""

import json
import os
import sys
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fetch as f

HOUR, DAY = 3600, 86400
MAX_DAYS = 1000
PAUSE = 0.15  # between pages, to stay below the public rate limits


def to_ts(date):
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def to_date(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def shift(date, days):
    return to_date(to_ts(date) + days * DAY)


def get(url):
    """get_json, retrying what a long run of requests is likely to trip over."""
    for attempt in range(4):
        try:
            body = f.get_json(url)
            time.sleep(PAUSE)
            return body
        except urllib.error.HTTPError as error:
            if attempt == 3 or (error.code != 429 and error.code < 500):
                raise
        except (OSError, f.FeedError):
            if attempt == 3:
                raise
        time.sleep(2 ** (attempt + 1))


# ----------------------------------------------------------------- archives

def fred(series, start):
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s&cosd=%s" % (series, shift(start, -200))
    return f.parse_fred(f.http_get(url), 0)


def coinbase_candles(product, granularity, start, end):
    """{start: (high, low, close)}; the API returns at most 300 per request."""
    out, at = {}, start
    while at < end:
        until = min(end, at + 299 * granularity)
        iso = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for t in (at, until)]
        for r in get("https://api.exchange.coinbase.com/products/%s/candles?granularity=%d&start=%s&end=%s"
                     % (product, granularity, *iso)):
            out[int(r[0])] = tuple(f.number(v, 0.01, 1e8) for v in (r[2], r[1], r[4]))
        at = until + granularity
    return out


def binance_candles(interval, start, end):
    def ask(host):
        out, at = {}, start
        while at < end:
            rows = get("https://%s/api/v3/klines?symbol=BTCUSDT&interval=%s&startTime=%d&endTime=%d&limit=1000"
                       % (host, interval, at * 1000, end * 1000))
            if not rows:
                break
            for r in rows:
                out[int(r[0]) // 1000] = tuple(f.number(v, 1, 1e8) for v in (r[2], r[3], r[4]))
            if len(rows) < 1000:
                break
            at = int(rows[-1][0]) // 1000 + 1
        if not out:
            raise f.FeedError("no candles")
        return out
    return f.first_of(("binance.vision", lambda: ask("data-api.binance.vision")),
                      ("binance.com", lambda: ask("api.binance.com")))[1]


def daily_candles(start, end):
    first = to_ts(shift(start, -130))
    candles = f.first_of(("Coinbase", lambda: coinbase_candles("BTC-USD", DAY, first, end)),
                         ("Binance", lambda: binance_candles("1d", first, end)))[1]
    return f.clean_candles(((t, *v) for t, v in candles.items()), 0)


def hourly_closes(start, end):
    first = to_ts(start) - DAY
    series = (coinbase_candles("BTC-USD", HOUR, first, end), binance_candles("1h", first, end),
              coinbase_candles("USDT-USD", HOUR, first, end))
    return [{t: v[2] for t, v in s.items()} for s in series]


def etf_flows(start, closes):
    """CoinBoss, with bitcoin-data.com for the days before its first one."""
    def coinboss():
        body = f.get_json("https://www.coinboss.com/api/etf/flows?coin=BTC")
        if body.get("asset") != "BTC" or body.get("unit") != "million_usd":
            raise f.FeedError("unexpected response")
        return f.clean_flows(((r["date"], r["flow"]) for r in body["data"]), keep=0)

    def bitcoin_data():
        body = f.get_json("https://bitcoin-data.com/v1/etf-flow-btc")
        return f.clean_flows(((r["d"], float(r["etfFlow"]) * closes[r["d"]] / 1e6) for r in body
                              if r.get("etfFlow") is not None and r["d"] in closes), keep=0)

    # Enough earlier trading days for the first day's long window.
    needed = shift(start, -30)
    try:
        rows = coinboss()
    except Exception:
        return bitcoin_data()
    if rows[0][0] > needed:
        try:
            return [r for r in bitcoin_data() if r[0] < rows[0][0]] + rows
        except Exception:
            pass  # a shorter history is still a history
    return rows


def stablecoin_supply():
    """{day: USDT + USDC in circulation}, for the days that list both."""
    coins = []
    for asset in ("1", "2"):
        body = get("https://stablecoins.llama.fi/stablecoincharts/all?stablecoin=" + asset)
        coins.append({to_date(int(r["date"])): f.number(r["totalCirculating"]["peggedUSD"], 0, 1e13)
                      for r in body if "peggedUSD" in (r.get("totalCirculating") or {})})
    supply = {d: coins[0][d] + coins[1][d] for d in coins[0].keys() & coins[1].keys()}
    if not supply:
        raise f.FeedError("no supply history")
    return supply


def bybit_pages(path, start, end, step, stamp):
    """All rows of a Bybit series, which pages in time windows of 200 rows."""
    rows, at = [], start
    while at < end:
        until = min(end, at + 199 * step)
        rows += get("https://api.bybit.com/v5/market/%s&startTime=%d&endTime=%d&limit=200"
                    % (path, at * 1000, until * 1000))["result"]["list"]
        at = until + 1
    return sorted(rows, key=lambda r: int(r[stamp]))


def funding_rates(start, end):
    """[(time, % per 8h)], oldest first."""
    first = to_ts(start) - DAY

    def binance():
        rows, at = [], first * 1000
        while True:
            page = get("https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&startTime=%d&limit=1000" % at)
            rows += page
            if len(page) < 1000:
                return [(int(r["fundingTime"]) // 1000, f.number(r["fundingRate"], -0.1, 0.1) * 100) for r in rows]
            at = int(page[-1]["fundingTime"]) + 1

    def bybit():
        rows = bybit_pages("funding/history?category=linear&symbol=BTCUSDT", first, end, 8 * HOUR,
                           "fundingRateTimestamp")
        return [(int(r["fundingRateTimestamp"]) // 1000, f.number(r["fundingRate"], -0.1, 0.1) * 100) for r in rows]

    rates = f.first_of(("Binance", binance), ("Bybit", bybit))[1]
    if not rates:
        raise f.FeedError("no funding history")
    return rates


def open_interest(start, end):
    """{day: BTC at 00:00}. Binance keeps only a month, so Bybit is asked first."""
    def bybit():
        rows = bybit_pages("open-interest?category=linear&symbol=BTCUSDT&intervalTime=1d", to_ts(start), end, DAY,
                           "timestamp")
        return {to_date(int(r["timestamp"]) // 1000): f.number(r["openInterest"], 1) for r in rows}

    def binance():
        rows = get("https://fapi.binance.com/futures/data/openInterestHist?symbol=BTCUSDT&period=1d&limit=30")
        return {to_date(int(r["timestamp"]) // 1000): f.number(r["sumOpenInterest"], 1) for r in rows}
    return f.first_of(("Bybit", bybit), ("Binance", binance))[1]


def collect(start, end_day):
    """(archives, errors) covering start..end_day. A failed one is left out."""
    end = to_ts(end_day) + DAY
    archives, errors = {}, []

    def take(name, label, load):
        print("backfill: loading %s" % label, flush=True)
        try:
            archives[name] = load()
        except Exception as error:  # one source must not cost the others
            errors.append("%s: %s" % (label, f.describe_error(error)))

    take("candles", "daily candles", lambda: daily_candles(start, end - 1))
    if "candles" not in archives:
        return archives, errors  # no price, no record
    closes = {r[0]: r[3] for r in archives["candles"]}
    take("yields", "real yield", lambda: fred("DFII10", start))
    take("dollar", "dollar index", lambda: fred("DTWEXBGS", start))
    take("etf", "ETF flows", lambda: etf_flows(start, closes))
    take("supply", "stablecoins", stablecoin_supply)
    take("hours", "hourly prices", lambda: hourly_closes(start, end - 1))
    take("funding", "funding", lambda: funding_rates(start, end - 1))
    take("oi", "open interest", lambda: open_interest(start, end))
    return archives, errors


# ------------------------------------------------------------------ rebuild

def dollar_known(date):
    """The Fed publishes a week's dollar index on the following Monday."""
    return shift(date, 7 - datetime.strptime(date, "%Y-%m-%d").weekday())


def entries_for(date, archives):
    """What feeds.json would have held at the end of that UTC day."""
    now = to_ts(date) + DAY - 1
    data = {}
    rows = [r for r in archives["candles"] if r[0] <= date][-150:]
    if not rows or rows[-1][0] != date:
        return {}, now
    data["candles"] = {"rows": rows}
    data["spot"] = {"price": rows[-1][3]}
    # A day's yield and ETF flows come out after that UTC day, or late in it.
    for name, source, known in (("real_yield", "yields", lambda d: d < date),
                                ("dollar", "dollar", lambda d: dollar_known(d) <= date),
                                ("etf", "etf", lambda d: d < date)):
        rows = [r for r in archives.get(source, []) if known(r[0])][-120:]
        # An archive that ended long before this day says nothing about it.
        if rows and f.days_between(rows[-1][0], date) <= f.FEEDS[name]["max_age"] + 7:
            data[name] = {"rows": rows}
    supply = archives.get("supply", {})
    days = (date, shift(date, -7), shift(date, -30))
    if all(d in supply for d in days):
        data["stablecoins"] = dict(zip(("now", "d7", "d30"), (supply[d] for d in days)))
    if "hours" in archives:
        try:
            data["premium"] = f.average_premium(*archives["hours"], now)
            last = max(h for h in archives["hours"][0]
                       if h <= now and all(h in series for series in archives["hours"]))
            data["premium"].update(zip(("coinbase", "binance", "usdt"), (s[last] for s in archives["hours"])))
        except (f.FeedError, ValueError):
            data.pop("premium", None)
    settled = [rate for t, rate in archives.get("funding", []) if now - DAY < t <= now]
    if settled:
        # Open interest only separates red from yellow, never green, so the
        # score does not depend on it. Without it the day cannot be red.
        oi, after = archives.get("oi", {}), shift(date, 1)
        change = f.oi_change(oi[date], oi[after]) if date in oi and after in oi else 0.0
        data["perp"] = {"funding_pct": settled[-1], "oi_change_pct": change}
    return {k: {"data": v, "fetched_at": now, "attempted_at": now} for k, v in data.items()}, now


def rebuild(archives, config, days, past):
    """Records for days, oldest first. past feeds the confirmation rule."""
    known = {r["date"]: r for r in past}
    records = []
    for date in sorted(days):
        entries, now = entries_for(date, archives)
        if not entries:
            continue
        before = [known[d] for d in sorted(known) if d < date]
        record = {**f.history_record(f.build_state(entries, config, now, "", before), date), "backfilled": True}
        records.append(record)
        if record["scored"] == len(f.SIGNALS):
            known[date] = {"date": date, "score": record["score"]}
    return records


def read_records(text):
    """{date: record} of the well-formed lines, complete or not."""
    out = {}
    for line in text.splitlines():
        try:
            record = json.loads(line)
            f.day(record["date"])
            if len(record["date"]) == 10 and isinstance(record["scored"], int) and isinstance(record["signals"], dict):
                out[record["date"]] = record
        except (ValueError, KeyError, TypeError):
            continue
    return out


def state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / f.APP


def read_text(path):
    return path.read_text() if path.exists() else ""


def complete_dates(folder):
    """Days with a full score, read or rebuilt."""
    return {r["date"] for name in ("history.jsonl", "backfill.jsonl") for r in f.parse_history(read_text(folder / name))}


def plan(meta, complete, today, days, now):
    """The days worth rebuilding now, given what the last run achieved."""
    wanted = [shift(today, -i) for i in range(days, 0, -1)]
    missing = [d for d in wanted if d not in complete]
    age = now - meta.get("ran_at", 0)
    if not missing or 0 <= age < 6 * HOUR:
        return []
    if not meta or meta.get("days", 0) < days or meta.get("errors"):
        return missing
    # Older gaps are ones the sources could not fill; do not ask every day.
    return [d for d in missing if d > meta.get("through", "")]


def main(argv):
    days = int(argv[argv.index("--days") + 1]) if "--days" in argv else 365
    days = min(MAX_DAYS, max(0, days))
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    today = to_date(now)
    targets = [shift(today, -i) for i in range(days, 0, -1)]
    targets = [d for d in targets if d not in complete_dates(folder)] if targets else []
    if "--since" in argv:
        targets = [d for d in targets if d >= argv[argv.index("--since") + 1]]
    if not targets:
        return 0

    archives, errors = collect(targets[0], targets[-1])
    records = []
    if "candles" in archives:
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        config, _ = f.load_config(config_home / f.APP / "config.json")
        old_text = read_text(folder / "backfill.jsonl")
        past = f.merge_history(f.parse_history(read_text(folder / "history.jsonl")), f.parse_history(old_text))
        records = rebuild(archives, config, targets, past)
        kept = read_records(old_text)
        for record in records:
            # A retry with a source down must not undo a better earlier result.
            if record["scored"] >= kept.get(record["date"], record)["scored"]:
                kept[record["date"]] = record
        f.write_text(folder / "backfill.jsonl",
                     "".join(json.dumps(kept[d], ensure_ascii=False) + "\n" for d in sorted(kept)))
    f.write_json(folder / "backfill-meta.json",
                 {"ran_at": int(now), "days": days, "through": targets[-1], "errors": errors})
    print("backfill: %d days rebuilt, %d with all signals%s" % (
        len(records), sum(r["scored"] == len(f.SIGNALS) for r in records),
        "; failed: " + "; ".join(errors) if errors else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
