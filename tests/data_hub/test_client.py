from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
import requests

from its.data_hub import DataHub, DataHubError, TrainTest


@pytest.fixture(autouse=True)
def isolated_access_environment(monkeypatch):
    for name in ("DATA_BACKEND_BASE_URL", "DATA_HUB_TOKEN", "DATA_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)


def response(items=None, *, status=200, **payload):
    return SimpleNamespace(
        status_code=status,
        json=Mock(return_value={"items": [] if items is None else items, **payload}),
    )


def client(monkeypatch, reply=None):
    hub = DataHub(token="test-access-token")
    get = Mock(return_value=reply or response())
    monkeypatch.setattr(hub._session, "get", get)
    return hub, get


def test_environment_access_is_automatic_and_tokens_are_reloaded(tmp_path, monkeypatch):
    token_file = tmp_path / "token"
    token_file.write_text("first-secret\n")
    monkeypatch.setenv("DATA_BACKEND_BASE_URL", "http://data-backend:8000/api/v1/")
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(token_file))
    hub = DataHub()
    get = Mock(return_value=response())
    monkeypatch.setattr(hub._session, "get", get)

    hub.catalog()
    token_file.write_text("second-secret\n")
    hub.catalog()

    assert get.call_args_list[0].args == ("http://data-backend:8000/api/v1/datasets",)
    assert get.call_args_list[0].kwargs["headers"] == {
        "Authorization": "Bearer first-secret"
    }
    assert get.call_args_list[1].kwargs["headers"] == {
        "Authorization": "Bearer second-secret"
    }
    assert get.call_args.kwargs["allow_redirects"] is False
    assert get.call_args.kwargs["timeout"] == 180


def test_explicit_access_overrides_environment(monkeypatch):
    monkeypatch.setenv("DATA_BACKEND_BASE_URL", "http://unused")
    monkeypatch.setenv("DATA_HUB_TOKEN", "unused-secret")
    hub = DataHub("http://configured/api/v1", token="explicit-secret", timeout=5)
    get = Mock(return_value=response())
    monkeypatch.setattr(hub._session, "get", get)

    hub.catalog()

    assert get.call_args.args == ("http://configured/api/v1/datasets",)
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer explicit-secret"
    assert get.call_args.kwargs["timeout"] == 5


@pytest.mark.parametrize("token_contents", [None, "", " \n"])
def test_missing_access_fails_without_network(tmp_path, monkeypatch, token_contents):
    token_file = tmp_path / "token"
    if token_contents is not None:
        token_file.write_text(token_contents)
    monkeypatch.setenv("DATA_HUB_TOKEN_FILE", str(token_file))
    hub = DataHub()
    get = Mock()
    monkeypatch.setattr(hub._session, "get", get)

    with pytest.raises(DataHubError, match="access"):
        hub.catalog()

    get.assert_not_called()


def test_prices_maps_request_and_projects_sorted_utc_frame(monkeypatch):
    hub, get = client(
        monkeypatch,
        response(
            [
                {
                    "time": "2025-01-03T00:00:00+03:00",
                    "figi": "b",
                    "ticker": "B",
                    "close": 12,
                    "volume": 7,
                    "open": 10,
                },
                {
                    "time": "2025-01-02T00:00:00+03:00",
                    "figi": "a",
                    "ticker": "A",
                    "close": 11,
                    "volume": 8,
                    "open": 9,
                },
            ]
        ),
    )

    frame = hub.prices(
        start=date(2025, 1, 1),
        end="2025-01-03",
        figis=[" a ", "a", "b"],
        tickers="SBER",
        features=["close", "volume"],
        interval="CANDLE_INTERVAL_HOUR",
        class_code="TEST",
        instrument_type="etfs",
    )

    assert get.call_args.args == ("http://localhost:8080/api/data/prices",)
    assert get.call_args.kwargs["params"] == {
        "start_date": "2025-01-01",
        "end_date": "2025-01-03",
        "figis": ["a", "b"],
        "tickers": ["SBER"],
        "interval": "CANDLE_INTERVAL_HOUR",
        "is_complete": "true",
        "class_code": "TEST",
        "instrument_type": "etfs",
    }
    assert frame.columns.tolist() == ["time", "figi", "ticker", "close", "volume"]
    assert frame["figi"].tolist() == ["a", "b"]
    assert str(frame["time"].dtype) == "datetime64[ns, UTC]"
    assert frame["time"].iloc[0] == pd.Timestamp("2025-01-01T21:00:00Z")
    assert frame.attrs == {
        "dataset": "prices",
        "source": "datahub",
        "time_column": "time",
    }


def test_dividends_maps_date_fields_and_omits_candle_arguments(monkeypatch):
    hub, get = client(
        monkeypatch,
        response(
            [
                {
                    "payment_date": "2025-02-01T00:00:00+03:00",
                    "figi": "a",
                    "ticker": "A",
                    "dividend_net": 5,
                    "last_buy_date": "2025-01-29T00:00:00+03:00",
                },
            ]
        ),
    )

    frame = hub.dividends(
        start="2025-01-01",
        end="2025-02-28",
        tickers="A",
        features=["dividend_net", "last_buy_date"],
    )

    assert get.call_args.args[0].endswith("/dividends")
    assert "interval" not in get.call_args.kwargs["params"]
    assert "instrument_type" not in get.call_args.kwargs["params"]
    assert frame.columns.tolist() == [
        "payment_date",
        "figi",
        "ticker",
        "dividend_net",
        "last_buy_date",
    ]
    assert str(frame["last_buy_date"].dtype) == "datetime64[ns, UTC]"
    assert frame.attrs["time_column"] == "payment_date"


def test_live_dividend_naive_market_dates_match_aware_dates(monkeypatch):
    hub, _ = client(
        monkeypatch,
        response(
            [
                {
                    "payment_date": "2025-02-01T00:00:00",
                    "figi": "a",
                    "ticker": "A",
                    "dividend_net": 5,
                    "last_buy_date": "2025-01-29T00:00:00",
                    "declared_date": None,
                },
                {
                    "payment_date": "2025-02-01T00:00:00+03:00",
                    "figi": "b",
                    "ticker": "B",
                    "dividend_net": 6,
                    "last_buy_date": "2025-01-28T21:00:00Z",
                    "declared_date": None,
                },
            ]
        ),
    )

    frame = hub.dividends(
        start="2025-01-01",
        end="2025-02-28",
        figis=["a", "b"],
        features=["dividend_net", "last_buy_date", "declared_date"],
    )

    assert frame["payment_date"].tolist() == [
        pd.Timestamp("2025-01-31T21:00:00Z"),
        pd.Timestamp("2025-01-31T21:00:00Z"),
    ]
    assert frame["last_buy_date"].tolist() == [
        pd.Timestamp("2025-01-28T21:00:00Z"),
        pd.Timestamp("2025-01-28T21:00:00Z"),
    ]
    assert frame["declared_date"].isna().all()
    assert str(frame["declared_date"].dtype) == "datetime64[ns, UTC]"


@pytest.mark.parametrize(
    "row,match",
    [
        ({"figi": "a", "close": 10}, "missing requested feature, entity or time"),
        (
            {"time": "2025-01-01T00:00:00Z", "close": 10},
            "missing requested feature, entity or time",
        ),
        (
            {"time": "2025-01-01T00:00:00Z", "figi": "a"},
            "missing requested feature, entity or time",
        ),
        ({"time": None, "figi": "a", "close": 10}, "missing timestamps"),
        (
            {"time": "2025-01-01T00:00:00Z", "figi": None, "close": 10},
            "missing entity identifiers",
        ),
        (
            {"time": "2025-01-01T00:00:00Z", "figi": " ", "close": 10},
            "missing entity identifiers",
        ),
    ],
)
def test_selected_features_do_not_fabricate_required_data(monkeypatch, row, match):
    hub, _ = client(monkeypatch, response([row]))

    with pytest.raises(DataHubError, match=match):
        hub.prices(start="2025-01-01", end="2025-01-31", figis="a", features="close")


def test_feast_requests_stored_features_and_uses_event_time(monkeypatch):
    columns = ["figi", "event_timestamp", "time", "candle_interval", "close"]
    hub, get = client(
        monkeypatch,
        response(
            [
                {
                    "figi": "a",
                    "event_timestamp": "2025-01-03T00:00:00Z",
                    "time": "2025-01-02T00:00:00Z",
                    "candle_interval": "CANDLE_INTERVAL_DAY",
                    "close": 10,
                },
            ],
            columns=columns,
        ),
    )

    frame = hub.load(
        "prices",
        start="2025-01-01",
        end="2025-01-31",
        figis="a",
        features="close",
        source="feast",
    )

    assert get.call_args.args[0].endswith("/features/prices")
    assert get.call_args.kwargs["params"] == {
        "start_date": "2025-01-01",
        "end_date": "2025-01-31",
        "figis": ["a"],
        "features": ["close"],
        "interval": "CANDLE_INTERVAL_DAY",
        "is_complete": "true",
    }
    assert frame.columns.tolist() == columns
    assert str(frame["event_timestamp"].dtype) == "datetime64[ns, UTC]"
    assert frame.attrs["time_column"] == "event_timestamp"


@pytest.mark.parametrize("source", ["datahub", "feast"])
def test_empty_results_keep_requested_schema(monkeypatch, source):
    columns = ["figi", "event_timestamp", "time", "candle_interval", "close"]
    hub, _ = client(
        monkeypatch, response(columns=columns) if source == "feast" else response()
    )

    frame = hub.prices(
        start="2025-01-01", end="2025-01-31", figis="a", features="close", source=source
    )

    expected = columns if source == "feast" else ["time", "figi", "ticker", "close"]
    assert frame.empty
    assert frame.columns.tolist() == expected
    assert str(frame["time"].dtype) == "datetime64[ns, UTC]"


@pytest.mark.parametrize(
    "arguments,match",
    [
        ({"dataset": "unknown"}, "dataset"),
        ({"source": "unknown"}, "source"),
        ({"start": "2025-02-01", "end": "2025-01-01"}, "start"),
        ({"start": "2025-01-01T00:00:00"}, "ISO date"),
        ({"end": "not-a-date"}, "ISO date"),
        ({"features": ["missing"]}, "Unknown prices features"),
        ({"features": []}, "features"),
        ({"figis": []}, "figis"),
        ({"figis": None}, "at least one"),
        ({"source": "feast", "tickers": ["A"]}, "uses figis"),
    ],
)
def test_invalid_requests_fail_before_network(monkeypatch, arguments, match):
    hub, get = client(monkeypatch)
    kwargs = {
        "dataset": "prices",
        "start": "2025-01-01",
        "end": "2025-01-31",
        "figis": "a",
        **arguments,
    }

    with pytest.raises(ValueError, match=match):
        hub.load(**kwargs)

    get.assert_not_called()


@pytest.mark.parametrize(
    "status,match",
    [
        (401, "rejected"),
        (403, "lacks permission"),
        (503, "HTTP 503"),
        (302, "HTTP 302"),
    ],
)
def test_http_errors_are_clear_and_do_not_expose_auth_headers(
    monkeypatch, status, match
):
    hub, _ = client(monkeypatch, response(status=status))

    with pytest.raises(DataHubError, match=match) as caught:
        hub.catalog()

    assert "test-access-token" not in str(caught.value)


def test_network_errors_do_not_expose_exception_content(monkeypatch):
    hub, get = client(monkeypatch)
    get.side_effect = requests.ConnectionError(
        "Bearer test-access-token at private-url"
    )

    with pytest.raises(DataHubError, match="Could not reach") as caught:
        hub.catalog()

    assert "test-access-token" not in str(caught.value)
    assert "private-url" not in str(caught.value)


@pytest.mark.parametrize("payload", [[], {"items": {}}, {"other": []}])
def test_invalid_dataset_payload_has_clear_error(monkeypatch, payload):
    reply = response()
    reply.json.return_value = payload
    hub, _ = client(monkeypatch, reply)

    with pytest.raises(DataHubError, match="invalid dataset response"):
        hub.catalog()


def test_invalid_json_has_clear_error(monkeypatch):
    reply = response()
    reply.json.side_effect = ValueError("not JSON")
    hub, _ = client(monkeypatch, reply)

    with pytest.raises(DataHubError, match="invalid JSON"):
        hub.catalog()


def test_context_manager_closes_session(monkeypatch):
    hub = DataHub()
    close = Mock()
    monkeypatch.setattr(hub._session, "close", close)

    with hub as entered:
        assert entered is hub

    close.assert_called_once_with()


def test_train_test_keeps_all_entities_at_cutoff_together():
    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(
                [
                    "2025-01-02T21:00:00Z",
                    "2025-01-01T21:00:00Z",
                    "2025-01-02T21:00:00Z",
                    "2025-01-02T20:59:00Z",
                ]
            ),
            "figi": ["a", "a", "b", "b"],
            "close": [11, 10, 21, 20],
        }
    )

    split = DataHub.train_test(frame, split="2025-01-03")

    assert isinstance(split, TrainTest)
    assert split.train["close"].tolist() == [10, 20]
    assert split.test["close"].tolist() == [11, 21]
    assert split.train["time"].max() < split.test["time"].min()
    split.train.loc[:, "close"] = 0
    assert frame["close"].tolist() == [11, 10, 21, 20]


def test_train_test_purges_future_labels_reaching_test_period():
    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(
                ["2025-01-01T12:00:00Z", "2025-01-02T12:00:00Z", "2025-01-03T12:00:00Z"]
            ),
            "target_time": pd.to_datetime(
                ["2025-01-02T12:00:00Z", "2025-01-03T12:00:00Z", "2025-01-04T12:00:00Z"]
            ),
            "value": [1, 2, 3],
        }
    )

    train, test = DataHub.train_test(
        frame, split="2025-01-03", target_time_column="target_time"
    )

    assert train["value"].tolist() == [1]
    assert test["value"].tolist() == [3]
    assert train["target_time"].max() < test["time"].min()


def test_train_test_uses_source_event_timestamp_metadata():
    frame = pd.DataFrame(
        {
            "event_timestamp": pd.to_datetime(
                ["2025-01-01T12:00:00Z", "2025-01-03T12:00:00Z"]
            )
        }
    )
    frame.attrs["time_column"] = "event_timestamp"

    train, test = DataHub.train_test(frame, split=date(2025, 1, 3))

    assert len(train) == len(test) == 1
    assert train.attrs["time_column"] == "event_timestamp"


@pytest.mark.parametrize("split", ["2024-12-01", "2026-01-01"])
def test_train_test_rejects_empty_sides(split):
    frame = pd.DataFrame(
        {"time": pd.to_datetime(["2025-01-01", "2025-01-03"], utc=True)}
    )

    with pytest.raises(ValueError, match="non-empty"):
        DataHub.train_test(frame, split=split)


def test_train_test_rejects_missing_feature_times():
    frame = pd.DataFrame({"time": [pd.Timestamp("2025-01-01", tz="UTC"), pd.NaT]})

    with pytest.raises(ValueError, match="missing timestamps"):
        DataHub.train_test(frame, split="2025-01-02")


@pytest.mark.parametrize("target", [None, "2024-12-31T00:00:00Z"])
def test_train_test_rejects_unknown_or_backdated_target_times(target):
    frame = pd.DataFrame(
        {
            "time": ["2025-01-01T00:00:00Z", "2025-01-03T00:00:00Z"],
            "target_time": [target, "2025-01-04T00:00:00Z"],
        }
    )

    with pytest.raises(ValueError, match="Target timestamps"):
        DataHub.train_test(frame, split="2025-01-02", target_time_column="target_time")


def test_train_test_sorts_mixed_offset_strings_chronologically():
    frame = pd.DataFrame(
        {
            "time": [
                "2025-01-01T21:30:00+00:00",
                "2025-01-02T00:00:00+03:00",
                "2025-01-04T00:00:00+00:00",
            ],
            "value": [2, 1, 3],
        }
    )

    train, test = DataHub.train_test(frame, split="2025-01-03")

    assert train["value"].tolist() == [1, 2]
    assert test["value"].tolist() == [3]
