from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import its.data_hub.api as data_hub_api
import services.data_backend.app.main as data_backend
from its.authz.permissions import Permissions
from its.data_hub.offline import OfflineDataUnavailableError
from its.tech_system.auth.security import create_jwt_token

QUERY = {
    "start_date": "2025-01-01",
    "end_date": "2025-01-03",
    "figis": ["A"],
    "features": ["close"],
}
PRICE_COLUMNS = ["figi", "event_timestamp", "time", "candle_interval", "close"]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Exercise the real routes and authentication without external persistence
    # or application startup jobs.
    monkeypatch.setattr(data_backend, "install_event_log", lambda *a, **k: None)
    monkeypatch.setattr(data_backend, "install_observability", lambda *a, **k: None)
    return TestClient(data_backend.create_app())


@pytest.fixture
def notebook_headers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    token = tmp_path / "token"
    token.write_text("workspace-secret\n")
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(token))
    return {"Authorization": "Bearer workspace-secret"}


def user_headers(*permissions: str) -> dict[str, str]:
    token, _ = create_jwt_token(
        subject=uuid4(),
        email="modeler@example.com",
        role_version=1,
        token_type="access",
        permissions=list(permissions),
    )
    return {"Authorization": f"Bearer {token}"}


def test_catalog_and_offline_queries_require_authentication(client: TestClient) -> None:
    assert client.get("/api/v1/datasets").status_code == 401
    assert client.get("/api/v1/features/prices", params=QUERY).status_code == 401


def test_notebook_catalog_describes_live_and_stored_data(
    client: TestClient, notebook_headers: dict[str, str]
) -> None:
    response = client.get("/api/v1/datasets", headers=notebook_headers)

    assert response.status_code == 200
    catalog = response.json()["items"]
    assert {(item["source"], item["name"]) for item in catalog} == {
        ("datahub", "prices"),
        ("datahub", "dividends"),
        ("feast", "prices"),
        ("feast", "dividends"),
        ("feast", "daily_ohlc_changes"),
        ("feast", "hourly_ohlcv_lags"),
    }
    assert all("features" in item and "time_column" in item for item in catalog)


def test_notebook_can_read_live_sources_but_cannot_load_rss(
    client: TestClient,
    notebook_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instruments = pd.DataFrame([{"figi": "A", "ticker": "SBER", "class_code": "TQBR"}])

    async def stocks(*args: object, **kwargs: object) -> pd.DataFrame:
        return instruments

    async def empty_rows(*args: object, **kwargs: object) -> pd.DataFrame:
        return pd.DataFrame()

    monkeypatch.setattr(data_backend, "get_tinvest_token", lambda: "test-broker-token")
    monkeypatch.setattr(data_backend, "get_instruments_frame", stocks)
    monkeypatch.setattr(data_backend.TInvestGateway, "get_stocks", stocks)
    monkeypatch.setattr(data_backend, "get_prices", empty_rows)
    monkeypatch.setattr(data_backend, "get_dividends", empty_rows)
    params = {key: value for key, value in QUERY.items() if key != "features"}

    for endpoint in ("prices", "dividends"):
        response = client.get(
            f"/api/v1/{endpoint}", params=params, headers=notebook_headers
        )
        assert response.status_code == 200
        assert response.json()["items"] == []
    assert client.post("/api/v1/rss/load", headers=notebook_headers).status_code == 403


def test_offline_query_uses_inclusive_market_days_and_stable_response(
    client: TestClient,
    notebook_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = pd.DataFrame(
        {
            "figi": ["A"],
            "event_timestamp": pd.to_datetime(["2025-01-03T20:59:59Z"]),
            "time": pd.to_datetime(["2025-01-02T20:59:59Z"]),
            "candle_interval": ["CANDLE_INTERVAL_DAY"],
            "close": [42.5],
        }
    )
    reader = Mock(return_value=frame)
    monkeypatch.setattr(data_hub_api, "read_offline", reader)

    response = client.get(
        "/api/v1/features/prices", params=QUERY, headers=notebook_headers
    )

    assert response.status_code == 200
    assert reader.call_args.args == ("prices",)
    options = reader.call_args.kwargs
    assert options["start"].astimezone(UTC) == datetime(2024, 12, 31, 21, tzinfo=UTC)
    assert options["end"].astimezone(UTC) == datetime(2025, 1, 3, 21, tzinfo=UTC)
    assert options["figis"] == ["A"]
    assert options["features"] == ["close"]
    assert options["interval"] == "CANDLE_INTERVAL_DAY"
    assert options["is_complete"] is True
    assert response.json() == {
        "items": [
            {
                "figi": "A",
                "event_timestamp": "2025-01-03T20:59:59.000Z",
                "time": "2025-01-02T20:59:59.000Z",
                "candle_interval": "CANDLE_INTERVAL_DAY",
                "close": 42.5,
            }
        ],
        "columns": PRICE_COLUMNS,
        "meta": {
            "source": "feast",
            "dataset": "prices",
            "time_column": "event_timestamp",
            "start_date": "2025-01-01",
            "end_date": "2025-01-03",
        },
    }


@pytest.mark.parametrize("dataset", ["prices", "dividends"])
def test_notebook_can_read_each_stored_dataset_with_empty_columns_preserved(
    client: TestClient,
    notebook_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    dataset: str,
) -> None:
    columns = (
        PRICE_COLUMNS
        if dataset == "prices"
        else ["figi", "event_timestamp", "dividend_net"]
    )
    monkeypatch.setattr(
        data_hub_api, "read_offline", Mock(return_value=pd.DataFrame(columns=columns))
    )
    query = dict(QUERY, features=["close" if dataset == "prices" else "dividend_net"])

    response = client.get(
        f"/api/v1/features/{dataset}", params=query, headers=notebook_headers
    )

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["columns"] == columns


@pytest.mark.parametrize(
    ("permission", "allowed", "denied"),
    [
        (Permissions.DATA_PRICES_READ, "prices", "dividends"),
        (Permissions.DATA_DIVIDENDS_READ, "dividends", "prices"),
    ],
)
def test_user_tokens_keep_dataset_permissions(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    permission: str,
    allowed: str,
    denied: str,
) -> None:
    monkeypatch.setattr(data_hub_api, "read_offline", Mock(return_value=pd.DataFrame()))
    headers = user_headers(permission)

    assert (
        client.get(
            f"/api/v1/features/{allowed}", params=QUERY, headers=headers
        ).status_code
        == 200
    )
    denied_response = client.get(
        f"/api/v1/features/{denied}", params=QUERY, headers=headers
    )
    assert denied_response.status_code == 403
    assert denied_response.json()["detail"]["required_permissions"] == [
        f"data.{denied}.read"
    ]
    assert client.get("/api/v1/datasets", headers=headers).status_code == 403


@pytest.mark.parametrize(
    "changes",
    [
        {"start_date": "not-a-date"},
        {"end_date": "2024-12-31"},
        {"figis": []},
        {"figis": [" "]},
        {"end_date": "9999-12-31"},
    ],
)
def test_invalid_offline_queries_fail_before_reading(
    client: TestClient,
    notebook_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, object],
) -> None:
    reader = Mock()
    monkeypatch.setattr(data_hub_api, "read_offline", reader)

    response = client.get(
        "/api/v1/features/prices", params={**QUERY, **changes}, headers=notebook_headers
    )

    assert response.status_code == 422
    reader.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (
            OfflineDataUnavailableError(
                "Feast offline dataset 'prices' is unavailable."
            ),
            503,
        ),
        (ValueError("Unknown features for prices: missing"), 422),
    ],
)
def test_reader_failures_return_useful_api_errors(
    client: TestClient,
    notebook_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: int,
) -> None:
    monkeypatch.setattr(data_hub_api, "read_offline", Mock(side_effect=error))

    response = client.get(
        "/api/v1/features/prices", params=QUERY, headers=notebook_headers
    )

    assert response.status_code == status
    assert response.json()["detail"] == str(error)


def test_unknown_offline_dataset_returns_not_found(
    client: TestClient, notebook_headers: dict[str, str]
) -> None:
    response = client.get(
        "/api/v1/features/unknown", params=QUERY, headers=notebook_headers
    )

    assert response.status_code == 404
