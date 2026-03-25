#!/usr/bin/env python3
"""Screen low-position tech stocks across A-share, HK, and US markets.

Strategy proxy used in this script:
- MA120
- MA120 - 12%
- MA120 + 12%
- 250-trading-day range position

The referenced Zhihu article could not be fetched reliably from this environment,
so this script implements a practical, configurable proxy around the MA120
framework already used in `market_ma120.py`.

Data sources:
- Eastmoney public quote + kline endpoints for A-share, HK, US, and A-share industries
- Stooq public daily CSV + quote endpoint for macro assets

Example:
    python3 market_low_position_screener.py
    python3 market_low_position_screener.py --top-n 15 --export-dir ./outputs
    python3 market_low_position_screener.py --markets a hk
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
import re
import time
from typing import Callable

import pandas as pd
import requests


DEFAULT_HEADERS = {
    "Accept": "*/*",
    "Connection": "close",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    )
}

STOOQ_DAILY_URL = "https://stooq.com/q/d/l/"
STOOQ_QUOTE_URL = "https://stooq.com/q/l/"


@dataclass(frozen=True)
class MacroAsset:
    key: str
    name: str
    symbol: str
    currency: str


MACRO_ASSETS = {
    "gold": MacroAsset("gold", "Gold Spot / USD", "xauusd", "USD"),
    "nasdaq": MacroAsset("nasdaq", "Nasdaq Composite", "^ndq", "USD"),
    "sp500": MacroAsset("sp500", "S&P 500", "^spx", "USD"),
    "sse": MacroAsset("sse", "Shanghai Composite", "^shc", "CNY"),
}

A_TECH_CONCEPT_KEYWORDS = (
    "AI",
    "算力",
    "数据",
    "云",
    "芯片",
    "机器人",
    "通信",
    "消费电子",
    "AIPC",
    "光模块",
    "智能驾驶",
)

HK_TECH_NAME_KEYWORDS = (
    "腾讯",
    "阿里",
    "美团",
    "京东",
    "快手",
    "百度",
    "小米",
    "网易",
    "哔哩",
    "商汤",
    "中芯",
    "华虹",
    "舜宇",
    "瑞声",
    "联想",
    "金蝶",
    "金山",
    "微盟",
    "同程",
    "携程",
    "知乎",
    "软件",
    "科技",
    "半导体",
    "电子",
    "光学",
    "网络",
    "信息",
    "智能",
    "云",
    "数据",
)

HK_CORE_STOCKS = {
    "00700": "Tencent Holdings",
    "09988": "Alibaba-W",
    "03690": "Meituan-W",
    "01810": "Xiaomi-W",
    "09618": "JD.com-SW",
    "09999": "NetEase-S",
    "09888": "Baidu-SW",
    "01024": "Kuaishou-W",
    "00981": "SMIC",
    "02382": "Sunny Optical",
    "01347": "Hua Hong Semiconductor",
    "02015": "LI AUTO-W",
    "09868": "XPeng-W",
    "09866": "NIO-SW",
    "06618": "JD Health",
    "03888": "Kingsoft",
    "03896": "Kingsoft Cloud",
    "02018": "AAC Technologies",
    "09696": "Trip.com-S",
    "09626": "Bilibili-W",
    "00285": "BYD Electronic",
}

STRATEGY_NOTE = (
    "Strategy proxy: current price vs MA120, MA120±12%, and 250-day range position."
)


def _safe_float(value: str | float | int | None) -> float | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_string(series: pd.Series, width: int | None = None) -> pd.Series:
    output = series.astype(str).fillna("")
    if width is not None:
        output = output.str.zfill(width)
    return output


def _to_numeric(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def _round_frame(frame: pd.DataFrame, digits: int = 4) -> pd.DataFrame:
    output = frame.copy()
    for column in output.columns:
        if pd.api.types.is_numeric_dtype(output[column]):
            output[column] = output[column].round(digits)
    return output


def format_table(frame: pd.DataFrame, columns: list[str], limit: int | None = None) -> str:
    if frame.empty:
        return ""
    output = frame.loc[:, [column for column in columns if column in frame.columns]].copy()
    if limit is not None:
        output = output.head(limit)
    output = _round_frame(output)
    return output.to_string(index=False)


def classify_band(current_price: float, ma_value: float, lower: float, upper: float) -> str:
    if current_price < lower:
        return "below_ma120_minus_12pct"
    if current_price < ma_value:
        return "between_lower_band_and_ma120"
    if current_price <= upper:
        return "between_ma120_and_upper_band"
    return "above_ma120_plus_12pct"


def classify_low_state(
    current_price: float,
    ma_value: float,
    lower: float,
    upper: float,
    range_position: float,
    low_range_threshold: float,
    deep_range_threshold: float,
) -> str:
    if current_price <= lower or range_position <= deep_range_threshold:
        return "deep_low"
    if current_price < ma_value and range_position <= low_range_threshold:
        return "low"
    if current_price < ma_value:
        return "below_ma120"
    if current_price <= upper:
        return "between_ma120_and_plus12pct"
    return "above_ma120_plus12pct"


class HttpClient:
    def __init__(self, timeout: int = 20) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update(DEFAULT_HEADERS)

    def get_json(self, url: str, params: dict[str, object]) -> dict:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                response.raise_for_status()
                return response.json()
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt == 2:
                    break
                time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"request failed for {url}: {last_exc}") from last_exc

    def get_text(self, url: str, params: dict[str, object]) -> str:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                response.raise_for_status()
                return response.text
            except requests.RequestException as exc:
                last_exc = exc
                if attempt == 2:
                    break
                time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"request failed for {url}: {last_exc}") from last_exc

    def fetch_paginated_diff(
        self,
        url: str,
        params: dict[str, object],
        page_size: int = 200,
        max_pages: int = 100,
    ) -> list[dict]:
        rows: list[dict] = []
        for page_number in range(1, max_pages + 1):
            page_params = dict(params)
            page_params.update({"pn": str(page_number), "pz": str(page_size)})
            payload = self.get_json(url, page_params)
            data = payload.get("data") or {}
            diff = data.get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            if not diff:
                break
            rows.extend(diff)
            total = int(data.get("total") or 0)
            if total and len(rows) >= total:
                break
            if len(diff) < page_size:
                break
        return rows


class StooqClient(HttpClient):
    def fetch_daily_history(self, symbol: str, lookback_range: str = "2y") -> pd.DataFrame:
        payload = self.get_text(STOOQ_DAILY_URL, {"s": symbol, "i": "d"}).strip()
        if not payload or payload == "No data":
            raise RuntimeError(f"{symbol}: no history returned from Stooq")

        frame = pd.read_csv(StringIO(payload))
        frame.columns = [column.lower() for column in frame.columns]
        if "date" not in frame.columns or "close" not in frame.columns:
            raise RuntimeError(f"{symbol}: unexpected Stooq format")

        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
        frame = frame.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
        if frame.empty:
            raise RuntimeError(f"{symbol}: no valid history rows")

        now = pd.Timestamp.now()
        if lookback_range.endswith("y"):
            years = int(lookback_range[:-1])
            cutoff = now - pd.DateOffset(years=years)
            frame = frame.loc[frame["date"] >= cutoff].reset_index(drop=True)
        elif lookback_range.endswith("mo"):
            months = int(lookback_range[:-2])
            cutoff = now - pd.DateOffset(months=months)
            frame = frame.loc[frame["date"] >= cutoff].reset_index(drop=True)
        return frame

    def fetch_latest_quote(self, symbol: str) -> dict[str, object]:
        line = self.get_text(
            STOOQ_QUOTE_URL,
            {"s": symbol, "f": "sd2t2ohlcv", "e": "csv"},
        ).strip()
        if not line or line == "No data":
            return {}
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            return {}
        return {
            "symbol": parts[0],
            "quote_date": parts[1],
            "quote_time": parts[2],
            "current_price": _safe_float(parts[6]),
        }


class EastmoneyClient(HttpClient):
    def fetch_a_spot(self) -> pd.DataFrame:
        url = "https://82.push2.eastmoney.com/api/qt/clist/get"
        params = {
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f12",
            "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
            "fields": "f12,f13,f14,f2,f3,f4,f5,f6,f20,f21",
        }
        rows = self.fetch_paginated_diff(url, params, page_size=500)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "f12": "symbol",
                "f13": "market_id",
                "f14": "name",
                "f2": "current_price",
                "f3": "pct_change",
                "f4": "change",
                "f5": "volume",
                "f6": "turnover",
                "f20": "total_market_cap",
                "f21": "free_float_market_cap",
            }
        )
        frame["symbol"] = _as_string(frame["symbol"], width=6)
        frame = _to_numeric(
            frame,
            [
                "market_id",
                "current_price",
                "pct_change",
                "change",
                "volume",
                "turnover",
                "total_market_cap",
                "free_float_market_cap",
            ],
        )
        return frame

    def fetch_a_industry_boards(self) -> pd.DataFrame:
        url = "https://17.push2.eastmoney.com/api/qt/clist/get"
        params = {
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f3",
            "fs": "m:90+t:2+f:!50",
            "fields": "f12,f14,f2,f3,f4,f5,f6,f20,f21",
        }
        rows = self.fetch_paginated_diff(url, params, page_size=100)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "f12": "board_code",
                "f14": "board_name",
                "f2": "current_price",
                "f3": "pct_change",
                "f4": "change",
                "f5": "volume",
                "f6": "turnover",
                "f20": "total_market_cap",
                "f21": "free_float_market_cap",
            }
        )
        frame = _to_numeric(
            frame,
            [
                "current_price",
                "pct_change",
                "change",
                "volume",
                "turnover",
                "total_market_cap",
                "free_float_market_cap",
            ],
        )
        return frame

    def fetch_a_concept_boards(self) -> pd.DataFrame:
        url = "https://79.push2.eastmoney.com/api/qt/clist/get"
        params = {
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f12",
            "fs": "m:90+t:3+f:!50",
            "fields": "f12,f14,f2,f3,f20",
        }
        rows = self.fetch_paginated_diff(url, params, page_size=200)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "f12": "board_code",
                "f14": "board_name",
                "f2": "current_price",
                "f3": "pct_change",
                "f20": "total_market_cap",
            }
        )
        frame = _to_numeric(frame, ["current_price", "pct_change", "total_market_cap"])
        return frame

    def fetch_board_constituents(self, board_code: str) -> pd.DataFrame:
        url = "https://29.push2.eastmoney.com/api/qt/clist/get"
        params = {
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f3",
            "fs": f"b:{board_code} f:!50",
            "fields": "f12,f13,f14,f2,f3,f4,f5,f6,f20,f21",
        }
        rows = self.fetch_paginated_diff(url, params, page_size=200)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "f12": "symbol",
                "f13": "market_id",
                "f14": "name",
                "f2": "current_price",
                "f3": "pct_change",
                "f4": "change",
                "f5": "volume",
                "f6": "turnover",
                "f20": "total_market_cap",
                "f21": "free_float_market_cap",
            }
        )
        frame["symbol"] = _as_string(frame["symbol"], width=6)
        frame = _to_numeric(
            frame,
            [
                "market_id",
                "current_price",
                "pct_change",
                "change",
                "volume",
                "turnover",
                "total_market_cap",
                "free_float_market_cap",
            ],
        )
        return frame

    def fetch_hk_spot(self) -> pd.DataFrame:
        url = "https://72.push2.eastmoney.com/api/qt/clist/get"
        params = {
            "po": "1",
            "np": "1",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f12",
            "fs": "m:128+t:3,m:128+t:4,m:128+t:1,m:128+t:2",
            "fields": "f12,f14,f2,f3,f4,f5,f6,f20,f21",
        }
        rows = self.fetch_paginated_diff(url, params, page_size=500)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "f12": "symbol",
                "f14": "name",
                "f2": "current_price",
                "f3": "pct_change",
                "f4": "change",
                "f5": "volume",
                "f6": "turnover",
                "f20": "total_market_cap",
                "f21": "free_float_market_cap",
            }
        )
        frame["symbol"] = _as_string(frame["symbol"], width=5)
        frame = _to_numeric(
            frame,
            [
                "current_price",
                "pct_change",
                "change",
                "volume",
                "turnover",
                "total_market_cap",
                "free_float_market_cap",
            ],
        )
        return frame

    def fetch_us_tech_spot(self) -> pd.DataFrame:
        url = "https://69.push2.eastmoney.com/api/qt/clist/get"
        params = {
            "po": "1",
            "np": "2",
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": "2",
            "invt": "2",
            "fid": "f3",
            "fs": "b:MK0216",
            "fields": "f12,f13,f14,f2,f3,f4,f5,f6,f20,f115",
        }
        rows = self.fetch_paginated_diff(url, params, page_size=500)
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "f12": "ticker",
                "f13": "exchange_id",
                "f14": "name",
                "f2": "current_price",
                "f3": "pct_change",
                "f4": "change",
                "f5": "volume",
                "f6": "turnover",
                "f20": "total_market_cap",
                "f115": "pe_ttm",
            }
        )
        frame["ticker"] = _as_string(frame["ticker"])
        frame["secid"] = frame["exchange_id"].astype(str) + "." + frame["ticker"]
        frame = _to_numeric(
            frame,
            [
                "exchange_id",
                "current_price",
                "pct_change",
                "change",
                "volume",
                "turnover",
                "total_market_cap",
                "pe_ttm",
            ],
        )
        return frame

    def _parse_kline(self, payload: dict, symbol: str) -> pd.DataFrame:
        data = payload.get("data") or {}
        klines = data.get("klines") or []
        if not klines:
            return pd.DataFrame()
        frame = pd.DataFrame([item.split(",") for item in klines])
        frame.columns = [
            "date",
            "open",
            "close",
            "high",
            "low",
            "volume",
            "turnover",
            "amplitude",
            "pct_change",
            "change",
            "turnover_rate",
        ]
        frame["symbol"] = symbol
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = _to_numeric(
            frame,
            [
                "open",
                "close",
                "high",
                "low",
                "volume",
                "turnover",
                "amplitude",
                "pct_change",
                "change",
                "turnover_rate",
            ],
        )
        frame = frame.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
        return frame

    def fetch_a_history(self, symbol: str, market_id: int, adjust: str = "qfq") -> pd.DataFrame:
        adjust_map = {"qfq": "1", "hfq": "2", "": "0"}
        payload = self.get_json(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": f"{int(market_id)}.{symbol}",
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "klt": "101",
                "fqt": adjust_map[adjust],
                "beg": "0",
                "end": "20500000",
                "lmt": "520",
            },
        )
        return self._parse_kline(payload, symbol)

    def fetch_hk_history(self, symbol: str, adjust: str = "qfq") -> pd.DataFrame:
        adjust_map = {"qfq": "1", "hfq": "2", "": "0"}
        payload = self.get_json(
            "https://33.push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": f"116.{symbol}",
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                "klt": "101",
                "fqt": adjust_map[adjust],
                "end": "20500000",
                "lmt": "520",
            },
        )
        return self._parse_kline(payload, symbol)

    def fetch_us_history(self, secid: str, adjust: str = "") -> pd.DataFrame:
        adjust_map = {"qfq": "1", "hfq": "2", "": "0"}
        payload = self.get_json(
            "https://63.push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": secid,
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                "klt": "101",
                "fqt": adjust_map[adjust],
                "end": "20500000",
                "lmt": "520",
            },
        )
        return self._parse_kline(payload, secid)

    def fetch_board_history(self, board_code: str) -> pd.DataFrame:
        payload = self.get_json(
            "https://7.push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": f"90.{board_code}",
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                "klt": "101",
                "fqt": "1",
                "beg": "0",
                "end": "20500000",
                "lmt": "520",
            },
        )
        return self._parse_kline(payload, board_code)


def compute_low_position_metrics(
    history: pd.DataFrame,
    current_price: float | None,
    ma_window: int,
    band_pct: float,
    range_window: int,
    low_range_threshold: float,
    deep_range_threshold: float,
) -> dict[str, object]:
    closes = history["close"].dropna().reset_index(drop=True)
    need_rows = max(ma_window, range_window)
    if len(closes) < need_rows:
        raise RuntimeError(f"not enough history rows for MA{ma_window} / range{range_window}")

    ma_value = float(closes.rolling(window=ma_window).mean().iloc[-1])
    lower = ma_value * (1.0 - band_pct)
    upper = ma_value * (1.0 + band_pct)

    last_close = float(closes.iloc[-1])
    effective_price = current_price if current_price and current_price > 0 else last_close

    recent = closes.tail(range_window)
    recent_low = float(recent.min())
    recent_high = float(recent.max())
    if recent_high == recent_low:
        range_position = 0.5
    else:
        range_position = (effective_price - recent_low) / (recent_high - recent_low)

    state = classify_low_state(
        effective_price,
        ma_value,
        lower,
        upper,
        range_position,
        low_range_threshold,
        deep_range_threshold,
    )
    return {
        "last_bar_date": history["date"].iloc[-1].strftime("%Y-%m-%d"),
        "last_close": last_close,
        "current_price": effective_price,
        "ma120": ma_value,
        "ma120_minus_12pct": lower,
        "ma120_plus_12pct": upper,
        "current_vs_ma120_pct": (effective_price / ma_value - 1.0) * 100.0,
        "range_low_250": recent_low,
        "range_high_250": recent_high,
        "range_position_250": range_position,
        "is_low": effective_price < ma_value and range_position <= low_range_threshold,
        "is_deep_low": effective_price <= lower or range_position <= deep_range_threshold,
        "state": state,
        "band_zone": classify_band(effective_price, ma_value, lower, upper),
    }


def build_macro_snapshot(
    stooq: StooqClient,
    ma_window: int,
    band_pct: float,
    lookback_range: str,
) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for asset in MACRO_ASSETS.values():
        try:
            history = stooq.fetch_daily_history(asset.symbol, lookback_range=lookback_range)
            closes = history["close"].dropna().reset_index(drop=True)
            if len(closes) < ma_window:
                continue
            ma_value = float(closes.rolling(window=ma_window).mean().iloc[-1])
            lower = ma_value * (1.0 - band_pct)
            upper = ma_value * (1.0 + band_pct)
            quote = stooq.fetch_latest_quote(asset.symbol)
            current_price = quote.get("current_price")
            if current_price is None:
                current_price = float(closes.iloc[-1])
            rows.append(
                {
                    "asset": asset.key,
                    "name": asset.name,
                    "symbol": asset.symbol,
                    "currency": asset.currency,
                    "quote_date": quote.get("quote_date") or history["date"].iloc[-1].strftime("%Y-%m-%d"),
                    "quote_time": quote.get("quote_time") or "",
                    "current_price": float(current_price),
                    "ma120": ma_value,
                    "ma120_minus_12pct": lower,
                    "ma120_plus_12pct": upper,
                    "current_vs_ma120_pct": (float(current_price) / ma_value - 1.0) * 100.0,
                    "band_zone": classify_band(float(current_price), ma_value, lower, upper),
                }
            )
        except Exception:
            continue
    return pd.DataFrame(rows)


def build_a_tech_universe(
    client: EastmoneyClient,
    universe_limit: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    boards = client.fetch_a_concept_boards()
    if boards.empty:
        return pd.DataFrame(), boards

    pattern = "|".join(re.escape(keyword) for keyword in A_TECH_CONCEPT_KEYWORDS)
    tech_boards = boards[boards["board_name"].str.contains(pattern, na=False)].copy()

    frames: list[pd.DataFrame] = []
    for _, board in tech_boards.iterrows():
        constituents = client.fetch_board_constituents(board["board_code"])
        if constituents.empty:
            continue
        constituents["source_board"] = board["board_name"]
        frames.append(constituents)

    if not frames:
        return pd.DataFrame(), tech_boards

    combined = pd.concat(frames, ignore_index=True)
    combined["source_board"] = combined["source_board"].astype(str)
    combined = combined.sort_values(
        ["total_market_cap", "free_float_market_cap"],
        ascending=[False, False],
        na_position="last",
    )
    universe = (
        combined.groupby(["symbol", "market_id"], as_index=False)
        .agg(
            {
                "name": "first",
                "current_price": "first",
                "pct_change": "first",
                "change": "first",
                "volume": "first",
                "turnover": "first",
                "total_market_cap": "max",
                "free_float_market_cap": "max",
                "source_board": lambda values: "|".join(sorted(set(v for v in values if v))),
            }
        )
        .sort_values(
            ["total_market_cap", "free_float_market_cap"],
            ascending=[False, False],
            na_position="last",
        )
        .reset_index(drop=True)
    )
    if universe_limit > 0:
        universe = universe.head(universe_limit).reset_index(drop=True)
    return universe, tech_boards.reset_index(drop=True)


def build_hk_tech_universe(client: EastmoneyClient, universe_limit: int) -> pd.DataFrame:
    universe = pd.DataFrame(
        [{"symbol": symbol, "name": name} for symbol, name in HK_CORE_STOCKS.items()]
    )
    if universe_limit > 0:
        universe = universe.head(universe_limit).reset_index(drop=True)
    universe["source_board"] = "hk_core_tech_watchlist"
    return universe


def build_us_tech_universe(client: EastmoneyClient, universe_limit: int) -> pd.DataFrame:
    universe = client.fetch_us_tech_spot()
    if universe.empty:
        return universe
    universe = universe.sort_values(
        ["total_market_cap", "turnover"],
        ascending=[False, False],
        na_position="last",
    ).reset_index(drop=True)
    if universe_limit > 0:
        universe = universe.head(universe_limit).reset_index(drop=True)
    universe["source_board"] = "eastmoney_us_famous_tech"
    return universe


def screen_universe(
    universe: pd.DataFrame,
    market_label: str,
    history_fetcher: Callable[[pd.Series], pd.DataFrame],
    symbol_column: str,
    name_column: str,
    current_price_column: str,
    ma_window: int,
    band_pct: float,
    range_window: int,
    low_range_threshold: float,
    deep_range_threshold: float,
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    if universe.empty:
        return pd.DataFrame(), []

    rows: list[dict[str, object]] = []
    failures: list[dict[str, str]] = []
    total = len(universe)
    for idx, (_, item) in enumerate(universe.iterrows(), start=1):
        symbol = str(item[symbol_column])
        name = str(item[name_column])
        try:
            history = history_fetcher(item)
            if history.empty:
                raise RuntimeError("empty history")
            metrics = compute_low_position_metrics(
                history=history,
                current_price=_safe_float(item.get(current_price_column)),
                ma_window=ma_window,
                band_pct=band_pct,
                range_window=range_window,
                low_range_threshold=low_range_threshold,
                deep_range_threshold=deep_range_threshold,
            )
            row = {
                "market": market_label,
                "symbol": symbol,
                "name": name,
                "source_board": item.get("source_board", ""),
                "total_market_cap": _safe_float(item.get("total_market_cap")),
                "free_float_market_cap": _safe_float(item.get("free_float_market_cap")),
                "spot_pct_change": _safe_float(item.get("pct_change")),
                "screen_index": idx,
                "screen_total": total,
            }
            row.update(metrics)
            rows.append(row)
        except Exception as exc:  # pragma: no cover - network data varies
            failures.append(
                {
                    "market": market_label,
                    "symbol": symbol,
                    "name": name,
                    "error": str(exc),
                }
            )

    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame = frame.sort_values(
            ["is_deep_low", "is_low", "range_position_250", "current_vs_ma120_pct"],
            ascending=[False, False, True, True],
            na_position="last",
        ).reset_index(drop=True)
    return frame, failures


def screen_industries(
    boards: pd.DataFrame,
    client: EastmoneyClient,
    ma_window: int,
    band_pct: float,
    range_window: int,
    low_range_threshold: float,
    deep_range_threshold: float,
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    if boards.empty:
        return pd.DataFrame(), []

    rows: list[dict[str, object]] = []
    failures: list[dict[str, str]] = []
    for _, board in boards.iterrows():
        board_code = str(board["board_code"])
        board_name = str(board["board_name"])
        try:
            history = client.fetch_board_history(board_code)
            if history.empty:
                raise RuntimeError("empty board history")
            metrics = compute_low_position_metrics(
                history=history,
                current_price=_safe_float(board.get("current_price")),
                ma_window=ma_window,
                band_pct=band_pct,
                range_window=range_window,
                low_range_threshold=low_range_threshold,
                deep_range_threshold=deep_range_threshold,
            )
            row = {
                "board_code": board_code,
                "board_name": board_name,
                "total_market_cap": _safe_float(board.get("total_market_cap")),
                "free_float_market_cap": _safe_float(board.get("free_float_market_cap")),
                "spot_pct_change": _safe_float(board.get("pct_change")),
            }
            row.update(metrics)
            rows.append(row)
        except Exception as exc:  # pragma: no cover - network data varies
            failures.append(
                {
                    "market": "industry",
                    "symbol": board_code,
                    "name": board_name,
                    "error": str(exc),
                }
            )

    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame = frame.sort_values(
            ["is_deep_low", "is_low", "range_position_250", "current_vs_ma120_pct"],
            ascending=[False, False, True, True],
            na_position="last",
        ).reset_index(drop=True)
    return frame, failures


def select_display_rows(frame: pd.DataFrame, include_non_low: bool, top_n: int) -> pd.DataFrame:
    if frame.empty:
        return frame
    if include_non_low:
        return frame.head(top_n).reset_index(drop=True)
    low_rows = frame.loc[frame["is_low"] | frame["is_deep_low"]].copy()
    return low_rows.head(top_n).reset_index(drop=True)


def export_outputs(
    export_dir: Path,
    macro_df: pd.DataFrame,
    a_df: pd.DataFrame,
    hk_df: pd.DataFrame,
    us_df: pd.DataFrame,
    industry_df: pd.DataFrame,
    failures: list[dict[str, str]],
) -> None:
    export_dir.mkdir(parents=True, exist_ok=True)
    macro_df.to_csv(export_dir / "macro_snapshot.csv", index=False)
    a_df.to_csv(export_dir / "a_share_tech_screen.csv", index=False)
    hk_df.to_csv(export_dir / "hk_tech_screen.csv", index=False)
    us_df.to_csv(export_dir / "us_tech_screen.csv", index=False)
    industry_df.to_csv(export_dir / "a_share_industry_screen.csv", index=False)
    pd.DataFrame(failures).to_csv(export_dir / "screen_failures.csv", index=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Screen low-position tech stocks and low-position A-share industries."
    )
    parser.add_argument(
        "--markets",
        nargs="+",
        choices=["all", "a", "hk", "us"],
        default=["all"],
        help="Markets to screen. Default: all.",
    )
    parser.add_argument("--top-n", type=int, default=20, help="Rows to print for each section.")
    parser.add_argument(
        "--a-universe-limit",
        type=int,
        default=180,
        help="How many A-share tech names to keep before history screening.",
    )
    parser.add_argument(
        "--hk-universe-limit",
        type=int,
        default=80,
        help="How many HK tech names to keep before history screening.",
    )
    parser.add_argument(
        "--us-universe-limit",
        type=int,
        default=100,
        help="How many US tech names to keep before history screening.",
    )
    parser.add_argument(
        "--ma-window",
        type=int,
        default=120,
        help="MA window in trading days. Default: 120.",
    )
    parser.add_argument(
        "--band-pct",
        type=float,
        default=0.12,
        help="Band percentage around MA. Default: 0.12.",
    )
    parser.add_argument(
        "--range-window",
        type=int,
        default=250,
        help="Lookback window for range position. Default: 250.",
    )
    parser.add_argument(
        "--low-range-threshold",
        type=float,
        default=0.35,
        help="Range-position threshold for low classification. Default: 0.35.",
    )
    parser.add_argument(
        "--deep-range-threshold",
        type=float,
        default=0.15,
        help="Range-position threshold for deep low classification. Default: 0.15.",
    )
    parser.add_argument(
        "--macro-lookback",
        default="2y",
        help="Macro history range for Stooq assets, e.g. 1y, 2y, 5y. Default: 2y.",
    )
    parser.add_argument(
        "--include-non-low",
        action="store_true",
        help="Print top rows even if they are not currently low.",
    )
    parser.add_argument(
        "--industry-limit",
        type=int,
        default=100,
        help="How many industry boards to screen. Default: 100.",
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        help="Optional directory to export CSV outputs.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    requested_markets = {"a", "hk", "us"} if "all" in args.markets else set(args.markets)

    stooq = StooqClient()
    eastmoney = EastmoneyClient()

    print(STRATEGY_NOTE)
    print("Universe proxy: A-share tech concept boards, HK core tech watchlist, Eastmoney US tech universe.")

    macro_df = build_macro_snapshot(
        stooq=stooq,
        ma_window=args.ma_window,
        band_pct=args.band_pct,
        lookback_range=args.macro_lookback,
    )

    a_screen = pd.DataFrame()
    hk_screen = pd.DataFrame()
    us_screen = pd.DataFrame()
    industry_screen = pd.DataFrame()
    boards = pd.DataFrame()
    tech_boards = pd.DataFrame()
    a_universe = pd.DataFrame()
    hk_universe = pd.DataFrame()
    us_universe = pd.DataFrame()
    failures: list[dict[str, str]] = []

    try:
        boards = eastmoney.fetch_a_industry_boards()
        if args.industry_limit > 0 and not boards.empty:
            boards = (
                boards.sort_values(
                    ["total_market_cap", "current_price"],
                    ascending=[False, False],
                    na_position="last",
                )
                .head(args.industry_limit)
                .reset_index(drop=True)
            )
    except Exception as exc:
        failures.append({"market": "industry", "symbol": "", "name": "industry_boards", "error": str(exc)})

    try:
        a_universe, tech_boards = build_a_tech_universe(eastmoney, universe_limit=args.a_universe_limit)
    except Exception as exc:
        failures.append({"market": "A-share", "symbol": "", "name": "a_universe", "error": str(exc)})

    try:
        hk_universe = build_hk_tech_universe(eastmoney, universe_limit=args.hk_universe_limit)
    except Exception as exc:
        failures.append({"market": "HK", "symbol": "", "name": "hk_universe", "error": str(exc)})

    try:
        us_universe = build_us_tech_universe(eastmoney, universe_limit=args.us_universe_limit)
    except Exception as exc:
        failures.append({"market": "US", "symbol": "", "name": "us_universe", "error": str(exc)})

    if "a" in requested_markets:
        a_screen, a_failures = screen_universe(
            universe=a_universe,
            market_label="A-share",
            history_fetcher=lambda row: eastmoney.fetch_a_history(
                symbol=str(row["symbol"]),
                market_id=int(row["market_id"]),
                adjust="qfq",
            ),
            symbol_column="symbol",
            name_column="name",
            current_price_column="current_price",
            ma_window=args.ma_window,
            band_pct=args.band_pct,
            range_window=args.range_window,
            low_range_threshold=args.low_range_threshold,
            deep_range_threshold=args.deep_range_threshold,
        )
        failures.extend(a_failures)

    if "hk" in requested_markets:
        hk_screen, hk_failures = screen_universe(
            universe=hk_universe,
            market_label="HK",
            history_fetcher=lambda row: eastmoney.fetch_hk_history(
                symbol=str(row["symbol"]),
                adjust="qfq",
            ),
            symbol_column="symbol",
            name_column="name",
            current_price_column="current_price",
            ma_window=args.ma_window,
            band_pct=args.band_pct,
            range_window=args.range_window,
            low_range_threshold=args.low_range_threshold,
            deep_range_threshold=args.deep_range_threshold,
        )
        failures.extend(hk_failures)

    if "us" in requested_markets:
        us_screen, us_failures = screen_universe(
            universe=us_universe,
            market_label="US",
            history_fetcher=lambda row: eastmoney.fetch_us_history(
                secid=str(row["secid"]),
                adjust="",
            ),
            symbol_column="ticker",
            name_column="name",
            current_price_column="current_price",
            ma_window=args.ma_window,
            band_pct=args.band_pct,
            range_window=args.range_window,
            low_range_threshold=args.low_range_threshold,
            deep_range_threshold=args.deep_range_threshold,
        )
        failures.extend(us_failures)

    if not boards.empty:
        industry_screen, industry_failures = screen_industries(
            boards=boards,
            client=eastmoney,
            ma_window=args.ma_window,
            band_pct=args.band_pct,
            range_window=args.range_window,
            low_range_threshold=args.low_range_threshold,
            deep_range_threshold=args.deep_range_threshold,
        )
        failures.extend(industry_failures)

    if args.export_dir:
        export_outputs(
            export_dir=args.export_dir,
            macro_df=macro_df,
            a_df=a_screen,
            hk_df=hk_screen,
            us_df=us_screen,
            industry_df=industry_screen,
            failures=failures,
        )

    print("\n[Macro Snapshot]")
    if macro_df.empty:
        print("No macro data returned.")
    else:
        print(
            format_table(
                macro_df,
                [
                    "asset",
                    "symbol",
                    "quote_date",
                    "quote_time",
                    "current_price",
                    "ma120",
                    "ma120_minus_12pct",
                    "ma120_plus_12pct",
                    "current_vs_ma120_pct",
                    "band_zone",
                ],
            )
        )

    if not tech_boards.empty:
        print("\n[A-share Tech Concept Boards Used]")
        print(format_table(tech_boards, ["board_code", "board_name", "current_price", "pct_change"], limit=50))

    if "a" in requested_markets:
        print("\n[A-share Tech Stocks In Low Position]")
        display = select_display_rows(a_screen, args.include_non_low, args.top_n)
        if display.empty:
            print("No A-share tech stock matched current thresholds.")
        else:
            print(
                format_table(
                    display,
                    [
                        "symbol",
                        "name",
                        "current_price",
                        "ma120",
                        "ma120_minus_12pct",
                        "current_vs_ma120_pct",
                        "range_position_250",
                        "state",
                        "source_board",
                    ],
                )
            )

    if "hk" in requested_markets:
        print("\n[HK Tech Stocks In Low Position]")
        display = select_display_rows(hk_screen, args.include_non_low, args.top_n)
        if display.empty:
            print("No HK tech stock matched current thresholds.")
        else:
            print(
                format_table(
                    display,
                    [
                        "symbol",
                        "name",
                        "current_price",
                        "ma120",
                        "ma120_minus_12pct",
                        "current_vs_ma120_pct",
                        "range_position_250",
                        "state",
                    ],
                )
            )

    if "us" in requested_markets:
        print("\n[US Tech Stocks In Low Position]")
        display = select_display_rows(us_screen, args.include_non_low, args.top_n)
        if display.empty:
            print("No US tech stock matched current thresholds.")
        else:
            print(
                format_table(
                    display,
                    [
                        "symbol",
                        "name",
                        "current_price",
                        "ma120",
                        "ma120_minus_12pct",
                        "current_vs_ma120_pct",
                        "range_position_250",
                        "state",
                    ],
                )
            )

    print("\n[A-share Industries In Low Position]")
    display = select_display_rows(industry_screen, args.include_non_low, args.top_n)
    if display.empty:
        print("No industry board matched current thresholds.")
    else:
        print(
            format_table(
                display,
                [
                    "board_code",
                    "board_name",
                    "current_price",
                    "ma120",
                    "ma120_minus_12pct",
                    "current_vs_ma120_pct",
                    "range_position_250",
                    "state",
                ],
            )
        )

    print(
        f"\nSummary: A={len(a_screen)} screened, HK={len(hk_screen)} screened, "
        f"US={len(us_screen)} screened, industries={len(industry_screen)} screened."
    )
    if failures:
        print(f"Skipped {len(failures)} items due to missing data or endpoint errors.")
    if args.export_dir:
        print(f"CSV exported to: {args.export_dir}")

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
