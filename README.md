# omarchy-btc-regime

An Omarchy bar pill (`₿ 3/5`) and dropdown that check whether Bitcoin is moving into a sustainable rally. Five signals are each scored red, yellow or green; the pill counts the greens.

| Score | Regime |
|---|---|
| 0–1 | `HEADWIND` (red) |
| 2–3 | `BUILDING` (yellow) |
| 4–5 | `RALLY READY` (green) |

It is a checklist, not investment advice.

## Install

From a git repository:

```bash
omarchy plugin add https://github.com/<you>/omarchy-btc-regime.git --enable --section right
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

To remove it, run `omarchy plugin remove omarchy-btc-regime`, then delete `~/.cache/omarchy-btc-regime` and `~/.config/omarchy-btc-regime`.

## Signals

| Signal | Green | Red |
|---|---|---|
| Macro | 10Y real yield below its 20D average, dollar not at a 20D high | Real yield above its average and higher than 5 observations ago |
| ETF flows | 5D net inflow, most of the 5 days green | 5D and 10D net outflow, most of the 10 days red |
| Stablecoins | USDT + USDC supply up over 7D and 30D | Down over both |
| Spot vs leverage | Coinbase premium with calm funding | Discount, hot funding and a 24h open interest spike together |
| Price structure | Above the 50D average and within 3% of the 20D high | Below the 20D and 50D averages, making lower lows |

Anything else is yellow. A signal without usable data is grey and does not count.

The Coinbase premium converts Binance's USDT price to dollars using Coinbase's USDT-USD rate. Without that, USDT trading at $0.999 looks like a −0.1% premium. Set `adjust_for_usdt` to `false` for the raw version.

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

## Configuration

The first run writes `~/.config/omarchy-btc-regime/config.json` with the defaults. Press Refresh after editing it. Missing or mistyped values fall back to the default.

| Key | Default | Meaning |
|---|---|---|
| `refresh.live_minutes` | 15 | Minimum 5; `0` turns off background refreshing |
| `refresh.daily_minutes` | 720 | Minimum 60 |
| `score.yellow_min`, `score.green_min` | 2, 4 | Greens needed for each regime |
| `macro.ma_days`, `high_days`, `trend_days` | 20, 20, 5 | Yield average, dollar high and yield trend windows |
| `etf.short_days`, `long_days` | 5, 10 | Flow windows, in trading days |
| `etf.flat_usd_m` | 0 | Net flow, in $M, treated as flat |
| `etf.cryptoetf_api_key` | empty | Optional cryptoetf.today key |
| `stablecoins.flat_pct` | 0.05 | Supply change treated as flat |
| `leverage.premium_min_pct` | 0.01 | Premium or discount that counts |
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
omarchy plugin validate . && omarchy agent look plugin .
```
