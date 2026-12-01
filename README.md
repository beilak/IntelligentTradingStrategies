# ISSAT

Intelligent system for securities analysis and trading.

## Быстрый старт

Создай или обнови `.env` в корне проекта:

```dotenv
EXECUTION_TINVEST_TOKEN=your_tinkoff_invest_token
EXECUTION_TINVEST_ACCOUNT_IDS=account_id_1,account_id_2
EXECUTION_ORDER_SUBMISSION_MODE=stub
```

Также поддерживаются имена `TINVEST_TOKEN` и `TINKOFF_INVEST_API_TOKEN`.
Для Execution можно задать человекочитаемые имена счетов:
`EXECUTION_TINVEST_ACCOUNTS=account_id_1:Main,account_id_2:IIS`.
В режиме `stub` заявки проходят валидацию, но не отправляются брокеру. Для
реального исполнения укажи `EXECUTION_ORDER_SUBMISSION_MODE=real`; ручные и
модельные заявки требуют права `trading.live.start`.
План ребалансировки использует лотность инструментов из DataHub, доступный cash
счета и резерв на изменение цены/комиссию (`cash_buffer_pct`, по умолчанию 1%).
UI отдельно показывает число целей модели и число позиций, достижимых целыми
лотами при текущем размере портфеля.

Запуск всей системы одной командой:

```bash
docker compose up --build
```

> Внутренние хосты `opensource.tbank.ru` (Poetry-источник `tbank`) и
> `invest-public-api.tinkoff.ru` подписаны CA «Russian Trusted», которого нет в
> стандартном trust store Docker-образов. Корневой и промежуточный сертификаты
> лежат в `infra/certs/russian-trusted-ca.crt` и устанавливаются в Python-образы
> на этапе сборки, поэтому дополнительная настройка не нужна.

После запуска:

- UI данных: http://localhost:8080/data/
- API данных: http://localhost:8080/api/data/
- Feast UI: http://localhost:8080/feast/ (redirect на http://localhost:8888/)
- API Feast: http://localhost:8080/api/feast/
- JupyterLab для обучения моделей: http://localhost:8889/lab (вход по токену
  `JUPYTER_TOKEN` из `.env`; если токен не задан, случайный печатается в
  `docker compose logs jupyter`)
- Реестр ML-моделей: http://localhost:5001/#/models
- UI стратегий: http://localhost:8080/strategies/
- API стратегий: http://localhost:8080/api/strategies/
- UI Execution: http://localhost:8080/execution/
- API Execution: http://localhost:8080/api/execution/
- Auth UI: http://localhost:8080/tech/auth/
- Auth API: http://localhost:8080/api/tech/
- Swagger backend: http://localhost:8080/api/data/docs

## Метрики и мониторинг

Observability-стек запускается через отдельный Docker Compose profile:

```bash
docker compose --profile observability up --build
```

После запуска доступны:

- Grafana через gateway: http://localhost:8080/grafana/
- OpenSearch API через gateway: http://localhost:8080/opensearch-api/
- OpenSearch Dashboards: http://localhost:5601/app/home
- GlitchTip: http://localhost:8001/

OpenSearch настраивается автоматически контейнером `opensearch-bootstrap`: создается ISM policy `technical-logs-retention`, index template `its-app-logs`, сегодняшний индекс `its-app-logs-YYYY.MM.DD`, index pattern `its-app-logs-*` в OpenSearch Dashboards и default index pattern. Ручная настройка в OpenSearch Dashboards не требуется.

GlitchTip использует отдельную БД `glitchtip-postgres`. Миграции и bootstrap admin выполняются автоматически контейнером `glitchtip-migrate`.
Логин GlitchTip по умолчанию: `admin@example.com`, пароль: `admin123`.
Также автоматически создаются организация `ITS`, команда `platform`, проект `its-platform` и default project key.
Их можно переопределить:

```bash
OBSERVABILITY_ERRORS_ENABLED=true GLITCHTIP_ADMIN_EMAIL=admin@example.com GLITCHTIP_ADMIN_PASSWORD=change_me GLITCHTIP_BOOTSTRAP_ORGANIZATION=ITS GLITCHTIP_BOOTSTRAP_PROJECT=its-platform docker compose --profile observability up --build
```

В Grafana по умолчанию создается datasource Prometheus и dashboard `ITS Platform Overview`.
Логин Grafana по умолчанию: `admin`, пароль: `admin`.
Их можно переопределить:

```bash
GRAFANA_ADMIN_USER=admin GRAFANA_ADMIN_PASSWORD=change_me docker compose --profile observability up --build
```

Backend-сервисы отдают Prometheus metrics на `/metrics` внутри Docker-сети:

- `http://data-backend:8000/metrics`
- `http://strategy-backend:8000/metrics`
- `http://ga-backend:8000/metrics`
- `http://execution-backend:8000/metrics`
- `http://tech-system-backend:8000/metrics`
- `http://event-log-backend:8000/metrics`

Prometheus собирает эти endpoints автоматически. Для локальной ручной проверки можно выполнить запрос из контейнера:

```bash
docker compose exec data-backend curl -s http://localhost:8000/metrics
```

Observability в backend-приложениях настраивается через env:

```dotenv
OBSERVABILITY_ENABLED=true
OBSERVABILITY_METRICS_ENABLED=true
OBSERVABILITY_JSON_LOGS_ENABLED=true
OBSERVABILITY_TRACING_ENABLED=false
OBSERVABILITY_ERRORS_ENABLED=true
SENTRY_DSN=http://85dc29c1a9b645aaab8680880aea79db@glitchtip-web:8000/1
SENTRY_TRACES_SAMPLE_RATE=0.01
```

Чтобы полностью выключить observability middleware:

```bash
OBSERVABILITY_ENABLED=false docker compose up --build
```

Порт gateway можно переопределить:

```bash
ITS_GATEWAY_PORT=8090 docker compose up --build
```

## Сервисы

- `data-backend` - Python, FastAPI, asyncio. Отдает инструменты и свечи из Tinkoff Invest.
- `data-ui` - Vue 3 UI для визуализации рыночных данных, dark mode, RU/EN.
- `feast` - Feast feature server с SQL registry и online store в PostgreSQL.
- `feast-ui` - Web UI Feast для просмотра feature views, сущностей и источников данных.
- `strategy-backend` - Python, FastAPI. Отдает registry компонентов и готовых стратегий.
- `strategy-ui` - Vue 3 UI для модельеров торговых стратегий, dark mode, RU/EN.
- `execution-backend` - Python, FastAPI. Читает счета T-Invest, принимает ручные заявки и исполняет подтвержденные планы ребалансировки production-стратегий.
- `execution-ui` - Vue 3 UI личного кабинета брокерских счетов.
- `tech-system-backend` - Python, FastAPI. Технические API платформы, включая auth/JWT.
- `tech-system-ui` - Vue 3 UI для входа и регистрации.
- `nginx-gateway` - единая точка входа, маршрутизирует `/data/` в UI, `/api/data/` в backend, `/api/feast/` в feature server и `/feast/` в Feast UI.

## Feature Store (Feast)

Feast разворачивается сервисами `feast` (feature server) и `feast-ui` (web UI).
Feature repo находится в `infra/feast/feature_repo/`, при старте контейнер
`feast-init` выполняет `feast apply`. Версия образа задается через `FEAST_VERSION`
(по умолчанию `0.67.0`).

Persistent storage:

- SQL registry и online store используют PostgreSQL (`postgres-data`);
- данные file offline store и артефакты feature repo хранятся в volume `feast-data`;
- параметры подключения задаются через `FEAST_POSTGRES_*` и по умолчанию
  совпадают с `POSTGRES_*`.

Feast UI доступен на http://localhost:8080/feast/ (redirect на порт 8888).
Порт можно переопределить через `FEAST_UI_PORT`, но redirect в `infra/nginx/nginx.conf`
нужно обновить вручную, если он отличается от 8888.

### Запись цен и дивидендов из DataHub

По умолчанию загрузчики используют CSV. Для теста параллельной записи в CSV и
Feast укажи в `.env` путь общего тома внутри контейнеров.

```dotenv
TINVEST_FEAST_DATA_DIR=/opt/app-root/src/feature_repo/data
```

Пересобери и запусти сервисы.

```bash
docker compose up -d --build data-backend feast feast-ui
```

Запроси цены или дивиденды через DataHub. В offline store попадут строки
запрошенного диапазона, в том числе прочитанные из CSV. Так можно перенести
нужную историю повторным запросом. Если запись в Feast завершилась ошибкой,
исправь причину и повтори запрос. Для возврата к записи только в CSV очисти
переменную и выполни `docker compose up -d data-backend`.

| Feature view | Ключи | Время события в UTC |
| --- | --- | --- |
| `t_invest_prices` | `figi`, `candle_interval` (например, `CANDLE_INTERVAL_DAY`) | Начало свечи плюс её интервал. Поле `time` хранит начало свечи, `is_complete` — признак завершения. |
| `t_invest_dividends` | `figi` | Дата выплаты `payment_date`. |
| `t_invest_daily_ohlc_changes` | `figi`, `candle_interval` | Конец дневной свечи. Четыре процентных изменения OHLC, рассчитываются задачей из `jobs/`. |

Пока одна из двух таблиц пуста, запрашивай каждую view отдельно. В Feast
0.67 совместный исторический запрос к заполненной и пустой view может завершиться
ошибкой Dask при объединении по времени.

Проверить дневную цену на выбранный момент можно из контейнера Feast.
Подставь FIGI и дату из своего запроса.

```bash
docker compose exec -T feast python - <<'PY'
import pandas as pd
from feast import FeatureStore

store = FeatureStore(repo_path=".")
entities = pd.DataFrame({
    "figi": ["BBG004730N88"],
    "candle_interval": ["CANDLE_INTERVAL_DAY"],
    "event_timestamp": [pd.Timestamp("2025-01-15", tz="UTC")],
})
print(store.get_historical_features(entities, ["t_invest_prices:close"]).to_df())
PY
```

Для online API материализуй загруженный диапазон, например
`docker compose exec feast feast materialize --views t_invest_prices 2025-01-01T00:00:00 2025-02-01T00:00:00`.

### Расчёт признаков для обучения

В каталоге `jobs/` находятся задачи загрузки признаков. Первая задача
`load_daily_ohlc_changes` читает дневные свечи из Data Hub и записывает в Feast
группу `t_invest_daily_ohlc_changes`: изменения `open`, `high`, `low`, `close`
относительно предыдущей завершённой торговой свечи в процентах
(`100 * (today / previous - 1)`, значение `5.0` означает рост на 5%).
В ноутбуке группа доступна через `hub.load("daily_ohlc_changes", source="feast", ...)`.
Команды запуска, время доступности признаков и примеры — в [jobs/README.md](jobs/README.md).

Задача `jobs.load_hourly_ohlcv_lags` загружает часовые свечи TRNFP (TQBR)
и группу `t_invest_hourly_ohlcv_lags`: процентные изменения OHLCV за 1–7 суток
по 24 часа и маркеры дня недели/часа по Москве. Ноутбук
`trnfp_hourly_price_windows.ipynb` обучает модель будущих минимумов/максимумов
за 24, 48 и 72 часа, проверяет её на 2026 году и регистрирует в MLflow.

## Обучение и регистрация ML-модели

JupyterLab и MLflow входят в стандартный локальный стек. Чтобы обновить
существующую установку, пересобери сервисы из корня репозитория.

```bash
docker compose up -d --build data-backend mlflow jupyter strategy-backend launchpad-ui nginx-gateway
```

1. Открой JupyterLab из Launchpad под ролью Quant Researcher. При первом входе
   получи токен командой `docker compose exec jupyter jupyter server list` и введи
   его на странице входа JupyterLab.
2. В Jupyter открой папку `examples` уровнем выше `work`, затем
   `next_day_return.ipynb`, выбери FIGI и период истории, выполни ячейки
   по порядку. `DataHub()` получает адрес и доступ на чтение из окружения
   автоматически. В Data Hub должен быть настроен токен T-Invest. Ноутбук получает
   завершённые дневные свечи через API, обучает регрессию Ridge и оценивает её
   на более позднем периоде.
3. В Launchpad открой «Реестр ML-моделей», выбери `its-next-day-return` и версию.
   Перейди по ссылке на исходный запуск для просмотра параметров обучения и метрик.
   Каждый успешный запуск ноутбука создаёт новую версию модели.
4. В стратегии загрузи выбранную версию один раз и передай в неё таблицу признаков
   с теми же столбцами и расчётами, что и в обучающем ноутбуке. Номер версии
   позволяет повторить бэктест с тем же артефактом.

```python
from its.strategies.model_registry import load_registered_model

model = load_registered_model("its-next-day-return", version=1)
predicted_returns = model.predict(features)
```

Для месячного переобучения TRNFP доступна серия
`its-trnfp-hourly-price-windows-monthly`: отдельная версия обучается на одном
месяце и применяется только к следующему. `MonthlyModelLoader` выбирает модель
по дате симуляции: для мая 2023 года — модель, обученную на апреле 2023 года.
Подробности запуска, защиты от утечки и закрепления версий в бэктестах:
[jobs/MONTHLY_MODELS.md](jobs/MONTHLY_MODELS.md).

Внутри Compose ноутбук и сервис стратегий используют `http://mlflow:5000`. На
хосте интерфейсы доступны через loopback. Порты задаются переменными
`JUPYTER_PORT` и `MLFLOW_PORT` в `.env`. После их изменения пересобери
Launchpad для обновления ссылок. Ноутбуки хранятся в томе `jupyter-notebooks`,
эксперименты, версии и артефакты — в `mlflow-data`. Это общее рабочее
пространство для одного локального пользователя. [Документация MLflow Model Registry](https://mlflow.org/docs/latest/ml/model-registry/workflow/)

### Данные в ноутбуке без настройки подключений

Новый пример `ohlc_next_day_return.ipynb` обучает Random Forest на четырёх
процентных признаках из Feast, проверяет модель на более позднем периоде и
регистрирует версию `its-ohlc-next-day-return` в MLflow. В ноутбуке сохраняются
метрики двух базовых прогнозов, исходные признаки и предсказания. Перед запуском
загрузи группу `daily_ohlc_changes` задачей из `jobs/`.

В конце этого ноутбука раздел «Forecast the next closing price from recent data»
читает последние 90 дней и сохранённую версию модели, рассчитывает следующую цену
закрытия как `last_close * (1 + prediction_pct / 100)` и строит график.
Свежие признаки предварительно загружаются той же задачей из `jobs/`.
Прогноз и график сохраняются рядом с ноутбуком в CSV, PNG и SVG.

Встроенная библиотека доступна в Jupyter после пересборки. Пример
`examples/data_hub.ipynb` показывает каталог, выбор признаков, Feast и подготовку
обучающей и тестовой выборок. Сохраняй свои ноутбуки в `work`.

```python
from its.data_hub import DataHub

hub = DataHub()
data = hub.prices(
    tickers=["SBER"],
    start="2024-01-01",
    end="2024-12-31",
    features=["close", "volume"],
)
train, test = hub.train_test(data, split="2024-10-01")
```

`hub.catalog()` показывает доступные наборы и признаки; `hub.dividends(...)`
загружает дивиденды. Границы периода включены и относятся к Europe/Moscow,
временные столбцы результата — UTC. К выбранным признакам сохраняются время и
идентификаторы инструмента. Разделение хронологическое; если метка использует
будущие данные, передай её время через `target_time_column`, чтобы исключить
обучающие строки с метками, попадающими в тестовый период.

Для чтения уже записанных offline-строк Feast используй тот же вызов с
`source="feast"` и `figis=["BBG004730N88"]` вместо тикеров. Data Hub читает
общий том, а notebook не получает доступ к БД. Для наполнения тома включи
`TINVEST_FEAST_DATA_DIR`, как описано выше, и загрузи историю через Data Hub.
Период offline-цен фильтруется по времени окончания свечи `event_timestamp`;
`time` хранит её начало. Это чтение строк за период; point-in-time join Feast
не выполняется. Время выплаты дивидендов не определяет доступность объявления.

Compose автоматически создаёт постоянный ключ с правами только на чтение
данных в томе `data-hub-access`; Jupyter и Data Backend монтируют его только
для чтения. Настраивать пароль или подключение в ячейках не требуется. За пределами
Compose библиотека использует `DATA_BACKEND_BASE_URL` и `DATA_HUB_TOKEN`
(обычный access token ITS); обновление истёкшего пользовательского JWT выполняет
вызывающая среда. При смене порта gateway задай адрес явно.

## Структура

```text
services/data_backend/   # backend сервиса данных
services/strategy_backend/ # backend registry торговых стратегий
ui/data-ui/              # Vue UI сервиса данных
ui/strategy-ui/          # Vue UI сервиса торговых стратегий
ui/execution-ui/         # Vue UI исполнительной подсистемы
ui/tech-system-ui/       # Vue UI технической подсистемы
its/execution/           # логика Execution и адаптер T-Invest
infra/feast/             # feature repo и Dockerfile Feast
infra/nginx/             # gateway nginx
docker-compose.yml       # общая оркестрация
```


Генерация pdf документации
```bash
poetry run python scripts/build_docs_pdf.py
```
