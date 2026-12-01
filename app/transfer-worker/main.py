"""transfer-worker: executes bank transfers queued by the API.

For every message {"transfer_id": "..."} from the "transfers" queue:
  1. execute the transfer in PostgreSQL (transfers.py)
  2. publish "notification.transfer.completed" or "...failed" for the notifier
  3. ack the message

If a step fails, the message is rejected and RabbitMQ brings it back after a
pause (retry queue). After MAX_RETRIES attempts, or if the message can never
succeed, it is moved to the dead-letter queue.

One message at a time. To process more, run more replicas.
"""

import json
import logging
import signal
import threading
import time
import uuid
import warnings
from datetime import UTC, datetime

import pika
from prometheus_client import Counter, Gauge, Histogram
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import config
import health
import logs
from transfers import TransferNotFound, process_transfer

# pika 1.5 marks BlockingConnection as deprecated (to be removed in pika 2.0).
# It is still supported and the simplest way to handle one message at a time;
# move to pika.Connection when upgrading to pika 2.0.
warnings.filterwarnings("ignore", message="BlockingConnection is deprecated", category=DeprecationWarning)

logs.setup(config.LOG_LEVEL)
log = logging.getLogger("transfer-worker")

MESSAGES = Counter(
    "transfer_worker_messages", "Messages by outcome: completed, failed, duplicate, retry, dead_lettered", ["outcome"]
)
DURATION = Histogram("transfer_worker_processing_duration_seconds", "Time to process one transfer message")
CONNECTED = Gauge("transfer_worker_rabbitmq_connected", "1 while connected to RabbitMQ and consuming")

stopping = threading.Event()  # set by SIGTERM
consuming = threading.Event()  # set while we receive messages

pool = ConnectionPool(
    make_conninfo(
        host=config.DB_HOST,
        port=config.DB_PORT,
        dbname=config.DB_NAME,
        user=config.DB_USER,
        password=config.DB_PASSWORD,
        sslmode=config.DB_SSLMODE,
        application_name="transfer-worker",
        connect_timeout=5,
        options="-c statement_timeout=10s",
    ),
    min_size=1,
    max_size=2,  # one for messages, one for the readiness probe
    kwargs={"autocommit": True, "row_factory": dict_row},
    check=ConnectionPool.check_connection,
    open=False,
)


# --- handling one message ------------------------------------------------------------


def handle_message(channel, method, properties, body):
    started = time.monotonic()

    try:
        transfer_id = str(uuid.UUID(json.loads(body)["transfer_id"]))
    except Exception:
        dead_letter(channel, method, properties, body, "invalid message payload")
        return

    try:
        with pool.connection() as conn:
            transfer, already_done = process_transfer(conn, transfer_id)
        # Sent after the commit, and again if the message is redelivered:
        # the notifier may get an event twice, but never zero times.
        publish_notification(channel, transfer, properties.correlation_id)
    except TransferNotFound:
        dead_letter(channel, method, properties, body, "transfer not found")
        return
    except (pika.exceptions.UnroutableError, pika.exceptions.NackError) as error:
        retry_or_dead_letter(channel, method, properties, body, error)
        return
    except pika.exceptions.AMQPError:
        raise  # connection to RabbitMQ is broken: reconnect; the message will be redelivered
    except Exception as error:  # database errors and anything unexpected
        retry_or_dead_letter(channel, method, properties, body, error)
        return

    channel.basic_ack(method.delivery_tag)

    outcome = "duplicate" if already_done else transfer["status"]
    MESSAGES.labels(outcome).inc()
    DURATION.observe(time.monotonic() - started)
    log.info(
        "transfer processed",
        extra={"fields": {
            "transfer_id": transfer_id,
            "outcome": outcome,
            "reason": transfer["failure_reason"],
            "correlation_id": properties.correlation_id,
        }},
    )


def publish_notification(channel, transfer, correlation_id):
    event = {
        "event": "transfer." + transfer["status"],
        "transfer_id": transfer["id"],
        "from": transfer["from_user"],
        "to": transfer["to_user"],
        "amount": transfer["amount"],
        "fee": transfer["fee"],
        "status": transfer["status"],
        "reason": transfer["failure_reason"],
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    channel.basic_publish(
        exchange=config.EVENTS_EXCHANGE,
        routing_key="notification.transfer." + transfer["status"],
        body=json.dumps(event),
        properties=pika.BasicProperties(
            content_type="application/json",
            delivery_mode=pika.DeliveryMode.Persistent,
            message_id=f"{transfer['id']}:{transfer['status']}",
            correlation_id=correlation_id,
        ),
        mandatory=True,  # error if no queue is bound, instead of silently dropping
    )


def retry_or_dead_letter(channel, method, properties, body, error):
    attempt = rejected_count(properties.headers, config.TRANSFERS_QUEUE) + 1
    if attempt >= config.MAX_RETRIES:
        dead_letter(channel, method, properties, body, f"gave up after {attempt} attempts: {error}")
        return

    MESSAGES.labels("retry").inc()
    log.warning(
        "processing failed, will retry",
        extra={"fields": {"attempt": attempt, "max_retries": config.MAX_RETRIES, "error": str(error)}},
    )
    # Reject without requeue: the queue sends the message to the retry queue,
    # where it waits (TTL) and then comes back to us.
    channel.basic_reject(method.delivery_tag, requeue=False)


def rejected_count(headers, queue):
    """How many times this message was already rejected by us (RabbitMQ's x-death header)."""
    for death in (headers or {}).get("x-death", []):
        if death.get("queue") == queue and death.get("reason") == "rejected":
            return int(death.get("count", 0))
    return 0


def dead_letter(channel, method, properties, body, reason):
    headers = dict(properties.headers or {})
    headers["x-last-error"] = reason
    headers["x-failed-at"] = datetime.now(UTC).isoformat()
    try:
        channel.basic_publish(
            exchange=config.DLX_EXCHANGE,
            routing_key=method.routing_key,
            body=body,
            properties=pika.BasicProperties(
                content_type=properties.content_type,
                delivery_mode=pika.DeliveryMode.Persistent,
                message_id=properties.message_id,
                correlation_id=properties.correlation_id,
                headers=headers,
            ),
            mandatory=True,
        )
    except (pika.exceptions.UnroutableError, pika.exceptions.NackError):
        log.error("cannot publish to the dead-letter exchange, sending the message to retry instead")
        channel.basic_reject(method.delivery_tag, requeue=False)
        return

    channel.basic_ack(method.delivery_tag)
    MESSAGES.labels("dead_lettered").inc()
    log.error("message moved to the dead-letter queue", extra={"fields": {"reason": reason}})


# --- connection loop ------------------------------------------------------------------


def consume_forever():
    params = pika.ConnectionParameters(
        host=config.RABBITMQ_HOST,
        port=config.RABBITMQ_PORT,
        virtual_host=config.RABBITMQ_VHOST,
        credentials=pika.PlainCredentials(config.RABBITMQ_USER, config.RABBITMQ_PASSWORD),
        heartbeat=30,
        client_properties={"connection_name": "transfer-worker"},
    )
    delay = 1

    while not stopping.is_set():
        connection = None
        try:
            connection = pika.BlockingConnection(params)
            channel = connection.channel()
            channel.confirm_delivery()  # every publish waits until RabbitMQ has stored it
            channel.basic_qos(prefetch_count=1)  # one message at a time

            consuming.set()
            CONNECTED.set(1)
            delay = 1
            log.info("consuming", extra={"fields": {"queue": config.TRANSFERS_QUEUE}})

            # inactivity_timeout: wake up every second to check for SIGTERM
            for method, properties, body in channel.consume(config.TRANSFERS_QUEUE, inactivity_timeout=1):
                if stopping.is_set():
                    break
                if method is None:
                    continue  # no message this second
                handle_message(channel, method, properties, body)

            channel.cancel()  # stop receiving; unprocessed messages go back to the queue
        except pika.exceptions.AMQPError as error:
            log.error(
                "RabbitMQ connection problem, reconnecting",
                extra={"fields": {"error": repr(error), "retry_in_seconds": delay}},
            )
            stopping.wait(delay)  # sleep, but wake up at once on SIGTERM
            delay = min(delay * 2, 30)
        finally:
            consuming.clear()
            CONNECTED.set(0)
            if connection is not None and connection.is_open:
                try:
                    connection.close()
                except pika.exceptions.AMQPError:
                    pass


def is_ready():
    if not consuming.is_set():
        return False, "not consuming from RabbitMQ"
    try:
        with pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1")
    except Exception:
        return False, "database unavailable"
    return True, "ok"


def request_stop(signum, frame):
    log.info("stop signal received, finishing the current message")
    stopping.set()


def main():
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    pool.open(wait=False)  # do not crash if the database is not up yet
    health.start(config.HTTP_PORT, is_ready)
    log.info("transfer-worker started", extra={"fields": {"http_port": config.HTTP_PORT}})

    consume_forever()

    pool.close()
    log.info("transfer-worker stopped")


if __name__ == "__main__":
    main()
