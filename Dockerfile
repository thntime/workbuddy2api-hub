# Stage 1: Build the local Go/uTLS ClientHello bridge
FROM golang:1.25-alpine AS tls-bridge
WORKDIR /src
COPY tools/wb-tls-bridge/go.mod tools/wb-tls-bridge/go.sum* tools/wb-tls-bridge/main.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /wb-tls-bridge .

# Go gateway and managed panel for Linux images (amd64 and arm64). Cross-compile
# on the builder so the gateway build itself needs no target emulation.
FROM --platform=$BUILDPLATFORM golang:1.24-alpine AS gateway
ARG TARGETOS
ARG TARGETARCH
ARG GOPROXY=https://goproxy.cn,direct
ENV GOPROXY=${GOPROXY}
WORKDIR /src
COPY gateway/go.mod gateway/go.sum ./
RUN go mod download
COPY gateway/internal/ ./internal/
COPY gateway/cmd/wb-gateway/*.go ./cmd/wb-gateway/
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build \
    -trimpath -ldflags="-s -w" -o /wb-gateway ./cmd/wb-gateway

# WorkBuddy Multi-Account Reverse Proxy Gateway
FROM python:3.12-slim

# Set environment
ENV PYTHONUNBUFFERED=1     HOST=0.0.0.0     PORT=8788     API_KEY=     TZ=Asia/Shanghai

WORKDIR /app

# Debian timezone & certs
RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates &&     ln -snf /usr/share/zoneinfo/${TZ} /etc/localtime &&     echo "${TZ}" > /etc/timezone &&     rm -rf /var/lib/apt/lists/*

# Copy application files. The gateway itself uses only the standard library;
# PyYAML is installed below solely for the optional subscription bridge.
COPY backend/wb_*.py frontend/dashboard.html ./
COPY frontend/web/ ./web/
COPY backend/wb_webgateway/ ./wb_webgateway/
COPY backend/wb_quwork/ ./wb_quwork/
COPY docker-entrypoint.sh /app/
COPY --from=gateway /wb-gateway /app/bin/wb-gateway
COPY --from=tls-bridge /wb-tls-bridge /app/bin/wb-tls-bridge
COPY tools/wb-tls-bridge/README.md /app/licenses/wb-tls-bridge/README.md
COPY tools/wb-tls-bridge/licenses/ /app/licenses/wb-tls-bridge/

# The subscription bridge writes config.yaml for a mihomo instance that must
# run on the host (or in another container). Persist its data and mount the
# rendered config into that instance; see docs/SUBBRIDGE.md.
# Playwright + Chromium + system dependencies are installed at image build time.
# Never pip-install a browser stack at runtime.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN pip install --no-cache-dir PyYAML==6.0.3 playwright==1.62.0 &&     python -m playwright install --with-deps chromium &&     rm -rf /var/lib/apt/lists/*

# Create data directories
RUN mkdir -p /app/accounts /app/usage /app/subbridge-data

# Keep the existing volume layout. Do not shadow a previous bridge volume
# with an empty Compose bind mount during an image upgrade.
VOLUME ["/app/accounts", "/app/usage", "/app/subbridge-data"]

EXPOSE 8788

# Health probe for docker / orchestrators: /health always answers 200 and
# only exposes account identity to an authorised caller. The URL follows
# PORT so a remapped container still reports healthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import http.client,os; c=http.client.HTTPConnection('127.0.0.1',int(os.getenv('PORT','8788')),timeout=3); c.request('GET','/health'); raise SystemExit(c.getresponse().status != 200)"]

CMD ["sh", "/app/docker-entrypoint.sh"]
