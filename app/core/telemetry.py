"""
Configuração centralizada de OpenTelemetry (Traces, Métricas e Correlação de Logs)
para o backend Operion, compatível com Grafana / OTel Collector / Alloy via OTLP/HTTP.
"""

from __future__ import annotations

import atexit
from contextlib import contextmanager
import os
from typing import Any

try:
    from opentelemetry import context as otel_context
    from opentelemetry import metrics, trace
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
        OTLPMetricExporter as OTLPHttpMetricExporter,
    )
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter as OTLPHttpSpanExporter,
    )
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.logging import LoggingInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    from opentelemetry.trace import Link, Status, StatusCode

    OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback defensivo caso pacotes OTel não estejam instalados
    OTEL_AVAILABLE = False
    otel_context = None
    metrics = None
    trace = None
    Link = None
    Status = None
    StatusCode = None
    OTLPHttpMetricExporter = None
    OTLPHttpSpanExporter = None

try:
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
        OTLPMetricExporter as OTLPGrpcMetricExporter,
    )
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
        OTLPSpanExporter as OTLPGrpcSpanExporter,
    )

    OTEL_GRPC_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback caso pacote gRPC não esteja instalado
    OTEL_GRPC_AVAILABLE = False
    OTLPGrpcSpanExporter = None
    OTLPGrpcMetricExporter = None


_TRUTHY_VALUES = {"1", "true", "yes", "on"}
_DEFAULT_EXCLUDED_URLS = "/api/execucoes/.*/status,/api/agentes/scan/.*/status"

_telemetry_initialized = False
_tracer_provider: Any = None
_meter_provider: Any = None


class _NoopSpan:
    """Span no-op usado quando o pacote OpenTelemetry não está disponível."""

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        return None

    def record_exception(self, exception: BaseException) -> None:
        return None

    def set_status(self, status: Any, description: str | None = None) -> None:
        return None


class _NoopTracer:
    @contextmanager
    def start_as_current_span(self, name: str, **kwargs: Any):
        yield _NoopSpan()


class _NoopInstrument:
    def add(self, amount: int | float, attributes: dict[str, Any] | None = None) -> None:
        return None

    def record(self, amount: int | float, attributes: dict[str, Any] | None = None) -> None:
        return None


class _NoopMeter:
    def create_counter(self, name: str, **kwargs: Any) -> _NoopInstrument:
        return _NoopInstrument()

    def create_up_down_counter(self, name: str, **kwargs: Any) -> _NoopInstrument:
        return _NoopInstrument()

    def create_histogram(self, name: str, **kwargs: Any) -> _NoopInstrument:
        return _NoopInstrument()


def is_telemetry_enabled() -> bool:
    """Indica se a exportação OpenTelemetry está habilitada via variável de ambiente."""
    raw = os.getenv("OTEL_ENABLED", "false").strip().lower()
    return raw in _TRUTHY_VALUES


def parse_otlp_headers(raw: str | None) -> dict[str, str]:
    """Converte string 'K1=V1,K2=V2' em dicionário de cabeçalhos OTLP."""
    headers: dict[str, str] = {}
    if not raw:
        return headers
    for item in raw.split(","):
        part = item.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        clean_key = key.strip()
        if clean_key:
            headers[clean_key] = value.strip()
    return headers


def get_otlp_protocol() -> str:
    """Retorna o protocolo OTLP configurado ('grpc' ou 'http/protobuf')."""
    raw = os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf").strip().lower()
    if raw == "grpc":
        return "grpc"
    return "http/protobuf"


def build_grpc_endpoint(base_endpoint: str | None) -> tuple[str, bool]:
    """
    Normaliza o endpoint OTLP/gRPC (ex: Zabbix 8.0 Proxy na porta 4317)
    e retorna (endpoint, insecure).
    """
    clean = (base_endpoint or "http://localhost:4317").strip().rstrip("/")
    if not clean:
        clean = "http://localhost:4317"
    for known_suffix in ("/v1/traces", "/v1/metrics", "/v1/logs"):
        if clean.endswith(known_suffix):
            clean = clean[: -len(known_suffix)].rstrip("/")
            break
    raw_insecure = os.getenv("OTEL_EXPORTER_OTLP_INSECURE", "").strip().lower()
    if raw_insecure:
        insecure = raw_insecure in _TRUTHY_VALUES
    else:
        insecure = not clean.lower().startswith("https://")
    return clean, insecure


def build_otlp_signal_endpoint(base_endpoint: str | None, signal_path: str) -> str:
    """
    Normaliza o endpoint OTLP/HTTP para o sinal especificado (ex: 'v1/traces', 'v1/metrics'),
    sem duplicar o sufixo caso já tenha sido informado.
    """
    clean_signal = signal_path.strip().lstrip("/")
    base = (base_endpoint or "http://localhost:4318").strip().rstrip("/")
    if not base:
        base = "http://localhost:4318"
    if base.endswith(f"/{clean_signal}"):
        return base
    for known_suffix in ("/v1/traces", "/v1/metrics", "/v1/logs"):
        if base.endswith(known_suffix):
            base = base[: -len(known_suffix)].rstrip("/")
            break
    return f"{base}/{clean_signal}"


def _parse_sampler_ratio(raw: str | None) -> float:
    try:
        value = float((raw or "1.0").strip())
    except (TypeError, ValueError):
        return 1.0
    return max(0.0, min(1.0, value))


def _parse_export_interval_ms(raw: str | None) -> int:
    try:
        value = int((raw or "30000").strip())
    except (TypeError, ValueError):
        return 30000
    return max(1000, value)


def setup_telemetry(app: Any, engine: Any = None) -> bool:
    """
    Inicializa OpenTelemetry (TracerProvider, MeterProvider e auto-instrumentação).
    Retorna True se ativado nesta chamada, False se desabilitado, indisponível ou já inicializado.
    """
    global _telemetry_initialized, _tracer_provider, _meter_provider

    if _telemetry_initialized or not OTEL_AVAILABLE or not is_telemetry_enabled():
        return False

    service_name = os.getenv("OTEL_SERVICE_NAME", "operion-backend").strip() or "operion-backend"
    environment = os.getenv("OTEL_ENVIRONMENT", "production").strip() or "production"
    protocol = get_otlp_protocol()
    default_endpoint = "http://localhost:4317" if protocol == "grpc" else "http://localhost:4318"
    base_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", default_endpoint)
    headers = parse_otlp_headers(os.getenv("OTEL_EXPORTER_OTLP_HEADERS", ""))
    sampler_ratio = _parse_sampler_ratio(os.getenv("OTEL_TRACES_SAMPLER_ARG", "1.0"))
    interval_ms = _parse_export_interval_ms(os.getenv("OTEL_METRICS_EXPORT_INTERVAL_MS", "30000"))
    excluded_urls = os.getenv("OTEL_EXCLUDED_URLS", _DEFAULT_EXCLUDED_URLS).strip()

    if protocol == "grpc":
        if not OTEL_GRPC_AVAILABLE or OTLPGrpcSpanExporter is None or OTLPGrpcMetricExporter is None:
            print("[AVISO] [OTEL] OTEL_EXPORTER_OTLP_PROTOCOL=grpc, mas opentelemetry-exporter-otlp-proto-grpc não está instalado.")
            return False
        grpc_endpoint, insecure = build_grpc_endpoint(base_endpoint)
        span_exporter = OTLPGrpcSpanExporter(
            endpoint=grpc_endpoint,
            headers=headers or None,
            insecure=insecure,
        )
        metric_exporter = OTLPGrpcMetricExporter(
            endpoint=grpc_endpoint,
            headers=headers or None,
            insecure=insecure,
        )
    else:
        traces_endpoint = build_otlp_signal_endpoint(base_endpoint, "v1/traces")
        metrics_endpoint = build_otlp_signal_endpoint(base_endpoint, "v1/metrics")
        span_exporter = OTLPHttpSpanExporter(endpoint=traces_endpoint, headers=headers or None)
        metric_exporter = OTLPHttpMetricExporter(endpoint=metrics_endpoint, headers=headers or None)

    resource = Resource.create(
        {
            "service.name": service_name,
            "service.version": getattr(app, "version", "2.0.0"),
            "deployment.environment": environment,
        }
    )

    sampler = ParentBased(TraceIdRatioBased(sampler_ratio))
    _tracer_provider = TracerProvider(resource=resource, sampler=sampler)
    _tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    trace.set_tracer_provider(_tracer_provider)

    metric_reader = PeriodicExportingMetricReader(
        metric_exporter,
        export_interval_millis=interval_ms,
    )
    _meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
    metrics.set_meter_provider(_meter_provider)

    FastAPIInstrumentor.instrument_app(app, excluded_urls=excluded_urls or None)
    if engine is not None:
        SQLAlchemyInstrumentor().instrument(engine=engine)
    HTTPXClientInstrumentor().instrument()
    LoggingInstrumentor().instrument(set_logging_format=False)

    atexit.register(shutdown_telemetry)
    _telemetry_initialized = True
    return True


def shutdown_telemetry() -> None:
    """Descarrega e encerra os provedores OpenTelemetry de forma segura."""
    global _telemetry_initialized, _tracer_provider, _meter_provider

    if _tracer_provider is not None:
        try:
            _tracer_provider.shutdown()
        except Exception:
            pass
        _tracer_provider = None

    if _meter_provider is not None:
        try:
            _meter_provider.shutdown()
        except Exception:
            pass
        _meter_provider = None

    _telemetry_initialized = False


def get_tracer(name: str):
    """Retorna um tracer OpenTelemetry (ou fallback no-op)."""
    if not OTEL_AVAILABLE or trace is None:
        return _NoopTracer()
    return trace.get_tracer(name)


def get_meter(name: str = "operion"):
    """Retorna um meter OpenTelemetry (ou fallback no-op)."""
    if not OTEL_AVAILABLE or metrics is None:
        return _NoopMeter()
    return metrics.get_meter(name)


def capture_current_span_link() -> list:
    """
    Captura o SpanContext atual como Link para correlacionar tarefas em background
    sem inflar a duração da requisição HTTP original.
    """
    if not OTEL_AVAILABLE or trace is None or Link is None:
        return []
    current_span = trace.get_current_span()
    if current_span is None:
        return []
    span_ctx = current_span.get_span_context()
    if span_ctx is not None and span_ctx.is_valid:
        return [Link(span_ctx)]
    return []


def submit_with_context(executor, fn, *args, **kwargs):
    """
    Submete uma função ao ThreadPoolExecutor propagando o contexto OpenTelemetry atual,
    garantindo que spans filhos nas threads fiquem vinculados ao span pai.
    """
    if not OTEL_AVAILABLE or otel_context is None:
        return executor.submit(fn, *args, **kwargs)

    parent_ctx = otel_context.get_current()

    def _wrapped():
        token = otel_context.attach(parent_ctx)
        try:
            return fn(*args, **kwargs)
        finally:
            otel_context.detach(token)

    return executor.submit(_wrapped)


def set_span_error(span: Any, exc: BaseException) -> None:
    """Registra exceção e marca o span com StatusCode.ERROR."""
    if span is None:
        return
    try:
        span.record_exception(exc)
        if OTEL_AVAILABLE and Status is not None and StatusCode is not None:
            span.set_status(Status(StatusCode.ERROR, str(exc)))
    except Exception:
        pass


def record_odbc_operation(operation: str, db_name: str, duration_ms: float, outcome: str) -> None:
    """Registra duração (ms) e erros de operações ODBC sem labels de alta cardinalidade."""
    meter = get_meter("operion")
    duration_hist = meter.create_histogram(
        "operion.odbc.duration",
        unit="ms",
        description="Duração de conexões, probes TCP e queries ODBC",
    )
    duration_hist.record(
        max(0.0, float(duration_ms)),
        {"operation": operation, "db_name": db_name, "outcome": outcome},
    )
    if outcome != "ok":
        err_counter = meter.create_counter(
            "operion.odbc.errors",
            unit="1",
            description="Contagem de falhas em operações ODBC",
        )
        err_counter.add(
            1,
            {"operation": operation, "db_name": db_name, "error_type": outcome},
        )


def change_active_jobs(job_type: str, delta: int) -> None:
    """Atualiza o contador de jobs em background ativos."""
    meter = get_meter("operion")
    active_counter = meter.create_up_down_counter(
        "operion.jobs.active",
        unit="1",
        description="Quantidade de jobs em background em execução",
    )
    active_counter.add(delta, {"job_type": job_type})


def record_job_duration(job_type: str, status: str, duration_s: float) -> None:
    """Registra a duração total (s) de um job em background."""
    meter = get_meter("operion")
    hist = meter.create_histogram(
        "operion.jobs.duration",
        unit="s",
        description="Duração total de jobs em background",
    )
    hist.record(max(0.0, float(duration_s)), {"job_type": job_type, "status": status})


def record_broadcast_store_outcome(outcome: str) -> None:
    """Registra o resultado agregado de cada loja processada em um broadcast."""
    meter = get_meter("operion")
    counter = meter.create_counter(
        "operion.broadcast.store_outcomes",
        unit="1",
        description="Resultados por loja nas execuções de broadcast",
    )
    counter.add(1, {"outcome": outcome})


def record_store_scan_duration(scan_type: str, duration_s: float) -> None:
    """Registra a duração total (s) de scans de auditoria ou inventário de loja."""
    meter = get_meter("operion")
    hist = meter.create_histogram(
        "operion.store_scan.duration",
        unit="s",
        description="Duração de scans paralelos de loja (auditoria ou inventário)",
    )
    hist.record(max(0.0, float(duration_s)), {"scan_type": scan_type})


def record_meshcentral_operation(operation: str, duration_ms: float, outcome: str) -> None:
    """Registra duração (ms) e falhas de operações MeshCentral (sync, proxy, sessões e ações)."""
    meter = get_meter("operion")
    duration_hist = meter.create_histogram(
        "operion.meshcentral.duration",
        unit="ms",
        description="Duração de operações e chamadas ao MeshCentral",
    )
    duration_hist.record(
        max(0.0, float(duration_ms)),
        {"operation": operation, "outcome": outcome},
    )
    if outcome != "ok":
        err_counter = meter.create_counter(
            "operion.meshcentral.errors",
            unit="1",
            description="Contagem de erros em operações MeshCentral",
        )
        err_counter.add(1, {"operation": operation, "error_type": outcome})


def change_meshcentral_ws_active(endpoint: str, delta: int) -> None:
    """Atualiza o contador de túneis WebSocket ativos com o MeshCentral."""
    meter = get_meter("operion")
    active_counter = meter.create_up_down_counter(
        "operion.meshcentral.ws.active",
        unit="1",
        description="Quantidade de conexões WebSocket ativas no proxy MeshCentral",
    )
    active_counter.add(delta, {"endpoint": endpoint})


def record_meshcentral_proxy_cache(result: str) -> None:
    """Registra hit/miss no cache em memória de assets estáticos do proxy MeshCentral."""
    meter = get_meter("operion")
    counter = meter.create_counter(
        "operion.meshcentral.proxy.cache",
        unit="1",
        description="Hits e misses do cache estático do proxy MeshCentral",
    )
    counter.add(1, {"result": result})
