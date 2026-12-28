FROM node:22-bookworm-slim AS web-build
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/index.html web/postcss.config.js web/tailwind.config.js web/tsconfig.json web/tsconfig.contracts.json web/vite.config.ts ./
COPY web/src ./src
RUN npm run build

# Keep the integrated initializer completely out of the pure image layers.
FROM python:3.12-slim-bookworm AS panel-source
WORKDIR /source
COPY server/app ./app
RUN rm ./app/integrated_bootstrap.py ./app/integrated_stack.py ./app/integrated_first_login.py

FROM python:3.12-slim-bookworm AS panel-runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/server
COPY server/requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt \
    && groupadd --system --gid 10001 panel \
    && useradd --system --uid 10001 --gid 10001 --no-create-home panel \
    && install -d -m 0700 -o panel -g panel /app/server/data
COPY --from=panel-source /source/app ./app
COPY --from=web-build /build/web/dist /app/web/dist
USER 10001:10001
EXPOSE 8788
HEALTHCHECK --interval=15s --timeout=4s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import build_opener, ProxyHandler; build_opener(ProxyHandler({})).open('http://127.0.0.1:8788/api/health', timeout=2).close()"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8788", "--forwarded-allow-ips", ""]

# Real single-container integrated edition. Use the official architecture-matched
# binaries on the same Debian generation as the HAProxy upstream image.
FROM authelia/authelia:latest AS authelia-binary
FROM haproxy:3.2-trixie AS haproxy-binary
FROM python:3.12-slim-trixie AS integrated
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/server
COPY server/requirements.txt ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends libssl3t64 liblua5.4-0 libpcre2-8-0 libcrypt1 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --requirement requirements.txt \
    && groupadd --system --gid 10001 panel \
    && useradd --system --uid 10001 --gid 10001 --no-create-home panel \
    && groupadd --system --gid 10002 identity \
    && useradd --system --uid 10002 --gid 10002 --no-create-home identity \
    && groupadd --system --gid 10003 gateway \
    && useradd --system --uid 10003 --gid 10003 --no-create-home gateway \
    && mkdir /data && ln -s /data/panel /app/server/data
COPY --from=panel-source /source/app ./app
COPY server/app/integrated_bootstrap.py server/app/integrated_stack.py server/app/integrated_first_login.py ./app/
COPY --from=web-build /build/web/dist /app/web/dist
COPY deploy/authelia/configuration.example.yml /app/integrated/configuration.example.yml
COPY --from=authelia-binary /app/authelia /usr/local/bin/authelia
COPY --from=authelia-binary /app/LICENSE /usr/share/doc/authelia/LICENSE
COPY --from=haproxy-binary /usr/local/sbin/haproxy /usr/local/sbin/haproxy
RUN /usr/local/bin/authelia --version && /usr/local/sbin/haproxy -v
LABEL org.opencontainers.image.variant="integrated"
USER 0:0
EXPOSE 8788
HEALTHCHECK --interval=15s --timeout=7s --start-period=40s --retries=3 \
    CMD ["python", "-m", "app.integrated_stack", "health"]
CMD ["python", "-m", "app.integrated_stack", "run"]

# Keep the unqualified internal Dockerfile build compatible with existing
# Panel-only test fixtures. Public images always build an explicit target.
# Pure Panel only; requires an external OIDC provider and HTTPS proxy.
FROM panel-runtime AS clear
LABEL org.opencontainers.image.variant="clear"
