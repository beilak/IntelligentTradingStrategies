from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import BackgroundTasks, HTTPException, Request

from its.strategies.testing.backtest.core import load_registered_trading_strategy
from services.strategy_backend.app import trading_strategy_backtest as routes
from services.strategy_backend.app.backtest import BacktestRunRequest
from services.strategy_backend.app.main import inspect_trading_strategy_composition

TRNFP_STRATEGY = "ModelTRNFPMonthlyHigh1DayWithEQStopLoss1TakeProfit3Builder"


def test_trnfp_composition_shows_inherited_core_and_exit_policy() -> None:
    core = "ModelTRNFPMonthlyHigh1DayWithEQBuilder"
    exit_policy = "FixedStopTakeProfitPolicy"
    component_groups = [
        {"id": "strategy_model", "items": [{"name": core, "status": "registered"}]},
        {
            "id": "trading_policy",
            "items": [{"name": exit_policy, "status": "registered"}],
        },
    ]
    composition = inspect_trading_strategy_composition(
        load_registered_trading_strategy(TRNFP_STRATEGY), component_groups
    )
    assert {step["step"]: step["component"] for step in composition["steps"]} == {
        "core_strategy": core,
        "exit_policy": exit_policy,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [False, True])
async def test_trnfp_routes_forward_hourly_settings_and_ticker(
    monkeypatch: pytest.MonkeyPatch, queued: bool
) -> None:
    request = BacktestRunRequest(
        test_name="trnfp-hourly",
        start_date="2024-02-01",
        end_date="2024-03-31",
    )
    http_request = Request({"type": "http", "headers": []})

    if queued:
        dispatch = Mock(return_value={"status": "queued"})
        monkeypatch.setattr(routes, "queue_backtest_run", dispatch)
        await routes.start_trading_strategy_backtest_run(
            TRNFP_STRATEGY, request, BackgroundTasks(), http_request
        )
    else:
        dispatch = AsyncMock(return_value={})
        monkeypatch.setattr(routes, "run_backtest_flow", dispatch)
        await routes.run_trading_strategy_backtest_test(
            TRNFP_STRATEGY, request, http_request
        )

    dispatched = dispatch.call_args.kwargs
    assert dispatched["tickers"] == ("TRNFP",)
    assert dispatched["request"].interval == "CANDLE_INTERVAL_HOUR"
    assert dispatched["request"].class_code == "TQBR"
    assert dispatched["request"].rebalance_freq == 1
    assert dispatched["request"].fees == 0.0005


@pytest.mark.asyncio
async def test_trnfp_route_rejects_daily_interval_before_fetching_prices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch = AsyncMock()
    monkeypatch.setattr(routes, "run_backtest_flow", dispatch)
    request = BacktestRunRequest(
        test_name="trnfp-daily",
        start_date="2024-02-01",
        end_date="2024-03-31",
        interval="CANDLE_INTERVAL_DAY",
    )
    http_request = Request({"type": "http", "headers": []})

    with pytest.raises(HTTPException, match="requires candle interval") as error:
        await routes.run_trading_strategy_backtest_test(
            TRNFP_STRATEGY, request, http_request
        )

    assert error.value.status_code == 422
    dispatch.assert_not_called()
