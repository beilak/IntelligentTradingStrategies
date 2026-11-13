FROM python:3.12-slim

ENV POETRY_VERSION=2.1.4 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

# opensource.tbank.ru (the "tbank" Poetry source) and the T-Invest API are
# signed by the Russian Trusted CA, which is not in the default trust store.
COPY infra/certs/russian-trusted-ca.crt /usr/local/share/ca-certificates/russian-trusted-ca.crt
RUN update-ca-certificates

ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    GRPC_DEFAULT_SSL_ROOTS_FILE_PATH=/etc/ssl/certs/ca-certificates.crt

RUN pip install --no-cache-dir "poetry==${POETRY_VERSION}"

COPY pyproject.toml poetry.lock poetry.toml ./
RUN poetry config virtualenvs.create false \
    && poetry config certificates.tbank.cert /etc/ssl/certs/ca-certificates.crt \
    && poetry install --only main --no-interaction --no-ansi --no-root

COPY services/strategy_backend/requirements-mlflow.txt /tmp/requirements-mlflow.txt
RUN pip freeze > /tmp/strategy-constraints.txt \
    && pip install --no-cache-dir -c /tmp/strategy-constraints.txt -r /tmp/requirements-mlflow.txt

COPY its ./its
COPY services ./services

EXPOSE 8000

CMD ["uvicorn", "services.strategy_backend.app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
