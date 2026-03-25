#!/usr/bin/env python3
"""Calculate MA120 bands for gold, Nasdaq, S&P 500, and the SSE Composite.

Data source:
- Default: Stooq public historical CSV + quote endpoints (no API key).

Notes:
- MA120 is computed on daily closes.
- `current_price` comes from Stooq's latest quote endpoint when available.
- Gold defaults to `xauusd` (gold spot against USD).

Example:
    python3 market_ma120.py
    python3 market_ma120.py --history-days 10
    python3 market_ma120.py --assets gold nasdaq sp500
    python3 market_ma120.py --csv /tmp/ma120.csv
"""

from __future__ import annotations

import argparse
from io import StringIO
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd
import requests


STOOQ_DAILY_URL = "https://stooq.com/q/d/l/"
STOOQ_QUOTE_URL = "https://stooq.com/q/l/"
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    )
}


@dataclass(frozen=True)
class Asset:
    key: str
    name: str
    symbol: str
    currency: str


@dataclass
class PriceHistory:
    prices: pd.DataFrame
    meta: dict[str, object]


ASSETS = {
    "gold": Asset("gold", "Gold Spot / USD", "xauusd", "USD"),
    "nasdaq": Asset("nasdaq", "Nasdaq Composite", "^ndq", "USD"),
    "sp500": Asset("sp500", "S&P 500", "^spx", "USD"),
    "sse": Asset("sse", "Shanghai Composite", "^shc", "CNY"),
}


def _safe_float(value: str | None) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


class StooqClient:
    def __init__(self, timeout: int = 20) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def fetch_daily_history(self, symbol: str, lookback_range: str = "2y") -> PriceHistory:
        response = self.session.get(
            STOOQ_DAILY_URL,
            params={"s": symbol, "i": "d"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.text.strip()
        if not payload or payload == "No data":
            raise RuntimeError(f"{symbol}: no historical rows returned from Stooq")

        frame = pd.read_csv(StringIO(payload))
        frame.columns = [column.lower() for column in frame.columns]
        if "date" not in frame.columns or "close" not in frame.columns:
            raise RuntimeError(f"{symbol}: unexpected Stooq historical format")

        frame["date"] = pd.to_datetime(frame["date"])
        frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
        frame = frame.dropna(subset=["close"]).sort_values("date").reset_index(drop=True)
        if frame.empty:
            raise RuntimeError(f"{symbol}: no valid close rows after cleanup")

        if lookback_range.endswith("y"):
            years = int(lookback_range[:-1])
            cutoff = pd.Timestamp.utcnow().tz_localize(None) - pd.DateOffset(years=years)
            frame = frame.loc[frame["date"] >= cutoff].reset_index(drop=True)
        elif lookback_range.endswith("mo"):
            months = int(lookback_range[:-2])
            cutoff = pd.Timestamp.utcnow().tz_localize(None) - pd.DateOffset(months=months)
            frame = frame.loc[frame["date"] >= cutoff].reset_index(drop=True)

        quote_meta = self.fetch_latest_quote(symbol)
        return PriceHistory(prices=frame, meta=quote_meta)

    def fetch_latest_quote(self, symbol: str) -> dict[str, object]:
        response = self.session.get(
            STOOQ_QUOTE_URL,
            params={"s": symbol, "f": "sd2t2ohlcv", "e": "csv"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        line = response.text.strip()
        if not line or line == "No data":
            return {}

        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            return {}
        return {
            "symbol": parts[0],
            "quote_date": parts[1],
            "quote_time": parts[2],
            "open": _safe_float(parts[3]),
            "high": _safe_float(parts[4]),
            "low": _safe_float(parts[5]),
            "current_price": _safe_float(parts[6]),
            "volume": _safe_float(parts[7]) if len(parts) > 7 else None,
        }


def calculate_ma_metrics(
    prices: pd.DataFrame,
    window: int,
    band_pct: float,
) -> pd.DataFrame:
    output = prices.copy()
    output["ma"] = output["close"].rolling(window=window).mean()
    output["ma_minus"] = output["ma"] * (1.0 - band_pct)
    output["ma_plus"] = output["ma"] * (1.0 + band_pct)
    output = output.dropna(subset=["ma"]).reset_index(drop=True)
    if output.empty:
        raise RuntimeError(f"not enough history to compute MA{window}")
    return output


def classify_band(current_price: float, ma_value: float, lower: float, upper: float) -> str:
    if current_price < lower:
        return "below_ma120_minus_12pct"
    if current_price < ma_value:
        return "between_lower_band_and_ma120"
    if current_price <= upper:
        return "between_ma120_and_upper_band"
    return "above_ma120_plus_12pct"


def build_summary_row(asset: Asset, history: PriceHistory, metrics: pd.DataFrame) -> dict[str, object]:
    latest = metrics.iloc[-1]
    current_price = history.meta.get("current_price")
    if current_price is None:
        current_price = float(latest["close"])
    current_price = float(current_price)
    ma_value = float(latest["ma"])
    lower = float(latest["ma_minus"])
    upper = float(latest["ma_plus"])
    return {
        "asset": asset.key,
        "name": asset.name,
        "symbol": asset.symbol,
        "currency": asset.currency,
        "quote_date": history.meta.get("quote_date") or latest["date"].strftime("%Y-%m-%d"),
        "quote_time": history.meta.get("quote_time") or "",
        "ma_date": latest["date"].strftime("%Y-%m-%d"),
        "current_price": round(current_price, 4),
        "close": round(float(latest["close"]), 4),
        "ma120": round(ma_value, 4),
        "ma120_minus_12pct": round(lower, 4),
        "ma120_plus_12pct": round(upper, 4),
        "current_vs_ma120_pct": round((current_price / ma_value - 1.0) * 100.0, 4),
        "band_zone": classify_band(current_price, ma_value, lower, upper),
    }


def format_table(rows: Iterable[dict[str, object]]) -> str:
    frame = pd.DataFrame(rows)
    if frame.empty:
        return ""
    frame = frame[
        [
            "asset",
            "symbol",
            "quote_date",
            "quote_time",
            "ma_date",
            "current_price",
            "close",
            "ma120",
            "ma120_minus_12pct",
            "ma120_plus_12pct",
            "current_vs_ma120_pct",
            "band_zone",
        ]
    ]
    return frame.to_string(index=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch daily market data and calculate MA120, MA120-12%%, and MA120+12%%."
        )
    )
    parser.add_argument(
        "--assets",
        nargs="+",
        choices=list(ASSETS.keys()),
        default=list(ASSETS.keys()),
        help="Assets to query. Default: all supported assets.",
    )
    parser.add_argument(
        "--ma-window",
        type=int,
        default=120,
        help="Moving average window in trading days. Default: 120.",
    )
    parser.add_argument(
        "--band-pct",
        type=float,
        default=0.12,
        help="Band percentage around the MA. Default: 0.12 for +-12%%.",
    )
    parser.add_argument(
        "--history-days",
        type=int,
        default=5,
        help="How many latest MA rows to print per asset. Default: 5.",
    )
    parser.add_argument(
        "--range",
        dest="lookback_range",
        default="2y",
        help="Lookback range, e.g. 6mo, 1y, 2y, 5y. Default: 2y.",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        help="Optional CSV path for the summary table.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Print machine-readable JSON summary instead of the plain table.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    client = StooqClient()

    summary_rows: list[dict[str, object]] = []

    for asset_key in args.assets:
        asset = ASSETS[asset_key]
        history = client.fetch_daily_history(asset.symbol, lookback_range=args.lookback_range)
        metrics = calculate_ma_metrics(history.prices, window=args.ma_window, band_pct=args.band_pct)
        summary_rows.append(build_summary_row(asset, history, metrics))

        history = metrics.tail(max(args.history_days, 1)).copy()
        history["date"] = history["date"].dt.strftime("%Y-%m-%d")
        history = history[["date", "close", "ma", "ma_minus", "ma_plus"]]
        print(f"\n[{asset.name}] {asset.symbol}")
        print(history.to_string(index=False))

    if args.csv:
        pd.DataFrame(summary_rows).to_csv(args.csv, index=False)

    print("\nSummary")
    if args.json_output:
        print(json.dumps(summary_rows, ensure_ascii=False, indent=2))
    else:
        print(format_table(summary_rows))

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except requests.HTTPError as exc:
        print(f"HTTP error: {exc}", file=sys.stderr)
        raise SystemExit(1)
    except Exception as exc:  # pragma: no cover - CLI guard
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
