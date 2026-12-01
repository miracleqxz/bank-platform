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


# Who may log in (HTTP Basic auth). The VPN decides who can reach the page,
# this decides who may use it.
ADMIN_USER = env("ADMIN_USER")
ADMIN_PASSWORD = env("ADMIN_PASSWORD")

# PostgreSQL: use a read-only database user (see README)
DB_HOST = env("DB_HOST")
DB_PORT = env("DB_PORT", "5432")
DB_NAME = env("DB_NAME", "bankapi")
DB_USER = env("DB_USER")
DB_PASSWORD = env("DB_PASSWORD")
DB_SSLMODE = env("DB_SSLMODE", "require")

# RabbitMQ: only for re-queuing stuck transfers
RABBITMQ_HOST = env("RABBITMQ_HOST", "rabbitmq")
RABBITMQ_PORT = int(env("RABBITMQ_PORT", "5672"))
RABBITMQ_VHOST = env("RABBITMQ_VHOST", "/")
RABBITMQ_USER = env("RABBITMQ_USER")
RABBITMQ_PASSWORD = env("RABBITMQ_PASSWORD")
EVENTS_EXCHANGE = env("EVENTS_EXCHANGE", "bank.events")

# A pending transfer older than this is "stuck" and may be re-queued
STUCK_AFTER_SECONDS = int(env("STUCK_AFTER_SECONDS", "60"))
LOG_LEVEL = env("LOG_LEVEL", "INFO").upper()
