# Bank apps: developer handoff for DevOps

Application code only. Dockerfiles, Compose, proxy, RabbitMQ definitions,
monitoring and CI are the DevOps part and are not here on purpose.
`aws_project/` is untouched: its API still runs synchronously in AWS.

Three independent services, one language (Python 3.13). Each has its own
`requirements.txt`, its own image and its own version: changing one never
requires rebuilding another. They share no code; they only share the message
format in RabbitMQ and the database schema.

```
browser ─► proxy ─┬─ /       ─► frontend (static index.html)
                  └─ /api/*  ─► api ──► PostgreSQL
                                 │  POST /api/transfer: row "pending" + message
                                 ▼
                     RabbitMQ  bank.events  "transfer.requested"
                                 ▼
                     transfer-worker ──► PostgreSQL (locked transaction)
                                 │  "notification.transfer.completed|failed"
                                 ▼
                     notifier ──► SMTP (Mailpit)
```

| Service | Dir | Start command | Port | Liveness | Readiness | Metrics |
|---|---|---|---|---|---|---|
| api | `api/` | `gunicorn -c gunicorn.conf.py app:app` | 5000 | `/livez` | `/readyz` (DB) | `/metrics` |
| migrate (one-off, api image) | `api/` | `python migrate.py` | — | — | — | — |
| transfer-worker | `transfer-worker/` | `python main.py` | 8080 | `/livez` | `/readyz` (RabbitMQ + DB) | `/metrics` |
| notifier | `notifier/` | `python main.py` | 8080 | `/livez` | `/readyz` (RabbitMQ) | `/metrics` |
| admin | `admin/` | `gunicorn -c gunicorn.conf.py app:app` | 8000 | `/livez` | `/readyz` (DB) | — |
| frontend | `frontend/` | static files | — | — | — | — |

Only `/api/*` and the frontend should be reachable from outside. Probes and
metrics are for the orchestrator and Prometheus.

Workers handle one message at a time. To process more, run more replicas.

## Configuration

Every setting can be passed as a file: if `NAME_FILE` is set, the value is read
from that path (Compose secrets, Kubernetes Secret volumes).

**PostgreSQL** (api, migrate, transfer-worker)

| Variable | Default | |
|---|---|---|
| `DB_HOST` | — | required |
| `DB_PORT` | `5432` | |
| `DB_NAME` | `bankapi` | |
| `DB_USER` | — | required |
| `DB_PASSWORD` | — | required |
| `DB_SSLMODE` | `require` | `disable` for a local container |
| `DB_POOL_MIN` / `DB_POOL_MAX` | `1` / `5` | api only, per gunicorn process |

**RabbitMQ** (api, transfer-worker, notifier)

| Variable | Default | |
|---|---|---|
| `RABBITMQ_HOST` | `rabbitmq` | |
| `RABBITMQ_PORT` | `5672` | |
| `RABBITMQ_VHOST` | `/` | |
| `RABBITMQ_USER` | api: `guest` | required for the workers; create one user per service |
| `RABBITMQ_PASSWORD` | api: `guest` | same |

**api**

| Variable | Default | |
|---|---|---|
| `PORT` | `5000` | |
| `WEB_CONCURRENCY` | `2` | gunicorn processes |
| `GUNICORN_THREADS` | `4` | threads per process (keep `DB_POOL_MAX` ≥ threads) |
| `GRACEFUL_TIMEOUT` | `20` | seconds to finish requests after SIGTERM |
| `TRANSFER_FEE` | `1` | |
| `EVENTS_EXCHANGE` / `TRANSFER_ROUTING_KEY` | `bank.events` / `transfer.requested` | |
| `LOG_LEVEL` | `INFO` | |

**transfer-worker**

| Variable | Default | |
|---|---|---|
| `TRANSFERS_QUEUE` | `transfers` | |
| `EVENTS_EXCHANGE` | `bank.events` | notifications are published here |
| `DLX_EXCHANGE` | `bank.dlx` | |
| `MAX_RETRIES` | `5` | attempts before the DLQ |
| `HTTP_PORT` | `8080` | probes + metrics |
| `LOG_LEVEL` | `INFO` | |

**notifier**

| Variable | Default | |
|---|---|---|
| `NOTIFICATIONS_QUEUE` | `notifications` | |
| `DLX_EXCHANGE` | `bank.dlx` | |
| `MAX_RETRIES` | `5` | |
| `SMTP_HOST` / `SMTP_PORT` | `mailpit` / `1025` | |
| `SMTP_USER` / `SMTP_PASSWORD` | empty | login only if `SMTP_USER` is set |
| `SMTP_STARTTLS` | `false` | |
| `MAIL_FROM` | `noreply@bank.local` | |
| `MAIL_DOMAIN` | `bank.local` | mail goes to `<username>@MAIL_DOMAIN` |
| `HTTP_PORT` | `8080` | |
| `LOG_LEVEL` | `INFO` | |

**admin**

| Variable | Default | |
|---|---|---|
| `ADMIN_USER` / `ADMIN_PASSWORD` | — | required: HTTP Basic login |
| `DB_*` | as above | use the read-only `bank_admin` user (below) |
| `RABBITMQ_*` | as above | user with write on `bank.events` only |
| `STUCK_AFTER_SECONDS` | `60` | pending longer than this = stuck |
| `PORT` / `WEB_CONCURRENCY` | `8000` / `2` | |

A missing required setting stops the service at start with
`Missing required setting: NAME (or NAME_FILE)`.

## Shutdown

All services stop cleanly on SIGTERM. The workers finish the message they are
processing (at most a few seconds: DB statement timeout 10 s, SMTP timeout
10 s) and give unprocessed prefetched messages back to the queue. The api
finishes requests within `GRACEFUL_TIMEOUT`. Keep the stop grace period above
that (Compose `stop_grace_period: 30s`; the Kubernetes default 30 s is fine).

Run the Python process as PID 1 directly (exec form `CMD ["python", "main.py"]`),
not through a shell, or SIGTERM never reaches it.

## RabbitMQ topology (must exist before the services start)

The apps declare nothing: topology is broker configuration (definitions.json).
Publishes are `mandatory`: a message with no bound queue is an error (the api
answers 503, the workers retry), never silently dropped.

| Exchange | Type |
|---|---|
| `bank.events` | topic, durable |
| `bank.retry` | topic, durable |
| `bank.dlx` | topic, durable |

| Queue | Bound to | Routing key | Arguments |
|---|---|---|---|
| `transfers` | `bank.events` | `transfer.requested` | `x-queue-type: quorum`, `x-dead-letter-exchange: bank.retry` |
| `transfers.retry` | `bank.retry` | `transfer.requested` | `x-queue-type: quorum`, `x-message-ttl: 5000`, `x-dead-letter-exchange: bank.events` |
| `transfers.dlq` | `bank.dlx` | `transfer.requested` | `x-queue-type: quorum` |
| `notifications` | `bank.events` | `notification.#` | `x-queue-type: quorum`, `x-dead-letter-exchange: bank.retry` |
| `notifications.retry` | `bank.retry` | `notification.#` | `x-queue-type: quorum`, `x-message-ttl: 10000`, `x-dead-letter-exchange: bank.events` |
| `notifications.dlq` | `bank.dlx` | `notification.#` | `x-queue-type: quorum` |

How retries work: a worker rejects a message without requeue → the queue
dead-letters it to `bank.retry` → it waits in `*.retry` for the TTL → expires
back to `bank.events` → the original queue. The worker counts attempts from
the `x-death` header; after `MAX_RETRIES` it publishes the message to `bank.dlx`
itself, with headers `x-last-error` and `x-failed-at`.

Recommended on `transfers` and `notifications`: `x-dead-letter-strategy:
at-least-once` + `x-overflow: reject-publish`, otherwise quorum queues
dead-letter at-most-once and a broker failure during a retry can drop a message.

Users: `api` writes to `bank.events`; `transfer-worker` reads `transfers` and
writes to `bank.events` and `bank.dlx`; `notifier` reads `notifications` and
writes to `bank.dlx`. Grant nothing else.

Messages (JSON, persistent):

- `transfer.requested`: `{"transfer_id": "<uuid>"}`, `message_id` = transfer id,
  `correlation_id` = the API's `X-Request-ID`
- `notification.transfer.completed|failed`: `event, transfer_id, from, to,
  amount, fee, status, reason, occurred_at`

## Database and migrations

Run `python migrate.py` (api image) once per deploy, before api and worker
start: a Compose service with `service_completed_successfully`, later a
Kubernetes Job. It applies only new files from `migrations/`, records them in
`schema_migrations`, runs each file in a transaction and takes an advisory lock,
so parallel runs are safe. Non-zero exit code on failure.

## Admin panel (internal, behind the VPN)

Pages: dashboard (users, money in the system, fees, transfers by status, stuck
count), users with search, transfers with filters, and one action: re-queue a
stuck `pending` transfer (safe: the worker skips transfers already done).
Every re-queue is logged with the admin name.

Access is layered:

1. **Network:** never publish the admin to the internet. Reach it only through
   the VPN, e.g. publish the port on the VPN interface address only
   (`10.8.0.1:8443:8000`, not `8443:8000`, because Docker's published ports
   bypass the host firewall), or a proxy server block with
   `allow 10.8.0.0/24; deny all;`.
2. **Login:** HTTP Basic auth (`ADMIN_USER` / `ADMIN_PASSWORD`). Use TLS in
   front of it: Basic auth sends the password with every request.
3. **Database:** a read-only user. The admin cannot change balances even if
   it is compromised:

   ```sql
   CREATE ROLE bank_admin LOGIN PASSWORD '...';
   GRANT CONNECT ON DATABASE bankapi TO bank_admin;
   GRANT USAGE ON SCHEMA public TO bank_admin;
   GRANT SELECT ON users, transfers TO bank_admin;
   ```

The page header shows the IP the admin sees you from: through the VPN it
should be your VPN address, which is a quick check that the traffic really
goes through the tunnel. A proxy in front must pass `Host`
(`proxy_set_header Host $host;`) and `X-Real-IP`. Forms are protected against
CSRF by checking that a POST comes from the admin's own page (`Origin`).

## Build notes

All three: `pip install -r requirements.txt` in a builder stage, copy the
installed packages and the `.py` files into a slim runtime. No compilers are
needed at runtime (`psycopg-binary` ships its own libpq).

- **api**: do not use gunicorn `--preload`: the app opens connections at
  import. gunicorn writes only to `/dev/shm` (worker heartbeat files and
  Prometheus multiprocess files), so a read-only root filesystem works.
- **transfer-worker, notifier**: write nothing to disk; read-only root
  filesystem works without any tmpfs.

## Behaviour worth knowing

- Transfers are asynchronous: `POST /api/transfer` answers `202` with
  `transfer_id`; `POST /api/transfer_status` returns `pending | completed | failed`.
  The frontend polls it.
- `Idempotency-Key` header: the same key from the same user returns the same
  transfer instead of creating a new one. The frontend reuses the key when it
  retries after a network error or 5xx.
- The worker locks the transfer and the account rows (`FOR UPDATE`, ordered by
  username, same order as the API) and skips transfers that are already done,
  so duplicates and parallel workers cannot double-spend.
- Database constraints forbid negative balances and debts.
- The api's readiness does not depend on RabbitMQ: without the broker the api
  still serves balances and answers 503 only for new transfers.
- The notifier's readiness does not depend on SMTP: while SMTP is down,
  messages wait in the retry queue.
- Logs are JSON on stdout in all services.

## Known limitations (next steps)

- Dual write: the api commits the transfer row and then publishes. If the
  process dies in between, the transfer stays `pending` until the client
  retries with the same key. The production fix is the transactional outbox
  pattern. Meanwhile, alert on `transfers` rows in `pending` older than a minute.
- Notifications are at-least-once: a repeated event can send an e-mail twice.
- pika 1.5 marks `BlockingConnection` as deprecated (removal in pika 2.0). The
  workers use it because it is the simplest correct consumer; the warning is
  silenced in code. Switch to `pika.Connection` when moving to pika 2.0.
- Every request sends the password and is checked with bcrypt (slow on
  purpose): CPU-heavy under load. Token auth is out of scope.

## Consistency test

`tools/loadtest.py` (standard library only) creates users, fires concurrent
transfers with duplicate keys, waits for the workers and checks that no money
appeared or vanished:

```
python3 tools/loadtest.py --url https://localhost --cacert "$(mkcert -CAROOT)/rootCA.pem" \
  --users 20 --transfers 1000 --concurrency 50
```
