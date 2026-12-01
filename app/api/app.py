import atexit
import logging
import time
import uuid

import bcrypt
import psycopg
from flask import Flask, Response, g, jsonify, request
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from werkzeug.exceptions import HTTPException

import config
import metrics
from logging_setup import setup_logging
from messaging import PublishError, publisher

setup_logging(config.LOG_LEVEL)
log = logging.getLogger("api")

app = Flask(__name__)

pool = ConnectionPool(
    make_conninfo(
        host=config.DB_HOST,
        port=config.DB_PORT,
        dbname=config.DB_NAME,
        user=config.DB_USER,
        password=config.DB_PASSWORD,
        sslmode=config.DB_SSLMODE,
        application_name="bank-api",
    ),
    min_size=config.DB_POOL_MIN,
    max_size=config.DB_POOL_MAX,
    timeout=3,
    kwargs={"autocommit": True, "row_factory": dict_row, "connect_timeout": 2},
    check=ConnectionPool.check_connection,
    open=False,
)
pool.open(wait=False)
atexit.register(pool.close)


# --- helpers ------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status
        self.msg = msg


def reply(status, msg, **extra):
    return jsonify({"status": status, "msg": msg, **extra}), status


def fetch_one(sql, params=()):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchone()


def lock_accounts(conn, *usernames):
    """Lock account rows in one global order (ORDER BY username) so concurrent
    transactions, including the transfer-worker, never deadlock each other."""
    rows = conn.execute(
        "SELECT username, own, debt FROM users WHERE username = ANY(%s) ORDER BY username FOR UPDATE",
        (list(set(usernames)),),
    ).fetchall()
    return {row["username"]: row for row in rows}


def json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "Request body must be a JSON object")
    return data


def get_str(data, key, max_len=64):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ApiError(400, f"'{key}' must be a non-empty string up to {max_len} characters")
    return value


def get_amount(data):
    value = data.get("amount")
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, "'amount' must be an integer")
    if value <= 0:
        raise ApiError(400, "The money amount entered must be positive!")
    if value > config.MAX_AMOUNT:
        raise ApiError(400, f"The amount must not exceed {config.MAX_AMOUNT}")
    return value


def authenticate(data):
    username = get_str(data, "username")
    password = get_str(data, "password", max_len=128)
    row = fetch_one("SELECT password FROM users WHERE username = %s", (username,))
    if row is None:
        raise ApiError(401, "Invalid username")
    hashed = row["password"]
    # The BANK account has no password and can never sign in
    if hashed is None or not bcrypt.checkpw(password.encode("utf8"), bytes(hashed)):
        raise ApiError(401, "Invalid password")
    return username


# --- request lifecycle ----------------------------------------------------------


@app.before_request
def start_request():
    g.started = time.perf_counter()
    request_id = request.headers.get("X-Request-ID", "")
    g.request_id = request_id if 0 < len(request_id) <= 128 else uuid.uuid4().hex


@app.after_request
def finish_request(response):
    response.headers["X-Request-ID"] = g.request_id
    endpoint = request.url_rule.rule if request.url_rule else "unmatched"
    metrics.HTTP_REQUESTS.labels(request.method, endpoint, str(response.status_code)).inc()
    metrics.HTTP_LATENCY.labels(endpoint).observe(time.perf_counter() - g.started)
    return response


@app.errorhandler(ApiError)
def handle_api_error(exc):
    return reply(exc.status, exc.msg)


@app.errorhandler(PoolTimeout)
@app.errorhandler(psycopg.OperationalError)
def handle_db_unavailable(exc):
    log.error("database unavailable", extra={"fields": {"error": repr(exc)}})
    return reply(503, "Database is unavailable, try again later")


@app.errorhandler(HTTPException)
def handle_http_error(exc):
    return reply(exc.code, exc.name)


@app.errorhandler(Exception)
def handle_unexpected(exc):
    log.exception("unhandled error")
    return reply(500, "Internal server error")


# --- probes and metrics (not routed by the public proxy) -------------------------


@app.get("/livez")
def livez():
    # Process is up and serving HTTP. No dependency checks: a database outage
    # must not make the orchestrator restart every API instance.
    return {"status": "ok"}, 200


@app.get("/readyz")
@app.get("/api/health")  # kept for the AWS ALB health check
def readyz():
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except (psycopg.Error, PoolTimeout):
        return {"status": "error", "database": "unavailable"}, 503
    return {"status": "ok"}, 200


@app.get("/metrics")
def prometheus_metrics():
    payload, content_type = metrics.render()
    return Response(payload, content_type=content_type)


# --- accounts -------------------------------------------------------------------


@app.post("/api/register")
def register():
    data = json_body()
    username = get_str(data, "username")
    password = get_str(data, "password", max_len=128)
    hashed = bcrypt.hashpw(password.encode("utf8"), bcrypt.gensalt())
    row = fetch_one(
        "INSERT INTO users (username, password, own, debt) VALUES (%s, %s, 0, 0) "
        "ON CONFLICT (username) DO NOTHING RETURNING username",
        (username, hashed),
    )
    if row is None:
        return reply(409, "Invalid username")
    return reply(200, "You successfully signed up for the API")


@app.post("/api/balance")
def balance():
    username = authenticate(json_body())
    row = fetch_one(
        'SELECT username AS "Username", own AS "Own", debt AS "Debt" FROM users WHERE username = %s',
        (username,),
    )
    return jsonify(row)


@app.post("/api/add")
def add():
    data = json_body()
    username = authenticate(data)
    amount = get_amount(data)
    if amount <= config.FEE:
        raise ApiError(400, f"The amount must be greater than the bank fee ({config.FEE})")

    with pool.connection() as conn, conn.transaction():
        lock_accounts(conn, username, config.BANK_ACCOUNT)
        conn.execute("UPDATE users SET own = own + %s WHERE username = %s", (amount - config.FEE, username))
        conn.execute("UPDATE users SET own = own + %s WHERE username = %s", (config.FEE, config.BANK_ACCOUNT))
    return reply(200, "Amount added successfully to account")


@app.post("/api/take_loan")
def take_loan():
    data = json_body()
    username = authenticate(data)
    amount = get_amount(data)
    fetch_one(
        "UPDATE users SET own = own + %s, debt = debt + %s WHERE username = %s RETURNING username",
        (amount, amount, username),
    )
    return reply(200, "Loan added successfully!")


@app.post("/api/pay_loan")
def pay_loan():
    data = json_body()
    username = authenticate(data)
    amount = get_amount(data)
    # Check and update in one statement: no window for a concurrent request
    row = fetch_one(
        "UPDATE users SET own = own - %s, debt = debt - %s "
        "WHERE username = %s AND own >= %s AND debt >= %s RETURNING username",
        (amount, amount, username, amount, amount),
    )
    if row is None:
        account = fetch_one("SELECT own, debt FROM users WHERE username = %s", (username,))
        if account["own"] < amount:
            return reply(400, "You don`t have enough money to pay the loan!")
        return reply(400, "The amount is greater than your debt")
    return reply(200, "Loan paid successfully!")


# --- transfers (asynchronous: executed by transfer-worker) -------------------------

TRANSFER_COLUMNS = "id::text AS transfer_id, from_user, to_user, amount, fee, status, failure_reason"


@app.post("/api/transfer")
def transfer():
    data = json_body()
    username = authenticate(data)
    amount = get_amount(data)
    to = get_str(data, "to")
    if to == username:
        raise ApiError(400, "You cannot transfer money to yourself")
    if amount <= config.FEE:
        raise ApiError(400, f"The amount must be greater than the bank fee ({config.FEE})")

    # Clients send Idempotency-Key so a retried request never creates a second transfer
    key = request.headers.get("Idempotency-Key", "").strip() or str(uuid.uuid4())
    if len(key) > 128:
        raise ApiError(400, "Idempotency-Key must be up to 128 characters")

    with pool.connection() as conn:
        receiver = conn.execute("SELECT 1 FROM users WHERE username = %s", (to,)).fetchone()
        if receiver is None:
            metrics.TRANSFERS_REQUESTED.labels("rejected").inc()
            raise ApiError(404, "Receiver username is invalid")

        existing = conn.execute(
            f"SELECT {TRANSFER_COLUMNS} FROM transfers WHERE from_user = %s AND idempotency_key = %s",
            (username, key),
        ).fetchone()

        if existing is None:
            # Fast feedback only; the worker re-checks the balance under a row lock
            own = conn.execute("SELECT own FROM users WHERE username = %s", (username,)).fetchone()["own"]
            if own < amount:
                metrics.TRANSFERS_REQUESTED.labels("rejected").inc()
                raise ApiError(400, "You`re out of money, please add or take a loan")
            row = conn.execute(
                "INSERT INTO transfers (idempotency_key, from_user, to_user, amount, fee) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (from_user, idempotency_key) DO NOTHING "
                f"RETURNING {TRANSFER_COLUMNS}",
                (key, username, to, amount, config.FEE),
            ).fetchone()
            created = row is not None
            if not created:  # lost a race with an identical concurrent request
                row = conn.execute(
                    f"SELECT {TRANSFER_COLUMNS} FROM transfers WHERE from_user = %s AND idempotency_key = %s",
                    (username, key),
                ).fetchone()
        else:
            row, created = existing, False

    if not created and (row["to_user"] != to or row["amount"] != amount):
        raise ApiError(422, "This Idempotency-Key was already used for a different transfer")

    # Publish while pending, also for a repeated request: that re-queues a transfer
    # whose first publish failed. The worker ignores transfers that are already done.
    if row["status"] == "pending":
        try:
            publisher.publish(
                config.TRANSFER_ROUTING_KEY,
                {"transfer_id": row["transfer_id"]},
                message_id=row["transfer_id"],
                correlation_id=g.request_id,
            )
        except PublishError as exc:
            metrics.TRANSFERS_REQUESTED.labels("publish_failed").inc()
            log.error("transfer not queued", extra={"fields": {"transfer_id": row["transfer_id"], "error": str(exc)}})
            return reply(
                503,
                "Transfer is saved but could not be queued. Retry with the same Idempotency-Key.",
                transfer_id=row["transfer_id"],
                transfer_status="pending",
            )

    metrics.TRANSFERS_REQUESTED.labels("accepted" if created else "duplicate").inc()
    log.info(
        "transfer accepted",
        extra={"fields": {"transfer_id": row["transfer_id"], "from": username, "to": to, "amount": amount, "created": created}},
    )
    return reply(
        202,
        "Transfer accepted" if created else "Transfer already submitted",
        transfer_id=row["transfer_id"],
        transfer_status=row["status"],
    )


@app.post("/api/transfer_status")
def transfer_status():
    data = json_body()
    username = authenticate(data)
    transfer_id = get_str(data, "transfer_id")
    try:
        uuid.UUID(transfer_id)
    except ValueError:
        raise ApiError(400, "'transfer_id' must be a UUID") from None

    row = fetch_one(
        f"SELECT {TRANSFER_COLUMNS}, created_at, updated_at FROM transfers "
        "WHERE id = %s AND (from_user = %s OR to_user = %s)",
        (transfer_id, username, username),
    )
    if row is None:
        raise ApiError(404, "Transfer not found")
    return reply(
        200,
        row["status"],
        transfer_id=row["transfer_id"],
        transfer_status=row["status"],
        reason=row["failure_reason"],
        from_user=row["from_user"],
        to_user=row["to_user"],
        amount=row["amount"],
        fee=row["fee"],
        created_at=row["created_at"].isoformat(),
        updated_at=row["updated_at"].isoformat(),
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
