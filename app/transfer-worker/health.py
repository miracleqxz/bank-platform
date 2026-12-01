"""Small HTTP server for the orchestrator and Prometheus.

  /livez    the process is alive (no dependency checks)
  /readyz   the service can do its work (is_ready() decides)
  /metrics  Prometheus metrics
"""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest


def start(port, is_ready):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/livez":
                self.reply(200, "ok")
            elif self.path == "/readyz":
                ready, reason = is_ready()
                self.reply(200 if ready else 503, reason)
            elif self.path == "/metrics":
                self.reply(200, generate_latest(), CONTENT_TYPE_LATEST)
            else:
                self.reply(404, "not found")

        def reply(self, status, body, content_type="text/plain"):
            if isinstance(body, str):
                body = (body + "\n").encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass  # probes every few seconds would flood the logs

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
