FROM python:3.12.10-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.12
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
RUN groupadd --gid 10001 docagent && useradd --uid 10001 --gid docagent --create-home docagent && mkdir /data /model-cache && chown docagent:docagent /data /model-cache
COPY --chown=docagent:docagent . .
USER docagent
ENV PATH="/app/.venv/bin:$PATH" DOCAGENT_STORAGE_DIR=/data HF_HOME=/model-cache API_HOST=0.0.0.0 API_PORT=8000
CMD ["python", "-m", "docagent.cli", "serve"]
