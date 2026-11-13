"""Publish hourly source candles and 1–7-day OHLCV change features to Feast."""

import argparse
import json
import os
from datetime import date, timedelta
from pathlib import Path

from t_tech.invest import CandleInterval

from its.data_hub import DataHub
from its.data_loader.feast_store import _write_prices
from its.features.hourly_ohlcv_lags import (
    build_hourly_ohlcv_lags,
    completed_hourly_candles,
    save_hourly_ohlcv_lags,
)


def run(
    hub: DataHub,
    *,
    start: date,
    end: date,
    output_dir: Path,
    tickers: list[str],
    class_code: str = "TQBR",
) -> list[dict[str, object]]:
    if start > end:
        raise ValueError("start must be on or before end.")
    reports = []
    cursor = start
    while cursor <= end:
        chunk_end = min(date(cursor.year, 12, 31), end)
        candles = hub.prices(
            tickers=tickers,
            class_code=class_code,
            interval="CANDLE_INTERVAL_HOUR",
            start=cursor - timedelta(days=30),
            end=chunk_end,
            features=["open", "high", "low", "close", "volume", "is_complete"],
        )
        rows = completed_hourly_candles(candles)
        if rows.empty:
            raise ValueError(f"No completed hourly candles for {cursor}–{chunk_end}.")
        features = build_hourly_ohlcv_lags(rows)
        dates = features.time.dt.tz_convert("Europe/Moscow").dt.date
        features = features.loc[dates.ge(cursor) & dates.le(chunk_end)]
        if features.empty:
            raise ValueError(f"No computable hourly features for {cursor}–{chunk_end}.")
        _write_prices(output_dir, rows, CandleInterval.CANDLE_INTERVAL_HOUR)
        save_hourly_ohlcv_lags(output_dir, features)
        report = {
            "start": str(cursor),
            "end": str(chunk_end),
            "rows_written": len(features),
            "figis": sorted(features.figi.unique().tolist()),
            "first_candle": features.time.min().isoformat(),
            "last_candle": features.time.max().isoformat(),
            "class_code": class_code,
            "interval": "CANDLE_INTERVAL_HOUR",
        }
        reports.append(report)
        print(json.dumps(report), flush=True)
        cursor = chunk_end + timedelta(days=1)
    return reports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2020, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--tickers", nargs="+", default=["TRNFP"])
    parser.add_argument("--class-code", default="TQBR")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(
            os.getenv("DATA_HUB_FEAST_DATA_DIR")
            or "/opt/app-root/src/feature_repo/data"
        ),
    )
    args = parser.parse_args()
    with DataHub(timeout=600) as hub:
        run(
            hub,
            start=args.start,
            end=args.end,
            tickers=args.tickers,
            class_code=args.class_code,
            output_dir=args.output_dir,
        )


if __name__ == "__main__":
    main()
