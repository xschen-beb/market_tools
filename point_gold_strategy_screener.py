#!/usr/bin/env python3
"""Screen A-share stocks with the Point-Gold strategy.

Strategy implemented from the user's description:
- Market cap > 50 yi CNY
- PE (TTM/dynamic) < 20
- Dividend yield > 4%
- ROE threshold over the latest 3 completed annual reports:
  - market cap >= 500 yi: each of recent 3 annual ROE >= 10%
  - 50 yi <= market cap < 500 yi: each of recent 3 annual ROE >= 15%
- Technical rule:
  - buy zone: current price <= MA120 * 0.88
  - sell zone: current price >= MA120 * 1.12

Data sources:
- Eastmoney quote endpoint for current price, PE, market cap
- Eastmoney annual report endpoint for ROE and dividend yield
- Eastmoney daily kline endpoint for MA120
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
import sys
import time

import pandas as pd
import requests

try:
    from tqdm.auto import tqdm
except Exception:  # pragma: no cover - tqdm is expected but optional
    tqdm = None

from akshare.stock.cons import zh_sina_a_stock_payload, zh_sina_a_stock_url


DEFAULT_HEADERS = {
    "Accept": "*/*",
    "Connection": "close",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
}


def _safe_float(value: str | float | int | None) -> float | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: str | float | int | None) -> int | None:
    parsed = _safe_float(value)
    if parsed is None:
        return None
    return int(parsed)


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


def latest_completed_annual_year(today: date | None = None) -> int:
    current = today or date.today()
    return current.year - 1 if current.month >= 5 else current.year - 2


def progress_bar(iterable=None, *, total: int | None = None, desc: str = "", enabled: bool = True):
    if enabled and tqdm is not None:
        return tqdm(iterable=iterable, total=total, desc=desc)
    return iterable if iterable is not None else range(total or 0)


@dataclass(frozen=True)
class StrategyConfig:
    market_cap_min_yi: float
    large_cap_threshold_yi: float
    pe_max: float
    dividend_yield_min_pct: float
    small_cap_roe_min_pct: float
    large_cap_roe_min_pct: float
    ma_window: int
    buy_ratio: float
    sell_ratio: float
    max_workers: int
    exclude_st: bool
    roe_mode: str
    show_progress: bool


class EastmoneyClient:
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

    def fetch_paginated_diff(
        self,
        url: str,
        params: dict[str, object],
        page_size: int,
    ) -> list[dict]:
        rows: list[dict] = []
        for page_number in range(1, 100):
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
            total = _safe_int(data.get("total"))
            if total is not None and len(rows) >= total:
                break
            if len(diff) < page_size:
                break
        return rows

    def fetch_datacenter_pages(
        self,
        params: dict[str, object],
        page_size: int = 500,
        desc: str = "",
        show_progress: bool = True,
    ) -> list[dict]:
        url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
        first_params = dict(params)
        first_params.update({"pageSize": str(page_size), "pageNumber": "1"})
        payload = self.get_json(url, first_params)
        result = payload.get("result") or {}
        total_pages = _safe_int(result.get("pages")) or 0
        rows = list(result.get("data") or [])
        if total_pages <= 1:
            return rows
        iterator = progress_bar(
            range(2, total_pages + 1),
            total=max(total_pages - 1, 0),
            desc=desc,
            enabled=show_progress,
        )
        for page_number in iterator:
            page_params = dict(params)
            page_params.update({"pageSize": str(page_size), "pageNumber": str(page_number)})
            page_payload = self.get_json(url, page_params)
            page_rows = (page_payload.get("result") or {}).get("data") or []
            rows.extend(page_rows)
        return rows

    def fetch_a_quotes(self, show_progress: bool) -> pd.DataFrame:
        rows: list[dict] = []
        iterator = progress_bar(range(1, 200), desc="Download Sina A-share quotes", enabled=show_progress)
        for page_number in iterator:
            payload = zh_sina_a_stock_payload.copy()
            payload.update({"page": str(page_number), "num": "80"})
            last_exc: Exception | None = None
            page_rows: list[dict] = []
            for attempt in range(5):
                try:
                    response = self.session.get(
                        zh_sina_a_stock_url,
                        params=payload,
                        timeout=self.timeout,
                        headers={**DEFAULT_HEADERS, "Referer": "https://vip.stock.finance.sina.com.cn/mkt/#hs_a"},
                    )
                    response.raise_for_status()
                    page_rows = json.loads(response.text)
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt == 4:
                        raise RuntimeError(f"failed to fetch Sina quote page {page_number}: {last_exc}") from last_exc
                    time.sleep(2.0 * (attempt + 1))
            if not page_rows:
                break
            rows.extend(page_rows)

        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "code": "symbol",
                "name": "name",
                "trade": "current_price",
                "changepercent": "pct_change",
                "pricechange": "change",
                "per": "pe_ttm",
                "mktcap": "total_market_cap_10k_cny",
                "nmc": "free_float_market_cap_10k_cny",
                "symbol": "quote_symbol",
            }
        )
        frame["symbol"] = frame["symbol"].astype(str).str.zfill(6)
        frame["market_id"] = frame["quote_symbol"].astype(str).apply(lambda value: 1 if value.startswith("sh") else 0)
        frame = _to_numeric(
            frame,
            [
                "market_id",
                "current_price",
                "pct_change",
                "change",
                "pe_ttm",
                "total_market_cap_10k_cny",
                "free_float_market_cap_10k_cny",
            ],
        )
        frame["total_market_cap_cny"] = frame["total_market_cap_10k_cny"] * 10000.0
        frame["free_float_market_cap_cny"] = frame["free_float_market_cap_10k_cny"] * 10000.0
        frame["market_cap_yi"] = frame["total_market_cap_cny"] / 1e8
        frame["free_float_market_cap_yi"] = frame["free_float_market_cap_cny"] / 1e8
        return frame[
            [
                "symbol",
                "quote_symbol",
                "market_id",
                "name",
                "current_price",
                "pct_change",
                "change",
                "pe_ttm",
                "total_market_cap_cny",
                "free_float_market_cap_cny",
                "market_cap_yi",
                "free_float_market_cap_yi",
            ]
        ].copy()

    def fetch_annual_report_snapshot(self, report_year: int, show_progress: bool) -> pd.DataFrame:
        rows = self.fetch_datacenter_pages(
            {
                "sortColumns": "UPDATE_DATE,SECURITY_CODE",
                "sortTypes": "-1,-1",
                "reportName": "RPT_LICO_FN_CPD",
                "columns": "ALL",
                "filter": f"(REPORTDATE='{report_year}-12-31')",
            },
            page_size=500,
            desc=f"Download {report_year} annual report",
            show_progress=show_progress,
        )
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        frame = frame.rename(
            columns={
                "SECURITY_CODE": "symbol",
                "SECURITY_NAME_ABBR": "name_report",
                "WEIGHTAVG_ROE": "weighted_roe_pct",
                "ZXGXL": "dividend_yield_pct",
                "BOARD_NAME": "board_name",
                "ASSIGNDSCRPT": "dividend_plan",
                "NOTICE_DATE": "notice_date",
                "SECUCODE": "secu_code",
            }
        )
        frame["symbol"] = frame["symbol"].astype(str).str.zfill(6)
        frame = _to_numeric(frame, ["weighted_roe_pct", "dividend_yield_pct"])
        frame["notice_date"] = pd.to_datetime(frame["notice_date"], errors="coerce")
        frame["report_year"] = report_year
        return frame[
            [
                "symbol",
                "name_report",
                "weighted_roe_pct",
                "dividend_yield_pct",
                "board_name",
                "dividend_plan",
                "notice_date",
                "secu_code",
                "report_year",
            ]
        ].copy()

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


def compute_ma_signal(history: pd.DataFrame, current_price: float, ma_window: int, buy_ratio: float, sell_ratio: float) -> dict[str, object]:
    closes = history["close"].dropna().reset_index(drop=True)
    if len(closes) < ma_window:
        raise RuntimeError(f"not enough history rows for MA{ma_window}")
    ma_value = float(closes.rolling(window=ma_window).mean().iloc[-1])
    buy_price = ma_value * buy_ratio
    sell_price = ma_value * sell_ratio
    ratio = current_price / ma_value
    if current_price <= buy_price:
        signal = "buy_zone"
    elif current_price >= sell_price:
        signal = "sell_zone"
    else:
        signal = "watch_zone"
    return {
        "last_bar_date": history["date"].iloc[-1].strftime("%Y-%m-%d"),
        "ma120": ma_value,
        "buy_line_price": buy_price,
        "sell_line_price": sell_price,
        "current_to_ma120_ratio": ratio,
        "current_to_ma120_pct": ratio * 100.0,
        "distance_to_buy_line_pct": (current_price / buy_price - 1.0) * 100.0,
        "distance_to_sell_line_pct": (current_price / sell_price - 1.0) * 100.0,
        "signal": signal,
    }


def build_fundamental_dataset(
    client: EastmoneyClient,
    config: StrategyConfig,
    report_years: list[int],
    quote_limit: int,
) -> tuple[pd.DataFrame, dict[int, pd.DataFrame], dict[str, int]]:
    quotes = client.fetch_a_quotes(show_progress=config.show_progress)
    if quotes.empty:
        return quotes, {}, {"quotes_total": 0, "quotes_after_limit": 0, "quotes_after_st": 0, "quotes_after_pe_cap": 0}

    quotes_total = len(quotes)
    quotes = quotes.sort_values(["total_market_cap_cny", "free_float_market_cap_cny"], ascending=[False, False])
    if quote_limit > 0:
        quotes = quotes.head(quote_limit).reset_index(drop=True)
    else:
        quotes = quotes.reset_index(drop=True)
    quotes_after_limit = len(quotes)

    if config.exclude_st:
        quotes = quotes.loc[~quotes["name"].astype(str).str.contains("ST", na=False)].reset_index(drop=True)
    quotes_after_st = len(quotes)

    quote_prefilter = quotes.loc[
        (quotes["market_cap_yi"] >= config.market_cap_min_yi)
        & (quotes["pe_ttm"] > 0)
        & (quotes["pe_ttm"] < config.pe_max)
    ].copy()
    quotes_after_pe_cap = len(quote_prefilter)

    annual_frames: dict[int, pd.DataFrame] = {}
    for year in report_years:
        annual_frames[year] = client.fetch_annual_report_snapshot(year, show_progress=config.show_progress)

    latest_year = max(report_years)
    merged = quote_prefilter.copy()

    latest_frame = annual_frames[latest_year].rename(
        columns={
            "weighted_roe_pct": f"roe_{latest_year}",
            "dividend_yield_pct": "dividend_yield_pct",
            "board_name": "board_name",
            "dividend_plan": "dividend_plan",
            "notice_date": "latest_notice_date",
        }
    )
    merged = merged.merge(
        latest_frame[["symbol", f"roe_{latest_year}", "dividend_yield_pct", "board_name", "dividend_plan", "latest_notice_date"]],
        on="symbol",
        how="left",
    )

    for year in sorted(set(report_years) - {latest_year}):
        frame = annual_frames[year].rename(columns={"weighted_roe_pct": f"roe_{year}"})
        merged = merged.merge(frame[["symbol", f"roe_{year}"]], on="symbol", how="left")

    roe_columns = [f"roe_{year}" for year in report_years]
    merged["roe_avg_3y"] = merged[roe_columns].mean(axis=1)
    merged["roe_min_3y"] = merged[roe_columns].min(axis=1)
    merged["roe_threshold_pct"] = merged["market_cap_yi"].apply(
        lambda value: config.large_cap_roe_min_pct if value >= config.large_cap_threshold_yi else config.small_cap_roe_min_pct
    )
    merged["passes_dividend"] = merged["dividend_yield_pct"] >= config.dividend_yield_min_pct
    if config.roe_mode == "avg":
        merged["passes_roe"] = merged["roe_avg_3y"] >= merged["roe_threshold_pct"]
    else:
        merged["passes_roe"] = merged["roe_min_3y"] >= merged["roe_threshold_pct"]

    merged["passes_strategy_fundamental"] = (
        (merged["market_cap_yi"] >= config.market_cap_min_yi)
        & (merged["pe_ttm"] > 0)
        & (merged["pe_ttm"] < config.pe_max)
        & merged["passes_dividend"]
        & merged["passes_roe"]
    )
    merged["latest_notice_date"] = pd.to_datetime(merged["latest_notice_date"], errors="coerce")
    return merged, annual_frames, {
        "quotes_total": quotes_total,
        "quotes_after_limit": quotes_after_limit,
        "quotes_after_st": quotes_after_st,
        "quotes_after_pe_cap": quotes_after_pe_cap,
    }


def compute_ma_for_candidates(
    candidates: pd.DataFrame,
    config: StrategyConfig,
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    if candidates.empty:
        return pd.DataFrame(), []

    rows: list[dict[str, object]] = []
    failures: list[dict[str, str]] = []

    def worker(item: dict[str, object]) -> dict[str, object]:
        local_client = EastmoneyClient()
        history = local_client.fetch_a_history(
            symbol=str(item["symbol"]),
            market_id=int(item["market_id"]),
            adjust="qfq",
        )
        if history.empty:
            raise RuntimeError("empty history")
        signal = compute_ma_signal(
            history=history,
            current_price=float(item["current_price"]),
            ma_window=config.ma_window,
            buy_ratio=config.buy_ratio,
            sell_ratio=config.sell_ratio,
        )
        return {**item, **signal}

    items = candidates.to_dict("records")
    with ThreadPoolExecutor(max_workers=max(config.max_workers, 1)) as executor:
        future_to_item = {executor.submit(worker, item): item for item in items}
        iterator = progress_bar(
            as_completed(future_to_item),
            total=len(future_to_item),
            desc="Fetch MA120 histories",
            enabled=config.show_progress,
        )
        for future in iterator:
            item = future_to_item[future]
            try:
                rows.append(future.result())
            except Exception as exc:  # pragma: no cover - depends on remote API stability
                failures.append(
                    {
                        "symbol": str(item["symbol"]),
                        "name": str(item["name"]),
                        "error": str(exc),
                    }
                )

    frame = pd.DataFrame(rows)
    if not frame.empty:
        signal_rank = {"buy_zone": 0, "watch_zone": 1, "sell_zone": 2}
        frame["signal_rank"] = frame["signal"].map(signal_rank).fillna(9)
        frame = frame.sort_values(
            ["signal_rank", "current_to_ma120_ratio", "market_cap_yi"],
            ascending=[True, True, False],
            na_position="last",
        ).reset_index(drop=True)
        frame = frame.drop(columns=["signal_rank"])
    return frame, failures


def export_outputs(
    export_dir: Path,
    fundamentals: pd.DataFrame,
    selected: pd.DataFrame,
    failures: list[dict[str, str]],
) -> None:
    export_dir.mkdir(parents=True, exist_ok=True)
    fundamentals.to_csv(export_dir / "point_gold_fundamentals.csv", index=False)
    selected.to_csv(export_dir / "point_gold_selected_with_ma.csv", index=False)
    pd.DataFrame(failures).to_csv(export_dir / "point_gold_failures.csv", index=False)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Screen A-share Point-Gold strategy candidates.")
    parser.add_argument("--top-n", type=int, default=20, help="Rows to print in each output section.")
    parser.add_argument("--quote-limit", type=int, default=0, help="Optional quote universe cap for smoke tests.")
    parser.add_argument("--selected-limit", type=int, default=0, help="Optional cap after fundamental filtering.")
    parser.add_argument("--max-workers", type=int, default=8, help="Concurrent workers for MA history fetch.")
    parser.add_argument("--report-year", type=int, help="Latest completed annual report year to use.")
    parser.add_argument("--ma-window", type=int, default=120, help="Moving average window. Default: 120.")
    parser.add_argument("--buy-ratio", type=float, default=0.88, help="Buy ratio vs MA120. Default: 0.88.")
    parser.add_argument("--sell-ratio", type=float, default=1.12, help="Sell ratio vs MA120. Default: 1.12.")
    parser.add_argument("--market-cap-min-yi", type=float, default=50.0, help="Minimum market cap in yi CNY.")
    parser.add_argument("--large-cap-threshold-yi", type=float, default=500.0, help="Large cap threshold in yi CNY.")
    parser.add_argument("--pe-max", type=float, default=20.0, help="Maximum PE.")
    parser.add_argument("--dividend-yield-min-pct", type=float, default=4.0, help="Minimum dividend yield percentage.")
    parser.add_argument("--small-cap-roe-min-pct", type=float, default=15.0, help="Minimum annual ROE for 50-500 yi names.")
    parser.add_argument("--large-cap-roe-min-pct", type=float, default=10.0, help="Minimum annual ROE for >=500 yi names.")
    parser.add_argument("--roe-mode", choices=["min", "avg"], default="min", help="Use min or average ROE across the 3 annual reports.")
    parser.add_argument("--include-watch", action="store_true", help="Print watch-zone candidates too.")
    parser.add_argument("--include-sell", action="store_true", help="Print sell-zone candidates too.")
    parser.add_argument("--include-st", action="store_true", help="Do not exclude ST names.")
    parser.add_argument("--no-progress", action="store_true", help="Disable tqdm progress bars.")
    parser.add_argument("--export-dir", type=Path, help="Optional CSV export directory.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report_year = args.report_year or latest_completed_annual_year()
    report_years = [report_year - 2, report_year - 1, report_year]
    config = StrategyConfig(
        market_cap_min_yi=args.market_cap_min_yi,
        large_cap_threshold_yi=args.large_cap_threshold_yi,
        pe_max=args.pe_max,
        dividend_yield_min_pct=args.dividend_yield_min_pct,
        small_cap_roe_min_pct=args.small_cap_roe_min_pct,
        large_cap_roe_min_pct=args.large_cap_roe_min_pct,
        ma_window=args.ma_window,
        buy_ratio=args.buy_ratio,
        sell_ratio=args.sell_ratio,
        max_workers=args.max_workers,
        exclude_st=not args.include_st,
        roe_mode=args.roe_mode,
        show_progress=not args.no_progress,
    )

    client = EastmoneyClient()
    fundamentals, annual_frames, stats = build_fundamental_dataset(
        client=client,
        config=config,
        report_years=report_years,
        quote_limit=args.quote_limit,
    )
    if fundamentals.empty:
        print("No quote or report data returned.", file=sys.stderr)
        return 1

    selected = fundamentals.loc[fundamentals["passes_strategy_fundamental"]].copy()
    if args.selected_limit > 0:
        selected = selected.sort_values(["market_cap_yi", "dividend_yield_pct"], ascending=[False, False]).head(args.selected_limit)
    selected = selected.reset_index(drop=True)

    selected_with_ma, failures = compute_ma_for_candidates(selected, config)

    if args.export_dir:
        export_outputs(args.export_dir, fundamentals, selected_with_ma, failures)

    buy_count = int((selected_with_ma["signal"] == "buy_zone").sum()) if not selected_with_ma.empty else 0
    watch_count = int((selected_with_ma["signal"] == "watch_zone").sum()) if not selected_with_ma.empty else 0
    sell_count = int((selected_with_ma["signal"] == "sell_zone").sum()) if not selected_with_ma.empty else 0

    print("Point-Gold strategy screener")
    print(
        f"Annual reports used: {report_years[0]}-12-31, {report_years[1]}-12-31, {report_years[2]}-12-31"
    )
    print(
        "Rules:"
        f" market_cap>={config.market_cap_min_yi} yi,"
        f" PE<{config.pe_max},"
        f" dividend>={config.dividend_yield_min_pct}%,"
        f" ROE mode={config.roe_mode},"
        f" buy<=MA{config.ma_window}*{config.buy_ratio:.2f},"
        f" sell>=MA{config.ma_window}*{config.sell_ratio:.2f}"
    )
    print(
        f"Universe summary: quotes_total={stats['quotes_total']}, quotes_after_limit={stats['quotes_after_limit']}, "
        f"quotes_after_st={stats['quotes_after_st']}, quotes_after_pe_cap={stats['quotes_after_pe_cap']}, "
        f"selected_by_fundamentals={len(selected)}, "
        f"with_ma={len(selected_with_ma)}, buy={buy_count}, watch={watch_count}, sell={sell_count}, failures={len(failures)}"
    )

    if not selected_with_ma.empty:
        print("\n[Buy Zone]")
        buy_df = selected_with_ma.loc[selected_with_ma["signal"] == "buy_zone"].copy()
        if buy_df.empty:
            print("No current buy-zone candidate.")
        else:
            print(
                format_table(
                    buy_df,
                    [
                        "symbol",
                        "name",
                        "board_name",
                        "market_cap_yi",
                        "pe_ttm",
                        "dividend_yield_pct",
                        f"roe_{report_years[0]}",
                        f"roe_{report_years[1]}",
                        f"roe_{report_years[2]}",
                        "current_price",
                        "ma120",
                        "buy_line_price",
                        "current_to_ma120_ratio",
                        "distance_to_buy_line_pct",
                    ],
                    limit=args.top_n,
                )
            )

        if args.include_watch:
            print("\n[Watch Zone]")
            watch_df = selected_with_ma.loc[selected_with_ma["signal"] == "watch_zone"].sort_values(
                ["distance_to_buy_line_pct", "current_to_ma120_ratio"],
                ascending=[True, True],
            )
            if watch_df.empty:
                print("No watch-zone candidate.")
            else:
                print(
                    format_table(
                        watch_df,
                        [
                            "symbol",
                            "name",
                            "board_name",
                            "market_cap_yi",
                            "pe_ttm",
                            "dividend_yield_pct",
                            "current_price",
                            "ma120",
                            "buy_line_price",
                            "sell_line_price",
                            "current_to_ma120_ratio",
                            "distance_to_buy_line_pct",
                        ],
                        limit=args.top_n,
                    )
                )

        if args.include_sell:
            print("\n[Sell Zone]")
            sell_df = selected_with_ma.loc[selected_with_ma["signal"] == "sell_zone"].sort_values(
                ["current_to_ma120_ratio", "market_cap_yi"],
                ascending=[False, False],
            )
            if sell_df.empty:
                print("No sell-zone candidate.")
            else:
                print(
                    format_table(
                        sell_df,
                        [
                            "symbol",
                            "name",
                            "board_name",
                            "market_cap_yi",
                            "pe_ttm",
                            "dividend_yield_pct",
                            "current_price",
                            "ma120",
                            "sell_line_price",
                            "current_to_ma120_ratio",
                            "distance_to_sell_line_pct",
                        ],
                        limit=args.top_n,
                    )
                )

        print("\n[All Selected Sorted By MA Ratio]")
        print(
            format_table(
                selected_with_ma,
                [
                    "symbol",
                    "name",
                    "board_name",
                    "market_cap_yi",
                    "pe_ttm",
                    "dividend_yield_pct",
                    f"roe_{report_years[0]}",
                    f"roe_{report_years[1]}",
                    f"roe_{report_years[2]}",
                    "roe_min_3y",
                    "current_price",
                    "ma120",
                    "buy_line_price",
                    "sell_line_price",
                    "current_to_ma120_ratio",
                    "signal",
                ],
                limit=args.top_n,
            )
        )

    if failures:
        print("\n[Failures]")
        print(format_table(pd.DataFrame(failures), ["symbol", "name", "error"], limit=min(args.top_n, len(failures))))

    if args.export_dir:
        print(f"\nCSV exported to: {args.export_dir}")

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
