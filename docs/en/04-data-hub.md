# Data Hub

[Back to Contents](README.md)

Data Hub is the ITS data subsystem. It connects sources, retrieves market information, normalizes data, and provides a unified API for other services.

![Data Hub UI](../img/data_ui.png)

## Purpose

Data Hub solves three groups of tasks:

- gives the modeler a visual interface for data exploration;
- provides backend API for Strategy Lab, GA Lab, and Execution;
- isolates external source integrations from strategy logic.

## Main Files

| Path | Purpose |
| --- | --- |
| `services/data_backend/app/main.py` | Data Backend FastAPI application |
| `ui/data-ui` | Data Hub Vue interface |
| `its/data_loader` | data loaders and source adapters |
| `its/data_loader/t_invest_data_readers` | connected T-Invest source |
| `its/data_loader/custom_bar/gold_bar` | custom gold bar construction |

## Data Available in the Base Version

The base version connects T-Invest and provides:

- Russian equities;
- currency instruments;
- OHLCV candles;
- ticker reference data;
- sectors, exchanges, currencies, instrument classes;
- dividends;
- RSS news from configured sources;
- Monte Carlo close-price scenarios;
- custom gold bars recalculated through gold.

## UI Sections

### Quotes

Used to inspect candles for a selected instrument.

The user selects:

- instrument class, for example `TQBR`;
- candle interval;
- start date;
- end date;
- instrument.

The UI displays:

- candlestick chart;
- latest price;
- percentage change for the period;
- number of candles;
- volume.

### Dividends

Shows dividend history for the selected security:

- declaration date;
- last buy date;
- record date;
- payment date;
- dividend amount;
- yield;
- type and regularity.

Dividends are also used as input data for components such as `DividendHistorySelector`.

### Instruments

Stock reference section. The user can search by name or ticker and see:

- FIGI;
- ticker;
- ISIN;
- name;
- sector;
- exchange;
- currency;
- country of risk;
- lot;
- trading status;
- buy/sell availability.

### Currencies

Currency instrument section. It is also used for `GLDRUB_TOM`, which is required for custom gold bars.

### Custom Gold Bar

Data Hub can build alternative bars through gold value. The user sets:

- base instrument;
- gold instrument, default `GLDRUB_TOM`;
- number of gold units;
- bar type, for example `GRAM`, `T_OUNCE`, `KG`, `T_OUNCE_400`;
- period and interval.

The result is OHLCV bars recalculated through the value of the selected gold amount.

## Data Backend API

External requests go through the gateway:

```text
/api/data/
```

Main endpoints:

| Endpoint | Purpose |
| --- | --- |
| `GET /api/data/health` | status check |
| `GET /api/data/sources` | source list |
| `GET /api/data/datasets` | live and offline datasets with selectable fields |
| `GET /api/data/features/{dataset}` | registered Feast offline rows by event time |
| `GET /api/data/stocks` | stock list |
| `GET /api/data/currencies` | currency list |
| `GET /api/data/instruments` | unified tradable-instrument reference |
| `GET /api/data/prices` | OHLCV candles |
| `GET /api/data/custom-gold-bars` | custom gold bars |
| `GET /api/data/monte-carlo` | Monte Carlo close-price scenarios |
| `GET /api/data/dividends` | dividends |
| `GET /api/data/rss` | news from RSS storage |
| `POST /api/data/rss/load` | load RSS sources into the DB |
| `GET /api/data/docs` | Swagger |

## Notebook Access

The local Jupyter service includes `its.data_hub`. Rebuild `data-backend` and
`jupyter` to enable it; Compose initializes the read-only workspace credential
automatically. Open `examples/data_hub.ipynb` from the Jupyter home directory for
a walkthrough. Fresh examples live outside the persistent `work` directory;
save your own notebooks in `work`.

```python
from its.data_hub import DataHub

hub = DataHub()
hub.catalog()  # datasets, sources, identifiers, selectable features
data = hub.prices(
    tickers=["SBER"], start="2024-01-01", end="2024-12-31",
    features=["close", "volume"],
)
train, test = hub.train_test(data, split="2024-10-01")
```

Both bounds are inclusive Europe/Moscow dates. Returned DataFrames retain time
and instrument columns and use UTC timestamps. Completed daily candles are the
default. `hub.dividends(...)` uses the same period and feature arguments.
`hub.load("prices", ...)` is the general form. Connections stay in Data Hub;
the notebook runtime supplies its endpoint and credential.

Training rows precede the split, test rows start at the split, and equal timestamps
stay together across instruments. For future targets, pass a column containing
the target observation time as `target_time_column="target_time"`; training rows
whose labels reach the test period are removed. The helper does not generate
features or labels or fill missing observations.

Use `source="feast"` and `figis=["BBG004730N88"]` to read the registered
`t_invest_prices` or `t_invest_dividends` offline tables through Data Hub. The
mirror must already contain the requested history: set `TINVEST_FEAST_DATA_DIR`,
recreate Data Backend, and request the history through the live adapter first.
Offline prices are filtered by candle-end `event_timestamp`, while `time` is the
candle start. These are event-time range reads, without Feast point-in-time
joins, broker fallback, or automatic backfill. Dividend payment dates do not
establish when announcements became known. Use event timestamps when splitting
offline rows; the SDK selects that column automatically.

The `daily_ohlc_changes` dataset reads the Feast view
`t_invest_daily_ohlc_changes`, populated by the batch job in
[`jobs/`](../../jobs/README.md). Its four `*_pct_change_1d` fields use
`100 * (current / previous - 1)` per FIGI and completed trading candle, so `5.0`
means a 5% increase. Load it with `hub.load("daily_ohlc_changes", source="feast", ...)`.
It uses the same candle-end availability timestamps as daily prices. The job's
date range selects candle dates; notebook offline queries select event dates.

Compose stores the generated credential in `data-hub-access` and mounts it read
only into Jupyter and Data Backend. It grants only data source, instrument,
price, and dividend reads in Data Backend. Other services still require user
authentication. Outside Compose, configure `DATA_BACKEND_BASE_URL` and
`DATA_HUB_TOKEN` with an ITS access token in the calling environment; the caller
renews expired user tokens.

## Supported Candle Intervals

- `CANDLE_INTERVAL_1_MIN`;
- `CANDLE_INTERVAL_5_MIN`;
- `CANDLE_INTERVAL_15_MIN`;
- `CANDLE_INTERVAL_HOUR`;
- `CANDLE_INTERVAL_DAY`;
- `CANDLE_INTERVAL_WEEK`;
- `CANDLE_INTERVAL_MONTH`.

## Caching

T-Invest loaders use a file cache inside `its/data` in the container. Docker Compose maps it to the volume:

```text
t-invest-cache
```

The cache reduces external API calls, speeds up repeated tests, and reuses already-loaded periods.

## Adding a New Data Source

New integrations are added under:

```text
its/data_loader
```

Recommended workflow:

1. Create a source adapter.
2. Normalize output fields to the format expected by Data Backend.
3. Add a use case if dedicated business logic is required.
4. Extend Data Backend endpoints or add a new one.
5. Update Data UI if the data must be visually available.

## Data Requirements for Strategies

Strategies and tests expect candles to contain at least:

| Field | Purpose |
| --- | --- |
| `time` | candle date and time |
| `ticker` | instrument ticker |
| `figi` | FIGI |
| `open` | open price |
| `high` | high price |
| `low` | low price |
| `close` | close price |
| `volume` | volume |
| `is_complete` | completed-candle flag |

Dividend selectors require:

| Field | Purpose |
| --- | --- |
| `ticker` | ticker |
| `last_buy_date` | last buy date to receive the dividend |
