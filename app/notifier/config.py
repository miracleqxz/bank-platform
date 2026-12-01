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


# RabbitMQ
RABBITMQ_HOST = env("RABBITMQ_HOST", "rabbitmq")
RABBITMQ_PORT = int(env("RABBITMQ_PORT", "5672"))
RABBITMQ_VHOST = env("RABBITMQ_VHOST", "/")
RABBITMQ_USER = env("RABBITMQ_USER")
RABBITMQ_PASSWORD = env("RABBITMQ_PASSWORD")

NOTIFICATIONS_QUEUE = env("NOTIFICATIONS_QUEUE", "notifications")  # we read from here
DLX_EXCHANGE = env("DLX_EXCHANGE", "bank.dlx")  # messages we give up on go here
MAX_RETRIES = int(env("MAX_RETRIES", "5"))

# SMTP (Mailpit locally)
SMTP_HOST = env("SMTP_HOST", "mailpit")
SMTP_PORT = int(env("SMTP_PORT", "1025"))
SMTP_USER = env("SMTP_USER", "")  # empty = no login
SMTP_PASSWORD = env("SMTP_PASSWORD", "")
SMTP_STARTTLS = env("SMTP_STARTTLS", "false").lower() == "true"
MAIL_FROM = env("MAIL_FROM", "noreply@bank.local")
MAIL_DOMAIN = env("MAIL_DOMAIN", "bank.local")  # mail goes to <username>@MAIL_DOMAIN

# Probes and metrics
HTTP_PORT = int(env("HTTP_PORT", "8080"))
LOG_LEVEL = env("LOG_LEVEL", "INFO").upper()
