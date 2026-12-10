FROM ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b AS uv
FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS python-base
RUN --mount=type=bind,source=debian-security.sh,target=/tmp/debian-security.sh,ro \
    --mount=type=tmpfs,target=/var/lib/apt/lists \
    sh /tmp/debian-security.sh

FROM python-base AS build
COPY --from=uv /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra api --no-install-project
COPY LICENSE THIRD-PARTY-NOTICES.md ./
COPY tachyron/ ./tachyron/
RUN uv sync --locked --no-dev --extra api --no-editable

FROM python-base
RUN useradd --uid 10001 --user-group --no-create-home tachyron \
    && install -d -m 0700 -o tachyron -g tachyron /var/lib/tachyron \
        /var/lib/tachyron/datasets /var/lib/tachyron/results
COPY --from=build /app/.venv /app/.venv
COPY container_notices.py /app/container_notices.py
RUN install -d /usr/share/doc/tachyron \
    && python /app/container_notices.py > /usr/share/doc/tachyron/python-runtime.txt \
    && /app/.venv/bin/python /app/container_notices.py > /usr/share/doc/tachyron/python-app.txt \
    && dpkg-query -W -f='${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n' \
        > /usr/share/doc/tachyron/debian-packages.tsv
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER tachyron
WORKDIR /app
CMD ["uvicorn", "tachyron.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-proxy-headers", "--timeout-graceful-shutdown", "15"]
