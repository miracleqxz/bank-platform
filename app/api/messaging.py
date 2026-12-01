"""RabbitMQ publisher with publisher confirms.

One connection per gunicorn worker process, opened lazily (after fork) and
re-opened on failure. Topology (exchanges, queues, bindings) is owned by the
broker configuration, not by this code: publish is `mandatory`, so a missing
binding surfaces as an error instead of a silently dropped message.
"""

import json
import logging
import threading

import pika
from pika.exceptions import AMQPError

import config

log = logging.getLogger("messaging")


class PublishError(RuntimeError):
    pass


class Publisher:
    def __init__(self):
        self._lock = threading.Lock()
        self._conn = None
        self._channel = None
        self._params = pika.ConnectionParameters(
            host=config.RABBITMQ_HOST,
            port=config.RABBITMQ_PORT,
            virtual_host=config.RABBITMQ_VHOST,
            credentials=pika.PlainCredentials(config.RABBITMQ_USER, config.RABBITMQ_PASSWORD),
            heartbeat=30,
            blocked_connection_timeout=10,
            connection_attempts=1,
            socket_timeout=5,
            client_properties={"connection_name": "bank-api"},
        )

    def _connect(self):
        self._close()
        self._conn = pika.BlockingConnection(self._params)
        self._channel = self._conn.channel()
        self._channel.confirm_delivery()

    def _close(self):
        try:
            if self._conn is not None and self._conn.is_open:
                self._conn.close()
        except AMQPError:
            pass
        self._conn = None
        self._channel = None

    def _ensure(self):
        if self._conn is None or self._conn.is_closed or self._channel is None or self._channel.is_closed:
            self._connect()
        else:
            # Blocking connections only answer heartbeats when called; keep it alive
            # and detect a connection the broker already dropped.
            self._conn.process_data_events(time_limit=0)

    def publish(self, routing_key, payload, *, message_id, correlation_id=None):
        body = json.dumps(payload).encode()
        props = pika.BasicProperties(
            content_type="application/json",
            delivery_mode=pika.DeliveryMode.Persistent,
            message_id=message_id,
            correlation_id=correlation_id,
        )
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure()
                    self._channel.basic_publish(
                        exchange=config.EVENTS_EXCHANGE,
                        routing_key=routing_key,
                        body=body,
                        properties=props,
                        mandatory=True,
                    )
                    return
                except (pika.exceptions.UnroutableError, pika.exceptions.NackError) as exc:
                    # Broker is reachable but refused the message: retrying will not help
                    raise PublishError(f"message rejected by broker: {exc!r}") from exc
                except (AMQPError, OSError) as exc:
                    log.warning("publish failed, reconnecting", extra={"fields": {"attempt": attempt, "error": repr(exc)}})
                    self._close()
                    if attempt == 2:
                        raise PublishError(f"broker unavailable: {exc!r}") from exc


publisher = Publisher()
