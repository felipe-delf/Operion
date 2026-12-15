import inspect
import os
import pyodbc
import concurrent.futures
import threading
import time
import socket
import re

from app.core.telemetry import (
    change_active_jobs,
    get_tracer,
    record_broadcast_store_outcome,
    record_job_duration,
    record_odbc_operation,
    record_store_scan_duration,
    set_span_error,
    submit_with_context,
)

_tracer = get_tracer("operion.worker")

# Desabilita o connection pooling do pyodbc.
# Por padrão, conn.close() apenas devolve a conexão ao pool — a sessão
# permanece aberta no SQL Server, acumulando conexões ociosas.
# Com pooling=False, conn.close() encerra a sessão de verdade.
pyodbc.pooling = False

ACTIVE_JOBS = {}

_store_info_cache: dict[int | str, tuple[float, dict]] = {}
_store_info_cache_lock = threading.Lock()
_retaguarda_expected_cache: dict[str, tuple[float, str]] = {}
_retaguarda_expected_lock = threading.Lock()


def _get_store_info_cache_ttl() -> float:
    try:
        return max(0.0, float(os.getenv("STORE_INFO_CACHE_TTL_SECONDS", "120").strip()))
    except (TypeError, ValueError):
        return 120.0


def clear_store_info_cache() -> None:
    """Limpa o cache em memória de get_store_info e regras da Retaguarda (uso em testes)."""
    with _store_info_cache_lock:
        _store_info_cache.clear()
    with _retaguarda_expected_lock:
        _retaguarda_expected_cache.clear()

class WorkerExecutionError(Exception):
    pass


def _build_connection_string(server, db, uid, pwd, timeout=None) -> str:
    drivers = pyodbc.drivers()
    if "ODBC Driver 18 for SQL Server" in drivers:
        driver = "ODBC Driver 18 for SQL Server"
        trust = "TrustServerCertificate=yes;"
    elif "ODBC Driver 17 for SQL Server" in drivers:
        driver = "ODBC Driver 17 for SQL Server"
        trust = ""
    elif "SQL Server Native Client 11.0" in drivers:
        driver = "SQL Server Native Client 11.0"
        trust = ""
    else:
        driver = "SQL Server"
        trust = ""
        
    conn_str = (
        f"DRIVER={{{driver}}};"
        f"SERVER={server};"
        f"DATABASE={db};"
        f"UID={uid};"
        f"PWD={pwd};"
        f"{trust}"
    )
    if timeout is not None:
        conn_str += f"LoginTimeout={timeout};"
    return conn_str


def _is_reachable(ip_com_instancia: str, timeout_seg: float = 3.0) -> bool:
    """
    Faz um TCP ping na porta 1433 do host.
    Retorna True se a porta estiver acessível, False caso contrário.
    Usa apenas o IP/hostname (remove \\INSTANCIA antes de testar).
    Timeout padrão de 3 segundos para não travar a execução.
    """
    host = ip_com_instancia.split('\\')[0].strip()
    t0 = time.perf_counter()
    reachable = False
    with _tracer.start_as_current_span("odbc.tcp_probe") as span:
        span.set_attribute("net.peer.name", host)
        span.set_attribute("net.peer.port", 1433)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout_seg)
        try:
            resultado = sock.connect_ex((host, 1433))
            reachable = resultado == 0
            span.set_attribute("odbc.reachable", reachable)
            return reachable
        except Exception as exc:
            span.set_attribute("odbc.reachable", False)
            set_span_error(span, exc)
            return False
        finally:
            sock.close()
            duration_ms = (time.perf_counter() - t0) * 1000.0
            record_odbc_operation("tcp_probe", "TCP", duration_ms, "ok" if reachable else "offline")

class OdbcWorker:
    def __init__(self):
        import os
        self.retaguarda_ip = os.getenv('RETAGUARDA_IP', '127.0.0.1')
        self.retaguarda_db = os.getenv('RETAGUARDA_DB', 'RETAGUARDA')
        self.user = os.getenv('RETAGUARDA_USER', 'sa')
        self.password = os.getenv('RETAGUARDA_PWD', 'SenhaForteAqui')
        
        self.lojas_uid = os.getenv('LOJAS_UID', 'sa')
        self.lojas_pwd = os.getenv('LOJAS_PWD', 'SenhaForteAqui')

    def connect_retaguarda(self, query_timeout: int = 10):
        """
        Abre uma conexão com a Retaguarda.
        - LoginTimeout (via connection string): tempo máximo para estabelecer a conexão TCP.
        - O timeout de query é controlado via QueryTimeout na connection string.
        """
        t0 = time.perf_counter()
        outcome = "ok"
        with _tracer.start_as_current_span("odbc.retaguarda.connect") as span:
            span.set_attribute("db.system", "mssql")
            span.set_attribute("db.name", self.retaguarda_db)
            span.set_attribute("net.peer.name", self.retaguarda_ip)
            try:
                conn_str = _build_connection_string(
                    self.retaguarda_ip,
                    self.retaguarda_db,
                    self.user,
                    self.password,
                    timeout=5
                )
                conn = pyodbc.connect(conn_str, timeout=5)
                return conn
            except Exception as e:
                outcome = "connect_error"
                set_span_error(span, e)
                print(f"[ERRO] [WORKER] Erro ao conectar na Retaguarda: {e}")
                raise WorkerExecutionError(f"Falha de conexão com a Retaguarda: {e}")
            finally:
                record_odbc_operation(
                    "connect",
                    self.retaguarda_db,
                    (time.perf_counter() - t0) * 1000.0,
                    outcome,
                )

    def get_store_info(self, loja_id):
        try:
            cache_key: int | str = int(loja_id)
        except (TypeError, ValueError):
            cache_key = str(loja_id)

        ttl = _get_store_info_cache_ttl()
        if ttl > 0:
            with _store_info_cache_lock:
                cached = _store_info_cache.get(cache_key)
                if cached and (time.monotonic() - cached[0]) < ttl:
                    val = cached[1]
                    return {
                        "ip_servidor": val["ip_servidor"],
                        "pdvs": [dict(p) for p in val["pdvs"]],
                    }

        print(f"[BUSCA] [WORKER] Buscando dados da loja {loja_id} na Retaguarda...")
        t0 = time.perf_counter()
        outcome = "ok"
        conn = None
        with _tracer.start_as_current_span("odbc.retaguarda.get_store_info") as span:
            span.set_attribute("loja.id", str(loja_id))
            try:
                conn = self.connect_retaguarda()
                cursor = conn.cursor()

                # Busca o IP do Servidor da Loja
                cursor.execute(f"SELECT IP_SERVIDOR_LOJA FROM LOJAS WHERE LOJA = {loja_id}")
                row = cursor.fetchone()

                if not row:
                    raise WorkerExecutionError(f"Loja {loja_id} não encontrada na Retaguarda.")

                ip_servidor = row[0]

                # Busca os PDVs atrelados à Loja
                cursor.execute(f"SELECT B.CAIXA, B.IP FROM LOJAS A INNER JOIN LOJAS_PDV B ON B.REGISTRO = A.REGISTRO WHERE A.LOJA = {loja_id}")
                pdvs = [{"caixa": int(r[0]), "ip": r[1]} for r in cursor.fetchall()]

                span.set_attribute("store.pdv_count", len(pdvs))
                print(f"[OK] [WORKER] Dados da loja {loja_id} encontrados. Servidor: {ip_servidor}, PDVs: {len(pdvs)}")
                result = {"ip_servidor": ip_servidor, "pdvs": pdvs}
                if ttl > 0:
                    with _store_info_cache_lock:
                        _store_info_cache[cache_key] = (
                            time.monotonic(),
                            {"ip_servidor": ip_servidor, "pdvs": [dict(p) for p in pdvs]},
                        )
                return result
            except Exception as e:
                outcome = "sql_error"
                set_span_error(span, e)
                raise
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
                record_odbc_operation(
                    "get_store_info",
                    self.retaguarda_db,
                    (time.perf_counter() - t0) * 1000.0,
                    outcome,
                )

    def connect_target(self, ip_alvo, base, timeout=3):
        """Abre uma conexão ODBC reutilizável com um servidor ou PDV de loja."""
        t0 = time.perf_counter()
        outcome = "ok"
        with _tracer.start_as_current_span("odbc.target.connect") as span:
            span.set_attribute("db.system", "mssql")
            span.set_attribute("db.name", str(base))
            span.set_attribute("net.peer.name", str(ip_alvo))
            try:
                conn_str = _build_connection_string(
                    ip_alvo,
                    base,
                    self.lojas_uid,
                    self.lojas_pwd,
                    timeout=timeout,
                )
                conn = pyodbc.connect(conn_str, timeout=timeout)
                try:
                    conn.timeout = timeout
                except AttributeError:
                    pass
                return conn
            except Exception as e:
                outcome = "connect_error"
                set_span_error(span, e)
                raise WorkerExecutionError(str(e))
            finally:
                record_odbc_operation(
                    "connect",
                    str(base),
                    (time.perf_counter() - t0) * 1000.0,
                    outcome,
                )

    def execute_sql(self, ip_alvo, base, sql, timeout=10):
        """
        Executa um script SQL no alvo especificado.

        Fluxo:
          1. TCP ping rápido (3s) na porta 1433 — se offline, aborta imediatamente
          2. Pré-processa o SQL (remove GO e USE)
          3. Executa via ODBC com LoginTimeout=5s
        """
        t0 = time.perf_counter()
        outcome = "ok"
        odbc_timeout = 5  # segundos — Login + query timeout via pyodbc

        with _tracer.start_as_current_span("odbc.execute_sql") as span:
            span.set_attribute("db.system", "mssql")
            span.set_attribute("db.name", str(base))
            span.set_attribute("net.peer.name", str(ip_alvo))
            span.set_attribute("odbc.timeout_s", odbc_timeout)
            try:
                # ─ 1. Verifica se a máquina está online antes de tentar ODBC ──────────────
                print(f"[TESTE] [WORKER] Verificando conexão com {ip_alvo}...")
                if not _is_reachable(ip_alvo, timeout_seg=3.0):
                    outcome = "offline"
                    msg = f"Máquina offline ou porta 1433 fechada: {ip_alvo}"
                    print(f"[ERRO] [WORKER] {msg}")
                    raise WorkerExecutionError(msg)

                # ─ 2. Pré-processa o SQL (remove GO e USE <banco>) ─────────────────
                sql_clean = re.sub(r'^\s*GO\s*$', '', sql, flags=re.IGNORECASE | re.MULTILINE)
                sql_clean = re.sub(r'^\s*USE\s+\S+\s*;?\s*$', '', sql_clean, flags=re.IGNORECASE | re.MULTILINE)
                sql_clean = '\n'.join(line for line in sql_clean.splitlines() if line.strip())
                span.set_attribute("odbc.sql_length", len(sql_clean))
                print(f"[SQL] [WORKER] Conectando no banco '{base}' | SQL: {len(sql_clean)} chars")

                # ─ 3. Executa via ODBC ────────────────────────────────────────
                def _connect_and_run():
                    conn_str = _build_connection_string(
                        ip_alvo,
                        base,
                        self.lojas_uid,
                        self.lojas_pwd,
                        timeout=odbc_timeout
                    )
                    conn_str += f"QueryTimeout={odbc_timeout};"
                    conn = pyodbc.connect(conn_str, timeout=odbc_timeout)
                    cursor = conn.cursor()
                    try:
                        cursor.execute(sql_clean)
                        conn.commit()
                        print(f"[OK] [WORKER] Script executado com sucesso em {ip_alvo}")
                    except Exception as e:
                        conn.rollback()
                        raise e
                    finally:
                        conn.close()

                executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                future = executor.submit(_connect_and_run)
                try:
                    future.result(timeout=odbc_timeout + 5)  # Margem de segurança
                except concurrent.futures.TimeoutError:
                    outcome = "timeout"
                    msg = f"Timeout ({odbc_timeout}s) ao executar em {ip_alvo}"
                    print(f"[ERRO] [WORKER] {msg}")
                    raise WorkerExecutionError(msg)
                except Exception as e:
                    outcome = "sql_error"
                    print(f"[ERRO] [WORKER] Erro SQL em {ip_alvo}: {e}")
                    raise WorkerExecutionError(str(e))
                finally:
                    executor.shutdown(wait=False)
            except Exception as exc:
                if outcome == "ok":
                    outcome = "sql_error"
                span.set_attribute("odbc.outcome", outcome)
                set_span_error(span, exc)
                raise
            finally:
                if outcome == "ok":
                    span.set_attribute("odbc.outcome", "ok")
                record_odbc_operation(
                    "execute_sql",
                    str(base),
                    (time.perf_counter() - t0) * 1000.0,
                    outcome,
                )

    def execute_query(self, ip_alvo, base, sql, timeout=3, conn=None):
        t0 = time.perf_counter()
        outcome = "ok"

        if conn is not None:
            with _tracer.start_as_current_span("odbc.execute_query") as span:
                span.set_attribute("db.system", "mssql")
                span.set_attribute("db.name", str(base))
                span.set_attribute("net.peer.name", str(ip_alvo))
                span.set_attribute("odbc.timeout_s", timeout)
                cursor = None
                try:
                    try:
                        conn.timeout = timeout
                    except AttributeError:
                        pass
                    cursor = conn.cursor()
                    cursor.execute(sql)
                    row = cursor.fetchone()
                    span.set_attribute("odbc.outcome", "ok")
                    return str(row[0]) if row else ""
                except Exception as e:
                    outcome = "sql_error"
                    span.set_attribute("odbc.outcome", outcome)
                    set_span_error(span, e)
                    raise WorkerExecutionError(str(e))
                finally:
                    if cursor is not None:
                        try:
                            cursor.close()
                        except Exception:
                            pass
                    record_odbc_operation(
                        "execute_query",
                        str(base),
                        (time.perf_counter() - t0) * 1000.0,
                        outcome,
                    )

        def _connect_and_run():
            conn_str = _build_connection_string(
                ip_alvo,
                base,
                self.lojas_uid,
                self.lojas_pwd,
                timeout=timeout
            )
            local_conn = pyodbc.connect(conn_str, timeout=timeout)
            try:
                cursor = local_conn.cursor()
                cursor.execute(sql)
                row = cursor.fetchone()
                return str(row[0]) if row else ""
            finally:
                try:
                    local_conn.close()
                except Exception:
                    pass

        with _tracer.start_as_current_span("odbc.execute_query") as span:
            span.set_attribute("db.system", "mssql")
            span.set_attribute("db.name", str(base))
            span.set_attribute("net.peer.name", str(ip_alvo))
            span.set_attribute("odbc.timeout_s", timeout)
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            future = executor.submit(_connect_and_run)
            try:
                res = future.result(timeout=timeout + 2)
                span.set_attribute("odbc.outcome", "ok")
                return res
            except concurrent.futures.TimeoutError as e:
                outcome = "timeout"
                span.set_attribute("odbc.outcome", outcome)
                set_span_error(span, e)
                raise WorkerExecutionError(str(e))
            except Exception as e:
                outcome = "sql_error"
                span.set_attribute("odbc.outcome", outcome)
                set_span_error(span, e)
                raise WorkerExecutionError(str(e))
            finally:
                executor.shutdown(wait=False)
                record_odbc_operation(
                    "execute_query",
                    str(base),
                    (time.perf_counter() - t0) * 1000.0,
                    outcome,
                )

def _atualizar_log_db(log_id: int, status: str):
    """Atualiza o status_final do log de execução no banco de dados."""
    if not log_id:
        return
    try:
        from app.core.database import SessionLocal
        from app.models.execution_log import ExecutionLogModel
        db = SessionLocal()
        log = db.query(ExecutionLogModel).filter(ExecutionLogModel.id == log_id).first()
        if log:
            log.status_final = status
            db.commit()
        db.close()
        print(f"[LOG] Log #{log_id} atualizado para '{status}'")
    except Exception as e:
        print(f"[AVISO] [LOG] Falha ao atualizar log #{log_id}: {e}")


def run_script_task(job_id: str, script_nome: str, sql_servidor: str, sql_pdv: str,
                   loja_id: str, alvo: str, parametros: dict, log_id: int = None,
                   otel_links: list | None = None):
    """
    Executa um script SQL em background e atualiza o log ao finalizar.

    Alvos suportados:
      - SERVIDOR       → roda sql_servidor no Servidor (banco LOJA)
      - TODOS_PDVS     → roda sql_pdv em cada IP de caixa (banco PDV)
      - PDV_ESPECIFICO → roda sql_pdv em 1 caixa específico (banco PDV)
      - AMBOS          → SERVIDOR + TODOS_PDVS
      - SERVIDOR_PDV   → roda sql_pdv no Servidor (banco PDV)
    """
    print(f"[INICIADO] [WORKER INICIADO] Job: {job_id} | Script '{script_nome}' | Loja: {loja_id} | Alvo: {alvo}")
    ACTIVE_JOBS[job_id] = {"status": "rodando", "etapas": []}

    def update_etapa(nome, status, detalhe=None):
        for e in ACTIVE_JOBS[job_id]["etapas"]:
            if e["nome"] == nome:
                e["status"] = status
                if detalhe:
                    e["detalhe"] = detalhe
                return
        entry = {"nome": nome, "status": status}
        if detalhe:
            entry["detalhe"] = detalhe
        ACTIVE_JOBS[job_id]["etapas"].append(entry)

    parametros = parametros or {}
    parametros["loja"] = loja_id
    parametros["loja_id"] = loja_id

    worker = OdbcWorker()
    t0 = time.perf_counter()
    change_active_jobs("script", 1)

    with _tracer.start_as_current_span("worker.run_script", links=otel_links or []) as span:
        span.set_attribute("job.id", str(job_id))
        span.set_attribute("script.nome", str(script_nome))
        span.set_attribute("loja.id", str(loja_id))
        span.set_attribute("job.alvo", str(alvo))

        try:
            update_etapa(f"Conectando na Retaguarda ({worker.retaguarda_ip})", "rodando")
            store_info = worker.get_store_info(loja_id)
            update_etapa(f"Conectando na Retaguarda ({worker.retaguarda_ip})", "sucesso")

            # 1. Alvo SERVIDOR ou AMBOS: roda sql_servidor no Servidor (banco LOJA)
            if alvo in ["SERVIDOR", "AMBOS"] and sql_servidor:
                etapa_nome = f"Servidor da Loja ({store_info['ip_servidor']})"
                update_etapa(etapa_nome, "rodando")
                sql_final = sql_servidor
                for key, val in parametros.items():
                    sql_final = sql_final.replace(f"{{{key}}}", str(val))
                with _tracer.start_as_current_span("worker.target.servidor") as t_span:
                    t_span.set_attribute("net.peer.name", str(store_info["ip_servidor"]))
                    try:
                        worker.execute_sql(store_info["ip_servidor"], "LOJA", sql_final)
                        update_etapa(etapa_nome, "sucesso")
                    except Exception as e:
                        set_span_error(t_span, e)
                        update_etapa(etapa_nome, "erro", detalhe=str(e))

            # 2. Alvo SERVIDOR_PDV: roda sql_pdv no Servidor (banco PDV)
            if alvo == "SERVIDOR_PDV" and sql_pdv:
                etapa_nome = f"Servidor da Loja - Banco PDV ({store_info['ip_servidor']})"
                update_etapa(etapa_nome, "rodando")
                sql_final = sql_pdv
                for key, val in parametros.items():
                    sql_final = sql_final.replace(f"{{{key}}}", str(val))
                with _tracer.start_as_current_span("worker.target.servidor_pdv") as t_span:
                    t_span.set_attribute("net.peer.name", str(store_info["ip_servidor"]))
                    try:
                        worker.execute_sql(store_info["ip_servidor"], "PDV", sql_final)
                        update_etapa(etapa_nome, "sucesso")
                    except Exception as e:
                        set_span_error(t_span, e)
                        update_etapa(etapa_nome, "erro", detalhe=str(e))

            # 3. Alvos que rodam em PDVs individuais
            if alvo in ["TODOS_PDVS", "PDV_ESPECIFICO", "AMBOS"] and sql_pdv:
                pdvs_alvo = store_info["pdvs"]
                if alvo == "PDV_ESPECIFICO":
                    try:
                        c_val = parametros.get("caixa", 0)
                        numero_caixa = int(c_val) if c_val else 0
                    except (ValueError, TypeError):
                        numero_caixa = 0
                    pdvs_alvo = [p for p in pdvs_alvo if p["caixa"] == numero_caixa]

                for pdv in pdvs_alvo:
                    etapa_nome = f"PDV Caixa {pdv['caixa']} ({pdv['ip']})"
                    update_etapa(etapa_nome, "rodando")
                    sql_final = sql_pdv.replace("{caixa}", str(pdv["caixa"]))
                    for key, val in parametros.items():
                        sql_final = sql_final.replace(f"{{{key}}}", str(val))
                    with _tracer.start_as_current_span("worker.target.pdv") as t_span:
                        t_span.set_attribute("pdv.caixa", int(pdv["caixa"]))
                        t_span.set_attribute("net.peer.name", str(pdv["ip"]))
                        try:
                            worker.execute_sql(pdv["ip"], "PDV", sql_final)
                            update_etapa(etapa_nome, "sucesso")
                        except Exception as e:
                            set_span_error(t_span, e)
                            update_etapa(etapa_nome, "erro", detalhe=str(e))
                    time.sleep(0.3)

            ACTIVE_JOBS[job_id]["status"] = "concluido"
            print(f"[FIM] [WORKER FINALIZADO] Script '{script_nome}' concluído.")

        except Exception as e:
            set_span_error(span, e)
            update_etapa("Falha Geral", "erro", detalhe=str(e))
            ACTIVE_JOBS[job_id]["status"] = "erro"
            ACTIVE_JOBS[job_id]["erro_detalhe"] = str(e)
            print(f"[ERRO] [WORKER FATAL] {e}")

        finally:
            final_status = ACTIVE_JOBS[job_id]["status"]
            span.set_attribute("job.status", final_status)
            change_active_jobs("script", -1)
            record_job_duration("script", final_status, time.perf_counter() - t0)
            # Persiste o status real no banco (pendente → concluido ou erro)
            _atualizar_log_db(log_id, final_status)


# ── BROADCAST: roda um script em TODAS as lojas ativas ──────────────────────────────────

def run_broadcast_task(job_id: str, script_nome: str, sql_servidor: str, sql_pdv: str,
                       alvo: str, parametros: dict, lojas: list, log_id: int = None,
                       otel_links: list | None = None):
    """
    Roda um script em TODAS as lojas fornecidas, uma por uma.
    Cada loja gera uma etapa no ACTIVE_JOBS com sub-etapas de resultado.
    Ao final, monta um 'relatorio' detalhado com lojas offline, lojas com erro,
    PDVs individuais com falha e um resumo consolidado.

    lojas: lista de dicts [{"id": int, "nome": str}, ...]
    """
    print(f"[BROADCAST] [BROADCAST INICIADO] Job: {job_id} | Script '{script_nome}' | {len(lojas)} lojas | Alvo: {alvo}")
    ACTIVE_JOBS[job_id] = {
        "status": "rodando",
        "etapas": [],
        "broadcast": True,
        "total_lojas": len(lojas),
        "relatorio": None
    }

    def update_etapa(nome, status, detalhe=None):
        for e in ACTIVE_JOBS[job_id]["etapas"]:
            if e["nome"] == nome:
                e["status"] = status
                if detalhe:
                    e["detalhe"] = detalhe
                return
        entry = {"nome": nome, "status": status}
        if detalhe:
            entry["detalhe"] = detalhe
        ACTIVE_JOBS[job_id]["etapas"].append(entry)

    worker = OdbcWorker()
    erros = 0
    t0 = time.perf_counter()
    change_active_jobs("broadcast", 1)

    # ── Estruturas para o relatório final ─────────────────────────────────────
    rel_lojas_sucesso = []        # [{"id", "nome"}]
    rel_lojas_offline = []        # [{"id", "nome", "detalhe"}]
    rel_lojas_erro_servidor = []  # [{"id", "nome", "detalhe"}]
    rel_pdvs_erro = []            # [{"loja_id", "loja_nome", "caixa", "ip", "detalhe"}]

    status_final = "erro"
    with _tracer.start_as_current_span("worker.broadcast", links=otel_links or []) as span:
        span.set_attribute("job.id", str(job_id))
        span.set_attribute("script.nome", str(script_nome))
        span.set_attribute("job.alvo", str(alvo))
        span.set_attribute("broadcast.total_lojas", len(lojas))

        try:
            for loja in lojas:
                loja_id  = str(loja["id"])
                loja_nom = loja.get("nome", f"Loja {loja_id}")
                etapa_nome = f"{loja_nom} (#{loja_id})"
                update_etapa(etapa_nome, "rodando")

                params = dict(parametros or {})
                params["loja"] = loja_id
                params["loja_id"] = loja_id

                loja_teve_erro = False
                loja_offline = False
                loja_erro_servidor = False
                pdv_erros_loja = []

                with _tracer.start_as_current_span("worker.broadcast.loja") as loja_span:
                    loja_span.set_attribute("loja.id", loja_id)
                    loja_span.set_attribute("loja.nome", str(loja_nom))
                    try:
                        store_info = worker.get_store_info(loja_id)

                        # — Servidor (banco LOJA)
                        if alvo in ["SERVIDOR", "AMBOS"] and sql_servidor:
                            sql_f = sql_servidor
                            for k, v in params.items():
                                sql_f = sql_f.replace(f"{{{k}}}", str(v))
                            try:
                                worker.execute_sql(store_info["ip_servidor"], "LOJA", sql_f)
                            except Exception as srv_e:
                                detalhe_srv = str(srv_e)
                                loja_teve_erro = True
                                is_offline = "offline" in detalhe_srv.lower() or "1433" in detalhe_srv
                                if is_offline:
                                    loja_offline = True
                                    rel_lojas_offline.append({"id": loja_id, "nome": loja_nom, "alvo": "Servidor", "detalhe": detalhe_srv})
                                else:
                                    loja_erro_servidor = True
                                    rel_lojas_erro_servidor.append({"id": loja_id, "nome": loja_nom, "alvo": "Servidor", "detalhe": detalhe_srv})
                                print(f"[AVISO] [BROADCAST] Servidor da {loja_nom}: {srv_e}")

                        # — Servidor (banco PDV)
                        if alvo == "SERVIDOR_PDV" and sql_pdv:
                            sql_f = sql_pdv
                            for k, v in params.items():
                                sql_f = sql_f.replace(f"{{{k}}}", str(v))
                            try:
                                worker.execute_sql(store_info["ip_servidor"], "PDV", sql_f)
                            except Exception as srv_e:
                                detalhe_srv = str(srv_e)
                                loja_teve_erro = True
                                is_offline = "offline" in detalhe_srv.lower() or "1433" in detalhe_srv
                                if is_offline:
                                    loja_offline = True
                                    rel_lojas_offline.append({"id": loja_id, "nome": loja_nom, "alvo": "Servidor (PDV)", "detalhe": detalhe_srv})
                                else:
                                    loja_erro_servidor = True
                                    rel_lojas_erro_servidor.append({"id": loja_id, "nome": loja_nom, "alvo": "Servidor (PDV)", "detalhe": detalhe_srv})

                        # — Todos os caixas
                        if alvo in ["TODOS_PDVS", "AMBOS"] and sql_pdv:
                            for pdv in store_info["pdvs"]:
                                sql_f = sql_pdv.replace("{caixa}", str(pdv["caixa"]))
                                for k, v in params.items():
                                    sql_f = sql_f.replace(f"{{{k}}}", str(v))
                                try:
                                    worker.execute_sql(pdv["ip"], "PDV", sql_f)
                                except Exception as pdv_e:
                                    detalhe_pdv = str(pdv_e)
                                    loja_teve_erro = True
                                    pdv_erros_loja.append({
                                        "loja_id": loja_id,
                                        "loja_nome": loja_nom,
                                        "caixa": pdv["caixa"],
                                        "ip": pdv["ip"],
                                        "detalhe": detalhe_pdv,
                                        "offline": "offline" in detalhe_pdv.lower() or "1433" in detalhe_pdv
                                    })
                                    print(f"[AVISO] [BROADCAST] PDV {pdv['caixa']} da {loja_nom}: {pdv_e}")
                                time.sleep(0.3)

                        rel_pdvs_erro.extend(pdv_erros_loja)

                        if loja_teve_erro:
                            erros += 1
                            update_etapa(etapa_nome, "erro", detalhe="Falha parcial — verifique o relatório final.")
                            if loja_offline:
                                outcome = "offline"
                            elif loja_erro_servidor:
                                outcome = "erro_servidor"
                            else:
                                outcome = "erro_pdv"
                            loja_span.set_attribute("broadcast.loja_outcome", outcome)
                            record_broadcast_store_outcome(outcome)
                        else:
                            update_etapa(etapa_nome, "sucesso")
                            rel_lojas_sucesso.append({"id": loja_id, "nome": loja_nom})
                            loja_span.set_attribute("broadcast.loja_outcome", "sucesso")
                            record_broadcast_store_outcome("sucesso")

                    except Exception as e:
                        erros += 1
                        set_span_error(loja_span, e)
                        detalhe_str = str(e)
                        update_etapa(etapa_nome, "erro", detalhe=detalhe_str)
                        is_offline = "offline" in detalhe_str.lower() or "1433" in detalhe_str
                        if is_offline:
                            rel_lojas_offline.append({"id": loja_id, "nome": loja_nom, "alvo": "Conexão", "detalhe": detalhe_str})
                            loja_span.set_attribute("broadcast.loja_outcome", "offline")
                            record_broadcast_store_outcome("offline")
                        else:
                            rel_lojas_erro_servidor.append({"id": loja_id, "nome": loja_nom, "alvo": "Geral", "detalhe": detalhe_str})
                            loja_span.set_attribute("broadcast.loja_outcome", "erro_geral")
                            record_broadcast_store_outcome("erro_geral")
                        print(f"[ERRO] [BROADCAST] Falha na {loja_nom}: {e}")

                time.sleep(0.5)  # Pausa entre lojas para não sobrecarregar a rede

            # ── Monta o relatório final ────────────────────────────────────────────────
            total_pdvs_erro = len(rel_pdvs_erro)
            total_offline = len(rel_lojas_offline)
            total_erros_servidor = len(rel_lojas_erro_servidor)
            total_sucesso = len(rel_lojas_sucesso)

            relatorio = {
                "script_nome": script_nome,
                "total_lojas": len(lojas),
                "total_sucesso": total_sucesso,
                "total_offline": total_offline,
                "total_erros_servidor": total_erros_servidor,
                "total_pdvs_com_erro": total_pdvs_erro,
                "lojas_sucesso": rel_lojas_sucesso,
                "lojas_offline": rel_lojas_offline,
                "lojas_erro_servidor": rel_lojas_erro_servidor,
                "pdvs_com_erro": rel_pdvs_erro
            }

            status_final = "concluido" if erros == 0 else ("erro" if erros == len(lojas) else "concluido")
            ACTIVE_JOBS[job_id]["status"] = status_final
            ACTIVE_JOBS[job_id]["erros_count"] = erros
            ACTIVE_JOBS[job_id]["relatorio"] = relatorio
            span.set_attribute("broadcast.total_sucesso", total_sucesso)
            span.set_attribute("broadcast.total_offline", total_offline)
            span.set_attribute("broadcast.total_erros", erros)
            print(f"[FIM] [BROADCAST FINALIZADO] {len(lojas) - erros}/{len(lojas)} lojas com sucesso. "
                  f"Offline: {total_offline} | Erros Servidor: {total_erros_servidor} | PDVs com erro: {total_pdvs_erro}")
            _atualizar_log_db(log_id, status_final)
        except Exception as exc:
            set_span_error(span, exc)
            ACTIVE_JOBS[job_id]["status"] = "erro"
            ACTIVE_JOBS[job_id]["erro_detalhe"] = str(exc)
            _atualizar_log_db(log_id, "erro")
            raise
        finally:
            change_active_jobs("broadcast", -1)
            record_job_duration("broadcast", ACTIVE_JOBS[job_id]["status"], time.perf_counter() - t0)


def run_store_scan(loja_id: int, regras: list):
    t0 = time.perf_counter()
    with _tracer.start_as_current_span("audit.store_scan") as scan_span:
        scan_span.set_attribute("loja.id", str(loja_id))
        scan_span.set_attribute("audit.rules_count", len(regras))

        try:
            worker = OdbcWorker()
            store_info = worker.get_store_info(loja_id)

            # Pre-processa o "Valor Esperado" de todas as regras reutilizando cache + 1 conexão na Retaguarda
            regras_processadas = []
            ret_ttl = _get_store_info_cache_ttl()
            with _tracer.start_as_current_span("audit.pre_process_retaguarda") as pre_span:
                ret_conn = None
                try:
                    for regra in regras:
                        esperado = regra.valor_esperado.strip()
                        if getattr(regra, "valor_esperado_is_query", False) or esperado.upper().startswith("SELECT"):
                            sql_ret = esperado.replace("{loja_id}", str(loja_id)).replace("{loja}", str(loja_id))
                            cached_val = None
                            if ret_ttl > 0:
                                with _retaguarda_expected_lock:
                                    entry = _retaguarda_expected_cache.get(sql_ret)
                                    if entry and (time.monotonic() - entry[0]) < ret_ttl:
                                        cached_val = entry[1]
                            if cached_val is not None:
                                esperado = cached_val
                            else:
                                cursor = None
                                try:
                                    if ret_conn is None:
                                        ret_conn = worker.connect_retaguarda()
                                    cursor = ret_conn.cursor()
                                    cursor.execute(sql_ret)
                                    row = cursor.fetchone()
                                    esperado = str(row[0]).strip() if row else "VAZIO_NA_RETAGUARDA"
                                    if ret_ttl > 0:
                                        with _retaguarda_expected_lock:
                                            _retaguarda_expected_cache[sql_ret] = (time.monotonic(), esperado)
                                except Exception:
                                    if ret_conn is not None:
                                        try:
                                            ret_conn.close()
                                        except Exception:
                                            pass
                                        ret_conn = None
                                    esperado = "ERRO_SQL_RETAGUARDA"
                                finally:
                                    if cursor is not None:
                                        try:
                                            cursor.close()
                                        except Exception:
                                            pass

                        regras_processadas.append({
                            "grupo_nome": regra.grupo.nome if regra.grupo else regra.nome,
                            "grupo_descricao": regra.grupo.descricao if regra.grupo and regra.grupo.descricao else "Verificação de parametrização.",
                            "regra_nome": regra.nome,
                            "tipo_alvo": regra.tipo_alvo,
                            "sql_query": regra.sql_query,
                            "valor_esperado": esperado
                        })
                finally:
                    if ret_conn is not None:
                        try:
                            ret_conn.close()
                        except Exception:
                            pass
                pre_span.set_attribute("audit.processed_rules_count", len(regras_processadas))

            resultado = {
                "loja_id": loja_id,
                "servidor": {"status": "offline", "parametros": [], "erros": []},
                "pdvs": []
            }

            def check_target(ip, is_servidor, caixa_id=None):
                base = "LOJA" if is_servidor else "PDV"
                tipo_alvo_req = "SERVIDOR" if is_servidor else "PDV"

                with _tracer.start_as_current_span("audit.check_target") as target_span:
                    target_span.set_attribute("net.peer.name", str(ip))
                    target_span.set_attribute("target.type", tipo_alvo_req)
                    if caixa_id is not None:
                        target_span.set_attribute("pdv.caixa", int(caixa_id))

                    status = "online"
                    parametros_ok = []
                    erros = []

                    # Faz um PING rápido na porta 1433 do TCP para não travar o ThreadPool com timeouts longos
                    clean_ip = ip.split('\\')[0]
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(1.0)
                    try:
                        result = sock.connect_ex((clean_ip, 1433))
                        sock.close()
                        if result != 0:
                            target_span.set_attribute("target.status", "offline")
                            return {"ip": ip, "caixa": caixa_id, "status": "offline", "parametros": [], "erros": []}
                    except Exception:
                        sock.close()
                        target_span.set_attribute("target.status", "offline")
                        return {"ip": ip, "caixa": caixa_id, "status": "offline", "parametros": [], "erros": []}

                    use_shared_conn = "conn" in inspect.signature(worker.execute_query).parameters
                    target_conn = None
                    if use_shared_conn:
                        try:
                            target_conn = worker.connect_target(ip, base, timeout=3)
                        except Exception:
                            target_span.set_attribute("target.status", "offline")
                            return {"ip": ip, "caixa": caixa_id, "status": "offline", "parametros": [], "erros": []}

                    try:
                        try:
                            if use_shared_conn:
                                worker.execute_query(ip, base, "SELECT 1", timeout=3, conn=target_conn)
                            else:
                                worker.execute_query(ip, base, "SELECT 1", timeout=3)
                        except Exception:
                            target_span.set_attribute("target.status", "offline")
                            return {"ip": ip, "caixa": caixa_id, "status": "offline", "parametros": [], "erros": []}

                        target_span.set_attribute("target.status", "online")

                        # Agrupar regras por nome do grupo para consolidar em uma unica TAG
                        regras_agrupadas = {}
                        for regra in regras_processadas:
                            if regra["tipo_alvo"] in [tipo_alvo_req, "AMBOS"]:
                                nome_g = regra["grupo_nome"]
                                if nome_g not in regras_agrupadas:
                                    regras_agrupadas[nome_g] = {"descricao": regra["grupo_descricao"], "regras": []}
                                regras_agrupadas[nome_g]["regras"].append(regra)

                        for nome_grupo, data_grupo in regras_agrupadas.items():
                            regras_ok = []
                            regras_erro = []

                            for regra in data_grupo["regras"]:
                                with _tracer.start_as_current_span("audit.rule") as rule_span:
                                    rule_span.set_attribute("audit.rule_name", str(regra["regra_nome"]))
                                    rule_span.set_attribute("audit.group_name", str(nome_grupo))
                                    try:
                                        if use_shared_conn:
                                            res = worker.execute_query(ip, base, regra["sql_query"], timeout=3, conn=target_conn)
                                        else:
                                            res = worker.execute_query(ip, base, regra["sql_query"], timeout=3)
                                        res_stripped = res.strip()
                                        passed = res_stripped.upper() == regra["valor_esperado"].upper()
                                        rule_span.set_attribute("audit.passed", passed)
                                        if passed:
                                            regras_ok.append(regra)
                                        else:
                                            regras_erro.append((regra, f"Retornou: {res_stripped}"))
                                    except Exception as e:
                                        rule_span.set_attribute("audit.passed", False)
                                        set_span_error(rule_span, e)
                                        regras_erro.append((regra, "Erro na Query SQL"))

                            if not regras_erro:
                                # Todas as regras do grupo passaram
                                tooltip_lines = [f"Objetivo: {data_grupo['descricao']}\n", "Regras analisadas:"]
                                for regra in regras_ok:
                                    tooltip_lines.append(f"• {regra['regra_nome']} (Esp: {regra['valor_esperado']})")
                                tooltip = "\n".join(tooltip_lines)
                                parametros_ok.append({"nome": nome_grupo, "tooltip": f"Validações OK:\n{tooltip}"})
                            else:
                                # Pelo menos uma regra falhou
                                tooltip_lines = [f"Objetivo: {data_grupo['descricao']}\n", "Parâmetro(s) incorreto(s):"]
                                erros_do_grupo = []
                                for regra, erro_msg in regras_erro:
                                    tooltip_lines.append(f"• {regra['regra_nome']} -> {erro_msg} (Esperado: {regra['valor_esperado']})")
                                    erros_do_grupo.append(erro_msg)

                                tooltip = "\n".join(tooltip_lines)
                                msg_erro = nome_grupo
                                erros.append({"nome": msg_erro, "tooltip": f"Falha na validação:\n{tooltip}"})

                        return {"ip": ip, "caixa": caixa_id, "status": status, "parametros": parametros_ok, "erros": erros}
                    finally:
                        if target_conn is not None:
                            try:
                                target_conn.close()
                            except Exception:
                                pass

            with concurrent.futures.ThreadPoolExecutor(max_workers=15) as executor:
                futures = []
                futures.append(submit_with_context(executor, check_target, store_info["ip_servidor"], True))

                for pdv in store_info["pdvs"]:
                    futures.append(submit_with_context(executor, check_target, pdv["ip"], False, pdv["caixa"]))

                for future in concurrent.futures.as_completed(futures):
                    res = future.result()
                    if res.get("caixa") is None:
                        resultado["servidor"] = {
                            "status": res["status"],
                            "parametros": res["parametros"],
                            "erros": res["erros"]
                        }
                    else:
                        resultado["pdvs"].append({
                            "id": res["caixa"],
                            "status": res["status"],
                            "parametros": res["parametros"],
                            "erros": res["erros"]
                        })

            resultado["pdvs"] = sorted(resultado["pdvs"], key=lambda x: x["id"])
            return resultado
        except Exception as exc:
            set_span_error(scan_span, exc)
            raise
        finally:
            record_store_scan_duration("audit", time.perf_counter() - t0)

