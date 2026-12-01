"""Hourly TRNFP entries with independent position exit rules."""

from typing import override

from its.strategies.core.types.strategy_types import Strategy as CoreStrategy
from its.strategies.models.trnfp_monthly_high_eq import (
    ModelTRNFPMonthlyHigh1DayWithEQBuilder,
)
from its.strategies_model.core.trading_strategy import (
    DonchianTrailingStopPolicy,
    FixedStopTakeProfitPolicy,
    PositionExitPolicy,
    PositionLifecycleConfig,
    TradingStrategyBuilder,
)


class _TRNFPMonthlyHigh1DayTradingBuilder(TradingStrategyBuilder):
    CORE_BUILDER = ModelTRNFPMonthlyHigh1DayWithEQBuilder
    BACKTEST_TICKERS = CORE_BUILDER.BACKTEST_TICKERS
    BACKTEST_DEFAULTS = CORE_BUILDER.BACKTEST_DEFAULTS
    REQUIRED_CANDLE_INTERVAL = CORE_BUILDER.REQUIRED_CANDLE_INTERVAL
    REQUIRED_CLASS_CODE = CORE_BUILDER.REQUIRED_CLASS_CODE
    ALLOCATION_PCT = 1.0

    @override
    def build_core_strategy(self) -> CoreStrategy:
        return self.CORE_BUILDER(
            self._asset_universe_prices,
            self._assets_info,
            self._runtime_context,
            self._dividends_info,
        ).build()

    @override
    def build_position_lifecycle(self) -> PositionLifecycleConfig:
        return PositionLifecycleConfig(
            mode="hold_until_exit",
            allocation_pct=self.ALLOCATION_PCT,
        )

    @override
    def build_supports_live_execution(self) -> bool:
        return False

    @override
    def build_metadata(self) -> dict[str, object]:
        return {
            "core_builder": self.CORE_BUILDER.__name__,
            "allocation_pct": self.ALLOCATION_PCT,
            "entry_trigger": "rebalance_close",
        }


class ModelTRNFPMonthlyHigh1DayWithEQStopLoss1TakeProfit3Builder(
    _TRNFPMonthlyHigh1DayTradingBuilder
):
    """TRNFP 1-day model entries with a 1% stop loss and 3% take profit."""

    STOP_LOSS_PCT = 0.001
    TAKE_PROFIT_PCT = 0.01

    @property
    @override
    def name(self) -> str:
        return "TRNFP_MonthlyHigh1Day_EQ_SL1_TP3"

    @property
    @override
    def description(self) -> str:
        return (
            f"Enters TRNFP on the 1-day ML signal and holds until a "
            f"{self.STOP_LOSS_PCT:.0%} stop loss or {self.TAKE_PROFIT_PCT:.0%} "
            "take profit measured from entry."
        )

    @override
    def build_exit_policy(self) -> PositionExitPolicy:
        return FixedStopTakeProfitPolicy(
            stop_loss_pct=self.STOP_LOSS_PCT,
            take_profit_pct=self.TAKE_PROFIT_PCT,
        )

    @override
    def build_metadata(self) -> dict[str, object]:
        return {
            **super().build_metadata(),
            "stop_loss_pct": self.STOP_LOSS_PCT,
            "take_profit_pct": self.TAKE_PROFIT_PCT,
        }


class ModelTRNFPMonthlyHigh1DayWithEQTrailingStop10Builder(
    _TRNFPMonthlyHigh1DayTradingBuilder
):
    """TRNFP 1-day model entries with a 10-candle Donchian trailing stop."""

    TRAIL_LOOKBACK_BARS = 10

    @property
    @override
    def name(self) -> str:
        return "TRNFP_MonthlyHigh1Day_EQ_T10"

    @property
    @override
    def description(self) -> str:
        return (
            "Enters TRNFP on the 1-day ML signal and holds until a trailing "
            f"stop based on the lowest low of {self.TRAIL_LOOKBACK_BARS} completed candles."
        )

    @override
    def build_exit_policy(self) -> PositionExitPolicy:
        return DonchianTrailingStopPolicy(trail_lookback_bars=self.TRAIL_LOOKBACK_BARS)

    @override
    def build_metadata(self) -> dict[str, object]:
        return {
            **super().build_metadata(),
            "trail_lookback_bars": self.TRAIL_LOOKBACK_BARS,
            "stop_refresh": "rebalance",
        }
