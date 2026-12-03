"""Prometheus instrumentation.

Mirrors the unicare_sdk service-factory convention so node3 Prometheus can scrape
this service the same way as the rest: a plain GET ``/metrics`` route (not
``app.mount``) rendering the default registry.

The middleware is installed OUTERMOST on purpose. Requests rejected by auth are
exactly the ones worth counting — a 401 storm is the signal you want — and an
inner middleware never runs when an outer layer short-circuits.
"""
from __future__ import annotations

import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response


def _registry_available() -> bool:
    try:
        import prometheus_client  # noqa: F401
        return True
    except ImportError:
        return False


class MetricsMiddleware(BaseHTTPMiddleware):
    """Record request count and latency, including auth-rejected requests."""

    def __init__(self, app):
        super().__init__(app)
        from prometheus_client import Counter, Histogram

        self._requests = Counter(
            "terminology_http_requests_total",
            "Terminology HTTP requests.",
            ["method", "route", "status"],
        )
        self._latency = Histogram(
            "terminology_http_request_duration_seconds",
            "Terminology HTTP request latency.",
            ["method", "route"],
        )

    @staticmethod
    def _route(request) -> str:
        # Use the route template, not the raw path: tenant ids and codes in the
        # URL would otherwise create unbounded label cardinality.
        route = request.scope.get("route")
        return getattr(route, "path", None) or "unmatched"

    async def dispatch(self, request, call_next):
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = self._route(request)
            self._requests.labels(request.method, route, str(status)).inc()
            self._latency.labels(request.method, route).observe(time.perf_counter() - start)


def install(app, health_probe=None) -> None:
    """Attach /metrics and the recording middleware when the client is present.

    ``health_probe`` is the async callable returning the /health payload. It is
    sampled at scrape time to export schema readiness, which is the failure the
    container healthcheck cannot see: /health returns 200 with
    ``status=degraded`` when migrations have not been applied, so the container
    reports healthy while every lookup misses.
    """
    if not _registry_available():
        return

    from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Gauge, generate_latest

    app.add_middleware(MetricsMiddleware)

    ready = Gauge("terminology_backend_ready",
                  "1 when the database schema is usable, 0 when degraded or unreachable.")
    seeded = Gauge("terminology_global_codes",
                   "Codes in the __global__ partition; 0 means seed_globals never ran.")

    @app.get("/metrics", include_in_schema=False)
    async def _metrics() -> Response:
        if health_probe is not None:
            try:
                payload = await health_probe()
                ready.set(1 if payload.get("status") == "ok" else 0)
                seeded.set(payload.get("globalCodes", 0))
            except Exception:
                ready.set(0)
        return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
