import asyncio
import functools
from pathlib import Path

import aiometer
import pandas as pd
from async_lru import alru_cache
from grpc import StatusCode
from loguru import logger
from t_tech.invest import AsyncClient, GetDividendsResponse
from t_tech.invest.exceptions import AioRequestError

from its.data_loader import feast_store

from .utils import (
    MARKET_TIME_ZONE,
    dataclasses_to_dict,
    get_max_requests_per_second,
)

CACHE_DIR = Path(__file__).resolve().parents[2] / "data"
CACHE_FILE_PREFIX = "dividends"
CACHE_FILE_SUFFIX = "csv"
CACHE_PATH = CACHE_DIR / f"{CACHE_FILE_PREFIX}.{CACHE_FILE_SUFFIX}"
NEGATIVE_CACHE_PATH = CACHE_DIR / f"{CACHE_FILE_PREFIX}.no_divs.{CACHE_FILE_SUFFIX}"
CACHE_START_COLUMN = "cache_requested_start"
CACHE_END_COLUMN = "cache_requested_end"
CACHE_MARKER_COLUMN = "cache_marker"
CACHE_METADATA_COLUMNS = [
    CACHE_START_COLUMN,
    CACHE_END_COLUMN,
    CACHE_MARKER_COLUMN,
]


def _normalize_timestamp(value: pd.Timestamp) -> pd.Timestamp:
    """Keep dividend requests and cache coverage on inclusive market dates."""
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_convert(MARKET_TIME_ZONE).tz_localize(None)
    return timestamp.normalize()


def _filter_payment_days(
    dividends: pd.DataFrame, start_date: pd.Timestamp, end_date: pd.Timestamp
) -> pd.DataFrame:
    if "payment_date" not in dividends.columns:
        return dividends
    return dividends.loc[
        (dividends["payment_date"] >= start_date)
        & (dividends["payment_date"] < end_date + pd.Timedelta(days=1))
    ].copy()


def _coerce_bool(value: object) -> object:
    if pd.isna(value):
        return pd.NA
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1"}:
        return True
    if text in {"false", "0"}:
        return False
    return pd.NA


def _ensure_cache_columns(dividends: pd.DataFrame) -> pd.DataFrame:
    dividends = dividends.copy()

    if CACHE_START_COLUMN not in dividends.columns:
        dividends[CACHE_START_COLUMN] = pd.NaT
    if CACHE_END_COLUMN not in dividends.columns:
        dividends[CACHE_END_COLUMN] = pd.NaT
    if CACHE_MARKER_COLUMN not in dividends.columns:
        dividends[CACHE_MARKER_COLUMN] = False

    return dividends


def _read_cache_file(cache_path: Path) -> pd.DataFrame:
    if not cache_path.exists():
        return pd.DataFrame()

    try:
        cache = pd.read_csv(cache_path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()

    cache = _ensure_cache_columns(cache)

    for column in [
        "payment_date",
        "declared_date",
        "last_buy_date",
        "record_date",
        CACHE_START_COLUMN,
        CACHE_END_COLUMN,
    ]:
        if column in cache.columns:
            cache[column] = pd.to_datetime(cache[column], errors="coerce")

    if CACHE_MARKER_COLUMN in cache.columns:
        cache[CACHE_MARKER_COLUMN] = (
            cache[CACHE_MARKER_COLUMN].fillna(False).astype(bool)
        )

    return cache


def _write_cache(cache_rows: pd.DataFrame, cache_path: Path) -> None:
    if cache_rows.empty:
        return

    existing_cache = _read_cache_file(cache_path)
    combined_cache = pd.concat(
        [existing_cache, cache_rows], ignore_index=True, sort=False
    )
    combined_cache = _ensure_cache_columns(combined_cache)

    for column in [
        "payment_date",
        "declared_date",
        "last_buy_date",
        "record_date",
        CACHE_START_COLUMN,
        CACHE_END_COLUMN,
    ]:
        if column in combined_cache.columns:
            combined_cache[column] = pd.to_datetime(
                combined_cache[column], errors="coerce"
            )

    if CACHE_MARKER_COLUMN in combined_cache.columns:
        combined_cache[CACHE_MARKER_COLUMN] = (
            combined_cache[CACHE_MARKER_COLUMN].fillna(False).astype(bool)
        )

    marker_mask = _is_marker_row(combined_cache)
    marker_rows = combined_cache.loc[marker_mask].copy()
    dividend_rows = combined_cache.loc[~marker_mask].copy()

    if not dividend_rows.empty:
        dividend_rows = dividend_rows.sort_values(
            ["figi", "payment_date"]
        ).drop_duplicates(
            subset=["figi", "payment_date"],
            keep="last",
        )

    if not marker_rows.empty:
        marker_rows = marker_rows.sort_values(
            ["figi", CACHE_START_COLUMN, CACHE_END_COLUMN]
        ).drop_duplicates(
            subset=["figi", CACHE_START_COLUMN, CACHE_END_COLUMN],
            keep="last",
        )

    cache_to_save = pd.concat(
        [dividend_rows, marker_rows], ignore_index=True, sort=False
    )
    sort_columns = ["figi"]
    if "payment_date" in cache_to_save.columns:
        sort_columns.append("payment_date")
    sort_columns.extend([CACHE_START_COLUMN, CACHE_END_COLUMN])
    sort_columns = [
        column for column in sort_columns if column in cache_to_save.columns
    ]
    cache_to_save = cache_to_save.sort_values(sort_columns, na_position="last")

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_to_save.to_csv(cache_path, index=False)


def _is_marker_row(cache: pd.DataFrame) -> pd.Series:
    marker_mask = cache[CACHE_MARKER_COLUMN].fillna(False).astype(bool)
    if "payment_date" not in cache.columns:
        return marker_mask
    return marker_mask & cache["payment_date"].isna()


def _get_missing_ranges(
    cached_dividends: pd.DataFrame,
    figis: list[str],
    start_date: pd.Timestamp,
    end_date: pd.Timestamp,
) -> dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]]:
    unique_figis = list(dict.fromkeys(figis))
    ranges = {figi: [(start_date, end_date)] for figi in unique_figis}

    if cached_dividends.empty or start_date > end_date:
        return ranges

    for figi in unique_figis:
        figi_cache = cached_dividends.loc[cached_dividends["figi"] == figi].copy()
        if figi_cache.empty:
            continue

        covered_ranges = figi_cache.loc[
            figi_cache[CACHE_START_COLUMN].notna()
            & figi_cache[CACHE_END_COLUMN].notna(),
            [CACHE_START_COLUMN, CACHE_END_COLUMN],
        ].drop_duplicates()
        if covered_ranges.empty:
            continue

        covered_ranges = covered_ranges.sort_values(CACHE_START_COLUMN)
        figi_ranges: list[tuple[pd.Timestamp, pd.Timestamp]] = []
        current_start = start_date

        for _, row in covered_ranges.iterrows():
            covered_start = pd.Timestamp(row[CACHE_START_COLUMN])
            covered_end = pd.Timestamp(row[CACHE_END_COLUMN])
            if covered_end < start_date or covered_start > end_date:
                continue
            covered_start = max(covered_start, start_date)
            covered_end = min(covered_end, end_date)
            if covered_end < current_start:
                continue

            if covered_start > current_start:
                figi_ranges.append(
                    (current_start, covered_start - pd.Timedelta(days=1))
                )
            current_start = max(current_start, covered_end + pd.Timedelta(days=1))

        if current_start <= end_date:
            figi_ranges.append((current_start, end_date))

        ranges[figi] = figi_ranges

    return ranges


def read_dividends_from_cache(
    figis: list[str],
    start_date: pd.Timestamp,
    end_date: pd.Timestamp,
    cache_path: Path | None = None,
) -> tuple[pd.DataFrame, dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]]]:
    start_date = _normalize_timestamp(start_date)
    end_date = _normalize_timestamp(end_date)
    unique_figis = list(dict.fromkeys(figis))

    if not unique_figis or start_date > end_date:
        return pd.DataFrame(), {figi: [(start_date, end_date)] for figi in unique_figis}

    if cache_path is None:
        cache_path = CACHE_PATH

    main_cache = _read_cache_file(cache_path)
    negative_cache = _read_cache_file(NEGATIVE_CACHE_PATH)

    if main_cache.empty and negative_cache.empty:
        return pd.DataFrame(), {figi: [(start_date, end_date)] for figi in unique_figis}

    cache = pd.concat([main_cache, negative_cache], ignore_index=True, sort=False)

    figi_mask = cache["figi"].isin(unique_figis)
    filtered_cache = cache.loc[figi_mask].copy()

    if filtered_cache.empty:
        return pd.DataFrame(), {figi: [(start_date, end_date)] for figi in unique_figis}

    marker_mask = _is_marker_row(filtered_cache)
    cached_dividends = filtered_cache.loc[~marker_mask].copy()

    cached_dividends = _filter_payment_days(cached_dividends, start_date, end_date)

    missing_ranges = _get_missing_ranges(
        filtered_cache,
        unique_figis,
        start_date,
        end_date,
    )

    return cached_dividends, missing_ranges


def _build_cache_rows(
    figi: str,
    dividends: pd.DataFrame,
    start_date: pd.Timestamp,
    end_date: pd.Timestamp,
) -> pd.DataFrame:
    marker_row = pd.DataFrame(
        [
            {
                "figi": figi,
                CACHE_START_COLUMN: start_date,
                CACHE_END_COLUMN: end_date,
                CACHE_MARKER_COLUMN: True,
                # include payment_date column to keep schema consistent when
                # saving marker-only rows to CSV and when reading later
                "payment_date": pd.NaT,
            }
        ]
    )

    if dividends.empty:
        return marker_row

    cache_rows = dividends.copy()
    cache_rows[CACHE_START_COLUMN] = start_date
    cache_rows[CACHE_END_COLUMN] = end_date
    cache_rows[CACHE_MARKER_COLUMN] = False

    return pd.concat([cache_rows, marker_row], ignore_index=True, sort=False)


@alru_cache(ttl=100)
async def _get_dividend(
    figi: str,
    start_date: pd.Timestamp,
    end_date: pd.Timestamp,
    client: AsyncClient,
):
    start_date = _normalize_timestamp(start_date)
    end_date = _normalize_timestamp(end_date)
    request_start = start_date.tz_localize(MARKET_TIME_ZONE).tz_convert("UTC")
    request_end = (
        (end_date + pd.Timedelta(days=1))
        .tz_localize(MARKET_TIME_ZONE)
        .tz_convert("UTC")
    )
    response = []
    retry_attempts = 10

    for attempt in range(retry_attempts):
        try:
            divs: GetDividendsResponse = await client.instruments.get_dividends(
                figi=figi,
                from_=request_start,
                to=request_end,
            )
            response = [dividend for dividend in divs.dividends]
            break
        except AioRequestError as error:
            logger.info(f"{error = }")

            if (
                error.code != StatusCode.RESOURCE_EXHAUSTED
                or attempt >= retry_attempts - 1
            ):
                raise

            has_ratelimit_limit = bool(getattr(error.metadata, "ratelimit_limit", None))
            if has_ratelimit_limit:
                logger.info(
                    "Rate limit detected by provider. Waiting 10 sec before retry."
                )
                await asyncio.sleep(30)
                continue

            ratelimit_reset = getattr(error.metadata, "ratelimit_reset", None)
            wait_seconds = ratelimit_reset if ratelimit_reset is not None else 10
            logger.info(f"Лимит исчерпан. Ждем {wait_seconds} сек.")
            await asyncio.sleep(wait_seconds)

    raw_dividends = dataclasses_to_dict(response)

    dividends = pd.DataFrame(raw_dividends).assign(figi=figi)

    if dividends.empty:
        logger.debug(f"No dividends for {figi} ({start_date}-{end_date})")
        return dividends

    if "dividend_type" in dividends.columns:
        dividends = dividends.loc[dividends["dividend_type"] != "Cancelled"].copy()

    return _filter_payment_days(dividends, start_date, end_date)


async def _download_dividends(
    missing_ranges: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]],
    token: str,
    max_per_second: float | None,
    cache_path: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    job_specs: list[tuple[str, pd.Timestamp, pd.Timestamp]] = []

    for figi, figi_ranges in missing_ranges.items():
        for range_start, range_end in figi_ranges:
            job_specs.append((figi, range_start, range_end))

    if not job_specs:
        return pd.DataFrame(), pd.DataFrame()

    if max_per_second is None:
        max_per_second = await get_max_requests_per_second(token)

    max_at_once = max(1, int(max_per_second))

    async with AsyncClient(token) as client:
        jobs = [
            functools.partial(
                _get_dividend, figi, current_from, current_to, client=client
            )
            for figi, current_from, current_to in job_specs
        ]
        try:
            raw_dividends = await aiometer.run_all(
                jobs,
                max_at_once=max_at_once,
                max_per_second=max_per_second,
            )
        except Exception as exc:  # pragma: no cover - fallback path
            # If the concurrent runner fails (network/library issue), fall
            # back to sequential execution so we still generate marker rows
            # for every requested range and persist coverage to cache.
            logger.warning(
                "aiometer.run_all failed, falling back to sequential fetch: {}", exc
            )
            raw_dividends = []
            for job in jobs:
                try:
                    result = await job()
                except Exception as err:
                    logger.exception(
                        "Failed to fetch dividends for a job; treating as no dividends: {}",
                        err,
                    )
                    # represent failure as empty DataFrame so we still write a marker row
                    result = pd.DataFrame()
                raw_dividends.append(result)

    downloaded_dividends = []
    cache_rows = []
    negative_cache_rows = []

    for (figi, current_from, current_to), dividends in zip(job_specs, raw_dividends):
        rows = _build_cache_rows(figi, dividends, current_from, current_to)
        # If there are actual dividend rows (cache_marker == False), keep
        # them in the main cache. If it's only a marker row (no dividends),
        # write it to the negative cache file so we don't re-request the
        # same empty range repeatedly.
        marker_mask = rows[CACHE_MARKER_COLUMN].fillna(False).astype(bool)
        has_dividend_rows = (~marker_mask).any()
        if has_dividend_rows:
            cache_rows.append(rows)
            downloaded_dividends.append(dividends)
        else:
            negative_cache_rows.append(rows)

    if downloaded_dividends:
        all_dividends = pd.concat(downloaded_dividends, ignore_index=True)
    else:
        all_dividends = pd.DataFrame()
    if cache_rows:
        all_cache_rows = pd.concat(cache_rows, ignore_index=True)
    else:
        all_cache_rows = pd.DataFrame()

    if negative_cache_rows:
        all_negative_rows = pd.concat(negative_cache_rows, ignore_index=True)
    else:
        all_negative_rows = pd.DataFrame()

    if not all_cache_rows.empty and cache_path is not None:
        _write_cache(all_cache_rows, cache_path)

    # write marker-only (no-div) rows into a separate negative cache file
    if not all_negative_rows.empty:
        _write_cache(all_negative_rows, NEGATIVE_CACHE_PATH)

    return all_dividends, all_cache_rows


async def get_dividends(
    figis: list[str],
    start_date: pd.Timestamp,
    end_date: pd.Timestamp,
    token: str,
    max_per_second: float | None = None,
) -> pd.DataFrame:
    """Load dividends for inclusive Moscow dates, consistently across cache hits."""
    start_date = _normalize_timestamp(start_date)
    end_date = _normalize_timestamp(end_date)
    unique_figis = list(dict.fromkeys(figis))

    if not unique_figis:
        return pd.DataFrame()

    cache_path = CACHE_PATH
    cached_dividends, missing_ranges = read_dividends_from_cache(
        unique_figis,
        start_date,
        end_date,
        cache_path,
    )

    if all(not ranges for ranges in missing_ranges.values()):
        await feast_store.save_dividends(cached_dividends)
        return cached_dividends

    downloaded_dividends, _ = await _download_dividends(
        missing_ranges,
        token,
        max_per_second,
        cache_path,
    )

    all_dividends = pd.concat(
        [cached_dividends, downloaded_dividends], ignore_index=True
    )
    all_dividends = _filter_payment_days(all_dividends, start_date, end_date)

    if not all_dividends.empty:
        all_dividends = (
            all_dividends.sort_values(["figi", "payment_date"])
            .drop_duplicates(
                subset=["figi", "payment_date"],
                keep="last",
            )
            .reset_index(drop=True)
        )

    await feast_store.save_dividends(all_dividends)
    return all_dividends
