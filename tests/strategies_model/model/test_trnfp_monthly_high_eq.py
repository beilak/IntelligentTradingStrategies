from unittest.mock import Mock

import httpx
import numpy as np
import pandas as pd
import pytest
from sklearn.base import clone

from its.strategies.core.optimization import EqualWeighted
from its.strategies.core.selectors import TickerSelector
from its.strategies.core.signals import MonthlyHighWindowSignal
from its.strategies.models import (
    ModelTRNFPMonthlyHigh1DayWithEQBuilder,
    ModelTRNFPMonthlyHigh2DayWithEQBuilder,
    ModelTRNFPMonthlyHigh3DayWithEQBuilder,
)
from its.strategies.testing.backtest.core import generate_backtest_report
from its.strategies.testing.backtest.vectorbt_backtest import (
    backtest_strategies_vectorbt,
)
from its.strategies.testing.cpcv.core import load_registered_model
from services.strategy_backend.app.backtest import (
    BacktestRunRequest,
    prepare_model_backtest,
    run_backtest_flow,
)

BUILDERS = [
    ModelTRNFPMonthlyHigh1DayWithEQBuilder,
    ModelTRNFPMonthlyHigh2DayWithEQBuilder,
    ModelTRNFPMonthlyHigh3DayWithEQBuilder,
]


def fixture():
    dates = pd.date_range("2024-02-20", "2024-03-01 02:00", freq="h", tz="UTC")
    prices = pd.DataFrame({"OTHER": 200.0, "TRNFP": 100.0}, index=dates)
    context = (
        prices.rename_axis("time")
        .reset_index()
        .melt(id_vars="time", var_name="ticker", value_name="close")
    )
    context["open"] = context.close
    context["high"] = context.close + 1
    context["low"] = context.close - 1
    context["volume"] = 1_000.0
    context["is_complete"] = True
    context["candle_interval"] = "CANDLE_INTERVAL_HOUR"
    return prices, context


@pytest.mark.parametrize("builder,horizon", list(zip(BUILDERS, [1, 2, 3], strict=True)))
def test_registered_strategy_composition(builder, horizon):
    _, context = fixture()
    versions = {"2024-03": "50"}
    strategy = builder(
        context, _runtime_context={"monthly_model_versions": versions}
    ).build()
    registered = load_registered_model(builder.__name__)
    assert registered.__module__ == builder.__module__
    assert registered(context).build().name == strategy.name
    assert strategy.name == f"TRNFP_monthly_high_{horizon}d_with_EQ"
    selector = strategy.pipeline.named_steps["trnfp_pre_selection"]
    signal = strategy.pipeline.named_steps["monthly_high_signal"]
    assert isinstance(selector, TickerSelector)
    assert selector.tickers == ["TRNFP"] and selector.allow_empty_selection
    assert isinstance(signal, MonthlyHighWindowSignal)
    assert signal.horizon_days == horizon
    assert signal.model_versions == versions
    assert isinstance(strategy.pipeline.named_steps["allocation"], EqualWeighted)
    clone(strategy.pipeline)


@pytest.mark.parametrize("builder", BUILDERS)
@pytest.mark.parametrize("naive_index", [False, True])
def test_backtest_buys_then_cash_with_correct_months(monkeypatch, builder, naive_index):
    prices, context = fixture()
    if naive_index:
        prices.index = prices.index.tz_localize(None)
    calls = []
    model = Mock()
    model.name = "its-trnfp-hourly-price-windows-monthly"

    def predict(features, *, as_of):
        calls.append((features.copy(), as_of))
        # Moscow March starts at 21:00 UTC; alternate buy/no-buy at each bar.
        high = 2 if len(calls) % 2 else 0.01
        return [[-1, high, -1, high, -1, high]]

    model.predict.side_effect = predict
    model.resolve_version.side_effect = lambda as_of: "49" if as_of.month == 2 else "50"
    factory = Mock(return_value=model)
    monkeypatch.setattr(
        "its.strategies.core.signals.monthly_high_window_signal.MonthlyModelLoader",
        factory,
    )
    strategy = builder(context).build()
    result = backtest_strategies_vectorbt(
        strategies={strategy.name: strategy},
        prices=prices,
        rebalance_freq=1,
        trading_start_date=prices.index[-8],
        fees=0.0005,
        freq="h",
    )[strategy.name]
    weights = result.weights.dropna(how="all")
    assert weights["TRNFP"].tolist() == [1, 0] * 4
    assert weights["OTHER"].eq(0).all()
    assert np.isfinite(weights.to_numpy()).all()
    assert weights.sum(axis=1).between(0, 1).all()
    factory.assert_called_once()
    assert len(calls) == 8
    # Each rebalance uses that date's Moscow month, including the boundary.
    for (features, as_of), date in zip(calls, weights.index, strict=True):
        assert as_of == pd.to_datetime(date, utc=True).tz_convert("Europe/Moscow")
        assert features.hour.iloc[0] == (as_of - pd.Timedelta(1, unit="h")).hour
    assert {as_of.month for _, as_of in calls} == {2, 3}
    signal = strategy.pipeline.named_steps["monthly_high_signal"]
    assert signal.model_version_ == "50"
    assert signal.feature_available_at_ == pd.to_datetime(prices.index[-1], utc=True)
    assert signal.diagnostics_.loc["TRNFP", "current_price"] == 100


def test_backtest_missing_ticker_is_cash_without_registry(monkeypatch):
    prices, context = fixture()
    model = Mock(side_effect=AssertionError("No model should load"))
    monkeypatch.setattr(
        "its.strategies.core.signals.monthly_high_window_signal.MonthlyModelLoader",
        model,
    )
    strategy = BUILDERS[0](context).build()
    result = backtest_strategies_vectorbt(
        strategies=strategy,
        prices=prices[["OTHER"]],
        rebalance_freq=1,
        trading_start_date=prices.index[-4],
        freq="h",
    )[strategy.name]
    assert result.weights.dropna(how="all").eq(0).all().all()
    model.assert_not_called()


@pytest.mark.parametrize(
    "failure", [ValueError("invalid monthly model"), LookupError("No model")]
)
def test_backtest_model_failure_is_not_mistaken_for_cash(monkeypatch, failure):
    prices, context = fixture()
    model = Mock(name="model")
    model.name = "its-trnfp-hourly-price-windows-monthly"
    model.predict.side_effect = failure
    monkeypatch.setattr(
        "its.strategies.core.signals.monthly_high_window_signal.MonthlyModelLoader",
        Mock(return_value=model),
    )
    strategy = BUILDERS[0](context).build()
    with pytest.raises(type(failure), match=str(failure)):
        backtest_strategies_vectorbt(
            strategies=strategy,
            prices=prices,
            rebalance_freq=1,
            trading_start_date=prices.index[-2],
            freq="h",
        )


def test_backtest_daily_candles_fail_explicitly():
    prices, context = fixture()
    context["candle_interval"] = "CANDLE_INTERVAL_DAY"
    strategy = BUILDERS[0](context).build()
    with pytest.raises(ValueError, match="Expected hourly"):
        backtest_strategies_vectorbt(
            strategies=strategy,
            prices=prices,
            rebalance_freq=1,
            trading_start_date=prices.index[-2],
            freq="h",
        )


async def test_trnfp_hourly_request_runs_report_on_actual_candles(
    monkeypatch, tmp_path
):
    _, context = fixture()
    candles = context.loc[context.ticker.eq("TRNFP")].copy()
    candles = candles.loc[~candles.time.eq(pd.Timestamp("2024-03-01T01:00:00Z"))]
    for column in ("open", "high", "low", "close"):
        candles[column] += np.arange(len(candles)) * 0.01
    candles["time"] = candles.time.map(pd.Timestamp.isoformat)

    figi = MonthlyHighWindowSignal.FIGI

    def respond(request):
        if request.url.path.endswith("/stocks"):
            assert request.url.params.get_list("tickers") == ["TRNFP"]
            assert request.url.params["class_code"] == "TQBR"
            return httpx.Response(
                200, json={"items": [{"ticker": "TRNFP", "figi": figi}]}
            )
        assert request.url.params.get_list("figis") == [figi]
        if request.url.path.endswith("/prices"):
            assert request.url.params["interval"] == "CANDLE_INTERVAL_HOUR"
            return httpx.Response(
                200, json={"items": candles.to_dict(orient="records")}
            )
        assert request.url.path.endswith("/dividends")
        return httpx.Response(200, json={"items": []})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "services.strategy_backend.app.backtest.httpx.AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(respond)),
    )
    model = Mock(name="monthly forecast")
    model.name = "its-trnfp-hourly-price-windows-monthly"
    model.predict.return_value = [[-1, 2, -1, 2, -1, 2]]
    model.resolve_version.return_value = "50"
    monkeypatch.setattr(
        "its.strategies.core.signals.monthly_high_window_signal.MonthlyModelLoader",
        Mock(return_value=model),
    )

    model_name = ModelTRNFPMonthlyHigh1DayWithEQBuilder.__name__
    # The UI's numeric frequency passes validation and remains an integer at fit time.
    request, tickers = prepare_model_backtest(
        model_name,
        BacktestRunRequest(
            test_name="trnfp-hourly",
            start_date="2024-02-20",
            end_date="2024-03-01",
            trading_start_date="2024-03-01",
            rebalance_freq=1,
            rolling_window=2,
        ),
    )
    result = await run_backtest_flow(
        subject_name=model_name,
        request=request,
        output_path=tmp_path / "trnfp-hourly.json",
        report_factory=generate_backtest_report,
        authorization=None,
        tickers=tickers,
    )
    settings = result["metadata"]["settings"]
    assert settings["interval"] == "CANDLE_INTERVAL_HOUR"
    assert settings["rebalance_freq"] == 1
    assert settings["freq"] == "1h"
    assert settings["fees"] == 0.0005
    assert [record["time"] for record in result["rebalance_weights"]] == [
        "2024-03-01T00:00:00",
        "2024-03-01T02:00:00",
    ]
    assert model.predict.call_count == 2
    assert len(result["rolling_sharpe"]["points"]) == 1
