FROM node:22-bookworm-slim AS web-build
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/index.html web/postcss.config.js web/tailwind.config.js web/tsconfig.json web/tsconfig.contracts.json web/vite.config.ts ./
COPY web/src ./src
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/server
COPY server/requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt \
    && groupadd --system --gid 10001 panel \
    && useradd --system --uid 10001 --gid 10001 --no-create-home panel \
    && install -d -m 0700 -o panel -g panel /app/server/data
COPY server/app ./app
COPY deploy/authelia/configuration.example.yml /app/integrated/configuration.example.yml
COPY --from=web-build /build/web/dist /app/web/dist
USER 10001:10001
EXPOSE 8788
HEALTHCHECK --interval=15s --timeout=4s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import build_opener, ProxyHandler; build_opener(ProxyHandler({})).open('http://127.0.0.1:8788/api/health', timeout=2).close()"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8788", "--forwarded-allow-ips", ""]
