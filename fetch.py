#!/usr/bin/env python3
"""Fetch the BTC regime feeds and write ~/.cache/omarchy-btc-regime/state.json.

Standard library only. Run by the bar widget; also works by hand:

  fetch.py            refresh whatever is due (exits at once when nothing is)
  fetch.py --force    refresh every feed now
  fetch.py --live     refresh the live feeds now, the daily ones only if due
  fetch.py --print    also print the snapshot

Each feed keeps its last good data in feeds.json, so one failing endpoint
marks its signal stale instead of losing the panel. One reading a day is kept
in ~/.local/state/omarchy-btc-regime/history.jsonl. The web version can add
reconstructed days beside it in backfill.jsonl; readings always win over those.
"""

import csv
import fcntl
import io
import json
import math
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

APP = "omarchy-btc-regime"
USER_AGENT = APP + "/1.0"
SOCKET_TIMEOUT = 10
REQUEST_DEADLINE = 20
MAX_BYTES = 4 * 1024 * 1024
RETRY_SECONDS = 30 * 60  # pause before retrying a failed daily feed

DEFAULTS = {
    "refresh": {
        "live_minutes": 15,      # price, premium, funding, OI; 0 = only by hand
        "daily_minutes": 720,    # FRED, ETF flows, stablecoins
    },
    "score": {"yellow_min": 2, "green_min": 4, "confirm_days": 2},
    "macro": {"ma_days": 20, "high_days": 20, "trend_days": 5},
    "etf": {
        "short_days": 5,
        "long_days": 10,
        "flat_usd_m": 0,
        "cryptoetf_api_key": "",
    },
    "stablecoins": {"flat_pct": 0.05},
    "leverage": {
        "premium_min_pct": 0.01,
        "adjust_for_usdt": True,
        "funding_flat_max_pct": 0.01,
        "funding_flat_min_pct": -0.03,
        "funding_hot_pct": 0.03,
        "oi_spike_pct": 5.0,
    },
    "price": {
        "fast_sma": 20,
        "slow_sma": 50,
        "swing_days": 20,
        "near_high_pct": 3.0,
        "lower_low_days": 10,
    },
}

# class: which refresh interval applies. expire: hours after the last good
# fetch at which the data is too old to score. max_age: days the newest
# observation may lag before the source itself counts as stale.
FEEDS = {
    "real_yield": {"label": "10Y real yield", "class": "daily", "expire": 168, "max_age": 7},
    "dollar": {"label": "Dollar index", "class": "daily", "expire": 168, "max_age": 14},
    "etf": {"label": "ETF flows", "class": "daily", "expire": 168, "max_age": 6},
    "stablecoins": {"label": "Stablecoins", "class": "daily", "expire": 168},
    "spot": {"label": "BTC price", "class": "live", "expire": 6},
    "premium": {"label": "Coinbase premium", "class": "live", "expire": 6},
    "perp": {"label": "Funding / OI", "class": "live", "expire": 6},
    "candles": {"label": "Daily candles", "class": "live", "expire": 48, "max_age": 2},
}


class FeedError(Exception):
    """A failure whose message is ours, so it is safe to show."""


# ------------------------------------------------------------------- config

def merge_config(defaults, given):
    """defaults overlaid with the values in given that have the right type."""
    out = {}
    for key, default in defaults.items():
        value = given.get(key) if isinstance(given, dict) else None
        if isinstance(default, dict):
            out[key] = merge_config(default, value)
        elif isinstance(default, bool):
            out[key] = value if isinstance(value, bool) else default
        elif isinstance(default, int) or isinstance(default, float):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            out[key] = value if ok else default
        else:
            out[key] = value if isinstance(value, str) else default
    # Values used as window lengths must stay whole and positive.
    for key in ("ma_days", "high_days", "trend_days", "short_days", "long_days", "fast_sma", "slow_sma",
                "swing_days", "lower_low_days", "confirm_days"):
        if key in out:
            out[key] = min(100, max(1, int(out[key])))
    for key in ("live_minutes", "daily_minutes"):
        if key in out:
            out[key] = max(0 if key == "live_minutes" else 60, int(out[key]))
            if key == "live_minutes" and out[key] > 0:
                out[key] = max(5, out[key])
    return out


def load_config(path):
    """(config, note). Creates the file with the defaults when it is missing."""
    try:
        return merge_config(DEFAULTS, json.loads(path.read_text())), ""
    except FileNotFoundError:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, DEFAULTS, indent=2)
        except OSError:
            pass
        return merge_config(DEFAULTS, {}), ""
    except (OSError, ValueError):
        return merge_config(DEFAULTS, {}), "config.json is not valid JSON; using the defaults"


# ------------------------------------------------------------------ storage

def write_text(path, text):
    """Replace path in one step, so a reader never sees half a file."""
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def write_json(path, value, indent=None):
    write_text(path, json.dumps(value, indent=indent, allow_nan=False) + "\n")


def read_json(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------------- http

class SameHostRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != "https" or new.hostname != old.hostname:
            raise FeedError("unexpected redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url, headers=None):
    # FRED drops connections from custom user agents and answers Python's own.
    base = {} if "fred.stlouisfed.org" in url else {"User-Agent": USER_AGENT}
    request = urllib.request.Request(url, headers={**base, **(headers or {})})
    opener = urllib.request.build_opener(SameHostRedirects)
    deadline = time.monotonic() + REQUEST_DEADLINE
    chunks, size = [], 0
    with opener.open(request, timeout=SOCKET_TIMEOUT) as response:
        while chunk := response.read1(65536):
            size += len(chunk)
            if size > MAX_BYTES:
                raise FeedError("response too large")
            if time.monotonic() > deadline:
                raise FeedError("timed out")
            chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", "replace")


def get_json(url, headers=None):
    return json.loads(http_get(url, headers))


def describe_error(error):
    if isinstance(error, FeedError):
        return str(error)
    if isinstance(error, urllib.error.HTTPError):
        return "HTTP %d" % error.code
    if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
        return "timed out"
    if isinstance(error, (urllib.error.URLError, OSError)):
        return "network error"
    return "unexpected response"


def number(value, low=None, high=None):
    out = float(value)
    if not math.isfinite(out) or (low is not None and out < low) or (high is not None and out > high):
        raise FeedError("value out of range")
    return out


def day(value):
    text = str(value)[:10]
    datetime.strptime(text, "%Y-%m-%d")
    return text


def first_of(*sources):
    """The first (name, function) that answers, as (name, data)."""
    errors = []
    for name, fetch in sources:
        try:
            return name, fetch()
        except Exception as error:  # any one source may fail in any way
            errors.append("%s: %s" % (name, describe_error(error)))
    raise FeedError("; ".join(errors))


# -------------------------------------------------------------------- feeds

def parse_fred(text, keep=120):
    rows = []
    for row in list(csv.reader(io.StringIO(text)))[1:]:
        # Holidays are listed with an empty value.
        if len(row) == 2 and row[1] not in ("", "."):
            rows.append([day(row[0]), number(row[1], -20, 1000)])
    if len(rows) < 21:
        raise FeedError("too few observations")
    return rows[-keep:]


def fred(series):
    # Room for the longest configurable window (100 observations).
    start = (datetime.now(timezone.utc) - timedelta(days=200)).date()
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s&cosd=%s" % (series, start)
    return {"rows": parse_fred(http_get(url))}


def clean_flows(rows, scale=1.0, keep=120):
    """[[day, net flow in $M]], oldest first, without market holidays.

    Sources list holidays and not-yet-published days as exactly 0.
    """
    out = {}
    for date, flow in rows:
        if flow is None:
            continue
        value = number(flow, -1e6, 1e6) * scale
        if value != 0:
            out[day(date)] = round(value, 1)
    if len(out) < 10:
        raise FeedError("too few days of flows")
    return sorted([d, v] for d, v in out.items())[-keep:]


def etf_coinboss():
    body = get_json("https://www.coinboss.com/api/etf/flows?coin=BTC")
    if body.get("asset") != "BTC" or body.get("unit") != "million_usd":
        raise FeedError("unexpected response")
    return clean_flows((r["date"], r["flow"]) for r in body["data"])


def etf_bitcoin_data():
    # Reports BTC, not dollars, and allows 15 requests a day: a fallback only.
    body = get_json("https://bitcoin-data.com/v1/etf-flow-btc")[-130:]
    price = coinbase_quote("BTC-USD")["mid"]
    return clean_flows(((r["d"], r["etfFlow"]) for r in body), price / 1e6)


def etf_cryptoetf(key):
    body = get_json("https://api.cryptoetf.today/v1/flows/btc", {"X-API-Key": key})
    return clean_flows((r["date"], r["netFlowUsdM"]) for r in body["days"])


def fetch_etf(config):
    sources = [("coinboss.com", etf_coinboss), ("bitcoin-data.com", etf_bitcoin_data)]
    key = config["etf"]["cryptoetf_api_key"].strip()
    if key:
        sources.insert(0, ("cryptoetf.today", lambda: etf_cryptoetf(key)))
    source, rows = first_of(*sources)
    return {"rows": rows, "source": source}


def parse_stablecoins(body):
    totals = {"now": 0.0, "d7": 0.0, "d30": 0.0}
    seen = set()
    for asset in body["peggedAssets"]:
        # Symbols are not unique; the DefiLlama ids of Tether and USDC are.
        if asset.get("id") not in ("1", "2"):
            continue
        seen.add(asset["id"])
        for key, field in (("now", "circulating"), ("d7", "circulatingPrevWeek"), ("d30", "circulatingPrevMonth")):
            totals[key] += number(asset[field]["peggedUSD"], 1e9, 1e13)
    if len(seen) != 2:
        raise FeedError("USDT or USDC missing")
    return totals


def fetch_stablecoins(config):
    return parse_stablecoins(get_json("https://stablecoins.llama.fi/stablecoins"))


def coinbase_quote(product):
    body = get_json("https://api.exchange.coinbase.com/products/%s/ticker" % product)
    return {"mid": (number(body["bid"], 0.01, 1e8) + number(body["ask"], 0.01, 1e8)) / 2}


def binance_quote():
    def ask(host):
        body = get_json("https://%s/api/v3/ticker/bookTicker?symbol=BTCUSDT" % host)
        return {"mid": (number(body["bidPrice"], 1, 1e8) + number(body["askPrice"], 1, 1e8)) / 2}
    # The .vision host is Binance's market-data mirror, open where the API is geo-blocked.
    return first_of(("binance.com", lambda: ask("api.binance.com")),
                    ("binance.vision", lambda: ask("data-api.binance.vision")))[1]


def fetch_spot(config):
    source, quote = first_of(("Coinbase", lambda: coinbase_quote("BTC-USD")), ("Binance", binance_quote))
    return {"price": quote["mid"], "source": source}


def coinbase_hours(product):
    """{hour start: close} for the last 300 hours."""
    rows = get_json("https://api.exchange.coinbase.com/products/%s/candles?granularity=3600" % product)
    return {int(r[0]): number(r[4], 0.01, 1e8) for r in rows}


def binance_hours():
    def ask(host):
        rows = get_json("https://%s/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=30" % host)
        return {int(r[0]) // 1000: number(r[4], 1, 1e8) for r in rows}
    return first_of(("binance.com", lambda: ask("api.binance.com")),
                    ("binance.vision", lambda: ask("data-api.binance.vision")))[1]


def average_premium(coinbase, binance, tether, now):
    """Mean premium over the last 24 finished hours, with and without the USDT rate."""
    current = int(now) // 3600 * 3600
    hours = [h for h in range(current - 24 * 3600, current, 3600) if h in coinbase and h in binance and h in tether]
    if len(hours) < 20:
        raise FeedError("incomplete hourly prices")
    quotes = [{"coinbase": coinbase[h], "binance": binance[h], "usdt": number(tether[h], 0.5, 1.5)} for h in hours]
    return {"avg_pct": mean([premium_pct(q, True) for q in quotes]),
            "avg_raw_pct": mean([premium_pct(q, False) for q in quotes])}


def fetch_premium(config):
    # All the quotes come from one moment or not at all: a premium between a
    # fresh price and an old one would be noise.
    with ThreadPoolExecutor(6) as pool:
        coinbase = pool.submit(coinbase_quote, "BTC-USD")
        binance = pool.submit(binance_quote)
        tether = pool.submit(coinbase_quote, "USDT-USD")
        hours = [pool.submit(coinbase_hours, "BTC-USD"), pool.submit(binance_hours),
                 pool.submit(coinbase_hours, "USDT-USD")]
        return {"coinbase": coinbase.result()["mid"], "binance": binance.result()["mid"],
                "usdt": number(tether.result()["mid"], 0.5, 1.5),
                **average_premium(*(h.result() for h in hours), time.time())}


def oi_change(first, last):
    return (number(last, 1) / number(first, 1) - 1) * 100


def perp_binance():
    base = "https://fapi.binance.com"
    funding = get_json(base + "/fapi/v1/premiumIndex?symbol=BTCUSDT")
    # In BTC, so a price move alone does not read as new leverage.
    history = get_json(base + "/futures/data/openInterestHist?symbol=BTCUSDT&period=1h&limit=25")
    history.sort(key=lambda r: r["timestamp"])
    if len(history) != 25:
        raise FeedError("incomplete open interest")
    return {"funding_pct": number(funding["lastFundingRate"], -0.1, 0.1) * 100,
            "oi_change_pct": oi_change(history[0]["sumOpenInterest"], history[-1]["sumOpenInterest"])}


def perp_bybit():
    base = "https://api.bybit.com/v5/market"
    ticker = get_json(base + "/tickers?category=linear&symbol=BTCUSDT")["result"]["list"][0]
    history = get_json(base + "/open-interest?category=linear&symbol=BTCUSDT&intervalTime=1h&limit=25")["result"]["list"]
    history.sort(key=lambda r: int(r["timestamp"]))
    if len(history) != 25:
        raise FeedError("incomplete open interest")
    return {"funding_pct": number(ticker["fundingRate"], -0.1, 0.1) * 100,
            "oi_change_pct": oi_change(history[0]["openInterest"], history[-1]["openInterest"])}


def fetch_perp(config):
    source, data = first_of(("Binance", perp_binance), ("Bybit", perp_bybit))
    return {**data, "source": source}


def clean_candles(rows, keep=150):
    """[[day, high, low, close]], oldest first; the last may still be open."""
    out = {}
    for start, high, low, close in rows:
        date = datetime.fromtimestamp(int(start), timezone.utc).strftime("%Y-%m-%d")
        out[date] = [number(v, 1, 1e8) for v in (high, low, close)]
    if len(out) < 101:
        raise FeedError("too few candles")
    return [[d, *v] for d, v in sorted(out.items())][-keep:]


def candles_coinbase():
    rows = get_json("https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=86400")
    return clean_candles((r[0], r[2], r[1], r[4]) for r in rows)


def candles_binance():
    rows = get_json("https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=150")
    return clean_candles((r[0] / 1000, r[2], r[3], r[4]) for r in rows)


def fetch_candles(config):
    source, rows = first_of(("Coinbase", candles_coinbase), ("Binance", candles_binance))
    return {"rows": rows, "source": source}


FETCHERS = {
    "real_yield": lambda config: fred("DFII10"),
    "dollar": lambda config: fred("DTWEXBGS"),
    "etf": fetch_etf,
    "stablecoins": fetch_stablecoins,
    "spot": fetch_spot,
    "premium": fetch_premium,
    "perp": fetch_perp,
    "candles": fetch_candles,
}


# ------------------------------------------------------------------ signals
#
# Each takes feed data and its config section and returns
# (status, value, delta, reason).

def mean(values):
    return sum(values) / len(values)


def signed(value, digits=2, prefix="", suffix=""):
    # Rounded first, so a tiny negative never shows as "−0.00".
    value = round(value, digits)
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return "%s%s%s%s" % (sign, prefix, format(abs(value), ",.%df" % digits), suffix)


def usd_m(value):
    if abs(value) >= 1000:
        return signed(value / 1000, 2, "$", "B")
    return signed(value, 0, "$", "M")


def macro_signal(yields, dollar, c):
    y = [v for _, v in yields["rows"]]
    d = [v for _, v in dollar["rows"]]
    if len(y) < max(c["ma_days"], c["trend_days"] + 1) or len(d) < c["high_days"]:
        raise FeedError("not enough history")
    average = mean(y[-c["ma_days"]:])
    change = y[-1] - y[-1 - c["trend_days"]]
    dollar_high = d[-1] >= max(d[-c["high_days"]:])
    below, above = y[-1] < average, y[-1] > average
    n = c["ma_days"]
    if below and not dollar_high:
        status, reason = "green", "Real yield is below its %dD average and the dollar is off its highs" % n
    elif above and change > 0:
        status, reason = "red", "Real yield is above its %dD average and rising" % n
    elif below:
        status, reason = "yellow", "Real yield is easing, but the dollar is at a %dD high" % c["high_days"]
    else:
        status, reason = "yellow", "Real yield is not clearly trending against its %dD average" % n
    dollar_change = (d[-1] / mean(d[-c["high_days"]:]) - 1) * 100
    return (status, "%.2f%% real" % y[-1],
            "%dD avg %.2f%% · USD %.1f (%s vs avg)" % (n, average, d[-1], signed(dollar_change, 1, suffix="%")), reason)


def etf_signal(etf, c):
    flows = [v for _, v in etf["rows"]]
    short, long = flows[-c["short_days"]:], flows[-c["long_days"]:]
    if len(short) < c["short_days"] or len(long) < c["long_days"]:
        raise FeedError("not enough history")
    ups, downs = sum(v > 0 for v in short), sum(v < 0 for v in long)
    net_short, net_long, flat = sum(short), sum(long), abs(c["flat_usd_m"])
    streak = 1
    while streak < len(flows) and (flows[-streak - 1] > 0) == (flows[-1] > 0):
        streak += 1
    if net_short > flat and ups * 2 > len(short):
        status, reason = "green", "Net inflows over %dD with most days green" % len(short)
    elif net_short < -flat and net_long < -flat and downs * 2 > len(long):
        status, reason = "red", "Sustained outflows: %d of the last %d days red" % (downs, len(long))
    else:
        status, reason = "yellow", "Choppy: no sustained flow in either direction"
    delta = "%dD %s · %d/%d days green · %dD %s streak" % (
        len(long), usd_m(net_long), ups, len(short), streak, "inflow" if flows[-1] > 0 else "outflow")
    return status, "%s %dD" % (usd_m(net_short), len(short)), delta, reason


def stablecoin_signal(s, c):
    week, month = s["now"] - s["d7"], s["now"] - s["d30"]
    week_pct, month_pct, flat = week / s["d7"] * 100, month / s["d30"] * 100, abs(c["flat_pct"])
    if week_pct > flat and month_pct > flat:
        status, reason = "green", "USDT + USDC supply is growing over both 7D and 30D"
    elif week_pct < -flat and month_pct < -flat:
        status, reason = "red", "USDT + USDC supply is shrinking over both 7D and 30D"
    else:
        status, reason = "yellow", "USDT + USDC supply is flat or mixed"
    delta = "30D %s (%s) · supply $%.0fB" % (usd_m(month / 1e6), signed(month_pct, 1, suffix="%"), s["now"] / 1e9)
    return status, "%s 7D" % usd_m(week / 1e6), delta, reason


def premium_pct(p, adjust):
    binance = p["binance"] * (p["usdt"] if adjust else 1)
    return (p["coinbase"] / binance - 1) * 100


def leverage_signal(premium, perp, c):
    # Scored on the day's average; a single moment flips sign within minutes.
    gap = premium["avg_pct" if c["adjust_for_usdt"] else "avg_raw_pct"]
    live = premium_pct(premium, c["adjust_for_usdt"])
    funding, oi = perp["funding_pct"], perp["oi_change_pct"]
    positive, negative = gap >= c["premium_min_pct"], gap <= -c["premium_min_pct"]
    # Rates are quoted to 4 decimals; the epsilon keeps 0.01 equal to 0.01.
    calm = c["funding_flat_min_pct"] - 1e-9 <= funding <= c["funding_flat_max_pct"] + 1e-9
    hot = funding >= c["funding_hot_pct"] - 1e-9
    spike = oi >= c["oi_spike_pct"]
    if positive and calm:
        status, reason = "green", "Spot-led: Coinbase pays up while funding stays calm"
    elif negative and hot and spike:
        status, reason = "red", "Leverage trap: hot funding and rising OI without US spot demand"
    elif hot:
        status, reason = "yellow", "Funding is running hot"
    elif negative:
        status, reason = "yellow", "Coinbase trades at a discount: no US spot bid"
    elif positive:
        status, reason = "yellow", "US spot bid, but funding is not calm"
    else:
        status, reason = "yellow", "No clear spot or leverage lead"
    return (status, signed(gap, 3, suffix="% premium 24h"),
            "Now %s · funding %s/8h · OI 24h %s" % (signed(live, 3, suffix="%"), signed(funding, 4, suffix="%"), signed(oi, 1, suffix="%")), reason)


def price_signal(price, candles, today, c):
    # Averages and the swing high use finished days, so today cannot be its own high.
    done = [r for r in candles["rows"] if r[0] < today]
    n = c["lower_low_days"]
    if len(done) < max(c["slow_sma"], c["fast_sma"], c["swing_days"], n * 2):
        raise FeedError("not enough history")
    closes = [r[3] for r in done]
    fast, slow = mean(closes[-c["fast_sma"]:]), mean(closes[-c["slow_sma"]:])
    swing = max(r[1] for r in done[-c["swing_days"]:])
    lows = [r[2] for r in candles["rows"]]
    lower_low = min(lows[-n:] + [price]) < min(lows[-2 * n:-n])
    near = price >= swing * (1 - c["near_high_pct"] / 100)
    if price > slow and near:
        status, reason = "green", "Above the %dD average and holding near the %dD high" % (c["slow_sma"], c["swing_days"])
    elif price < fast and price < slow and lower_low:
        status, reason = "red", "Below the %dD and %dD averages and making lower lows" % (c["fast_sma"], c["slow_sma"])
    elif price > slow:
        status, reason = "yellow", "Above the %dD average but well off the %dD high" % (c["slow_sma"], c["swing_days"])
    elif price >= fast:
        status, reason = "yellow", "Back above the %dD average but still below the %dD" % (c["fast_sma"], c["slow_sma"])
    else:
        status, reason = "yellow", "Below the %dD average, but not making lower lows" % c["slow_sma"]
    delta = "%dD $%s · %dD $%s · high $%s" % (
        c["fast_sma"], format(fast, ",.0f"), c["slow_sma"], format(slow, ",.0f"), format(swing, ",.0f"))
    return status, signed((price / slow - 1) * 100, 1, suffix="% vs " + "%dD" % c["slow_sma"]), delta, reason


# ----------------------------------------------------------------- snapshot

SIGNALS = [
    ("macro", ["real_yield", "dollar"], lambda f, c, today: macro_signal(f["real_yield"], f["dollar"], c["macro"])),
    ("etf", ["etf"], lambda f, c, today: etf_signal(f["etf"], c["etf"])),
    ("stablecoins", ["stablecoins"], lambda f, c, today: stablecoin_signal(f["stablecoins"], c["stablecoins"])),
    ("leverage", ["premium", "perp"], lambda f, c, today: leverage_signal(f["premium"], f["perp"], c["leverage"])),
    ("price", ["spot", "candles"], lambda f, c, today: price_signal(f["spot"]["price"], f["candles"], today, c["price"])),
]


def ago(seconds):
    if seconds < 5400:
        return "%dm" % max(1, round(seconds / 60))
    return "%dh" % round(seconds / 3600) if seconds < 172800 else "%dd" % round(seconds / 86400)


def feed_health(name, entry, now):
    """(usable, note). A note means the feed is stale or missing."""
    spec = FEEDS[name]
    error = entry.get("error") or ""
    if "data" not in entry:
        return False, "%s unavailable (%s)" % (spec["label"], error or "not fetched yet")
    age = now - entry["fetched_at"]
    if age > spec["expire"] * 3600:
        return False, "%s too old to score (%s)" % (spec["label"], ago(age))
    if error:
        return True, "%s from %s ago (%s)" % (spec["label"], ago(age), error)
    if "max_age" in spec:
        last = entry["data"]["rows"][-1][0]
        lag = (datetime.fromtimestamp(now, timezone.utc).date() - datetime.strptime(last, "%Y-%m-%d").date()).days
        if lag > spec["max_age"]:
            return True, "%s source last updated %s" % (spec["label"], last)
    return True, ""


def regime(score, c):
    if score >= c["green_min"]:
        return "SUPPORTIVE", "green"
    if score >= c["yellow_min"]:
        return "BUILDING", "yellow"
    return "HEADWIND", "red"


# ------------------------------------------------------------------ history

HISTORY_GAP_DAYS = 7  # readings further apart than this are not "in a row"


def parse_history(text):
    """The readable, complete records in file order. Others stay in the file."""
    out = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
            date, score = day(record["date"]), record["score"]
        except (ValueError, KeyError, TypeError):
            continue
        # A score missing a signal is not comparable with a full one.
        if type(score) is int and 0 <= score <= len(SIGNALS) and record.get("scored") == len(SIGNALS):
            out.append({"date": date, "score": score})
    return out


def merge_history(readings, backfill):
    """Both sets of parsed records by date; a real reading replaces a rebuilt one."""
    merged = {r["date"]: r for r in backfill}
    merged.update((r["date"], r) for r in readings)
    return [merged[date] for date in sorted(merged)]


def days_between(first, last):
    return (datetime.strptime(last, "%Y-%m-%d") - datetime.strptime(first, "%Y-%m-%d")).days


def confirmed_regime(scores, c):
    """The regime after a run of daily scores [(date, score)], oldest first.

    It moves only once the new level has held for confirm_days readings.
    """
    confirmed, run, last = None, 0, None
    for date, score in scores:
        level = regime(score, c)
        if last is None or days_between(last[0], date) > HISTORY_GAP_DAYS:
            confirmed, run = level, 1
        else:
            run = run + 1 if level == last[1] else 1
        if run >= c["confirm_days"]:
            confirmed = level
        last = (date, level)
    return confirmed


def score_a_week_ago(past, today):
    """The reading from 7 days ago, or the nearest one up to 3 days older."""
    for record in reversed(past):
        age = days_between(record["date"], today)
        if 7 <= age <= 10:
            return record["score"]
        if age > 10:
            break
    return None


def history_record(state, date):
    return {
        "date": date, "at": state["updated_at"], "price": state["price"],
        "score": state["score"], "scored": state["scored"], "regime": state["regime"],
        "signals": {row["id"]: row["status"] for row in state["signals"]},
        "values": {row["id"]: row["value"] for row in state["signals"]},
    }


def updated_history(text, state, today):
    """text with today's record added, or replaced by this later reading."""
    if state["price_stale"] or state["price"] is None or not state["scored"]:
        return text
    lines = text.splitlines()
    try:
        last = json.loads(lines[-1])
        if last["date"] == today:
            # An outage in the evening must not cost the day its full reading.
            if last["scored"] > state["scored"]:
                return text
            lines.pop()
    except (IndexError, ValueError, KeyError, TypeError):
        pass
    lines.append(json.dumps(history_record(state, today), ensure_ascii=False))
    return "\n".join(lines) + "\n"


def build_state(entries, config, now, config_note="", past=()):
    today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    health = {name: feed_health(name, entries.get(name, {}), now) for name in FEEDS}
    data = {name: entry.get("data") for name, entry in entries.items()}
    notes = [config_note] if config_note else []
    notes += [note for _, note in health.values() if note]

    signals = []
    for name, needs, evaluate in SIGNALS:
        row = {"id": name, "status": "unknown", "value": "—", "delta": "", "reason": "No usable data right now",
               "stale": False}
        if all(health[n][0] for n in needs):
            row["stale"] = any(health[n][1] for n in needs)
            try:
                row["status"], row["value"], row["delta"], row["reason"] = evaluate(data, config, today)
            except Exception as error:  # one signal must not take the others down
                notes.append("%s could not be scored (%s)" % (name.capitalize(), describe_error(error)))
        signals.append(row)

    score = sum(row["status"] == "green" for row in signals)
    scored = sum(row["status"] != "unknown" for row in signals)
    past = [r for r in past if r["date"] < today]
    readings = [(r["date"], r["score"]) for r in past]
    if scored == len(SIGNALS):
        readings.append((today, score))
    current = regime(score, config["score"]) if scored else ("NO DATA", "unknown")
    recent = readings and days_between(readings[-1][0], today) <= HISTORY_GAP_DAYS
    label, level = confirmed_regime(readings, config["score"]) if scored and recent else current

    price, change = None, None
    if data.get("spot"):
        price = round(data["spot"]["price"], 2)
        done = [r for r in (data.get("candles") or {"rows": []})["rows"] if r[0] < today]
        if done and health["candles"][0]:
            change = round((price / done[-1][3] - 1) * 100, 2)
    fetched = [e["fetched_at"] for e in entries.values() if "fetched_at" in e]
    return {
        "schema": 1,
        "checked_at": int(now),
        "updated_at": int(max(fetched)) if fetched else 0,
        "refresh_minutes": config["refresh"]["live_minutes"],
        "price": price,
        "price_change_pct": change,
        "price_stale": bool(health["spot"][1]),
        "score": score,
        "scored": scored,
        "score_week_ago": score_a_week_ago(past, today) if scored == len(SIGNALS) else None,
        "regime": label,
        "level": level,
        "pending": current[0] if scored == len(SIGNALS) and current[0] != label else "",
        "signals": signals,
        "notes": notes,
    }


def is_due(name, entry, config, now, force):
    if force or "attempted_at" not in entry or entry["attempted_at"] > now:
        return True
    if FEEDS[name]["class"] == "live":
        interval = config["refresh"]["live_minutes"] * 60
        # A little early is fine: timers and the last run's length drift.
        return interval > 0 and now - entry["attempted_at"] >= interval - 60
    interval = RETRY_SECONDS if entry.get("error") else config["refresh"]["daily_minutes"] * 60
    return now - entry["attempted_at"] >= interval - 60


def refresh(entries, config, names, now, fetchers=FETCHERS):
    def run(name):
        try:
            return name, {"data": fetchers[name](config), "fetched_at": now, "attempted_at": now}
        except Exception as error:  # whatever broke, keep the last good data
            kept = {k: v for k, v in entries.get(name, {}).items() if k in ("data", "fetched_at")}
            return name, {**kept, "attempted_at": now, "error": describe_error(error)[:160]}
    with ThreadPoolExecutor(max(1, len(names))) as pool:
        return {**entries, **dict(pool.map(run, names))}


def valid_entries(raw):
    entries = {name: entry for name, entry in raw.items() if name in FEEDS and isinstance(entry, dict)
               and ("data" not in entry or isinstance(entry.get("fetched_at"), (int, float)))}
    # Version 1.0.0 cached no average; dropping the entry fetches one now.
    if "avg_pct" not in entries.get("premium", {}).get("data", {"avg_pct": 0}):
        del entries["premium"]
    return entries


def acquire_lock(path, wait):
    """The lock's handle, or None when another run holds it (one bar per monitor)."""
    handle = open(path, "w")
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() >= deadline:
                handle.close()
                return None
            time.sleep(0.2)


def main(argv):
    live = "--live" in argv
    force = live or "--force" in argv
    started = time.time()
    home = Path.home()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / APP
    config_path = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / APP / "config.json"
    # Not in the cache, which is fair game for cleaners: this cannot be refetched.
    history_path = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / APP / "history.jsonl"
    cache.mkdir(parents=True, exist_ok=True)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    lock = acquire_lock(cache / "lock", 60 if force else 0)
    if lock is None:
        return 0
    try:
        entries = valid_entries(read_json(cache / "feeds.json"))
        # Whoever held the lock may have just fetched what was asked for.
        if force and any(e.get("attempted_at", 0) >= started for e in entries.values()):
            force = False
        config, note = load_config(config_path)
        now = time.time()
        due = [name for name in FEEDS if is_due(name, entries.get(name, {}), config, now,
                                             force and (not live or FEEDS[name]["class"] == "live"))]
        if due:
            entries = refresh(entries, config, due, now)
            write_json(cache / "feeds.json", entries)
        # Any other read error stops here rather than replacing the history.
        history = history_path.read_text() if history_path.exists() else ""
        try:
            backfill = history_path.with_name("backfill.jsonl").read_text()
        except (OSError, ValueError):
            backfill = ""
        past = merge_history(parse_history(history), parse_history(backfill))
        state = build_state(entries, config, now, note, past)
        write_json(cache / "state.json", state)
        today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        updated = updated_history(history, state, today)
        if updated != history:
            write_text(history_path, updated)
    finally:
        lock.close()
    if "--print" in argv:
        print(json.dumps(state, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
