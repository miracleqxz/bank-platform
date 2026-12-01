"""gunicorn settings. Start with: gunicorn -c gunicorn.conf.py app:app

Every value can be overridden with environment variables. Writable paths live
in /dev/shm, so the container can run with a read-only root filesystem.
"""

import os
import pathlib

bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "30"))
# Must stay below the orchestrator's stop grace period (Compose/K8s default: 10s/30s)
graceful_timeout = int(os.environ.get("GRACEFUL_TIMEOUT", "20"))
# Longer than the proxy's idle upstream keepalive, so the proxy closes first
keepalive = int(os.environ.get("GUNICORN_KEEPALIVE", "75"))
# The app opens DB/RabbitMQ connections at import: never import before fork
preload_app = False
# gunicorn >= 25 opens a control socket in $HOME; not needed in a container and
# it would fail on a read-only root filesystem
control_socket_disable = True

if os.path.isdir("/dev/shm"):
    worker_tmp_dir = "/dev/shm"

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info").lower()
access_log_format = (
    '{"ts":"%(t)s","logger":"access","remote":"%(h)s","method":"%(m)s","path":"%(U)s",'
    '"status":%(s)s,"bytes":"%(B)s","duration_ms":%(M)s,'
    '"request_id":"%({x-request-id}o)s","user_agent":"%(a)s"}'
)

# Prometheus multiprocess mode: one directory shared by all workers
os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", "/dev/shm/prometheus")
_metrics_dir = pathlib.Path(os.environ["PROMETHEUS_MULTIPROC_DIR"])


def on_starting(server):
    _metrics_dir.mkdir(parents=True, exist_ok=True)
    for stale in _metrics_dir.glob("*.db"):
        stale.unlink()


def child_exit(server, worker):
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)
