"""TRNFP monthly ML forecasts with cost-aware entries and equal weights."""

from typing import ClassVar, override

from its.strategies.core.optimization import EqualWeighted
from its.strategies.core.selectors import TickerSelector
from its.strategies.core.signals import MonthlyHighWindowSignal
from its.strategies.core.types.strategy_types import Pipeline, Strategy, StrategyBuilder


class _TRNFPMonthlyHighBuilder(StrategyBuilder):
    MIN_NET_RETURN_PCT = 0.09
    BACKTEST_TICKERS = (MonthlyHighWindowSignal.TICKER,)
    REQUIRED_CANDLE_INTERVAL = "CANDLE_INTERVAL_HOUR"
    REQUIRED_CLASS_CODE = "TQBR"
    BACKTEST_DEFAULTS: ClassVar[dict[str, str | int | float]] = {
        "interval": REQUIRED_CANDLE_INTERVAL,
        "class_code": REQUIRED_CLASS_CODE,
        "rebalance_freq": 1,
        "fees": 0.0005,
    }


def _build(builder: _TRNFPMonthlyHighBuilder, horizon_days: int) -> Strategy:
    return Strategy(
        name=f"TRNFP_monthly_high_{horizon_days}d_with_EQ",
        description=(
            f"TRNFP TQBR hourly: previous-month MLflow model's {horizon_days}-day "
            f"high must imply at least {builder.MIN_NET_RETURN_PCT:g}% net return "
            "after fees and tax; EqualWeighted, otherwise cash"
        ),
        pipeline=Pipeline(
            steps=[
                (
                    "trnfp_pre_selection",
                    TickerSelector(
                        list(builder.BACKTEST_TICKERS), allow_empty_selection=True
                    ),
                ),
                (
                    "monthly_high_signal",
                    MonthlyHighWindowSignal(
                        asset_universe_prices=builder._asset_universe_prices,
                        horizon_days=horizon_days,
                        min_net_return_pct=builder.MIN_NET_RETURN_PCT,
                        model_versions=builder._runtime_context.get(
                            "monthly_model_versions"
                        ),
                    ),
                ),
                ("allocation", EqualWeighted()),
            ]
        ),
    )


class ModelTRNFPMonthlyHigh1DayWithEQBuilder(_TRNFPMonthlyHighBuilder):
    """Buy a cost-covering predicted high over the next 24 elapsed hours."""

    @override
    def build(self) -> Strategy:
        return _build(self, horizon_days=1)


class ModelTRNFPMonthlyHigh2DayWithEQBuilder(_TRNFPMonthlyHighBuilder):
    """Buy a cost-covering predicted high over the next 48 elapsed hours."""

    @override
    def build(self) -> Strategy:
        return _build(self, horizon_days=2)


class ModelTRNFPMonthlyHigh3DayWithEQBuilder(_TRNFPMonthlyHighBuilder):
    """Buy a cost-covering predicted high over the next 72 elapsed hours."""

    @override
    def build(self) -> Strategy:
        return _build(self, horizon_days=3)
