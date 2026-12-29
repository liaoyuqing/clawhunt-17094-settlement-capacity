# Harbor task environment image: Go 1.22 + PostgreSQL 16 in one container.
FROM golang:1.22-bookworm AS go
FROM postgres:16-bookworm

COPY --from=go /usr/local/go /usr/local/go
ENV PATH="/usr/local/go/bin:${PATH}" \
    GOPATH=/root/go \
    GOCACHE=/root/.cache/go-build \
    GOFLAGS=-mod=vendor \
    CGO_ENABLED=0 \
    SETTLEMENT_DSN="user=settlement dbname=settlement host=/var/run/postgresql sslmode=disable"

RUN apt-get update \
    && apt-get install -y --no-install-recommends git make python3 ca-certificates procps time \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /var/run/postgresql /logs/verifier \
    && chown postgres:postgres /var/run/postgresql \
    && su postgres -c "/usr/lib/postgresql/16/bin/initdb -D /var/lib/postgresql/data -A trust -U postgres" \
    && printf "listen_addresses = ''\nunix_socket_directories = '/var/run/postgresql'\n" >> /var/lib/postgresql/data/postgresql.conf

WORKDIR /app
COPY settlement /app
RUN go build -o /app/bin/settle ./cmd/settle \
    && chmod +x /app/scripts/start-db.sh

CMD ["sleep", "infinity"]