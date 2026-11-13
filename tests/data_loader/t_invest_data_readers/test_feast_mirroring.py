from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from t_tech.invest import CandleInterval

from its.data_loader.t_invest_data_readers import dividents_reader, prices_reader


async def test_prices_retry_mirrors_cached_candles_without_downloading_again(
    tmp_path, monkeypatch
) -> None:
    figi = "figi-1"
    start = pd.Timestamp("2025-01-10 12:00")
    end = start + pd.Timedelta(hours=1)
    interval = CandleInterval.CANDLE_INTERVAL_HOUR
    candles = pd.DataFrame(
        {
            "figi": [figi, figi],
            "time": [start, end],
            "close": [51.0, 55.0],
            "is_complete": [True, True],
        }
    )
    download = AsyncMock(return_value=candles)
    dataset = tmp_path / "feast"
    # A file in place of the configured directory forces a real sink failure.
    dataset.touch()
    monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(dataset))
    monkeypatch.setattr(prices_reader, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(prices_reader, "AsyncClient", MagicMock())
    monkeypatch.setattr(prices_reader, "_get_price", download)

    with pytest.raises(NotADirectoryError):
        await prices_reader.get_prices(
            [figi], start, end, "test", interval=interval, max_per_second=100
        )
    assert prices_reader._get_cache_path(interval).is_file()

    dataset.unlink()
    result = await prices_reader.get_prices(
        [figi], start, end, "test", interval=interval, max_per_second=100
    )
    download.assert_awaited_once()
    stored = pd.read_parquet(dataset / "t_invest_prices")
    assert list(stored["candle_interval"].unique()) == [interval.name]
    assert stored["close"].tolist() == candles["close"].tolist()
    pd.testing.assert_frame_equal(result, candles, check_dtype=False)


async def test_dividends_mirror_broker_results_and_full_csv_cache_hits(
    tmp_path, monkeypatch
) -> None:
    figi = "figi-1"
    start = pd.Timestamp("2025-01-10")
    payment_date = start + pd.Timedelta(days=1)
    dividends = pd.DataFrame(
        {"figi": [figi], "payment_date": [payment_date], "dividend_net": [15.5]}
    )
    download = AsyncMock(return_value=dividends)
    monkeypatch.setattr(dividents_reader, "CACHE_PATH", tmp_path / "dividends.csv")
    monkeypatch.setattr(
        dividents_reader, "NEGATIVE_CACHE_PATH", tmp_path / "dividends.no_divs.csv"
    )
    monkeypatch.setattr(dividents_reader, "AsyncClient", MagicMock())
    monkeypatch.setattr(dividents_reader, "_get_dividend", download)

    for dataset in [tmp_path / "from_download", tmp_path / "from_cache"]:
        monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(dataset))
        result = await dividents_reader.get_dividends(
            [figi], start, payment_date, "test", max_per_second=100
        )
        pd.testing.assert_frame_equal(result[dividends.columns], dividends)
        stored = pd.read_parquet(dataset / "t_invest_dividends")
        assert stored["dividend_net"].tolist() == [15.5]

    assert dividents_reader.CACHE_PATH.is_file()
    download.assert_awaited_once()
