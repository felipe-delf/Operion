"""Consulta direta ao Prometheus e Tempo para diagnóstico rápido de gargalos e erros do Operion."""
import json
import os
import sys
import urllib.parse
import urllib.request

PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://192.168.3.180:9090").rstrip("/")
TEMPO_URL = os.getenv("TEMPO_URL", "http://192.168.3.180:3200").rstrip("/")


def _get_json(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def query_prometheus(expr: str) -> list[dict]:
    url = f"{PROMETHEUS_URL}/api/v1/query?query={urllib.parse.quote(expr)}"
    data = _get_json(url)
    return data.get("data", {}).get("result", [])


def query_tempo(traceql: str, limit: int = 10) -> list[dict]:
    url = f"{TEMPO_URL}/api/search?q={urllib.parse.quote(traceql)}&limit={limit}"
    data = _get_json(url)
    return data.get("traces", [])


def _fmt_float(raw: str, suffix: str = "") -> str:
    try:
        val = float(raw)
        if val != val:  # NaN
            return "NaN"
        return f"{val:.2f}{suffix}"
    except (TypeError, ValueError):
        return str(raw)


def main() -> int:
    window = sys.argv[1] if len(sys.argv) > 1 else "1h"
    print(f"=== Operion Observability Check (Prometheus={PROMETHEUS_URL} | Tempo={TEMPO_URL} | window={window}) ===")

    print("\n[1] Top 10 Rotas Mais Lentas (P95)")
    slow_routes = query_prometheus(
        f'topk(10, histogram_quantile(0.95, sum by (le, http_method, http_target) '
        f'(rate(http_server_duration_milliseconds_bucket{{service_name="operion-backend"}}[{window}]))))'
    )
    for item in slow_routes:
        m = item.get("metric", {})
        val = item.get("value", [None, "NaN"])[1]
        if val == "NaN":
            continue
        print(f"  - {m.get('http_method', '?')} {m.get('http_target', '?')}: {_fmt_float(val, ' ms')}")

    print("\n[2] Erros HTTP (4xx / 5xx)")
    http_errors = query_prometheus(
        f'topk(10, sum by (http_method, http_target, http_status_code) '
        f'(increase(http_server_duration_milliseconds_count{{service_name="operion-backend", http_status_code=~"4..|5.."}}[{window}])) > 0)'
    )
    if not http_errors:
        print("  - Nenhum erro HTTP registrado.")
    for item in http_errors:
        m = item.get("metric", {})
        val = item.get("value", [None, "0"])[1]
        print(f"  - HTTP {m.get('http_status_code')} | {m.get('http_method')} {m.get('http_target')}: {_fmt_float(val)}")

    print("\n[3] ODBC — Latência Média e Erros")
    odbc_avg = query_prometheus(
        f'sum by (operation, db_name) (rate(operion_odbc_duration_milliseconds_sum{{service_name="operion-backend"}}[{window}])) '
        f'/ clamp_min(sum by (operation, db_name) (rate(operion_odbc_duration_milliseconds_count{{service_name="operion-backend"}}[{window}])), 0.0001)'
    )
    for item in odbc_avg:
        m = item.get("metric", {})
        val = item.get("value", [None, "0"])[1]
        print(f"  - {m.get('operation')} · {m.get('db_name')}: {_fmt_float(val, ' ms')}")

    odbc_errs = query_prometheus(
        f'sum by (operation, db_name, error_type) (increase(operion_odbc_errors_total{{service_name="operion-backend"}}[{window}])) > 0'
    )
    if not odbc_errs:
        print("  - Erros ODBC: 0")
    for item in odbc_errs:
        m = item.get("metric", {})
        val = item.get("value", [None, "0"])[1]
        print(f"  - ERRO ODBC {m.get('operation')} · {m.get('db_name')} ({m.get('error_type')}): {_fmt_float(val)}")

    print("\n[4] Tempo — Traces Lentos (> 500ms) e Erros")
    slow_traces = query_tempo('{ resource.service.name = "operion-backend" && duration > 500ms }', limit=10)
    if not slow_traces:
        print("  - Nenhum trace > 500ms encontrado.")
    for tr in slow_traces:
        print(f"  - {tr.get('traceID')} | {tr.get('rootTraceName')} | {tr.get('durationMs')} ms")

    err_traces = query_tempo('{ resource.service.name = "operion-backend" && (status = error || span.http.status_code >= 500) }', limit=10)
    if not err_traces:
        print("  - Nenhum trace com erro/5xx encontrado.")
    for tr in err_traces:
        print(f"  - [ERRO] {tr.get('traceID')} | {tr.get('rootTraceName')} | {tr.get('durationMs')} ms")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
