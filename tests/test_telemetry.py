"""
Testes para a camada de observabilidade OpenTelemetry (Fase 1 e Fase 2).
Valida configuração, preservação de segurança (sem SQL bruto),
propagação de contexto em ThreadPoolExecutor, Span Links e métricas.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core import telemetry
from app.services import wmi_scanner, worker


def test_is_telemetry_enabled_env_values(monkeypatch):
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    assert telemetry.is_telemetry_enabled() is False

    for val in ("true", "TRUE", "1", "yes", "on"):
        monkeypatch.setenv("OTEL_ENABLED", val)
        assert telemetry.is_telemetry_enabled() is True

    for val in ("false", "0", "no", "off", ""):
        monkeypatch.setenv("OTEL_ENABLED", val)
        assert telemetry.is_telemetry_enabled() is False


def test_parse_otlp_headers():
    assert telemetry.parse_otlp_headers("") == {}
    assert telemetry.parse_otlp_headers("invalid_no_equals") == {}
    parsed = telemetry.parse_otlp_headers("Authorization=Bearer abc, X-Scope-OrgID = operion , =empty")
    assert parsed == {
        "Authorization": "Bearer abc",
        "X-Scope-OrgID": "operion",
    }


def test_build_otlp_signal_endpoint():
    assert telemetry.build_otlp_signal_endpoint("http://grafana:4318", "v1/traces") == "http://grafana:4318/v1/traces"
    assert telemetry.build_otlp_signal_endpoint("http://grafana:4318/", "v1/metrics") == "http://grafana:4318/v1/metrics"
    assert telemetry.build_otlp_signal_endpoint("http://grafana:4318/v1/traces", "v1/traces") == "http://grafana:4318/v1/traces"
    assert telemetry.build_otlp_signal_endpoint("http://grafana:4318/v1/traces", "v1/metrics") == "http://grafana:4318/v1/metrics"


def test_setup_telemetry_returns_false_when_disabled(monkeypatch):
    monkeypatch.setenv("OTEL_ENABLED", "false")
    monkeypatch.setattr(telemetry, "_telemetry_initialized", False)
    fake_app = SimpleNamespace(version="2.0.0")
    assert telemetry.setup_telemetry(fake_app, engine=None) is False


@pytest.fixture()
def otel_memory(monkeypatch):
    """Configura TracerProvider e MeterProvider em memória isolados para os testes."""
    if not telemetry.OTEL_AVAILABLE:
        pytest.skip("Pacotes OpenTelemetry não instalados.")

    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.api import agent as agent_api

    span_exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))

    metric_reader = InMemoryMetricReader()
    meter_provider = MeterProvider(metric_readers=[metric_reader])

    monkeypatch.setattr(worker, "_tracer", tracer_provider.get_tracer("operion.worker"))
    monkeypatch.setattr(wmi_scanner, "_tracer", tracer_provider.get_tracer("operion.wmi_scanner"))
    monkeypatch.setattr(agent_api, "_tracer", tracer_provider.get_tracer("operion.agent"))
    monkeypatch.setattr(telemetry, "get_meter", lambda name="operion": meter_provider.get_meter(name))

    yield span_exporter, metric_reader, tracer_provider

    tracer_provider.shutdown()
    meter_provider.shutdown()


def _collect_metric_points(metric_reader) -> dict[str, list]:
    data = metric_reader.get_metrics_data()
    out: dict[str, list] = {}
    if not data or not data.resource_metrics:
        return out
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                out[metric.name] = list(metric.data.data_points)
    return out


def test_odbc_execute_sql_spans_and_no_raw_sql_leaked(otel_memory, monkeypatch):
    span_exporter, metric_reader, _ = otel_memory
    odbc = worker.OdbcWorker()

    # 1. Caminho de sucesso (mockando _is_reachable e pyodbc.connect)
    monkeypatch.setattr(worker, "_is_reachable", lambda ip, timeout_seg=3.0: True)
    fake_cursor = MagicMock()
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    monkeypatch.setattr(worker.pyodbc, "connect", lambda *a, **kw: fake_conn)

    odbc.execute_sql("10.0.0.10", "LOJA", "UPDATE PARAM SET SEGREDO = '12345'")

    # 2. Caminho offline
    monkeypatch.setattr(worker, "_is_reachable", lambda ip, timeout_seg=3.0: False)
    with pytest.raises(worker.WorkerExecutionError):
        odbc.execute_sql("10.0.0.11", "PDV", "SELECT 1")

    spans = span_exporter.get_finished_spans()
    exec_spans = [s for s in spans if s.name == "odbc.execute_sql"]
    assert len(exec_spans) == 2

    ok_span, offline_span = exec_spans
    assert ok_span.attributes["db.system"] == "mssql"
    assert ok_span.attributes["db.name"] == "LOJA"
    assert ok_span.attributes["net.peer.name"] == "10.0.0.10"
    assert ok_span.attributes["odbc.outcome"] == "ok"
    assert "db.statement" not in ok_span.attributes
    assert "12345" not in str(ok_span.attributes)

    assert offline_span.attributes["odbc.outcome"] == "offline"
    assert offline_span.status.status_code.name == "ERROR"

    metrics_map = _collect_metric_points(metric_reader)
    assert "operion.odbc.duration" in metrics_map
    assert "operion.odbc.errors" in metrics_map


def test_run_script_task_and_broadcast_metrics_and_links(otel_memory, monkeypatch):
    span_exporter, metric_reader, tracer_provider = otel_memory
    from opentelemetry.trace import Link

    monkeypatch.setattr(worker, "_atualizar_log_db", lambda log_id, status: None)
    monkeypatch.setattr(worker.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        worker.OdbcWorker,
        "get_store_info",
        lambda self, loja_id: {
            "ip_servidor": "10.1.0.1",
            "pdvs": [{"caixa": 1, "ip": "10.1.0.11"}],
        },
    )

    def fake_execute_sql(self, ip_alvo, base, sql, timeout=10):
        if ip_alvo == "10.2.0.1":
            raise worker.WorkerExecutionError("Máquina offline ou porta 1433 fechada: 10.2.0.1")

    monkeypatch.setattr(worker.OdbcWorker, "execute_sql", fake_execute_sql)

    # Captura um SpanContext válido para testar Link
    http_tracer = tracer_provider.get_tracer("http.test")
    with http_tracer.start_as_current_span("POST /api/execucoes/") as req_span:
        links = [Link(req_span.get_span_context())]

    worker.run_script_task(
        job_id="job-1",
        script_nome="Teste",
        sql_servidor="SELECT 1",
        sql_pdv="SELECT 1",
        loja_id="1",
        alvo="AMBOS",
        parametros={},
        otel_links=links,
    )

    # Broadcast com 1 loja ok e 1 loja offline
    def fake_store_info(self, loja_id):
        if str(loja_id) == "2":
            return {"ip_servidor": "10.2.0.1", "pdvs": []}
        return {"ip_servidor": "10.1.0.1", "pdvs": []}

    monkeypatch.setattr(worker.OdbcWorker, "get_store_info", fake_store_info)
    worker.run_broadcast_task(
        job_id="job-bcast",
        script_nome="Broadcast Teste",
        sql_servidor="SELECT 1",
        sql_pdv="",
        alvo="SERVIDOR",
        parametros={},
        lojas=[{"id": 1, "nome": "Loja 1"}, {"id": 2, "nome": "Loja 2"}],
        otel_links=links,
    )

    spans = span_exporter.get_finished_spans()
    script_spans = [s for s in spans if s.name == "worker.run_script"]
    assert len(script_spans) == 1
    assert len(script_spans[0].links) == 1
    assert script_spans[0].links[0].context.span_id == links[0].context.span_id

    bcast_spans = [s for s in spans if s.name == "worker.broadcast"]
    assert len(bcast_spans) == 1
    assert bcast_spans[0].attributes["broadcast.total_sucesso"] == 1
    assert bcast_spans[0].attributes["broadcast.total_offline"] == 1

    metrics_map = _collect_metric_points(metric_reader)
    assert "operion.jobs.duration" in metrics_map
    assert "operion.jobs.active" in metrics_map
    assert "operion.broadcast.store_outcomes" in metrics_map
    outcomes = {dp.attributes["outcome"]: dp.value for dp in metrics_map["operion.broadcast.store_outcomes"]}
    assert outcomes.get("sucesso") == 1
    assert outcomes.get("offline") == 1


def test_run_store_scan_preserves_threadpool_trace_hierarchy(otel_memory, monkeypatch):
    span_exporter, metric_reader, _ = otel_memory

    monkeypatch.setattr(
        worker.OdbcWorker,
        "get_store_info",
        lambda self, loja_id: {
            "ip_servidor": "10.5.0.1",
            "pdvs": [{"caixa": 1, "ip": "10.5.0.11"}],
        },
    )

    class FakeSock:
        def settimeout(self, _t):
            pass

        def connect_ex(self, _addr):
            return 0

        def close(self):
            pass

    monkeypatch.setattr(worker.socket, "socket", lambda *a, **kw: FakeSock())
    monkeypatch.setattr(worker.OdbcWorker, "execute_query", lambda self, ip, base, sql, timeout=3: "OK")

    regra = SimpleNamespace(
        nome="Regra Teste",
        valor_esperado="OK",
        valor_esperado_is_query=False,
        tipo_alvo="AMBOS",
        sql_query="SELECT 'OK'",
        grupo=SimpleNamespace(nome="Grupo Teste", descricao="Desc"),
    )

    res = worker.run_store_scan(5, [regra])
    assert res["servidor"]["status"] == "online"
    assert len(res["pdvs"]) == 1

    spans = span_exporter.get_finished_spans()
    scan_span = next(s for s in spans if s.name == "audit.store_scan")
    target_spans = [s for s in spans if s.name == "audit.check_target"]
    rule_spans = [s for s in spans if s.name == "audit.rule"]

    assert len(target_spans) == 2
    assert len(rule_spans) == 2
    # Garante que os spans criados dentro do ThreadPoolExecutor herdaram o trace_id do scan
    for ts in target_spans:
        assert ts.context.trace_id == scan_span.context.trace_id
        assert ts.parent.span_id == scan_span.context.span_id

    metrics_map = _collect_metric_points(metric_reader)
    assert "operion.store_scan.duration" in metrics_map


def test_pc_inventory_scan_spans(otel_memory, monkeypatch):
    span_exporter, metric_reader, _ = otel_memory

    monkeypatch.setattr(wmi_scanner, "_check_port", lambda ip, port=1433, timeout=1.5: False)

    resultados = wmi_scanner.scan_store_pcs(
        {"ip_servidor": "10.9.0.1", "pdvs": [{"caixa": 1, "ip": "10.9.0.11"}]},
        loja_id=9,
    )
    assert len(resultados) == 2
    assert all(r["status"] == "offline" for r in resultados)

    spans = span_exporter.get_finished_spans()
    store_span = next(s for s in spans if s.name == "pc_scan.store")
    host_spans = [s for s in spans if s.name == "pc_scan.host"]
    assert len(host_spans) == 2
    for hs in host_spans:
        assert hs.context.trace_id == store_span.context.trace_id
        assert hs.parent.span_id == store_span.context.span_id

    metrics_map = _collect_metric_points(metric_reader)
    assert "operion.store_scan.duration" in metrics_map


def test_get_otlp_protocol_and_grpc_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_PROTOCOL", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_INSECURE", raising=False)
    assert telemetry.get_otlp_protocol() == "http/protobuf"

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "GRPC")
    assert telemetry.get_otlp_protocol() == "grpc"

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    assert telemetry.get_otlp_protocol() == "http/protobuf"

    assert telemetry.build_grpc_endpoint(None) == ("http://localhost:4317", True)
    assert telemetry.build_grpc_endpoint("http://zabbix:4317/v1/traces") == ("http://zabbix:4317", True)
    assert telemetry.build_grpc_endpoint("https://zabbix:4317/") == ("https://zabbix:4317", False)

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_INSECURE", "false")
    assert telemetry.build_grpc_endpoint("http://zabbix:4317") == ("http://zabbix:4317", False)


def test_setup_telemetry_uses_grpc_exporters(monkeypatch):
    if not telemetry.OTEL_AVAILABLE:
        pytest.skip("Pacotes OpenTelemetry não instalados.")

    created = {"span": [], "metric": []}

    class FakeGrpcSpanExporter:
        def __init__(self, endpoint=None, headers=None, insecure=None):
            created["span"].append({"endpoint": endpoint, "headers": headers, "insecure": insecure})

        def export(self, spans):
            return None

        def shutdown(self):
            return None

        def force_flush(self, timeout_millis=30000):
            return True

    class FakeGrpcMetricExporter:
        def __init__(self, endpoint=None, headers=None, insecure=None):
            created["metric"].append({"endpoint": endpoint, "headers": headers, "insecure": insecure})
            self._preferred_temporality = {}
            self._preferred_aggregation = {}

        def export(self, metrics_data, timeout_millis=10000, **kwargs):
            return None

        def shutdown(self, timeout_millis=30000, **kwargs):
            return None

        def force_flush(self, timeout_millis=10000):
            return True

    monkeypatch.setattr(telemetry, "_telemetry_initialized", False)
    monkeypatch.setattr(telemetry, "OTEL_GRPC_AVAILABLE", True)
    monkeypatch.setattr(telemetry, "OTLPGrpcSpanExporter", FakeGrpcSpanExporter)
    monkeypatch.setattr(telemetry, "OTLPGrpcMetricExporter", FakeGrpcMetricExporter)
    monkeypatch.setattr(telemetry.FastAPIInstrumentor, "instrument_app", lambda *a, **kw: None)
    monkeypatch.setattr(telemetry.HTTPXClientInstrumentor, "instrument", lambda *a, **kw: None)
    monkeypatch.setattr(telemetry.LoggingInstrumentor, "instrument", lambda *a, **kw: None)
    monkeypatch.setattr(telemetry.trace, "set_tracer_provider", lambda *a, **kw: None)
    monkeypatch.setattr(telemetry.metrics, "set_meter_provider", lambda *a, **kw: None)

    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://zabbix:4317")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_INSECURE", raising=False)

    try:
        ok = telemetry.setup_telemetry(SimpleNamespace(version="2.0.0"), engine=None)
        assert ok is True
        assert created["span"] == [{"endpoint": "http://zabbix:4317", "headers": None, "insecure": True}]
        assert created["metric"] == [{"endpoint": "http://zabbix:4317", "headers": None, "insecure": True}]
    finally:
        telemetry.shutdown_telemetry()


def test_run_store_scan_reuses_single_retaguarda_connection(monkeypatch):
    connect_calls = {"count": 0}

    class FakeCursor:
        def execute(self, sql):
            self.sql = sql

        def fetchone(self):
            return ("OK",)

        def close(self):
            pass

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    def fake_connect_retaguarda(self, query_timeout=10):
        connect_calls["count"] += 1
        return FakeConn()

    class FakeSock:
        def settimeout(self, _t):
            pass

        def connect_ex(self, _addr):
            return 0

        def close(self):
            pass

    monkeypatch.setattr(worker.OdbcWorker, "connect_retaguarda", fake_connect_retaguarda)
    monkeypatch.setattr(
        worker.OdbcWorker,
        "get_store_info",
        lambda self, loja_id: {"ip_servidor": "10.5.0.1", "pdvs": []},
    )
    monkeypatch.setattr(worker.socket, "socket", lambda *a, **kw: FakeSock())
    monkeypatch.setattr(worker.OdbcWorker, "execute_query", lambda self, ip, base, sql, timeout=3: "OK")

    regras = [
        SimpleNamespace(
            nome=f"Regra {i}",
            valor_esperado="SELECT 'OK'",
            valor_esperado_is_query=True,
            tipo_alvo="SERVIDOR",
            sql_query="SELECT 'OK'",
            grupo=SimpleNamespace(nome=f"Grupo {i}", descricao="Desc"),
        )
        for i in range(3)
    ]

    res = worker.run_store_scan(12, regras)
    assert res["servidor"]["status"] == "online"
    assert connect_calls["count"] == 1


def test_get_store_info_uses_ttl_cache(monkeypatch):
    worker.clear_store_info_cache()
    monkeypatch.setenv("STORE_INFO_CACHE_TTL_SECONDS", "120")
    connect_calls = {"count": 0}

    class FakeCursor:
        def __init__(self):
            self._mode = None

        def execute(self, sql):
            self._mode = "pdvs" if "LOJAS_PDV" in sql else "loja"

        def fetchone(self):
            return ("10.10.10.40",)

        def fetchall(self):
            return [(1, "10.10.10.20")]

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    def fake_connect(self, query_timeout=10):
        connect_calls["count"] += 1
        return FakeConn()

    monkeypatch.setattr(worker.OdbcWorker, "connect_retaguarda", fake_connect)

    try:
        odbc = worker.OdbcWorker()
        first = odbc.get_store_info(10)
        second = odbc.get_store_info(10)
        assert first == second
        assert connect_calls["count"] == 1

        worker.clear_store_info_cache()
        odbc.get_store_info(10)
        assert connect_calls["count"] == 2
    finally:
        worker.clear_store_info_cache()


def test_meshcentral_sync_cooldown_and_force(client, admin_token, monkeypatch):
    from app.api import meshcentral as meshcentral_api

    meshcentral_api.reset_meshcentral_sync_cooldown()
    monkeypatch.setenv("MESHCENTRAL_SYNC_COOLDOWN_SECONDS", "60")
    sync_calls = {"count": 0}

    def fake_sync(db):
        sync_calls["count"] += 1
        return {"synced": 5, "lojas": [1], "users_synced": 1}

    monkeypatch.setattr(meshcentral_api, "sync_meshcentral_devices", fake_sync)
    headers = {"Authorization": f"Bearer {admin_token}"}

    try:
        r1 = client.post("/api/meshcentral/sync", headers=headers)
        assert r1.status_code == 200
        assert r1.json().get("cached") is None
        assert sync_calls["count"] == 1

        r2 = client.post("/api/meshcentral/sync", headers=headers)
        assert r2.status_code == 200
        assert r2.json().get("cached") is True
        assert sync_calls["count"] == 1

        r3 = client.post("/api/meshcentral/sync?force=true", headers=headers)
        assert r3.status_code == 200
        assert r3.json().get("cached") is None
        assert sync_calls["count"] == 2
    finally:
        meshcentral_api.reset_meshcentral_sync_cooldown()


def test_meshcentral_telemetry_helpers_record_without_errors():
    from app.core.telemetry import (
        change_meshcentral_ws_active,
        record_meshcentral_operation,
        record_meshcentral_proxy_cache,
    )

    record_meshcentral_operation("sync_devices", 123.4, "ok")
    record_meshcentral_operation("http_proxy", 50.0, "http_5xx")
    change_meshcentral_ws_active("mstscrelay.ashx", 1)
    change_meshcentral_ws_active("mstscrelay.ashx", -1)
    record_meshcentral_proxy_cache("hit")
    record_meshcentral_proxy_cache("miss")


def test_agent_scan_dispatches_via_thread_pool(client, admin_token, monkeypatch):
    from app.api import agent as agent_api

    dispatched = []

    def fake_submit(executor, fn, *args, **kwargs):
        dispatched.append((executor, fn, args, kwargs))
        return None

    monkeypatch.setattr(agent_api, "submit_with_context", fake_submit)
    agent_api._scan_running.discard(10)
    try:
        res = client.post(
            "/api/agentes/scan/10",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert res.status_code == 200
        assert res.json()["status"] == "iniciado"
        assert len(dispatched) == 1
        assert dispatched[0][0] is agent_api._scan_executor
        assert dispatched[0][1] is agent_api._run_scan_background
        assert dispatched[0][2][0] == 10
    finally:
        agent_api._scan_running.discard(10)


def test_meshcentral_sync_dispatches_users_via_thread_pool(client, admin_token, monkeypatch):
    from app.api import meshcentral as meshcentral_api

    meshcentral_api.reset_meshcentral_sync_cooldown()
    dispatched = []

    def fake_sync(db, sync_users=True):
        return {"synced": 1, "sync_users": sync_users}

    def fake_submit(executor, fn, *args, **kwargs):
        dispatched.append((executor, fn, args, kwargs))
        return None

    monkeypatch.setattr(meshcentral_api, "sync_meshcentral_devices", fake_sync)
    monkeypatch.setattr(meshcentral_api, "submit_with_context", fake_submit)
    try:
        res = client.post(
            "/api/meshcentral/sync?force=true",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert res.status_code == 200
        assert res.json()["synced"] == 1
        assert len(dispatched) == 1
        assert dispatched[0][0] is meshcentral_api._mesh_sync_executor
        assert dispatched[0][1] is meshcentral_api._sync_meshcentral_users_background
    finally:
        meshcentral_api.reset_meshcentral_sync_cooldown()


def test_meshcentral_telemetry_helpers_record_without_errors():
    from app.core.telemetry import (
        change_meshcentral_ws_active,
        record_meshcentral_operation,
        record_meshcentral_proxy_cache,
    )

    record_meshcentral_operation("sync_devices", 123.4, "ok")
    record_meshcentral_operation("http_proxy", 50.0, "http_5xx")
    change_meshcentral_ws_active("mstscrelay.ashx", 1)
    change_meshcentral_ws_active("mstscrelay.ashx", -1)
    record_meshcentral_proxy_cache("hit")
    record_meshcentral_proxy_cache("miss")
