"""Settings from environment variables.

A secret can also be read from a file: set NAME_FILE=/run/secrets/name instead
of NAME (Docker secrets, Kubernetes Secret volumes).
"""

import os


def env(name, default=None):
    path = os.environ.get(name + "_FILE")
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()

    value = os.environ.get(name, default)
    if value is None:
        raise SystemExit(f"Missing required setting: {name} (or {name}_FILE)")
    return value


# PostgreSQL
DB_HOST = env("DB_HOST")
DB_PORT = env("DB_PORT", "5432")
DB_NAME = env("DB_NAME", "bankapi")
DB_USER = env("DB_USER")
DB_PASSWORD = env("DB_PASSWORD")
DB_SSLMODE = env("DB_SSLMODE", "require")

# RabbitMQ
RABBITMQ_HOST = env("RABBITMQ_HOST", "rabbitmq")
RABBITMQ_PORT = int(env("RABBITMQ_PORT", "5672"))
RABBITMQ_VHOST = env("RABBITMQ_VHOST", "/")
RABBITMQ_USER = env("RABBITMQ_USER")
RABBITMQ_PASSWORD = env("RABBITMQ_PASSWORD")

TRANSFERS_QUEUE = env("TRANSFERS_QUEUE", "transfers")  # we read from here
EVENTS_EXCHANGE = env("EVENTS_EXCHANGE", "bank.events")  # notifications go here
DLX_EXCHANGE = env("DLX_EXCHANGE", "bank.dlx")  # messages we give up on go here
MAX_RETRIES = int(env("MAX_RETRIES", "5"))

# Probes and metrics
HTTP_PORT = int(env("HTTP_PORT", "8080"))
LOG_LEVEL = env("LOG_LEVEL", "INFO").upper()
