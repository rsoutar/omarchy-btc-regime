# omarchy-btc-regime

An Omarchy bar pill (`₿ 3/5`) and dropdown that check whether Bitcoin is moving into a sustainable rally. Five signals are each scored red, yellow or green; the pill counts the greens.

| Score | Regime |
|---|---|
| 0–1 | `HEADWIND` (red) |
| 2–3 | `BUILDING` (yellow) |
| 4–5 | `SUPPORTIVE` (green) |

The regime changes only after the new level has held for two days in a row. Until then the panel shows the coming change, such as "SUPPORTIVE if it holds". The number in the pill is always the current score; its color is the regime's.

It is a checklist, not investment advice. In a backtest from January 2024 to December 2026, high scores did not predict rallies. That test scored one premium sample a day and had no two-day rule, so it does not cover the current version exactly.

## Install

From a git repository:

```bash
omarchy plugin add https://github.com/rsoutar/omarchy-btc-regime.git --enable --section right
```

From this folder, once it is a git repository with a commit:

```bash
omarchy plugin add file://$HOME/Projects/omarchy-btc-regime --enable --section right
```

Omarchy plugins are unsandboxed code running in your shell, so `add` asks you to confirm.

### Position on the bar

`--section` takes `left`, `centerBegin`, `center`, `centerEnd`, `tray` or `right`. To move it later, for example next to another widget:

```bash
omarchy bar move omarchy-btc-regime --before omarchy.agents
```

### Use

- Left click opens the dropdown. Right or middle click refreshes.
- In the dropdown, `r` refreshes and `Esc` closes.
- From a hotkey: `omarchy-shell shell toggle omarchy-btc-regime`. The widget has to be on the bar.

## Uninstall

```bash
omarchy plugin remove omarchy-btc-regime
```

This takes the pill off the bar and deletes the installed plugin. It leaves your settings, cached data and score history, so a reinstall picks up where you left off.

To delete the settings and cached data too:

```bash
rm -r ~/.config/omarchy-btc-regime ~/.cache/omarchy-btc-regime
```

To delete the score history, which cannot be downloaded again:

```bash
rm -r ~/.local/state/omarchy-btc-regime
```

To hide the pill without uninstalling, run `omarchy plugin disable omarchy-btc-regime`.

## Web version

The same checklist as a web page with a history chart, for a server with Docker. It needs no Omarchy and no API keys.

```bash
git clone https://github.com/<you>/omarchy-btc-regime.git && cd omarchy-btc-regime
```

```bash
docker compose up -d --build
```

It listens on `127.0.0.1:8787` only, so point your reverse proxy there. For Caddy:

```
btc.example.com {
    reverse_proxy 127.0.0.1:8787
}
```

For nginx, inside the `server` block that has your certificate:

```nginx
location / {
    proxy_pass http://127.0.0.1:8787;
}
```

If the proxy itself runs in a container, `127.0.0.1` is the proxy, not the host. Put both on one Docker network and proxy to `btc-regime:8787` instead.

The page is public and read-only: there is no login. Anyone can press Refresh, which updates price, premium, funding and open interest, at most once every 5 minutes for all visitors together. Daily sources keep to their own schedule.

These go in a `.env` file next to `compose.yaml`:

| Variable | Default | Meaning |
|---|---|---|
| `BTC_REGIME_PORT` | 8787 | Port on the host |
| `BACKFILL_DAYS` | 365 | Past days to rebuild, up to 1000; `0` turns it off |
| `REFRESH_COOLDOWN_SECONDS` | 300 | Minimum 60 |

### Rebuilt days

On first start, `web/backfill.py` scores the past year from the sources' archives, which takes a few minutes. It runs again if an archive failed or the server was off for a while. The page marks these days as rebuilt, and a full live reading always replaces one. They come close to what a live reading would have shown, with these differences:

- Each day uses only what had been published by then, but publication times are approximated and later revisions are included.
- Funding is the last settled rate, not the current one.
- If Bybit cannot be reached, open interest covers only the last month. Before that, Spot vs leverage shows yellow where it may have been red. The score counts greens, so it does not change.
- Changing the configuration does not rescore days already rebuilt. Delete `backfill.jsonl` and `backfill-meta.json` and restart to do that.

### Data

The `data` volume holds everything. Back up the history from time to time:

```bash
docker compose cp btc-regime:/data/state/omarchy-btc-regime/history.jsonl .
```

The configuration below is at `/data/config/omarchy-btc-regime/config.json` in the volume. To edit it:

```bash
docker compose exec btc-regime vi /data/config/omarchy-btc-regime/config.json
```

To update, run `git pull`, then `docker compose up -d --build`.

## Signals

| Signal | Green | Red |
|---|---|---|
| Macro | 10Y real yield below its 20D average, dollar not at a 20D high | Real yield above its average and higher than 5 observations ago |
| ETF flows | 5D net inflow, most of the 5 days green | 5D and 10D net outflow, most of the 10 days red |
| Stablecoins | USDT + USDC supply up over 7D and 30D | Down over both |
| Spot vs leverage | Coinbase premium over the last 24 hours with calm funding | Discount, hot funding and a 24h open interest spike together |
| Price structure | Above the 50D average and within 3% of the 20D high | Below the 20D and 50D averages, making lower lows |

Anything else is yellow. A signal without usable data is grey and does not count.

The premium is the average of the last 24 finished hours, from hourly closes on both exchanges; the row also shows the live value. It converts Binance's USDT price to dollars using Coinbase's USDT-USD rate. Without that, USDT trading at $0.999 looks like a −0.1% premium. Set `adjust_for_usdt` to `false` for the raw version.

## Data sources

All were called live on 2026-12-24. None needs a key.

| Data | Source | Fallback |
|---|---|---|
| Real yield, dollar | FRED CSV: `DFII10`, `DTWEXBGS` | none |
| ETF flows | CoinBoss `/api/etf/flows` | bitcoin-data.com |
| Stablecoins | DefiLlama `/stablecoins` | none |
| BTC price, candles | Coinbase Exchange | Binance |
| Premium | Coinbase and Binance spot | `data-api.binance.vision` for the Binance side |
| Funding, open interest | Binance futures | Bybit |

- `akpasz.github.io/btc-data` is not used: its flows had stopped at 2026-12-08 and cover only five issuers.
- FRED drops requests that send a custom user agent, so the fetcher uses Python's default one there.
- bitcoin-data.com reports BTC, runs a day behind, allows 15 requests a day, and its daily figures differ from CoinBoss's.
- FRED publishes the dollar index about a week late.
- With `cryptoetf_api_key` set, cryptoetf.today is tried first. That path follows their published format but has not been tested with a real key.

## Refreshing and failures

The widget runs `fetch.py` in the background: price, premium, funding and open interest every 15 minutes, everything else every 12 hours so a morning ETF release shows up the same day. The Refresh button fetches everything.

If a feed fails, its last good value stays, the row is marked stale, and the footer says why. Live data stops scoring after 6 hours without a successful fetch (candles after 48), daily data after 7 days. The pill dims when nothing has updated for three intervals.

The snapshot is `~/.cache/omarchy-btc-regime/state.json`. To see it from a terminal:

```bash
python3 ~/.config/omarchy/plugins/omarchy-btc-regime/fetch.py --force --print
```

## Score history

Each UTC day's last complete reading is added to `~/.local/state/omarchy-btc-regime/history.jsonl`, one JSON object per line, with the price, the score and every signal. It drives the two-day rule and the comparison with last week, which appears once there are 7 days of history. Days when the machine is off are missing. Days missing a signal are recorded but not compared.

This file cannot be downloaded again, so back it up if you want to evaluate the score later.

## Configuration

The first run writes `~/.config/omarchy-btc-regime/config.json` with the defaults. Press Refresh after editing it. Missing or mistyped values fall back to the default.

| Key | Default | Meaning |
|---|---|---|
| `refresh.live_minutes` | 15 | Minimum 5; `0` turns off background refreshing |
| `refresh.daily_minutes` | 720 | Minimum 60 |
| `score.yellow_min`, `score.green_min` | 2, 4 | Greens needed for each regime |
| `score.confirm_days` | 2 | Days a new regime must hold; `1` turns this off |
| `macro.ma_days`, `high_days`, `trend_days` | 20, 20, 5 | Yield average, dollar high and yield trend windows |
| `etf.short_days`, `long_days` | 5, 10 | Flow windows, in trading days |
| `etf.flat_usd_m` | 0 | Net flow, in $M, treated as flat |
| `etf.cryptoetf_api_key` | empty | Optional cryptoetf.today key |
| `stablecoins.flat_pct` | 0.05 | Supply change treated as flat |
| `leverage.premium_min_pct` | 0.01 | 24-hour premium or discount that counts |
| `leverage.adjust_for_usdt` | true | See above |
| `leverage.funding_flat_min_pct`, `funding_flat_max_pct` | −0.03, 0.01 | Calm funding range per 8h; 0.01 is the exchanges' neutral rate |
| `leverage.funding_hot_pct` | 0.03 | Hot funding per 8h |
| `leverage.oi_spike_pct` | 5 | 24h open interest rise, measured in BTC |
| `price.fast_sma`, `slow_sma`, `swing_days` | 20, 50, 20 | Windows in finished UTC days |
| `price.near_high_pct` | 3 | How close counts as near the high |
| `price.lower_low_days` | 10 | Low of the last N days against the N before |

## Development

```bash
python3 tests/test_fetch.py
```

```bash
python3 tests/test_web.py
```

```bash
omarchy plugin validate . && omarchy agent look plugin .
```
