# One image for the API and the UI. No secrets are copied in: keys arrive as runtime
# environment variables (see docker-compose.yml). Build: docker compose build

# ---- build stage: dependencies and the embedding model --------------------------------------
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first: this layer is rebuilt only when pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable

COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# Bake the embedding model into the image (about 450 MB), so no start ever downloads it.
# The model name comes from the app's own config, never from this file.
ENV HF_HOME=/opt/hf
RUN /app/.venv/bin/python -c "\
from deposit_assistant.config import get_settings; \
from sentence_transformers import SentenceTransformer; \
SentenceTransformer(get_settings().embedding_model)"

# ---- run stage -------------------------------------------------------------------------------
FROM python:3.12-slim
# A fixed non-root user. It owns the model cache and /data (the volume is created from it).
RUN useradd --system --uid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir /data \
    && chown app:app /data

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    GRADIO_ANALYTICS_ENABLED=False \
    DB_PATH=/data/demo_bank.db \
    CHROMA_PATH=/data/chroma \
    API_HOST=0.0.0.0 \
    UI_HOST=0.0.0.0

WORKDIR /app
COPY --from=build --chown=app:app /app/.venv /app/.venv
COPY --from=build --chown=app:app /opt/hf /opt/hf
# seed.py and the documents are read at first start only (deposit_assistant.bootstrap).
COPY --chown=app:app data/seed.py ./data/seed.py
COPY --chown=app:app data/docs ./data/docs

USER app
EXPOSE 8000 7860
CMD ["python", "-m", "deposit_assistant.api"]
