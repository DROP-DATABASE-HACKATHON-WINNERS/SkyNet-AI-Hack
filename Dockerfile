FROM docker.io/library/node:20-alpine AS frontend
WORKDIR /src
COPY . .
RUN mkdir -p /build-output \
    && if [ -f frontend/package.json ]; then \
        cd frontend \
        && if [ -f package-lock.json ] || [ -f npm-shrinkwrap.json ]; then npm ci; else npm install; fi \
        && npm run build \
        && test -f dist/index.html \
        && mv dist /build-output/static; \
    fi

FROM docker.io/library/python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app app \
    && chown app:app /app
COPY --chown=10001:10001 . .
COPY --from=frontend --chown=10001:10001 /build-output/ /app/

USER app
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
