"""Runtime configuration.

Everything comes from environment variables. Any secret can also be passed as
a file: if NAME_FILE is set, the value is read from that path (Docker/Compose
secrets, Kubernetes Secret volumes).
"""

import os


class ConfigError(RuntimeError):
    pass


def env(name, default=None, *, required=False):
    file_path = os.environ.get(f"{name}_FILE")
    if file_path:
        try:
            with open(file_path, encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError as exc:
            raise ConfigError(f"Cannot read {name}_FILE={file_path}: {exc}") from exc

    value = os.environ.get(name, default)
    if required and (value is None or value == ""):
        raise ConfigError(f"Environment variable {name} (or {name}_FILE) is required")
    return value


def env_int(name, default):
    raw = env(name, str(default))
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


# --- PostgreSQL ---------------------------------------------------------------
DB_HOST = env("DB_HOST", required=True)
DB_PORT = env("DB_PORT", "5432")
DB_NAME = env("DB_NAME", "bankapi")
DB_USER = env("DB_USER", required=True)
DB_PASSWORD = env("DB_PASSWORD", required=True)
# TLS by default (RDS); set DB_SSLMODE=disable only for a local database
DB_SSLMODE = env("DB_SSLMODE", "require")
DB_POOL_MIN = env_int("DB_POOL_MIN", 1)
DB_POOL_MAX = env_int("DB_POOL_MAX", 5)

# --- RabbitMQ -----------------------------------------------------------------
RABBITMQ_HOST = env("RABBITMQ_HOST", "rabbitmq")
RABBITMQ_PORT = env_int("RABBITMQ_PORT", 5672)
RABBITMQ_VHOST = env("RABBITMQ_VHOST", "/")
RABBITMQ_USER = env("RABBITMQ_USER", "guest")
RABBITMQ_PASSWORD = env("RABBITMQ_PASSWORD", "guest")
EVENTS_EXCHANGE = env("EVENTS_EXCHANGE", "bank.events")
TRANSFER_ROUTING_KEY = env("TRANSFER_ROUTING_KEY", "transfer.requested")

# --- Business -----------------------------------------------------------------
BANK_ACCOUNT = "BANK"
FEE = env_int("TRANSFER_FEE", 1)
MAX_AMOUNT = env_int("MAX_AMOUNT", 1_000_000_000)

# --- Observability ------------------------------------------------------------
LOG_LEVEL = env("LOG_LEVEL", "INFO").upper()
