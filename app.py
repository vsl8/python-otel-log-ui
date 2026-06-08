import logging
import time
import uuid
from dataclasses import dataclass

from flask import Flask, render_template, request

from opentelemetry.trace import Status, StatusCode
from opentelemetry.sdk.resources import Resource

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import SimpleLogRecordProcessor

# gRPC exporters
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
    OTLPSpanExporter as GrpcOTLPSpanExporter,
)
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
    OTLPMetricExporter as GrpcOTLPMetricExporter,
)
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import (
    OTLPLogExporter as GrpcOTLPLogExporter,
)

# HTTP exporters
from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
    OTLPSpanExporter as HttpOTLPSpanExporter,
)
from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
    OTLPMetricExporter as HttpOTLPMetricExporter,
)
from opentelemetry.exporter.otlp.proto.http._log_exporter import (
    OTLPLogExporter as HttpOTLPLogExporter,
)

app = Flask(__name__)


@dataclass
class FormData:
    protocol: str = "grpc"
    endpoint: str = "localhost:4317"
    message: str = "Hello from Flask OpenTelemetry sample"


def build_resource() -> Resource:
    return Resource.create(
        {
            "service.name": "flask-otel-ui-sample",
            "service.version": "1.0.0",
            "deployment.environment": "demo",
        }
    )


def normalize_http_endpoint(base: str, signal: str) -> str:
    """
    OTLP HTTP requires signal-specific paths:
      /v1/traces
      /v1/logs
      /v1/metrics
    """
    base = base.strip().rstrip("/")
    if base.endswith(f"/v1/{signal}"):
        return base
    return f"{base}/v1/{signal}"


def normalize_grpc_endpoint(endpoint: str) -> tuple[str, bool]:
    """
    gRPC exporter usually expects host:port.
    If user enters http://host:port, treat it as insecure.
    If user enters https://host:port, treat it as secure.
    """
    value = endpoint.strip()
    insecure = True

    if value.startswith("https://"):
        insecure = False
        value = value.removeprefix("https://")
    elif value.startswith("http://"):
        insecure = True
        value = value.removeprefix("http://")

    return value, insecure


def create_trace_exporter(protocol: str, endpoint: str):
    if protocol == "grpc":
        grpc_endpoint, insecure = normalize_grpc_endpoint(endpoint)
        return GrpcOTLPSpanExporter(
            endpoint=grpc_endpoint,
            insecure=insecure,
            timeout=10,
        )

    return HttpOTLPSpanExporter(
        endpoint=normalize_http_endpoint(endpoint, "traces"),
        timeout=10,
    )


def create_log_exporter(protocol: str, endpoint: str):
    if protocol == "grpc":
        grpc_endpoint, insecure = normalize_grpc_endpoint(endpoint)
        return GrpcOTLPLogExporter(
            endpoint=grpc_endpoint,
            insecure=insecure,
            timeout=10,
        )

    return HttpOTLPLogExporter(
        endpoint=normalize_http_endpoint(endpoint, "logs"),
        timeout=10,
    )


def create_metric_exporter(protocol: str, endpoint: str):
    if protocol == "grpc":
        grpc_endpoint, insecure = normalize_grpc_endpoint(endpoint)
        return GrpcOTLPMetricExporter(
            endpoint=grpc_endpoint,
            insecure=insecure,
            timeout=10,
        )

    return HttpOTLPMetricExporter(
        endpoint=normalize_http_endpoint(endpoint, "metrics"),
        timeout=10,
    )


def emit_telemetry(protocol: str, endpoint: str, message: str, action: str) -> str:
    """
    Correlation behavior:
    - action=all:
        Creates one trace span and emits logs inside that active span context,
        so logs carry the same trace_id/span_id.
        Metrics are recorded during the same operation.
    - action=trace:
        Sends only a trace.
    - action=log:
        Sends only a log.
    - action=metric:
        Sends only metrics.
    """
    resource = build_resource()
    correlation_id = str(uuid.uuid4())

    tracer_provider = None
    logger_provider = None
    meter_provider = None
    logger = None
    handler = None

    trace_id = None
    span_id = None

    try:
        tracer = None
        otel_logger = None
        emit_counter = None
        message_size_histogram = None

        # Create only the providers needed for the chosen action.
        if action in {"trace", "all"}:
            trace_exporter = create_trace_exporter(protocol, endpoint)
            tracer_provider = TracerProvider(resource=resource)
            tracer_provider.add_span_processor(SimpleSpanProcessor(trace_exporter))
            tracer = tracer_provider.get_tracer("flask-otel-ui.trace")

        if action in {"log", "all"}:
            log_exporter = create_log_exporter(protocol, endpoint)
            logger_provider = LoggerProvider(resource=resource)
            logger_provider.add_log_record_processor(
                SimpleLogRecordProcessor(log_exporter)
            )

            handler = LoggingHandler(
                level=logging.INFO,
                logger_provider=logger_provider,
            )
            logger = logging.getLogger(f"flask-otel-ui-{uuid.uuid4()}")
            logger.setLevel(logging.INFO)
            logger.propagate = False
            logger.addHandler(handler)
            otel_logger = logger

        if action in {"metric", "all"}:
            metric_exporter = create_metric_exporter(protocol, endpoint)
            metric_reader = PeriodicExportingMetricReader(
                metric_exporter,
                export_interval_millis=1000,
            )
            meter_provider = MeterProvider(
                resource=resource,
                metric_readers=[metric_reader],
            )
            meter = meter_provider.get_meter("flask-otel-ui.metric")

            emit_counter = meter.create_counter(
                name="demo_emit_total",
                description="Counts telemetry emits from the Flask demo UI",
                unit="1",
            )
            message_size_histogram = meter.create_histogram(
                name="demo_message_size_bytes",
                description="Size of custom messages submitted from the Flask demo UI",
                unit="By",
            )

        # Send all 3 signals in one correlated flow.
        if action == "all":
            with tracer.start_as_current_span("ui.emit.all") as span:
                span_context = span.get_span_context()
                trace_id = format(span_context.trace_id, "032x")
                span_id = format(span_context.span_id, "016x")

                span.set_attribute("correlation.id", correlation_id)
                span.set_attribute("custom.message", message)
                span.set_attribute("message.length", len(message))
                span.set_attribute("transport.protocol", protocol)
                span.set_attribute("collector.endpoint", endpoint)
                span.set_attribute("ui.action", action)

                span.add_event(
                    "telemetry.emit.started",
                    {
                        "correlation.id": correlation_id,
                        "ui.action": action,
                    },
                )

                # Log emitted inside the active span context.
                # This gives the log the same trace_id/span_id correlation.
                otel_logger.info(
                    message,
                    extra={
                        "correlation_id": correlation_id,
                        "custom_message": message,
                        "message_length": len(message),
                        "transport_protocol": protocol,
                        "collector_endpoint": endpoint,
                        "ui_action": action,
                    },
                )

                # For metrics, avoid high-cardinality attributes like raw message or trace_id.
                metric_attributes = {
                    "transport.protocol": protocol,
                    "ui.action": action,
                }
                emit_counter.add(1, attributes=metric_attributes)
                message_size_histogram.record(
                    len(message.encode("utf-8")),
                    attributes=metric_attributes,
                )

                time.sleep(0.05)
                span.add_event(
                    "telemetry.emit.completed",
                    {
                        "correlation.id": correlation_id,
                    },
                )
                span.set_status(Status(StatusCode.OK))

            return (
                "Sent trace, log, and metric successfully. "
                f"trace_id={trace_id} span_id={span_id} correlation_id={correlation_id}"
            )

        if action == "trace":
            with tracer.start_as_current_span("ui.emit.trace") as span:
                span_context = span.get_span_context()
                trace_id = format(span_context.trace_id, "032x")
                span_id = format(span_context.span_id, "016x")

                span.set_attribute("correlation.id", correlation_id)
                span.set_attribute("custom.message", message)
                span.set_attribute("message.length", len(message))
                span.set_attribute("transport.protocol", protocol)
                span.set_attribute("collector.endpoint", endpoint)
                span.set_attribute("ui.action", action)

                span.add_event(
                    "custom.trace.event",
                    {
                        "correlation.id": correlation_id,
                        "message": message,
                    },
                )

                time.sleep(0.05)
                span.set_status(Status(StatusCode.OK))

            return (
                "Trace sent successfully. "
                f"trace_id={trace_id} span_id={span_id} correlation_id={correlation_id}"
            )

        if action == "log":
            otel_logger.info(
                message,
                extra={
                    "correlation_id": correlation_id,
                    "custom_message": message,
                    "message_length": len(message),
                    "transport_protocol": protocol,
                    "collector_endpoint": endpoint,
                    "ui_action": action,
                },
            )
            return f"Log sent successfully. correlation_id={correlation_id}"

        if action == "metric":
            metric_attributes = {
                "transport.protocol": protocol,
                "ui.action": action,
            }
            emit_counter.add(1, attributes=metric_attributes)
            message_size_histogram.record(
                len(message.encode("utf-8")),
                attributes=metric_attributes,
            )
            return f"Metric sent successfully. correlation_id={correlation_id}"

        raise ValueError("Invalid action selected.")

    finally:
        # Flush and shutdown cleanly.
        if logger_provider:
            logger_provider.force_flush()

        if meter_provider:
            meter_provider.force_flush()

        if tracer_provider:
            tracer_provider.force_flush()

        if logger and handler:
            logger.removeHandler(handler)
            handler.close()

        if logger_provider:
            logger_provider.shutdown()

        if meter_provider:
            meter_provider.shutdown()

        if tracer_provider:
            tracer_provider.shutdown()


@app.route("/", methods=["GET"])
def index():
    form = FormData()
    return render_template("index.html", form=form, result=None, error=None)


@app.route("/emit", methods=["POST"])
def emit():
    form = FormData(
        protocol=request.form.get("protocol", "grpc").strip(),
        endpoint=request.form.get("endpoint", "").strip(),
        message=request.form.get("message", "").strip() or "Hello from UI",
    )
    action = request.form.get("action", "all").strip().lower()

    try:
        if form.protocol not in {"grpc", "http"}:
            raise ValueError("Protocol must be either 'grpc' or 'http'.")

        if not form.endpoint:
            raise ValueError("Collector endpoint is required.")

        result = emit_telemetry(
            protocol=form.protocol,
            endpoint=form.endpoint,
            message=form.message,
            action=action,
        )

        return render_template(
            "index.html",
            form=form,
            result=result,
            error=None,
        )

    except Exception as exc:
        return render_template(
            "index.html",
            form=form,
            result=None,
            error=f"Failed to send telemetry: {exc}",
        )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)