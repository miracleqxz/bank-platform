"""Bank admin panel: an internal page for the support team.

  /            totals: users, money in the system, transfers by status
  /users       accounts and balances (search by username)
  /transfers   latest transfers (filter by status, user, stuck)
  POST /transfers/<id>/requeue   send a stuck "pending" transfer to the worker again

Reachable only through the VPN (network level) and protected with a login
(Basic auth). Reads the database with a read-only user.
"""

import hmac
import json
import logging
import sys
import uuid
from datetime import UTC, datetime
from urllib.parse import urlparse

import psycopg
from flask import Flask, Response, abort, redirect, render_template, request, url_for
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

import config
from messaging import PublishError, publish_transfer


# --- logging (JSON to stdout) ---------------------------------------------------------
class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        entry.update(getattr(record, "fields", {}))
        return json.dumps(entry, default=str)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
logging.basicConfig(level=config.LOG_LEVEL, handlers=[handler], force=True)
log = logging.getLogger("admin")

app = Flask(__name__)

pool = ConnectionPool(
    make_conninfo(
        host=config.DB_HOST,
        port=config.DB_PORT,
        dbname=config.DB_NAME,
        user=config.DB_USER,
        password=config.DB_PASSWORD,
        sslmode=config.DB_SSLMODE,
        application_name="bank-admin",
        connect_timeout=5,
    ),
    min_size=1,
    max_size=4,
    kwargs={"autocommit": True, "row_factory": dict_row},
    check=ConnectionPool.check_connection,
    open=False,
)
pool.open(wait=False)

TRANSFER_STATUSES = ("pending", "completed", "failed")


def query(sql, params=()):
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def query_one(sql, params=()):
    rows = query(sql, params)
    return rows[0] if rows else None


# --- security: login + protection of POST forms -----------------------------------------


def same_bytes(a, b):
    return hmac.compare_digest(a.encode(), b.encode())  # constant time: no timing attacks


@app.before_request
def require_login():
    if request.path in ("/livez", "/readyz"):
        return None  # probes come from the orchestrator, without a password

    auth = request.authorization
    logged_in = (
        auth is not None
        and auth.type == "basic"
        and same_bytes(auth.username or "", config.ADMIN_USER)
        and same_bytes(auth.password or "", config.ADMIN_PASSWORD)
    )
    if not logged_in:
        return Response("Login required\n", 401, {"WWW-Authenticate": 'Basic realm="bank-admin"'})

    # The browser sends the Basic-auth password with every request, even with a
    # form submitted from another site (CSRF). A POST must come from our own page.
    if request.method == "POST":
        source = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if urlparse(source).netloc != request.host:
            log.warning("POST from a foreign page rejected", extra={"fields": {"source": source}})
            abort(403)
    return None


@app.context_processor
def page_info():
    # Shown in the page header: which IP the admin sees you from.
    # Through the VPN this is your VPN address (e.g. 10.8.0.2).
    # Informational only: never use these headers for access decisions.
    client_ip = (
        request.headers.get("X-Real-IP")
        or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or request.remote_addr
    )
    return {"client_ip": client_ip, "admin_user": config.ADMIN_USER}


@app.errorhandler(PoolTimeout)
@app.errorhandler(psycopg.OperationalError)
def database_unavailable(error):
    log.error("database unavailable", extra={"fields": {"error": repr(error)}})
    return Response("Database is unavailable\n", 503)


# --- probes ------------------------------------------------------------------------------


@app.get("/livez")
def livez():
    return "ok\n"


@app.get("/readyz")
def readyz():
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except (psycopg.Error, PoolTimeout):
        return "database unavailable\n", 503
    return "ok\n"


# --- pages -------------------------------------------------------------------------------


@app.get("/")
def dashboard():
    totals = query_one(
        "SELECT count(*) AS users, coalesce(sum(own), 0) AS money, coalesce(sum(debt), 0) AS debt "
        "FROM users WHERE username <> 'BANK'"
    )
    bank = query_one("SELECT own FROM users WHERE username = 'BANK'")
    by_status = {row["status"]: row["count"] for row in query("SELECT status, count(*) FROM transfers GROUP BY status")}
    stuck = query_one(
        "SELECT count(*) FROM transfers WHERE status = 'pending' AND created_at < now() - make_interval(secs => %s)",
        (config.STUCK_AFTER_SECONDS,),
    )["count"]
    return render_template(
        "dashboard.html",
        totals=totals,
        fees=bank["own"] if bank else 0,
        by_status={status: by_status.get(status, 0) for status in TRANSFER_STATUSES},
        stuck=stuck,
        stuck_after=config.STUCK_AFTER_SECONDS,
    )


@app.get("/users")
def users():
    search = request.args.get("q", "").strip()
    rows = query(
        "SELECT username, own, debt FROM users WHERE username ILIKE %s ORDER BY username LIMIT 200",
        (f"%{search}%",),
    )
    return render_template("users.html", rows=rows, search=search)


@app.get("/transfers")
def transfers():
    status = request.args.get("status", "")
    user = request.args.get("user", "").strip()
    only_stuck = request.args.get("stuck") == "1"

    conditions, params = [], []
    if status in TRANSFER_STATUSES:
        conditions.append("status = %s")
        params.append(status)
    if user:
        conditions.append("(from_user = %s OR to_user = %s)")
        params += [user, user]
    if only_stuck:
        conditions.append("status = 'pending' AND created_at < now() - make_interval(secs => %s)")
        params.append(config.STUCK_AFTER_SECONDS)
    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    rows = query(
        "SELECT id::text AS id, from_user, to_user, amount, fee, status, failure_reason, created_at, "
        "       status = 'pending' AND created_at < now() - make_interval(secs => %s) AS stuck "
        f"FROM transfers {where} ORDER BY created_at DESC LIMIT 200",
        [config.STUCK_AFTER_SECONDS, *params],
    )
    return render_template(
        "transfers.html",
        rows=rows,
        status=status,
        user=user,
        only_stuck=only_stuck,
        statuses=TRANSFER_STATUSES,
        notice=request.args.get("notice", ""),
    )


@app.post("/transfers/<uuid:transfer_id>/requeue")
def requeue(transfer_id):
    transfer_id = str(transfer_id)
    row = query_one(
        "SELECT status = 'pending' AND created_at < now() - make_interval(secs => %s) AS stuck "
        "FROM transfers WHERE id = %s",
        (config.STUCK_AFTER_SECONDS, transfer_id),
    )
    if row is None:
        abort(404)

    if not row["stuck"]:
        notice = "Only a stuck pending transfer can be re-queued."
    else:
        try:
            publish_transfer(transfer_id, correlation_id="admin-" + uuid.uuid4().hex)
        except PublishError as error:
            log.error("re-queue failed", extra={"fields": {"transfer_id": transfer_id, "error": str(error)}})
            notice = "RabbitMQ is unavailable, the transfer was not re-queued."
        else:
            # Audit trail: who re-queued what
            log.info("transfer re-queued", extra={"fields": {"transfer_id": transfer_id, "admin": config.ADMIN_USER}})
            notice = f"Transfer {transfer_id} was sent to the worker again."

    return redirect(url_for("transfers", stuck="1", notice=notice))
