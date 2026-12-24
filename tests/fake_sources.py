"""Made-up answers in the shape of each source, for tests without a network."""

import io
import json
import math
import time
import urllib.error
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

HOUR, DAY = 3600, 86400


def price(t):
    x = t / DAY
    return 90000 + 15000 * math.sin(x / 45) + 3000 * math.sin(x / 9) + 900 * math.sin(x * 2.1)


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def parse_iso(text):
    return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def weekdays(first, last):
    return [t for t in range(first // DAY * DAY, last, DAY) if datetime.fromtimestamp(t, timezone.utc).weekday() < 5]


class Sources:
    """down: hosts that answer 503. Every URL asked for is kept in .urls."""

    def __init__(self, now=None, down=()):
        self.now, self.down, self.urls = int(now or time.time()), set(down), []

    def open(self, request, *args, **kwargs):
        url = request if isinstance(request, str) else request.full_url
        self.urls.append(url)
        parts = urlsplit(url)
        if parts.hostname in self.down:
            raise urllib.error.HTTPError(url, 503, "down", {}, None)
        body = self.answer(parts.hostname, parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()})
        return io.BytesIO((body if isinstance(body, str) else json.dumps(body)).encode())

    def candles(self, start, end, step):
        for t in range(-(-start // step) * step, min(end, self.now) + 1, step):
            prices = [price(t), price(t + step)]
            yield t, max(prices) + 200, min(prices) - 200, prices[1]

    def answer(self, host, path, q):
        now = self.now
        if host == "fred.stlouisfed.org":
            start = parse_iso(q["cosd"] + "T00:00:00Z")
            speed, base = (30, 2) if q["id"] == "DFII10" else (50, 120)
            return "observation_date,%s\n" % q["id"] + "".join(
                "%s,%.3f\n" % (iso(t), base + .4 * math.sin(t / DAY / speed)) for t in weekdays(start, now - DAY))
        if host == "www.coinboss.com":
            return {"asset": "BTC", "unit": "million_usd", "data": [
                {"date": iso(t), "flow": round(300 * math.sin(t / DAY / 12) + 120 * math.sin(t / DAY * 2), 1)}
                for t in weekdays(now - 420 * DAY, now - DAY)]}
        if host == "bitcoin-data.com":
            return [{"d": iso(t), "etfFlow": 1000.0} for t in weekdays(now - 600 * DAY, now - DAY)]
        if host == "stablecoins.llama.fi":
            def supply(t): return 1.2e11 + 3e9 * math.sin(t / DAY / 25) + (t - now) / DAY * 2e7
            if path == "/stablecoins":
                return {"peggedAssets": [{"id": i, "circulating": {"peggedUSD": supply(now)},
                                          "circulatingPrevWeek": {"peggedUSD": supply(now - 7 * DAY)},
                                          "circulatingPrevMonth": {"peggedUSD": supply(now - 30 * DAY)}} for i in "12"]}
            return [{"date": str(t), "totalCirculating": {"peggedUSD": supply(t)}}
                    for t in range((now - 1100 * DAY) // DAY * DAY, now, DAY)]
        if host == "api.exchange.coinbase.com":
            tether = "USDT" in path
            if path.endswith("ticker"):
                mid = .999 if tether else price(now)
                return {"bid": mid, "ask": mid}
            step = int(q["granularity"])
            end = parse_iso(q["end"]) if "end" in q else now
            start = parse_iso(q["start"]) if "start" in q else end - 299 * step
            if (end - start) / step > 300:
                raise urllib.error.HTTPError(host, 400, "too many", {}, None)
            premium = 1 + .0006 * math.sin(end / DAY / 14)
            return [[t, *((.99, 1.01, 1, .999) if tether else (l * premium, h * premium, c, c * premium)), 1]
                    for t, h, l, c in self.candles(start, end, step)][::-1]
        if host in ("api.binance.com", "data-api.binance.vision"):
            if path.endswith("bookTicker"):
                return {"bidPrice": str(price(now)), "askPrice": str(price(now))}
            step, limit = {"1h": HOUR, "1d": DAY}[q["interval"]], int(q["limit"])
            start = int(q["startTime"]) // 1000 if "startTime" in q else now - (limit - 1) * step
            end = int(q["endTime"]) // 1000 if "endTime" in q else now
            return [[t * 1000, str(c), str(h), str(l), str(c), "1"] for t, h, l, c in self.candles(start, end, step)][:limit]
        rate = lambda t: "%.6f" % (.0001 + .0003 * math.sin(t / DAY / 20))
        interest = lambda t: str(80000 + 6000 * math.sin(t / DAY / 1.5))
        if host == "fapi.binance.com":
            if path.endswith("premiumIndex"):
                return {"lastFundingRate": rate(now)}
            if path.endswith("fundingRate"):
                start = int(q["startTime"]) // 1000
                return [{"fundingTime": t * 1000, "fundingRate": rate(t)}
                        for t in range(-(-start // (8 * HOUR)) * 8 * HOUR, now, 8 * HOUR)][:int(q["limit"])]
            step = {"1h": HOUR, "1d": DAY}[q["period"]]
            return [{"timestamp": t * 1000, "sumOpenInterest": interest(t)}
                    for t in [now // step * step - i * step for i in range(int(q["limit"]))]]
        if host == "api.bybit.com":
            if path.endswith("tickers"):
                return {"result": {"list": [{"fundingRate": rate(now)}]}}
            step = 8 * HOUR if "funding" in path else {"1h": HOUR, "1d": DAY}[q["intervalTime"]]
            end = min(now, int(q["endTime"]) // 1000 if "endTime" in q else now)
            start = int(q["startTime"]) // 1000 if "startTime" in q else 0
            times = [t for t in (end // step * step - i * step for i in range(int(q["limit"]))) if t >= start]
            return {"result": {"list": [{"timestamp": str(t * 1000), "openInterest": interest(t),
                                         "fundingRateTimestamp": str(t * 1000), "fundingRate": rate(t)} for t in times]}}
        raise AssertionError("unexpected request to " + host + path)
