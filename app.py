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


def send_trace(protocol: str, endpoint: str, message: str) -> str:
    resource = build_resource()
    exporter = create_trace_exporter(protocol, endpoint)

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))

    tracer = tracer_provider.get_tracer("flask-otel-ui.trace")

    with tracer.start_as_current_span("ui.emit.trace") as span:
        request_id = str(uuid.uuid4())
        span.set_attribute("custom.message", message)
        span.set_attribute("transport.protocol", protocol)
        span.set_attribute("collector.endpoint", endpoint)
        span.set_attribute("request.id", request_id)
        span.add_event(
            "custom.trace.event",
            {
                "message": message,
                "request.id": request_id,
            },
        )
        time.sleep(0.05)
        span.set_status(Status(StatusCode.OK))

    tracer_provider.force_flush()
    tracer_provider.shutdown()
    return "Trace sent successfully."


def send_log(protocol: str, endpoint: str, message: str) -> str:
    resource = build_resource()
    exporter = create_log_exporter(protocol, endpoint)

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))

    handler = LoggingHandler(level=logging.INFO, logger_provider=logger_provider)

    logger_name = f"flask-otel-ui-{uuid.uuid4()}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)

    logger.info(
        message,
        extra={
            "custom_message": message,
            "transport_protocol": protocol,
            "collector_endpoint": endpoint,
            "request_id": str(uuid.uuid4()),
        },
    )

    logger_provider.force_flush()
    logger.removeHandler(handler)
    handler.close()
    logger_provider.shutdown()
    return "Log sent successfully."


def send_metric(protocol: str, endpoint: str, message: str) -> str:
    resource = build_resource()
    exporter = create_metric_exporter(protocol, endpoint)

    reader = PeriodicExportingMetricReader(
        exporter,
        export_interval_millis=1000,
    )
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[reader],
    )

    meter = meter_provider.get_meter("flask-otel-ui.metric")
    counter = meter.create_counter(
        name="demo_button_click_total",
        description="Counts how many times the UI emit button was clicked",
        unit="1",
    )

    counter.add(
        1,
        attributes={
            "custom.message": message,
            "transport.protocol": protocol,
            "collector.endpoint": endpoint,
        },
    )

    meter_provider.force_flush()
    meter_provider.shutdown()
    return "Metric sent successfully."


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

        messages = []

        if action == "trace":
            messages.append(send_trace(form.protocol, form.endpoint, form.message))
        elif action == "log":
            messages.append(send_log(form.protocol, form.endpoint, form.message))
        elif action == "metric":
            messages.append(send_metric(form.protocol, form.endpoint, form.message))
        elif action == "all":
            messages.append(send_trace(form.protocol, form.endpoint, form.message))
            messages.append(send_log(form.protocol, form.endpoint, form.message))
            messages.append(send_metric(form.protocol, form.endpoint, form.message))
        else:
            raise ValueError("Invalid action selected.")

        return render_template(
            "index.html",
            form=form,
            result=" ".join(messages),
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