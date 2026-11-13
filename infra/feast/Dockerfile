ARG FEAST_VERSION=0.67.0
FROM quay.io/feastdev/feature-server:${FEAST_VERSION}

USER 0

COPY infra/feast/feature_repo/ /opt/app-root/src/feature_repo/

# Feast runs as UID 1001 in the upstream image. Pre-create the data directory
# with the right ownership so the named volume is writable by the container.
RUN chown -R 1001:0 /opt/app-root/src/feature_repo \
    && chmod -R g+rwX /opt/app-root/src/feature_repo

USER 1001
WORKDIR /opt/app-root/src/feature_repo
RUN python t_invest.py
