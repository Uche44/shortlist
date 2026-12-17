# One image for the API, the worker and the milestone 1 script; only the command differs.
FROM python:3.13.11-slim-bookworm AS base
COPY --from=ghcr.io/astral-sh/uv:0.12.22 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
ENV PATH=/opt/venv/bin:$PATH
ARG UID=1000
RUN useradd --uid ${UID} --create-home app && mkdir -p /app/private && chown app /app/private
USER app
EXPOSE 8000
CMD ["uvicorn", "shortlist.server:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]

# Tests: same image plus dev dependencies.
FROM base AS test
USER root
RUN uv sync --frozen
COPY tests ./tests
COPY examples ./examples
USER app
CMD ["pytest", "-q", "-p", "no:cacheprovider"]
