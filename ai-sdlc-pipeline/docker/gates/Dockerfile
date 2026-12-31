# Gate image: every scanner the static gate needs, usable with `--network none`.
#
#   docker build -t mergewarrant-gates:local ai-sdlc-pipeline/docker/gates
#
# The vulnerability database is a snapshot taken at build time. Rebuild with
# `--no-cache` to refresh it.
FROM python:3.12-slim

ARG TARGETARCH
ARG SEMGREP_VERSION=1.190.0
ARG RUFF_VERSION=0.17.8
ARG MYPY_VERSION=2.5.0

COPY fetch_tools.py /opt/gates/fetch_tools.py
RUN python -I /opt/gates/fetch_tools.py "$TARGETARCH"

# The scanners live in their own virtualenv so their dependencies can never
# satisfy, shadow or constrain what the target repository installs.
RUN python -m venv /opt/gates/venv \
    && /opt/gates/venv/bin/pip install --no-cache-dir \
        "semgrep==${SEMGREP_VERSION}" "ruff==${RUFF_VERSION}" "mypy==${MYPY_VERSION}" \
    && for tool in semgrep pysemgrep ruff mypy; do \
        ln -s "/opt/gates/venv/bin/$tool" "/usr/local/bin/$tool"; \
    done

COPY semgrep.yml gitleaks.toml /opt/gates/
COPY gates-osv-scan /usr/local/bin/gates-osv-scan

ENV OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY=/opt/gates/osv-db
RUN printf 'pip==26.0\n' > /tmp/requirements.txt \
    && { osv-scanner scan source --offline-vulnerabilities --download-offline-databases \
            --format json --lockfile requirements.txt:/tmp/requirements.txt > /tmp/osv.json; \
         status=$?; [ "$status" -le 1 ]; } \
    && date -u +%Y-%m-%dT%H:%M:%SZ > /opt/gates/osv-db/BUILT_AT \
    && rm -f /tmp/requirements.txt /tmp/osv.json \
    && chmod 0755 /usr/local/bin/gates-osv-scan \
    && chmod -R a+rX /opt/gates

# Containers run as the calling host user, which has no home directory here.
# Tool caches stay out of the mounted workspace.
ENV HOME=/tmp \
    MYPY_CACHE_DIR=/tmp/mypy-cache \
    RUFF_CACHE_DIR=/tmp/ruff-cache \
    GITLEAKS_CONFIG=/opt/gates/gitleaks.toml \
    SEMGREP_SEND_METRICS=off \
    SEMGREP_ENABLE_VERSION_CHECK=0

WORKDIR /workspace
