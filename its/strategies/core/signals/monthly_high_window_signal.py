"""Causal inference from the previous calendar month's hourly range model."""

from __future__ import annotations

from numbers import Integral, Real
from typing import Any

import numpy as np
import pandas as pd
import sklearn.utils.validation as skv

from its.data_hub.hourly_modeling import RANGE_TARGETS, hourly_model_inputs
from its.features.hourly_ohlcv_lags import HOUR, build_hourly_ohlcv_lags
from its.modeling.monthly import market_timestamp
from its.strategies.core.types.signals_types import Siglans
from its.strategies.model_registry import MonthlyModelLoader


class MonthlyHighWindowSignal(Siglans):
    """Buy TRNFP when predicted net return meets the minimum percentage.

    ``X`` contains returns; OHLCV comes from the supplied hourly price context.
    Backtests supply the actual execution timestamp in ``X.attrs`` separately
    from model features. Direct callers can supply ``as_of`` (naive dates mean
    Moscow time). Otherwise the last X candle's close time is the origin; naive
    X/context candle timestamps follow the repository's UTC convention.

    A 30-day context bounds feature computation. Missing seven-day history stays
    in cash; missing/invalid monthly registry entries fail explicitly. Loaded
    versions are cached across rebalances and can be pinned with a manifest.
    """

    TICKER = "TRNFP"
    FIGI = "BBG00475KHX6"

    def __init__(
        self,
        asset_universe_prices: pd.DataFrame | None = None,
        model_name: str = "its-trnfp-hourly-price-windows-monthly",
        horizon_days: int = 1,
        fee_rate: float = 0.0005,
        tax_rate: float = 0.13,
        lookback_days: int = 30,
        model_versions: dict[str, str | int] | None = None,
        as_of: object | None = None,
        min_net_return_pct: float = 0.05,
    ) -> None:
        self.asset_universe_prices = asset_universe_prices
        self.model_name = model_name
        self.horizon_days = horizon_days
        self.fee_rate = fee_rate
        self.tax_rate = tax_rate
        self.lookback_days = lookback_days
        self.model_versions = model_versions
        self.as_of = as_of
        self.min_net_return_pct = min_net_return_pct

    def fit(self, X: Any, y: Any = None) -> MonthlyHighWindowSignal:
        # A failed refit must not look like a valid all-cash selection to the
        # backtest's empty-universe handler (or retain the prior decision).
        if hasattr(self, "to_keep_"):
            del self.to_keep_
        self._validate_parameters()
        skv.validate_data(self, X, ensure_all_finite="allow-nan")
        if not isinstance(X, pd.DataFrame) or not isinstance(X.index, pd.DatetimeIndex):
            raise TypeError("X must be a returns DataFrame with a DatetimeIndex")
        if X.index.hasnans or not X.index.is_monotonic_increasing:
            raise ValueError("X timestamps must be present and increasing")
        mask = np.zeros(X.shape[1], dtype=bool)
        self.diagnostics_ = pd.DataFrame(
            np.nan,
            index=X.columns,
            columns=[
                "current_price",
                "predicted_high",
                "gross_profit",
                "fees",
                "tax",
                "net_profit",
                "net_return_pct",
            ],
        )
        self.feature_available_at_ = None
        self.model_version_ = None
        self.features_ = pd.DataFrame()
        self.observations_used_ = 0
        last_candle = pd.to_datetime(X.index[-1], utc=True)
        origin = self.as_of
        if origin is None:
            origin = X.attrs.get("rebalance_timestamp", last_candle + HOUR)
        self.prediction_as_of_ = market_timestamp(origin)
        if self.TICKER not in X.columns:
            self.to_keep_ = mask
            return self
        candles = self._available_candles(last_candle)
        self.observations_used_ = len(candles)
        features = build_hourly_ohlcv_lags(candles)
        if features.empty:
            self.to_keep_ = mask
            return self
        latest = features.iloc[[-1]]
        self.feature_available_at_ = latest.event_timestamp.iloc[0]
        self.features_ = hourly_model_inputs(latest)
        if (
            not hasattr(self, "model_loader_")
            or self.model_loader_.name != self.model_name
            or self.model_versions_ != self.model_versions
        ):
            self.model_loader_ = MonthlyModelLoader(
                self.model_name, versions=self.model_versions
            )
            self.model_versions_ = (
                None if self.model_versions is None else dict(self.model_versions)
            )
        forecast = np.asarray(
            self.model_loader_.predict(self.features_, as_of=self.prediction_as_of_),
            dtype=float,
        )
        if forecast.shape != (1, len(RANGE_TARGETS)) or not np.isfinite(forecast).all():
            raise ValueError("Monthly range model must predict six finite values")
        windows = forecast.reshape(3, 2)
        if (windows[:, 0] > windows[:, 1]).any() or (windows <= -100).any():
            raise ValueError("Monthly range model must predict ordered positive prices")
        self.model_version_ = self.model_loader_.resolve_version(self.prediction_as_of_)
        current = float(candles.close.iloc[-1])
        predicted_high = current * (1 + windows[self.horizon_days - 1, 1] / 100)
        gross = predicted_high - current
        fees = self.fee_rate * (current + predicted_high)
        tax = self.tax_rate * max(gross, 0.0)
        net = gross - fees - tax
        net_return_pct = 100 * (net / current)
        self.diagnostics_.loc[self.TICKER] = [
            current,
            predicted_high,
            gross,
            fees,
            tax,
            net,
            net_return_pct,
        ]
        # Allow rounding at the inclusive threshold, in percentage points.
        tolerance_pct = 800 * np.finfo(float).eps * max(1.0, predicted_high / current)
        mask[X.columns.get_loc(self.TICKER)] = (
            net_return_pct >= self.min_net_return_pct - tolerance_pct
        )
        self.to_keep_ = mask
        return self

    def _available_candles(self, last_candle: pd.Timestamp) -> pd.DataFrame:
        prices = self.asset_universe_prices
        required = {
            "ticker",
            "time",
            "candle_interval",
            "is_complete",
            "open",
            "high",
            "low",
            "close",
            "volume",
        }
        if not isinstance(prices, pd.DataFrame) or not required.issubset(
            prices.columns
        ):
            raise ValueError(
                "asset_universe_prices requires hourly ticker, time, candle_interval, "
                "is_complete and OHLCV columns"
            )
        rows = prices.loc[prices.ticker.eq(self.TICKER)].copy()
        rows["time"] = pd.to_datetime(rows.time, utc=True, errors="raise")
        if rows.time.isna().any():
            raise ValueError("Hourly candle timestamps must be present")
        cutoff = self.prediction_as_of_.tz_convert("UTC")
        rows = rows.loc[
            rows.is_complete.eq(True)
            & rows.time.le(last_candle)
            & (rows.time + HOUR).le(cutoff)
            & rows.time.ge(cutoff - pd.Timedelta(self.lookback_days, unit="D"))
        ].copy()
        if "class_code" in rows and not rows.class_code.eq("TQBR").all():
            raise ValueError("Expected TRNFP from class TQBR")
        if "figi" in rows and not rows.figi.eq(self.FIGI).all():
            raise ValueError("Unexpected TRNFP FIGI")
        rows["figi"] = self.FIGI
        return rows.sort_values("time", ignore_index=True)

    def _validate_parameters(self) -> None:
        if (
            isinstance(self.horizon_days, bool)
            or not isinstance(self.horizon_days, Integral)
            or self.horizon_days not in (1, 2, 3)
        ):
            raise ValueError("horizon_days must be 1, 2 or 3")
        if (
            isinstance(self.lookback_days, bool)
            or not isinstance(self.lookback_days, Integral)
            or self.lookback_days < 8
        ):
            raise ValueError("lookback_days must be an integer of at least 8")
        for name in ("fee_rate", "tax_rate"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, Real)
                or not np.isfinite(value)
                or not 0 <= value < 1
            ):
                raise ValueError(f"{name} must be finite and in [0, 1)")
        if not isinstance(self.model_name, str) or not self.model_name.strip():
            raise ValueError("model_name must be a non-empty registry name")
        threshold = self.min_net_return_pct
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, Real)
            or not np.isfinite(threshold)
            or threshold < 0
        ):
            raise ValueError("min_net_return_pct must be finite and non-negative")
