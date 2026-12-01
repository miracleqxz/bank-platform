"""Publishing a transfer to RabbitMQ again (for stuck transfers).

The admin publishes rarely, so it simply opens a connection, publishes and
closes it. The transfer-worker skips transfers that are already done, so
publishing a transfer twice is safe.
"""

import json
import warnings

import pika

import config

# pika 1.5 marks BlockingConnection as deprecated (to be removed in pika 2.0).
# It is still supported and the simplest way to publish one message.
warnings.filterwarnings("ignore", message="BlockingConnection is deprecated", category=DeprecationWarning)


class PublishError(Exception):
    pass


def publish_transfer(transfer_id, correlation_id):
    params = pika.ConnectionParameters(
        host=config.RABBITMQ_HOST,
        port=config.RABBITMQ_PORT,
        virtual_host=config.RABBITMQ_VHOST,
        credentials=pika.PlainCredentials(config.RABBITMQ_USER, config.RABBITMQ_PASSWORD),
        connection_attempts=1,
        socket_timeout=5,
        client_properties={"connection_name": "bank-admin"},
    )
    try:
        connection = pika.BlockingConnection(params)
        try:
            channel = connection.channel()
            channel.confirm_delivery()  # wait until RabbitMQ has stored the message
            channel.basic_publish(
                exchange=config.EVENTS_EXCHANGE,
                routing_key="transfer.requested",
                body=json.dumps({"transfer_id": transfer_id}),
                properties=pika.BasicProperties(
                    content_type="application/json",
                    delivery_mode=pika.DeliveryMode.Persistent,
                    message_id=transfer_id,
                    correlation_id=correlation_id,
                ),
                mandatory=True,  # error if no queue is bound
            )
        finally:
            connection.close()
    except (pika.exceptions.AMQPError, OSError) as error:
        raise PublishError(repr(error)) from error
