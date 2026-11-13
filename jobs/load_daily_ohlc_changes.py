"""Load daily candles through Data Hub and publish OHLC percentage changes to Feast."""

import argparse
import json
import os
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from its.data_hub import DataHub
from its.features.daily_ohlc_changes import (
    FEATURE_VIEW,
    build_daily_ohlc_changes,
    save_daily_ohlc_changes,
)


def run(
    hub: DataHub,
    *,
    start: date,
    end: date,
    output_dir: Path,
    figis: list[str] | None = None,
    tickers: list[str] | None = None,
    lookback_days: int = 30,
) -> dict[str, object]:
    """Publish inclusive candle dates, loading extra context before ``start``.

    Lookback is explicit: if an instrument has no earlier candle in that window,
    its first observed candle has no difference and is skipped. Increase the
    window for long trading suspensions. An empty load fails without writes.
    """
    if start > end:
        raise ValueError("start must be on or before end.")
    if lookback_days < 1:
        raise ValueError("lookback_days must be positive.")
    candles = hub.prices(
        start=start - timedelta(days=lookback_days),
        end=end,
        figis=figis,
        tickers=tickers,
        features=["open", "high", "low", "close", "is_complete"],
        interval="CANDLE_INTERVAL_DAY",
        is_complete=True,
    )
    if candles.empty:
        raise ValueError(
            "Data Hub returned no daily candles; no features were written."
        )
    features = build_daily_ohlc_changes(candles)
    market_start = pd.Timestamp(start, tz="Europe/Moscow").tz_convert("UTC")
    market_end = pd.Timestamp(end + timedelta(days=1), tz="Europe/Moscow").tz_convert(
        "UTC"
    )
    features = features.loc[
        features["time"].ge(market_start) & features["time"].lt(market_end)
    ]
    requested = candles.loc[
        candles["time"].ge(market_start)
        & candles["time"].lt(market_end)
        & candles["is_complete"].eq(True)
    ]
    if features.empty:
        raise ValueError(
            "No features could be computed for the requested dates. Load predecessor history."
        )
    save_daily_ohlc_changes(output_dir, features)
    return {
        "feature_view": FEATURE_VIEW,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "rows_written": len(features),
        "instruments": sorted(features["figi"].unique().tolist()),
        "rows_without_predecessor": len(requested) - len(features),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    instruments = parser.add_mutually_exclusive_group(required=True)
    instruments.add_argument("--figis", nargs="+")
    instruments.add_argument("--tickers", nargs="+")
    parser.add_argument("--lookback-days", type=int, default=30)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(
            os.getenv("DATA_HUB_FEAST_DATA_DIR")
            or os.getenv("TINVEST_FEAST_DATA_DIR")
            or "/opt/app-root/src/feature_repo/data"
        ),
    )
    args = parser.parse_args()
    with DataHub() as hub:
        result = run(
            hub,
            start=args.start,
            end=args.end,
            output_dir=args.output_dir,
            figis=args.figis,
            tickers=args.tickers,
            lookback_days=args.lookback_days,
        )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
