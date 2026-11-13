from datetime import date
from unittest.mock import Mock

import numpy as np
import pandas as pd

from jobs.load_hourly_ohlcv_lags import run


def test_year_chunks_keep_context_and_can_be_repeated(tmp_path):
    hub = Mock()

    def source(**kwargs):
        times = pd.date_range(
            kwargs["start"], kwargs["end"], freq="h", tz="Europe/Moscow"
        )
        values = np.arange(len(times), dtype=float) + 100
        return pd.DataFrame(
            {
                "figi": "A",
                "time": times.tz_convert("UTC"),
                "open": values,
                "high": values + 1,
                "low": values - 1,
                "close": values,
                "volume": 100,
                "is_complete": True,
            }
        )

    hub.prices.side_effect = source
    reports = run(
        hub,
        start=date(2020, 12, 27),
        end=date(2021, 1, 4),
        output_dir=tmp_path,
        tickers=["TRNFP"],
    )
    assert len(reports) == 2
    assert hub.prices.call_args.kwargs["interval"] == "CANDLE_INTERVAL_HOUR"
    assert hub.prices.call_args.kwargs["class_code"] == "TQBR"
    assert hub.prices.call_args.kwargs["start"] == date(2020, 12, 2)
    raw = pd.read_parquet(tmp_path / "t_invest_prices")
    features = pd.read_parquet(tmp_path / "t_invest_hourly_ohlcv_lags")
    assert not raw.duplicated(["figi", "candle_interval", "event_timestamp"]).any()
    assert not features.duplicated(["figi", "candle_interval", "event_timestamp"]).any()
    before = len(features)
    run(
        hub,
        start=date(2020, 12, 27),
        end=date(2021, 1, 4),
        output_dir=tmp_path,
        tickers=["TRNFP"],
    )
    assert len(pd.read_parquet(tmp_path / "t_invest_hourly_ohlcv_lags")) == before
