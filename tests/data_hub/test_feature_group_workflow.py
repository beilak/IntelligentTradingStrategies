import pandas as pd
import pytest
from fastapi.testclient import TestClient

import services.data_backend.app.main as data_backend
from its.data_hub import DataHub
from its.features.daily_ohlc_changes import (
    build_daily_ohlc_changes,
    save_daily_ohlc_changes,
)


def test_feature_job_output_is_readable_through_notebook_sdk(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_HUB_FEAST_DATA_DIR", str(tmp_path))
    token_file = tmp_path / "token"
    token_file.write_text("test-workspace-token")
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("DATA_HUB_TOKEN", raising=False)
    monkeypatch.setattr(data_backend, "install_event_log", lambda *a, **kw: None)
    monkeypatch.setattr(data_backend, "install_observability", lambda *a, **kw: None)
    candles = pd.DataFrame(
        {
            "figi": ["A", "A"],
            "time": pd.to_datetime(["2025-01-03", "2025-01-06"])
            .tz_localize("Europe/Moscow")
            .tz_convert("UTC"),
            "open": [100.0, 105.0],
            "high": [120.0, 132.0],
            "low": [80.0, 76.0],
            "close": [100.0, 110.0],
            "is_complete": [True, True],
        }
    )
    save_daily_ohlc_changes(tmp_path, build_daily_ohlc_changes(candles))
    api = TestClient(data_backend.create_app())
    hub = DataHub(base_url="http://testserver/api/v1")

    def get(url, *, params, headers, **kwargs):
        return api.get(url, params=params, headers=headers)

    monkeypatch.setattr(hub._session, "get", get)
    result = hub.load(
        "daily_ohlc_changes",
        source="feast",
        start="2025-01-07",
        end="2025-01-07",
        figis=["A"],
        features=["open_pct_change_1d", "close_pct_change_1d", "previous_time"],
    )
    assert result["open_pct_change_1d"].tolist() == pytest.approx([5.0])
    assert result["close_pct_change_1d"].tolist() == pytest.approx([10.0])
    assert result.attrs["time_column"] == "event_timestamp"
    assert result["event_timestamp"].iloc[0] == pd.Timestamp(
        "2025-01-07", tz="Europe/Moscow"
    )
    assert str(result["previous_time"].dtype) == "datetime64[ns, UTC]"
    empty = hub.load(
        "daily_ohlc_changes",
        source="feast",
        start="2025-01-03",
        end="2025-01-03",
        figis=["A"],
    )
    assert empty.empty
    assert "close_pct_change_1d" in empty.columns
    assert (
        api.get(
            "/api/v1/features/daily_ohlc_changes",
            params={"start_date": "2025-01-07", "end_date": "2025-01-07", "figis": "A"},
        ).status_code
        == 401
    )


@pytest.mark.parametrize(
    "options",
    [{"source": "datahub"}, {"source": "feast", "interval": "CANDLE_INTERVAL_HOUR"}],
)
def test_feature_group_requires_stored_daily_source(options):
    with pytest.raises(ValueError):
        DataHub().load(
            "daily_ohlc_changes",
            start="2025-01-01",
            end="2025-01-31",
            figis="A",
            **options
        )
