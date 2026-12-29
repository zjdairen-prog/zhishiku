FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_DEFAULT_TIMEOUT=100
WORKDIR /opt/oh
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY backend/pyproject.toml /opt/oh/
RUN python -c "import tomllib; print(*tomllib.load(open('pyproject.toml','rb'))['project']['dependencies'],sep='\\n')" > /tmp/api.txt \
    && pip install --no-cache-dir -r /tmp/api.txt 'rapidocr-onnxruntime>=1.4,<2' 'onnxruntime>=1.19,<2' \
    && pip check

FROM runtime AS vector
RUN pip install --no-cache-dir --no-deps --index-url https://download.pytorch.org/whl/cpu 'torch==2.9.1+cpu' \
    && pip install --no-cache-dir 'sentence-transformers==5.1.2' 'transformers>=4.52,<5' \
    && pip check
COPY backend/src/ ./src/
ENV PYTHONPATH=/opt/oh/src HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
CMD ["python","-m","uvicorn","occupational_health.services.embedding.server:app","--host","0.0.0.0","--port","8001"]

FROM runtime AS app
COPY --from=web /web/dist/ ./web/
COPY backend/src/ ./src/
COPY backend/alembic/ ./alembic/
COPY backend/alembic.ini LICENSE ./
COPY deploy/scripts/bootstrap_admin.py deploy/scripts/check_index_alignment.py ./tools/
COPY deploy/release/repair_extraction.py deploy/release/ocr_fixes.json ./tools/
COPY deploy/release/official_web.py deploy/release/native_grid.py deploy/release/grading_grid.py ./tools/
COPY deploy/release/apply_reviews.py deploy/release/sync_library.py deploy/release/release_library.py ./tools/
COPY deploy/release/ops.py deploy/release/cold.py deploy/release/seed.py ./tools/
ENV PYTHONPATH=/opt/oh/src
CMD ["python","-m","uvicorn","occupational_health.api.main:app","--host","0.0.0.0","--port","8000"]
