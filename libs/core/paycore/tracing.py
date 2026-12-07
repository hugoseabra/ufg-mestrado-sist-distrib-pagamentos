"""One trace per payment, from the gateway to the notification (support for D3).

Active only when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set (Jaeger locally,
CloudWatch/X-Ray on AWS). Every incoming request and every outgoing httpx call
becomes a span; the idempotency key is put on the span, so a payment's trace
can be found by its key.
"""

import os

from fastapi import FastAPI

from paycore.contracts import IDEMPOTENCY_HEADER

_HEADER = IDEMPOTENCY_HEADER.lower().encode()


def enabled() -> bool:
    """Whether traces are exported."""
    return bool(os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"))


def init(service: str) -> None:
    """Configure the exporter and trace every httpx client created from now on."""
    if not enabled():
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()


def _tag_key(span, scope: dict) -> None:
    """Put the request's idempotency key on its span."""
    if span is None or not span.is_recording():
        return
    for name, value in scope.get("headers", []):
        if name == _HEADER:
            span.set_attribute("payment.idempotency_key", value.decode())


def instrument(app: FastAPI) -> FastAPI:
    """Trace every request the app receives."""
    if enabled():
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, server_request_hook=_tag_key)
    return app
