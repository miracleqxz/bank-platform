"""Prometheus metrics.

gunicorn runs several worker processes; with PROMETHEUS_MULTIPROC_DIR set
(gunicorn.conf.py sets it) each process writes its samples to that directory
and /metrics aggregates them.
"""

import os

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    multiprocess,
)

HTTP_REQUESTS = Counter(
    "bank_api_http_requests_total",
    "HTTP requests handled",
    ["method", "endpoint", "status"],
)
HTTP_LATENCY = Histogram(
    "bank_api_http_request_duration_seconds",
    "HTTP request latency",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
TRANSFERS_REQUESTED = Counter(
    "bank_api_transfers_requested_total",
    "Transfer requests by result: accepted, duplicate, rejected, publish_failed",
    ["result"],
)


def render():
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        registry = REGISTRY
    return generate_latest(registry), CONTENT_TYPE_LATEST
