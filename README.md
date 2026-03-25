# market_tools

Public-endpoint based market utilities for `MA120` tracking, low-position screening, and an A-share implementation of the "Point-Gold enhanced" strategy.

This repository currently contains three CLI tools:

| Script | Purpose | Main data sources |
| --- | --- | --- |
| `market_ma120.py` | Compute `MA120`, `MA120 - 12%`, and `MA120 + 12%` for gold, Nasdaq, S&P 500, and SSE Composite | Stooq |
| `market_low_position_screener.py` | Screen low-position tech names across A-share / HK / US, plus low-position A-share industries | Eastmoney + Stooq |
| `point_gold_strategy_screener.py` | Screen A-share stocks using a dividend + ROE + valuation + `MA120` strategy | Sina + Eastmoney |

## Highlights

- No API key required
- CLI-first workflow with CSV export
- Progress bars for long-running tasks
- Concurrent MA-history fetching for the A-share strategy screener
- Uses public endpoints only, so it is easy to run but not guaranteed to be perfectly stable

## Quick Start

```bash
git clone <your-repo-url>
cd market_tools
python3 -m pip install pandas requests tqdm akshare
```

Run the three tools:

```bash
python3 market_ma120.py
python3 market_low_position_screener.py --include-non-low
python3 point_gold_strategy_screener.py --include-watch --include-sell --export-dir ./outputs
```

## Repository Layout

```text
market_tools/
├── README.md
├── README_EN.md
├── market_ma120.py
├── market_low_position_screener.py
├── point_gold_strategy_screener.py
└── docs/
    └── screenshots/
        ├── market_ma120_example.svg
        ├── market_low_position_example.svg
        └── point_gold_strategy_example.svg
```

## Real Example Output

The examples below are based on real runs captured on March 23-24, 2026. Public endpoints are unstable by nature, so the exact values and row counts will vary between runs.

### 1. `point_gold_strategy_screener.py`

Command used:

```bash
python3 point_gold_strategy_screener.py --selected-limit 12 --top-n 8 --include-watch --include-sell --no-progress
```

Terminal snapshot:

![Point-Gold strategy example](docs/screenshots/point_gold_strategy_example.svg)

Sample table: nearest names to the buy line from a real exported snapshot

| Symbol | Name | Market Cap (yi) | PE | Dividend Yield (%) | Current | MA120 | Buy Line | Distance to Buy Line (%) | Signal |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 601668 | 中国建筑 | 1999.91 | 4.360 | 4.4581 | 4.84 | 5.2593 | 4.6282 | 4.5760 | watch_zone |
| 600887 | 伊利股份 | 1612.33 | 19.165 | 4.0397 | 25.49 | 27.3905 | 24.1036 | 5.7517 | watch_zone |
| 000651 | 格力电器 | 2069.16 | 6.336 | 4.2328 | 36.94 | 39.1129 | 34.4194 | 7.3233 | watch_zone |
| 000333 | 美的集团 | 5578.52 | 13.487 | 4.6364 | 73.37 | 77.1328 | 67.8768 | 8.0929 | watch_zone |
| 600036 | 招商银行 | 9755.04 | 6.834 | 4.1459 | 38.68 | 40.2679 | 35.4358 | 9.1553 | watch_zone |

Sample table: fundamental pass examples

| Symbol | Name | Market Cap (yi) | PE | Dividend Yield (%) | ROE 2022 | ROE 2023 | ROE 2024 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 601088 | 中国神华 | 10509.73 | 16.763 | 5.5055 | 18.08 | 14.88 | 14.04 |
| 600036 | 招商银行 | 9755.04 | 6.834 | 4.1459 | 17.06 | 16.22 | 14.49 |
| 000333 | 美的集团 | 5578.52 | 13.487 | 4.6364 | 22.21 | 22.23 | 21.29 |
| 601225 | 陕西煤业 | 2639.95 | 11.788 | 5.4853 | 32.47 | 20.64 | 21.32 |
| 601919 | 中远海控 | 2355.09 | 7.729 | 6.3620 | 59.84 | 11.80 | 22.60 |

How to interpret `distance_to_buy_line_pct`:

```text
distance_to_buy_line_pct = (current_price / buy_line_price - 1) * 100
```

- `< 0`: already below the buy line
- `= 0`: exactly on the buy line
- `> 0`: still above the buy line
- `abs(distance_to_buy_line_pct)` smaller means "closer to the buy point"

### 2. `market_ma120.py`

Command used:

```bash
python3 market_ma120.py --assets gold nasdaq sp500 sse --history-days 1 --range 1y
```

Terminal snapshot:

![MA120 example](docs/screenshots/market_ma120_example.svg)

Sample table: excerpt from a real run on March 24, 2026

| Asset | Symbol | Quote Date | Close | MA120 | MA120 - 12% | MA120 + 12% |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| Gold Spot / USD | `xauusd` | 2026-03-23 | 4376.4700 | 4516.9276 | 3974.8963 | 5058.9589 |
| Nasdaq Composite | `^ndq` | 2026-03-23 | 21907.3050 | 23060.4155 | 20293.1657 | 25827.6654 |

Note: the March 24, 2026 run only returned a partial successful response from Stooq, so the README intentionally shows the successful excerpt instead of fabricating a full four-asset sample.

### 3. `market_low_position_screener.py`

Command used:

```bash
python3 market_low_position_screener.py --markets hk us --top-n 5 --include-non-low
```

Terminal snapshot:

![Low-position screener example](docs/screenshots/market_low_position_example.svg)

Sample table: HK tech names from a real run on March 24, 2026

| Symbol | Name | Current Price | MA120 | MA120 - 12% | Current vs MA120 (%) | Range Position 250 | State |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 03888 | Kingsoft | 23.30 | 29.6913 | 26.1284 | -21.5259 | 0.0000 | deep_low |
| 02382 | Sunny Optical | 52.70 | 67.1400 | 59.0832 | -21.5073 | 0.0000 | deep_low |
| 02018 | AAC Technologies | 32.00 | 38.4382 | 33.8256 | -16.7494 | 0.0000 | deep_low |
| 01810 | Xiaomi-W | 32.06 | 40.5269 | 35.6637 | -20.8921 | 0.0168 | deep_low |
| 03690 | Meituan-W | 76.55 | 95.6971 | 84.2134 | -20.0080 | 0.0199 | deep_low |

This tool is more exploratory than the other two. It builds cross-market watchlists and screens:

- A-share tech names via concept-board matching
- HK core tech watchlist names
- US tech universe from Eastmoney
- A-share industry boards

Typical command:

```bash
python3 market_low_position_screener.py --markets a hk us --top-n 20 --include-non-low --export-dir ./outputs
```

Typical terminal sections:

- `[Macro Snapshot]`
- `[A-share Tech Concept Boards Used]`
- `[A-share Tech Stocks In Low Position]`
- `[HK Tech Stocks In Low Position]`
- `[US Tech Stocks In Low Position]`
- `[A-share Industries In Low Position]`

## Installation

### Requirements

- Python `3.10+`
- Recommended: a virtual environment

### Dependencies

```bash
python3 -m pip install pandas requests tqdm akshare
```

Dependency notes:

- `tqdm` is optional but recommended for progress bars.
- `akshare` is used only to reuse the Sina A-share quote endpoint constants.

## Script Reference

### `point_gold_strategy_screener.py`

This is the most strategy-specific tool in the repository. It implements the A-share "Point-Gold enhanced" rule set described below.

### Strategy Rules

Fundamental filters:

- Market cap `>= 50` yi CNY
- `PE < 20`
- Dividend yield `>= 4%`
- ROE threshold over the latest 3 completed annual reports
- Market cap `>= 500` yi: each annual ROE must be `>= 10%`
- Market cap `50 ~ 500` yi: each annual ROE must be `>= 15%`

Technical filters:

- `current_price <= MA120 * 0.88` -> `buy_zone`
- `current_price >= MA120 * 1.12` -> `sell_zone`
- Otherwise -> `watch_zone`

### Annual Report Year Logic

If `--report-year` is not provided, the script chooses the latest likely-complete annual report year:

- Month `>= 5`: use `current_year - 1`
- Month `< 5`: use `current_year - 2`

Example:

- On `2026-03-24`, the default `report_year` is `2024`
- Therefore the script uses `2022 / 2023 / 2024`

### Main Parameters

| Parameter | Default | Meaning |
| --- | --- | --- |
| `--top-n` | `20` | Max rows printed per section |
| `--quote-limit` | `0` | Optional universe cap before filtering |
| `--selected-limit` | `0` | Optional cap after fundamental filtering |
| `--max-workers` | `8` | Concurrent workers for MA-history fetch |
| `--report-year` | auto | Latest completed annual report year |
| `--ma-window` | `120` | MA window |
| `--buy-ratio` | `0.88` | Buy-line ratio |
| `--sell-ratio` | `1.12` | Sell-line ratio |
| `--market-cap-min-yi` | `50` | Minimum market cap in yi |
| `--large-cap-threshold-yi` | `500` | Threshold between large-cap and mid/small-cap rules |
| `--pe-max` | `20` | Maximum PE |
| `--dividend-yield-min-pct` | `4` | Minimum dividend yield |
| `--small-cap-roe-min-pct` | `15` | ROE floor for `50 ~ 500` yi names |
| `--large-cap-roe-min-pct` | `10` | ROE floor for `>= 500` yi names |
| `--roe-mode` | `min` | `min` or `avg` for 3-year ROE evaluation |
| `--include-watch` | off | Print watch-zone names |
| `--include-sell` | off | Print sell-zone names |
| `--include-st` | off | Keep `ST` names instead of excluding them |
| `--no-progress` | off | Disable progress bars |
| `--export-dir` | empty | Export CSVs to a directory |

### Output Files

With `--export-dir ./outputs`, the script writes:

| File | Description |
| --- | --- |
| `point_gold_fundamentals.csv` | Full fundamental dataset with pass/fail flags |
| `point_gold_selected_with_ma.csv` | Fundamental passers plus MA120-derived technical fields |
| `point_gold_failures.csv` | Failed requests and insufficient-history records |

### Important Output Columns

| Column | Meaning |
| --- | --- |
| `market_cap_yi` | Total market cap in yi CNY |
| `pe_ttm` | Price-to-earnings ratio |
| `dividend_yield_pct` | Dividend yield |
| `roe_2022 / roe_2023 / roe_2024` | Annual ROE values; exact years depend on the run date |
| `roe_avg_3y` | 3-year average ROE |
| `roe_min_3y` | 3-year minimum ROE |
| `roe_threshold_pct` | ROE threshold used for that stock |
| `buy_line_price` | `MA120 * 0.88` |
| `sell_line_price` | `MA120 * 1.12` |
| `current_to_ma120_ratio` | `current_price / MA120` |
| `distance_to_buy_line_pct` | Distance to the buy line |
| `distance_to_sell_line_pct` | Distance to the sell line |
| `signal` | `buy_zone`, `watch_zone`, or `sell_zone` |

### `market_ma120.py`

This script computes MA120-based bands for macro assets.

### Supported Assets

| Key | Asset |
| --- | --- |
| `gold` | Gold Spot / USD (`xauusd`) |
| `nasdaq` | Nasdaq Composite (`^ndq`) |
| `sp500` | S&P 500 (`^spx`) |
| `sse` | Shanghai Composite (`^shc`) |

### Main Parameters

| Parameter | Default | Meaning |
| --- | --- | --- |
| `--assets` | all | Asset list to query |
| `--ma-window` | `120` | MA window |
| `--band-pct` | `0.12` | Upper/lower band percentage |
| `--history-days` | `5` | How many recent MA rows to print per asset |
| `--range` | `2y` | Lookback range, e.g. `6mo`, `1y`, `2y`, `5y` |
| `--csv` | empty | Export summary CSV |
| `--json` | off | Print JSON instead of a plain summary table |

### Zone Labels

`band_zone` can be:

- `below_ma120_minus_12pct`
- `between_lower_band_and_ma120`
- `between_ma120_and_upper_band`
- `above_ma120_plus_12pct`

### `market_low_position_screener.py`

This script is an exploratory low-position scanner rather than a strict factor model.

It combines:

- `MA120`
- `MA120 - 12%`
- `MA120 + 12%`
- 250-trading-day range position

### Universe Construction

- A-share tech: concept-board keyword matching, then constituent aggregation
- HK tech: built-in core watchlist
- US tech: Eastmoney tech universe
- A-share industries: Eastmoney industry boards

### State Labels

- `deep_low`
- `low`
- `below_ma120`
- `between_ma120_and_plus12pct`
- `above_ma120_plus12pct`

### Main Parameters

| Parameter | Default | Meaning |
| --- | --- | --- |
| `--markets` | `all` | Choose `a`, `hk`, `us`, or all |
| `--top-n` | `20` | Max rows printed per section |
| `--a-universe-limit` | `180` | A-share tech universe cap |
| `--hk-universe-limit` | `80` | HK tech universe cap |
| `--us-universe-limit` | `100` | US tech universe cap |
| `--ma-window` | `120` | MA window |
| `--band-pct` | `0.12` | Upper/lower band percentage |
| `--range-window` | `250` | Lookback window for range position |
| `--low-range-threshold` | `0.35` | Threshold for `low` |
| `--deep-range-threshold` | `0.15` | Threshold for `deep_low` |
| `--macro-lookback` | `2y` | Lookback range for macro assets |
| `--include-non-low` | off | Print rows even if not currently low |
| `--industry-limit` | `100` | Industry board cap |
| `--export-dir` | empty | Export CSVs to a directory |

### Output Files

With `--export-dir ./outputs`, the script writes:

| File | Description |
| --- | --- |
| `macro_snapshot.csv` | MA120 snapshot for macro assets |
| `a_share_tech_screen.csv` | A-share tech screening result |
| `hk_tech_screen.csv` | HK tech screening result |
| `us_tech_screen.csv` | US tech screening result |
| `a_share_industry_screen.csv` | A-share industry screening result |
| `screen_failures.csv` | Failed requests / missing-data records |

## Data Sources

| Script | Data source |
| --- | --- |
| `market_ma120.py` | Stooq daily CSV + Stooq quote endpoint |
| `market_low_position_screener.py` | Eastmoney public quote and history endpoints; Stooq for macro assets |
| `point_gold_strategy_screener.py` | Sina A-share quote pages; Eastmoney annual-report and history endpoints |

## Known Caveats

- All three tools rely on public, unofficial endpoints.
- Public endpoints may rate-limit, return partial pages, or fail intermittently.
- The same command can return slightly different results when rerun intraday.
- Network quality matters. DNS failures and proxy interruptions can surface as request errors.
- `point_gold_strategy_screener.py` is currently A-share only by design because its ROE, dividend, and market-cap rules are defined around A-share-style fundamentals.

## Recommended Workflow

For routine monitoring:

1. Run `market_ma120.py` to understand the macro backdrop.
2. Run `market_low_position_screener.py` to see where low-position clusters exist across markets and industries.
3. Run `point_gold_strategy_screener.py` to apply a stricter A-share selection rule set.

For weekly tracking:

1. Use `--export-dir` every time.
2. Keep the exported CSV snapshots.
3. Compare `distance_to_buy_line_pct` across runs to see which names are drifting toward the buy line.

## Disclaimer

This repository is for research, screening, and workflow automation only.

- It is not investment advice.
- Public endpoint data can be stale, incomplete, or inconsistent.
- Always verify important conclusions against your own trusted data source before making decisions.
