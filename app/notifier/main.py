"""notifier: e-mails people about their transfers.

For every event from the "notifications" queue (published by transfer-worker):
  1. build the e-mails (emails.py)
  2. send them over SMTP
  3. ack the message

If SMTP fails, the message is rejected and RabbitMQ brings it back after a
pause (retry queue). After MAX_RETRIES attempts, or if the event is invalid,
it is moved to the dead-letter queue.

Delivery is at-least-once: a repeated event can send the same e-mail twice.
"""

import json
import logging
import signal
import smtplib
import threading
import warnings
from datetime import UTC, datetime

import pika
from prometheus_client import Counter, Gauge

import config
import emails
import health
import logs

# pika 1.5 marks BlockingConnection as deprecated (to be removed in pika 2.0).
# It is still supported and the simplest way to handle one message at a time;
# move to pika.Connection when upgrading to pika 2.0.
warnings.filterwarnings("ignore", message="BlockingConnection is deprecated", category=DeprecationWarning)

logs.setup(config.LOG_LEVEL)
log = logging.getLogger("notifier")

MESSAGES = Counter("notifier_messages", "Events by outcome: sent, retry, dead_lettered", ["outcome"])
CONNECTED = Gauge("notifier_rabbitmq_connected", "1 while connected to RabbitMQ and consuming")

stopping = threading.Event()  # set by SIGTERM
consuming = threading.Event()  # set while we receive messages

REQUIRED_FIELDS = ("transfer_id", "from", "to", "amount", "fee", "status")


# --- handling one message ------------------------------------------------------------


def handle_message(channel, method, properties, body):
    try:
        event = json.loads(body)
        if any(field not in event for field in REQUIRED_FIELDS):
            raise ValueError("missing fields")
        if event["status"] not in ("completed", "failed"):
            raise ValueError("unknown status")
        to_send = emails.emails_for(event)
    except Exception as error:
        dead_letter(channel, method, properties, body, f"invalid event: {error}")
        return

    try:
        for username, subject, text in to_send:
            emails.send(username, subject, text)
    except (smtplib.SMTPException, OSError) as error:  # SMTP down, timeout, refused...
        retry_or_dead_letter(channel, method, properties, body, error)
        return

    channel.basic_ack(method.delivery_tag)
    MESSAGES.labels("sent").inc()
    log.info(
        "notification sent",
        extra={"fields": {
            "transfer_id": event["transfer_id"],
            "status": event["status"],
            "emails": len(to_send),
            "correlation_id": properties.correlation_id,
        }},
    )


def retry_or_dead_letter(channel, method, properties, body, error):
    attempt = rejected_count(properties.headers, config.NOTIFICATIONS_QUEUE) + 1
    if attempt >= config.MAX_RETRIES:
        dead_letter(channel, method, properties, body, f"gave up after {attempt} attempts: {error}")
        return

    MESSAGES.labels("retry").inc()
    log.warning(
        "sending failed, will retry",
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
            mandatory=True,  # error if no queue is bound, instead of silently dropping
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
        client_properties={"connection_name": "notifier"},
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
            log.info("consuming", extra={"fields": {"queue": config.NOTIFICATIONS_QUEUE}})

            # inactivity_timeout: wake up every second to check for SIGTERM
            for method, properties, body in channel.consume(config.NOTIFICATIONS_QUEUE, inactivity_timeout=1):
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
    # SMTP is not checked on purpose: while it is down, messages wait in the retry queue
    if not consuming.is_set():
        return False, "not consuming from RabbitMQ"
    return True, "ok"


def request_stop(signum, frame):
    log.info("stop signal received, finishing the current message")
    stopping.set()


def main():
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    health.start(config.HTTP_PORT, is_ready)
    log.info("notifier started", extra={"fields": {"http_port": config.HTTP_PORT}})

    consume_forever()

    log.info("notifier stopped")


if __name__ == "__main__":
    main()
