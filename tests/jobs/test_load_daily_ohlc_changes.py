from datetime import date
from unittest.mock import Mock

import pandas as pd
import pytest

from jobs.load_daily_ohlc_changes import run


def test_job_fetches_context_and_publishes_only_requested_candle_dates(tmp_path):
    hub = Mock()
    hub.prices.return_value = pd.DataFrame(
        {
            "figi": ["A", "A", "A"],
            "time": pd.to_datetime(["2025-01-03", "2025-01-06", "2025-01-07"])
            .tz_localize("Europe/Moscow")
            .tz_convert("UTC"),
            "open": [100.0, 105.0, 107.0],
            "high": [110.0, 121.0, 130.0],
            "low": [80.0, 88.0, 90.0],
            "close": [100.0, 110.0, 120.0],
            "is_complete": [True, True, True],
        }
    )
    result = run(
        hub,
        start=date(2025, 1, 6),
        end=date(2025, 1, 6),
        output_dir=tmp_path,
        tickers=["SBER"],
    )
    assert hub.prices.call_args.kwargs["start"] == date(2024, 12, 7)
    assert hub.prices.call_args.kwargs["tickers"] == ["SBER"]
    stored = pd.read_parquet(tmp_path / "t_invest_daily_ohlc_changes")
    assert stored["open_pct_change_1d"].tolist() == pytest.approx([5])
    assert stored["time"].iloc[0] == pd.Timestamp("2025-01-06", tz="Europe/Moscow")
    assert stored["event_timestamp"].iloc[0] == pd.Timestamp(
        "2025-01-07", tz="Europe/Moscow"
    )
    assert result["rows_written"] == 1
    assert result["rows_without_predecessor"] == 0
    run(
        hub,
        start=date(2025, 1, 6),
        end=date(2025, 1, 6),
        output_dir=tmp_path,
        tickers=["SBER"],
    )
    assert len(pd.read_parquet(tmp_path / "t_invest_daily_ohlc_changes")) == 1


def test_job_reports_rows_without_a_predecessor(tmp_path):
    hub = Mock()
    hub.prices.return_value = pd.DataFrame(
        {
            "figi": ["A", "A"],
            "time": pd.to_datetime(["2025-01-06", "2025-01-07"], utc=True),
            "open": [100.0, 110.0],
            "high": [120.0, 132.0],
            "low": [90.0, 99.0],
            "close": [100.0, 110.0],
            "is_complete": [True, True],
        }
    )
    result = run(
        hub,
        start=date(2025, 1, 6),
        end=date(2025, 1, 7),
        output_dir=tmp_path,
        figis=["A"],
    )
    assert result["rows_without_predecessor"] == 1


@pytest.mark.parametrize("options", [{"lookback_days": 0}, {"end": date(2024, 1, 1)}])
def test_invalid_job_range_does_not_fetch_or_write(tmp_path, options):
    hub = Mock()
    args = {"start": date(2025, 1, 1), "end": date(2025, 2, 1), "output_dir": tmp_path}
    with pytest.raises(ValueError):
        run(hub, **{**args, **options})
    hub.prices.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_empty_source_fails_without_publishing(tmp_path):
    hub = Mock()
    hub.prices.return_value = pd.DataFrame()
    with pytest.raises(ValueError, match="no daily candles"):
        run(
            hub,
            start=date(2025, 1, 1),
            end=date(2025, 2, 1),
            output_dir=tmp_path,
            figis=["A"],
        )
    assert not list(tmp_path.iterdir())
