from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from its.data_loader.t_invest_data_readers import dividents_reader
from its.data_loader.t_invest_data_readers.dividents_reader import (
    _build_cache_rows,
    _write_cache,
    read_dividends_from_cache,
)


def test_empty_dividends_response_is_cached_as_covered_range(tmp_path) -> None:
    figi = "TCS10A0JR514"
    cache_path = tmp_path / "dividends.csv"
    start = pd.Timestamp("2010-05-05")
    end = pd.Timestamp("2026-05-01")

    _write_cache(
        _build_cache_rows(figi, pd.DataFrame(), start, end),
        cache_path=cache_path,
    )

    cached_dividends, missing_ranges = read_dividends_from_cache(
        [figi],
        start,
        end,
        cache_path=cache_path,
    )

    assert cached_dividends.empty
    assert missing_ranges == {figi: []}


def test_dividends_cache_uses_requested_range_not_payment_dates_for_coverage(
    tmp_path,
) -> None:
    figi = "figi-1"
    cache_path = tmp_path / "dividends.csv"
    start = pd.Timestamp("2020-01-01")
    end = pd.Timestamp("2020-12-31")
    dividends = pd.DataFrame(
        [
            {
                "figi": figi,
                "payment_date": pd.Timestamp("2020-06-01"),
                "last_buy_date": pd.Timestamp("2020-05-15"),
            }
        ]
    )

    _write_cache(
        _build_cache_rows(figi, dividends, start, end),
        cache_path=cache_path,
    )

    cached_dividends, missing_ranges = read_dividends_from_cache(
        [figi],
        start,
        end,
        cache_path=cache_path,
    )

    assert missing_ranges == {figi: []}
    assert len(cached_dividends) == 1
    assert cached_dividends.iloc[0]["payment_date"] == pd.Timestamp("2020-06-01")


def test_dividends_cache_reports_only_uncovered_requested_ranges(tmp_path) -> None:
    figi = "figi-1"
    cache_path = tmp_path / "dividends.csv"
    cached_start = pd.Timestamp("2020-03-01")
    cached_end = pd.Timestamp("2020-03-31")

    _write_cache(
        _build_cache_rows(figi, pd.DataFrame(), cached_start, cached_end),
        cache_path=cache_path,
    )

    _, missing_ranges = read_dividends_from_cache(
        [figi],
        pd.Timestamp("2020-02-01"),
        pd.Timestamp("2020-04-30"),
        cache_path=cache_path,
    )

    assert missing_ranges == {
        figi: [
            (pd.Timestamp("2020-02-01"), pd.Timestamp("2020-02-29")),
            (pd.Timestamp("2020-04-01"), pd.Timestamp("2020-04-30")),
        ]
    }


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (pd.Timestamp("2025-01-01"), pd.Timestamp("2025-01-03")),
        (pd.Timestamp("2025-01-01 12:30"), pd.Timestamp("2025-01-03 09:00")),
        (
            pd.Timestamp("2024-12-31 21:00Z"),
            pd.Timestamp("2025-01-03 12:00Z"),
        ),
    ],
)
async def test_cold_and_cached_dividends_include_whole_market_boundary_days(
    tmp_path, monkeypatch, start, end
):
    market_dates = pd.to_datetime(
        [
            "2024-12-31 23:59:59",
            "2025-01-01 00:00:00",
            "2025-01-03 03:00:00",
            "2025-01-03 23:59:59",
            "2025-01-04 00:00:00",
        ]
    )
    broker_dates = market_dates.tz_localize("Europe/Moscow").tz_convert("UTC")
    broker = MagicMock()
    broker.instruments.get_dividends = AsyncMock(
        return_value=SimpleNamespace(
            dividends=[
                {"payment_date": timestamp.to_pydatetime(), "dividend_net": float(i)}
                for i, timestamp in enumerate(broker_dates)
            ]
        )
    )
    connection = MagicMock()
    connection.__aenter__.return_value = broker
    monkeypatch.setattr(
        dividents_reader, "AsyncClient", MagicMock(return_value=connection)
    )
    monkeypatch.setattr(dividents_reader, "CACHE_PATH", tmp_path / "dividends.csv")
    monkeypatch.setattr(
        dividents_reader, "NEGATIVE_CACHE_PATH", tmp_path / "dividends.no_divs.csv"
    )
    monkeypatch.setattr(dividents_reader.feast_store, "save_dividends", AsyncMock())

    cold = await dividents_reader.get_dividends(
        ["A"], start, end, "test", max_per_second=100
    )
    warm = await dividents_reader.get_dividends(
        ["A"], start, end, "test", max_per_second=100
    )

    assert cold["payment_date"].tolist() == market_dates[1:4].tolist()
    pd.testing.assert_frame_equal(
        cold[["figi", "payment_date", "dividend_net"]],
        warm[["figi", "payment_date", "dividend_net"]],
    )
    broker.instruments.get_dividends.assert_awaited_once_with(
        figi="A",
        from_=pd.Timestamp("2024-12-31 21:00Z"),
        to=pd.Timestamp("2025-01-03 21:00Z"),
    )
    coverage = pd.read_csv(tmp_path / "dividends.csv")
    assert pd.to_datetime(coverage["cache_requested_start"]).eq("2025-01-01").all()
    assert pd.to_datetime(coverage["cache_requested_end"]).eq("2025-01-03").all()


async def test_combined_downloaded_rows_are_filtered_to_requested_payment_days(
    tmp_path, monkeypatch
):
    rows = pd.DataFrame(
        {
            "figi": ["A"] * 4,
            "payment_date": pd.to_datetime(
                [
                    "2024-12-31 23:59:59",
                    "2025-01-01 00:00:00",
                    "2025-01-03 23:59:59",
                    "2025-01-04 00:00:00",
                ]
            ),
        }
    )
    monkeypatch.setattr(dividents_reader, "CACHE_PATH", tmp_path / "dividends.csv")
    monkeypatch.setattr(
        dividents_reader, "NEGATIVE_CACHE_PATH", tmp_path / "dividends.no_divs.csv"
    )
    monkeypatch.setattr(
        dividents_reader, "_download_dividends", AsyncMock(return_value=(rows, rows))
    )
    monkeypatch.setattr(dividents_reader.feast_store, "save_dividends", AsyncMock())

    result = await dividents_reader.get_dividends(
        ["A"], pd.Timestamp("2025-01-01"), pd.Timestamp("2025-01-03"), "test"
    )

    assert result["payment_date"].tolist() == rows["payment_date"].iloc[1:3].tolist()
