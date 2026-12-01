import httpx
import pytest

from services.strategy_backend.app.backtest import BacktestRunRequest, fetch_prices


@pytest.mark.parametrize("source_interval", [None, "CANDLE_INTERVAL_HOUR"])
async def test_backtest_retains_hourly_interval_metadata(monkeypatch, source_interval):
    item = {"ticker": "TRNFP", "close": 100.0}
    if source_interval is not None:
        item["candle_interval"] = source_interval

    def respond(request):
        assert request.url.params["interval"] == "CANDLE_INTERVAL_HOUR"
        return httpx.Response(200, json={"items": [item]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(
        "services.strategy_backend.app.backtest.httpx.AsyncClient",
        lambda **kwargs: client,
    )
    request = BacktestRunRequest(
        test_name="hourly-ml",
        start_date="2024-03-01",
        end_date="2024-03-05",
        interval="CANDLE_INTERVAL_HOUR",
    )
    prices = await fetch_prices(["BBG00475KHX6"], request, authorization=None)
    assert prices.candle_interval.tolist() == ["CANDLE_INTERVAL_HOUR"]
    assert prices.close.tolist() == [100.0]
