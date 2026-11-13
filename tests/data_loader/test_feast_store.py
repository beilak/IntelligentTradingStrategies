import asyncio

import pandas as pd
import pytest
from t_tech.invest import CandleInterval

from its.data_loader.feast_store import save_dividends, save_prices

DAY = CandleInterval.CANDLE_INTERVAL_DAY
HOUR = CandleInterval.CANDLE_INTERVAL_HOUR


async def test_disabled_and_empty_writes_do_not_create_datasets(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TINVEST_FEAST_DATA_DIR", raising=False)
    await save_prices(pd.DataFrame({"close": [10]}), DAY)
    await save_dividends(pd.DataFrame({"dividend_net": [2]}))
    monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(tmp_path))
    await save_prices(pd.DataFrame(), DAY)
    await save_dividends(pd.DataFrame())
    assert not list(tmp_path.iterdir())


async def test_overlapping_price_writes_preserve_intervals_and_completed_candles(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(tmp_path))
    when = pd.Timestamp("2025-01-07")
    candle = pd.DataFrame(
        {"figi": ["A"], "time": [when], "close": [42.5], "is_complete": [True]}
    )
    partial = candle.assign(close=40.0, is_complete=False)
    await asyncio.gather(
        save_prices(candle, DAY),
        save_prices(candle.assign(figi="B"), DAY),
        save_prices(partial, HOUR),
    )
    await save_prices(candle.assign(close=43.0), DAY)
    await save_prices(partial, DAY)
    stored = pd.read_parquet(tmp_path / "t_invest_prices")
    assert len(stored) == 3
    by_key = stored.set_index(["figi", "candle_interval"])
    daily = by_key.loc[("A", DAY.name)]
    assert daily["close"] == 43.0
    assert daily["time"] == pd.Timestamp("2025-01-06 21:00Z")
    assert daily["event_timestamp"] == pd.Timestamp("2025-01-07 21:00Z")
    assert by_key.loc[("B", DAY.name), "close"] == 42.5
    hourly = by_key.loc[("A", HOUR.name)]
    assert hourly["event_timestamp"] == pd.Timestamp("2025-01-06 22:00Z")
    assert not hourly["is_complete"]
    assert pd.isna(hourly["volume_sell"])


async def test_dividend_cache_rows_keep_typed_dates_and_exclude_metadata(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(tmp_path))
    dividends = pd.DataFrame(
        {
            "figi": ["A", "A"],
            "payment_date": ["2025-01-07", "2025-02-07"],
            "created_at": ["2024-12-01", None],
            "dividend_net": [2.5, 3.0],
            "cache_marker": [False, False],
        }
    )
    await save_dividends(dividends)
    await save_dividends(dividends.iloc[:1].assign(dividend_net=2.75))
    stored = pd.read_parquet(tmp_path / "t_invest_dividends").sort_values(
        "payment_date"
    )
    assert stored["dividend_net"].tolist() == [2.75, 3.0]
    assert stored["payment_date"].equals(stored["event_timestamp"])
    assert stored["event_timestamp"].iloc[0] == pd.Timestamp("2025-01-06 21:00Z")
    assert stored["created_at"].iloc[0] == pd.Timestamp("2024-11-30 21:00Z")
    assert stored["declared_date"].isna().all()
    assert "cache_marker" not in stored


async def test_failed_partition_write_can_be_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("TINVEST_FEAST_DATA_DIR", str(tmp_path))
    dividend = pd.DataFrame(
        {"figi": ["A"], "payment_date": ["2025-01-07"], "dividend_net": [2.5]}
    )
    await save_dividends(dividend)
    updated = dividend.assign(dividend_net=3.5)

    def fail_write(self, path, **kwargs):
        path.write_bytes(b"partial parquet")
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(pd.DataFrame, "to_parquet", fail_write)
        with pytest.raises(OSError, match="disk full"):
            await save_dividends(updated)
    dataset = tmp_path / "t_invest_dividends"
    assert pd.read_parquet(dataset)["dividend_net"].tolist() == [2.5]
    await save_dividends(updated)
    assert pd.read_parquet(dataset)["dividend_net"].tolist() == [3.5]
