"""gunicorn settings. Start with: gunicorn -c gunicorn.conf.py app:app"""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = 30
graceful_timeout = 20
preload_app = False  # the app opens database connections at import
control_socket_disable = True  # not needed in a container; fails on a read-only filesystem
if os.path.isdir("/dev/shm"):
    worker_tmp_dir = "/dev/shm"  # writable even with a read-only root filesystem

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info").lower()
access_log_format = (
    '{"ts":"%(t)s","logger":"access","remote":"%(h)s","user":"%(u)s","method":"%(m)s",'
    '"path":"%(U)s","status":%(s)s,"duration_ms":%(M)s}'
)
