FROM docker.io/library/node:20-alpine AS frontend
WORKDIR /src
COPY frontend frontend
RUN mkdir -p /build-output \
    && if [ -f frontend/package.json ]; then \
        cd frontend \
        && if [ -f package-lock.json ] || [ -f npm-shrinkwrap.json ]; then npm ci; else npm install; fi \
        && npm run build \
        && test -f dist/index.html \
        && mv dist /build-output/static; \
    fi

FROM docker.io/library/python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app app \
    && chown app:app /app
RUN mkdir -p /app/data /home/app/.cache && chown -R app:app /app/data /home/app/.cache

FROM runtime AS app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY --chown=10001:10001 . .
COPY --from=frontend --chown=10001:10001 /build-output/ /app/
USER app
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS audio
COPY requirements-audio.txt .
ARG INSTALL_HUBERT=0
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements-audio.txt
RUN if [ "$INSTALL_HUBERT" = "1" ]; then pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir "transformers>=4.42,<5"; fi
COPY core core
COPY pipelines pipelines
COPY experiments/block2 experiments/block2
USER app
CMD ["python", "-m", "pipelines.worker"]

FROM runtime AS final_audio
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY requirements-block1.txt .
RUN pip install --no-cache-dir -r requirements-block1.txt "transformers==5.24.1"
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.11/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.11/site-packages/nvidia/cudnn/lib
COPY core core
COPY experiments/block2 experiments/block2
COPY pipelines pipelines
USER app

FROM nginx:stable-alpine AS web
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=frontend /build-output/static/ /usr/share/nginx/html/

FROM app AS default
