FROM python:3.15-slim AS builder
WORKDIR /app
# Keep downloaded wheels out of the builder layer. Large ML wheels otherwise
# consume disk alongside the installed environment and the final COPY layer.
ENV PDM_CHECK_UPDATE=false PDM_VENV_IN_PROJECT=true PDM_NO_CACHE=1
# Use PDM's published dependency snapshot: unconstrained hishel 2.x removes
# SyncSqliteStorage, which PDM 2.26.6 imports even with its cache disabled.
RUN pip install --no-cache-dir "pdm[locked]==2.26.6"
COPY pyproject.toml pdm.lock ./
ARG PESTO_INSTALL_GEMINI=false
RUN if [ "$PESTO_INSTALL_GEMINI" = "true" ]; then \
      pdm sync --prod -G server -G cli -G documents -G gemini --no-self --no-editable; \
    else \
      pdm sync --prod -G server -G cli -G documents --no-self --no-editable; \
    fi

FROM python:3.15-slim
WORKDIR /app
# Debian trixie security backport (DSA-6613-1); do not compare upstream 1.3.x
# numbers or mix suites. Fail the build if the configured repos lack the fix.
RUN apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade zlib1g \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge '1:1.3.dfsg+really1.3.1-1+deb13u1' \
    && rm -rf /var/lib/apt/lists/*
# No package installation happens at runtime. Drop base pip's vendored tools
# (including msgpack, urllib3 and old setuptools), plus ensurepip's wheel copy.
# Keep the interpreter/stdlib and the separately copied application venv intact.
RUN rm -rf /usr/local/lib/python3.13/site-packages/pip \
    /usr/local/lib/python3.13/site-packages/pip-*.dist-info \
    /usr/local/lib/python3.13/ensurepip \
    /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.13
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH="/app/src:/app" \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/home/pesto/.cache/huggingface HF_HUB_DISABLE_TELEMETRY=1 \
    DO_NOT_TRACK=1 ANONYMIZED_TELEMETRY=false
RUN groupadd --gid 10001 pesto && useradd --uid 10001 --gid pesto --create-home pesto \
    && mkdir -p /run/pesto /home/pesto/.cache/huggingface \
    && chown -R pesto:pesto /run/pesto /home/pesto/.cache
COPY --from=builder /app/.venv /app/.venv
COPY third_party/python-notices/dnspython-2.9.0/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/dnspython-2.9.0.dist-info/licenses/LICENSE
COPY third_party/python-notices/fastmcp-slim-3.4.10/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/fastmcp_slim-3.4.10.dist-info/licenses/LICENSE
COPY third_party/python-notices/loguru-0.7.3/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/loguru-0.7.3.dist-info/licenses/LICENSE
COPY third_party/python-notices/py-key-value-aio-0.4.4/upstream/LICENSE /app/.venv/lib/python3.13/site-packages/py_key_value_aio-0.4.4.dist-info/licenses/LICENSE
COPY third_party/python-notices/tokenizers-0.23.3/sdist/tokenizers-0.23.3/tokenizers/LICENSE /app/.venv/lib/python3.13/site-packages/tokenizers-0.23.3.dist-info/licenses/LICENSE
COPY third_party/python-notices/ /app/THIRD_PARTY_NOTICES.supplement/python/
COPY third_party/native-notices/ /app/THIRD_PARTY_NOTICES.supplement/native/
COPY src/ ./src/
COPY pesto_server/ ./pesto_server/
COPY migrations/ ./migrations/
COPY scripts/ ./scripts/
COPY alembic.ini pyproject.toml LICENSE THIRD_PARTY_NOTICES.md ./
USER pesto
EXPOSE 8080
CMD ["uvicorn", "pesto_server.app:app", "--host", "0.0.0.0", "--port", "8080"]
