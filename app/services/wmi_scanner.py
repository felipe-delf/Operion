"""
wmi_scanner.py — Coleta dados dos PCs via SQL Server (ODBC).

Compatível com SQL Server 2008, 2012, 2014 e superiores.
Não usa WMI — toda coleta é feita via conexão ODBC já existente no sistema.

Estratégia de compatibilidade:
  - RAM: tenta physical_memory_kb (2012+), cai em physical_memory_in_bytes (2008/2005)
  - IP local: via sys.dm_exec_connections (disponível em todas as versões)
  - Versão do Windows: extraída de @@VERSION (universal)
"""

import pyodbc
import concurrent.futures
import socket
import os
import logging
import time
from datetime import datetime
from dotenv import load_dotenv

from app.core.telemetry import (
    get_tracer,
    record_store_scan_duration,
    set_span_error,
    submit_with_context,
)

load_dotenv()

log = logging.getLogger("wmi_scanner")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_tracer = get_tracer("operion.wmi_scanner")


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

# ── Query base — 100% compatível com SQL Server 2008+ ───────────────────────
# NÃO inclui physical_memory_kb (não existe no 2008) — RAM é buscada separado
SQL_PC_INFO = """
SELECT
    CAST(SERVERPROPERTY('ComputerNamePhysicalNetBIOS') AS VARCHAR(255)) AS hostname,
    CAST(SERVERPROPERTY('ProductVersion')              AS VARCHAR(50))  AS sql_version,
    CAST(SERVERPROPERTY('Edition')                     AS VARCHAR(100)) AS sql_edition,
    CAST(SERVERPROPERTY('ProductLevel')                AS VARCHAR(20))  AS sql_level,
    DATEDIFF(SECOND, sqlserver_start_time, GETDATE())                   AS uptime_seg,
    cpu_count                                                           AS cpu_nucleos,
    CAST(@@VERSION AS VARCHAR(1000))                                    AS full_version
FROM sys.dm_os_sys_info
"""

# ── RAM: SQL 2012+ usa physical_memory_kb ────────────────────────────────────
SQL_RAM_NOVO = "SELECT physical_memory_kb / 1024 FROM sys.dm_os_sys_info"

# ── RAM: SQL 2008/2005 usa physical_memory_in_bytes ──────────────────────────
SQL_RAM_LEGADO = "SELECT physical_memory_in_bytes / 1048576 FROM sys.dm_os_sys_info"

# ── IP local do servidor (via sessão SQL ativa) ───────────────────────────────
SQL_IP_LOCAL = """
SELECT TOP 1 local_net_address
FROM sys.dm_exec_connections
WHERE session_id = @@SPID
"""


def _get_lojas_conn_params():
    """Lê credenciais ODBC das lojas do .env."""
    return os.getenv("LOJAS_UID", "sa"), os.getenv("LOJAS_PWD", "sua_senha_aqui")


def _connect_target(ip: str, database: str, timeout: int = 5):
    """Abre conexão ODBC no alvo (servidor ou PDV). Retorna None se falhar."""
    uid, pwd = _get_lojas_conn_params()
    try:
        conn_str = _build_connection_string(ip, database, uid, pwd, timeout=timeout)
        conn = pyodbc.connect(conn_str, timeout=timeout)
        return conn
    except Exception:
        return None


def _check_port(ip: str, port: int = 1433, timeout: float = 1.5) -> bool:
    """Ping TCP rápido — evita timeouts longos em IPs offline."""
    clean_ip = ip.split("\\")[0].strip()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        result = sock.connect_ex((clean_ip, port))
        sock.close()
        return result == 0
    except Exception:
        sock.close()
        return False


def _query_ram(cursor) -> int | None:
    """
    Tenta obter a RAM total em MB.
    SQL 2012+  → physical_memory_kb  / 1024
    SQL 2008   → physical_memory_in_bytes / 1048576
    """
    # Tenta coluna nova (2012+)
    try:
        cursor.execute(SQL_RAM_NOVO)
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
    except Exception:
        pass

    # Fallback para coluna legada (2008/2005)
    try:
        cursor.execute(SQL_RAM_LEGADO)
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
    except Exception:
        pass

    return None


def _query_ip_local(cursor) -> str | None:
    """Obtém o IP local do servidor via sessão SQL ativa."""
    try:
        cursor.execute(SQL_IP_LOCAL)
        row = cursor.fetchone()
        if row and row[0]:
            return str(row[0]).strip()
    except Exception:
        pass
    return None


def _query_disk_space(cursor) -> tuple[int | None, int | None]:
    """
    Retorna (total_gb, livre_gb) do disco onde o banco de dados está localizado.
    Usa sys.dm_os_volume_stats como principal e xp_fixeddrives como fallback.
    """
    # 1. Estratégia Principal (SQL Server 2008 R2 SP1+)
    try:
        query = """
        SELECT TOP 1
            CAST(total_bytes / 1073741824 AS INT) AS total_gb,
            CAST(available_bytes / 1073741824 AS INT) AS livre_gb
        FROM sys.master_files AS f
        CROSS APPLY sys.dm_os_volume_stats(f.database_id, f.file_id)
        WHERE f.database_id = DB_ID()
        """
        cursor.execute(query)
        row = cursor.fetchone()
        if row and row[0] is not None and row[1] is not None:
            return int(row[0]), int(row[1])
    except Exception:
        pass

    # Fallback 2: sys.dm_os_volume_stats sem filtro de DB_ID
    try:
        query = """
        SELECT TOP 1
            CAST(total_bytes / 1073741824 AS INT) AS total_gb,
            CAST(available_bytes / 1073741824 AS INT) AS livre_gb
        FROM sys.master_files AS f
        CROSS APPLY sys.dm_os_volume_stats(f.database_id, f.file_id)
        """
        cursor.execute(query)
        row = cursor.fetchone()
        if row and row[0] is not None and row[1] is not None:
            return int(row[0]), int(row[1])
    except Exception:
        pass

    # 2. Fallback (SQL Server 2008 / 2005 sem sys.dm_os_volume_stats)
    try:
        cursor.execute("EXEC xp_fixeddrives")
        rows = cursor.fetchall()
        if rows:
            # Tenta encontrar o driver C, senão pega o primeiro
            drive_c = None
            for r in rows:
                if str(r[0]).upper() == "C":
                    drive_c = r
                    break
            target_drive = drive_c if drive_c else rows[0]
            livre_mb = int(target_drive[1])
            livre_gb = max(1, livre_mb // 1024)
            # Para total_gb, como xp_fixeddrives não traz, retornamos None
            return None, livre_gb
    except Exception:
        pass

    return None, None


def _query_backup_age(cursor) -> int | None:
    """
    Retorna a quantidade de dias desde o último backup completo/diferencial do banco de dados atual.
    """
    try:
        # Filtra pelo banco ativo atual (DB_NAME()) e tipos de backup (D = Completo, I = Diferencial)
        query = """
        SELECT TOP 1 DATEDIFF(day, backup_finish_date, GETDATE()) AS dias_atras
        FROM msdb.dbo.backupset
        WHERE database_name = DB_NAME()
          AND type IN ('D', 'I')
        ORDER BY backup_finish_date DESC
        """
        cursor.execute(query)
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
    except Exception:
        pass

    # Fallback genérico sem filtrar pelo tipo de backup
    try:
        query = """
        SELECT TOP 1 DATEDIFF(day, backup_finish_date, GETDATE()) AS dias_atras
        FROM msdb.dbo.backupset
        WHERE database_name = DB_NAME()
        ORDER BY backup_finish_date DESC
        """
        cursor.execute(query)
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
    except Exception:
        pass

    return None


def _parse_os_version(full_ver: str) -> str:
    """Extrai a versão do Windows da string @@VERSION."""
    if not full_ver:
        return "Windows"

    # 1. Tenta encontrar termos explícitos comuns
    for term in ["Windows 11", "Windows 10", "Windows Server 2022", "Windows Server 2019", "Windows Server 2016", "Windows Server 2012 R2", "Windows Server 2012", "Windows Server 2008 R2"]:
        if term in full_ver:
            build_part = ""
            if "Build" in full_ver:
                try:
                    build = full_ver.split("Build")[1].strip().split(")")[0].strip().split()[0].rstrip(":")
                    build_part = f" (Build {build})"
                except Exception:
                    pass
            return f"{term}{build_part}"

    # 2. Fallback para mapeamento de Windows NT
    os_friendly = "Windows"
    if "Windows NT" in full_ver:
        try:
            nt_part = full_ver.split("Windows NT")[1].strip()
            nt_ver  = nt_part.split()[0]
            build_val = 0
            build_part = ""
            if "Build" in nt_part:
                build = nt_part.split("Build")[1].strip().split(")")[0].strip().rstrip(":")
                build_part = f" (Build {build})"
                try:
                    build_digits = "".join([c for c in build if c.isdigit()])
                    if build_digits:
                        build_val = int(build_digits)
                except Exception:
                    pass

            nt_map = {
                "10.0": "Windows 10/11",
                "6.3":  "Windows 8.1 / Server 2012 R2",
                "6.2":  "Windows 8 / Server 2012",
                "6.1":  "Windows 7 / Server 2008 R2",
                "5.2":  "Windows Server 2003",
            }
            
            os_name = nt_map.get(nt_ver, f"Windows NT {nt_ver}")
            if nt_ver == "10.0" and build_val > 0:
                if build_val >= 22000:
                    os_name = "Windows 11"
                else:
                    os_name = "Windows 10"
                    
            os_friendly = os_name + build_part
        except Exception:
            pass
    return os_friendly


def scan_pc(ip: str, tipo: str, caixa_id: int | None = None) -> dict:
    """
    Coleta dados de um PC via SQL Server (2008, 2012, 2014, 2016, 2019, 2022).
    Sem WMI, sem agente, sem permissões extras — apenas a conexão ODBC existente.
    """
    base = {
        "ip":         ip,
        "tipo":       tipo,
        "caixa_id":   caixa_id,
        "hostname":    None,
        "ip_local":    None,
        "mac_address": None,
        "cpu_nucleos":  None,
        "ram_total_mb": None,
        "db_size_mb":   None,
        "db_mdf_size_mb": None,
        "db_ldf_size_mb": None,
        "disco_total_gb": None,
        "disco_livre_gb": None,
        "backup_dias_atras": None,
        "os_version":     None,
        "uptime_segundos": None,
        "sql_version": None,
        "sql_edition": None,
        "sql_level":   None,
        "usuario_logado": None,
        "status":            "offline",
        "ultima_atualizacao": datetime.utcnow(),
    }

    database = "LOJA" if tipo == "SERVIDOR" else "PDV"

    with _tracer.start_as_current_span("pc_scan.host") as host_span:
        host_span.set_attribute("net.peer.name", str(ip))
        host_span.set_attribute("target.type", str(tipo))
        if caixa_id is not None:
            host_span.set_attribute("pdv.caixa", int(caixa_id))

        # Ping rápido nas portas 445 (SMB) e 1433 (SQL) — descarta IPs mortos sem travar
        clean_ip = ip.split("\\")[0].strip()
        with _tracer.start_as_current_span("pc_scan.port_probe") as probe_span:
            probe_span.set_attribute("net.peer.name", clean_ip)
            porta_aberta = _check_port(clean_ip, 1433, 1.5) or _check_port(clean_ip, 445, 1.5)
            probe_span.set_attribute("pc_scan.port_open", porta_aberta)
        if not porta_aberta:
            host_span.set_attribute("pc_scan.status", "offline")
            log.info(f"[{ip}] Nenhuma porta responde → offline")
            return base

        log.info(f"[{ip}] Conectando via ODBC ({database})...")
        with _tracer.start_as_current_span("pc_scan.odbc_connect") as conn_span:
            conn_span.set_attribute("db.name", database)
            conn = _connect_target(ip, database, timeout=5)
            conn_span.set_attribute("pc_scan.connected", bool(conn))
        if not conn:
            host_span.set_attribute("pc_scan.status", "sem_wmi")
            log.warning(f"[{ip}] Falha na conexão ODBC")
            base["status"] = "sem_wmi"
            return base

        try:
            with _tracer.start_as_current_span("pc_scan.collect_metrics"):
                cursor = conn.cursor()

                # ── 1. Informações principais (100% compat. 2008+) ─────────────────
                cursor.execute(SQL_PC_INFO)
                row = cursor.fetchone()

                if not row:
                    conn.close()
                    base["status"] = "sem_wmi"
                    host_span.set_attribute("pc_scan.status", "sem_wmi")
                    return base

                hostname    = str(row[0]).strip() if row[0] else None
                sql_version = str(row[1]).strip() if row[1] else None
                sql_edition = str(row[2]).strip() if row[2] else None
                sql_level   = str(row[3]).strip() if row[3] else None
                uptime_seg  = int(row[4])         if row[4] is not None else None
                cpu_nucleos = int(row[5])         if row[5] is not None else None
                full_ver    = str(row[6]).strip() if row[6] else ""

                os_version = _parse_os_version(full_ver)

                # ── 2. RAM — com fallback automático 2008 ↔ 2012+ ─────────────────
                ram_mb = _query_ram(cursor)

                # ── 3. IP local via sessão SQL ativa ───────────────────────────────
                ip_local = _query_ip_local(cursor)

                # ── 3.1. Espaço em Disco ───────────────────────────────────────────
                disco_total_gb, disco_livre_gb = _query_disk_space(cursor)

                # ── 4. Tamanho do Banco de Dados ───────────────────────────────────
                db_size_mb = None
                db_mdf_size_mb = None
                db_ldf_size_mb = None
                try:
                    # Query robusta buscando dados (type=0) e logs (type=1) de forma isolada
                    cursor.execute("""
                        SELECT 
                            SUM(CASE WHEN type = 0 THEN CAST(size AS BIGINT) ELSE 0 END) * 8 / 1024 AS mdf_mb,
                            SUM(CASE WHEN type = 1 THEN CAST(size AS BIGINT) ELSE 0 END) * 8 / 1024 AS ldf_mb,
                            SUM(CAST(size AS BIGINT)) * 8 / 1024 AS total_mb
                        FROM sys.database_files
                    """)
                    db_row = cursor.fetchone()
                    if db_row:
                        db_mdf_size_mb = int(db_row[0]) if db_row[0] is not None else 0
                        db_ldf_size_mb = int(db_row[1]) if db_row[1] is not None else 0
                        db_size_mb = int(db_row[2]) if db_row[2] is not None else 0
                except Exception as e_db:
                    log.warning(f"[{ip}] Erro ao obter tamanhos MDF/LDF via sys.database_files: {e_db}")
                    try:
                        cursor.execute("SELECT SUM(CAST(size AS BIGINT)) * 8 / 1024 FROM sys.database_files")
                        db_row = cursor.fetchone()
                        if db_row and db_row[0] is not None:
                            db_size_mb = int(db_row[0])
                            db_mdf_size_mb = db_size_mb
                            db_ldf_size_mb = 0
                    except Exception as e_db_fallback:
                        log.warning(f"[{ip}] Fallback de tamanho do banco falhou: {e_db_fallback}")

                conn.close()

                base.update({
                    "hostname":    hostname,
                    "ip_local":    ip_local,
                    "cpu_nucleos":  cpu_nucleos,
                    "ram_total_mb": ram_mb,
                    "db_size_mb":   db_size_mb,
                    "db_mdf_size_mb": db_mdf_size_mb,
                    "db_ldf_size_mb": db_ldf_size_mb,
                    "disco_total_gb": disco_total_gb,
                    "disco_livre_gb": disco_livre_gb,
                    "backup_dias_atras": None,
                    "os_version":     os_version,
                    "uptime_segundos": uptime_seg,
                    "sql_version": sql_version,
                    "sql_edition": sql_edition,
                    "sql_level":   sql_level,
                    "status": "online",
                })

            host_span.set_attribute("pc_scan.status", "online")
            log.info(
                f"[{ip}] [OK] host={hostname} | RAM={ram_mb}MB | CPU={cpu_nucleos} | "
                f"SQL {sql_version} {sql_level} ({sql_edition}) | OS={os_version}"
            )
            return base

        except Exception as e:
            set_span_error(host_span, e)
            host_span.set_attribute("pc_scan.status", "sem_wmi")
            log.error(f"[{ip}] Erro na query SQL: {e}")
            try:
                conn.close()
            except Exception:
                pass
            base["status"] = "sem_wmi"
            return base


def scan_store_pcs(store_info: dict, loja_id: int) -> list[dict]:
    """
    Escaneia servidor + todos os PDVs de uma loja em paralelo via SQL Server.
    """
    t0 = time.perf_counter()
    targets = [{"ip": store_info["ip_servidor"], "tipo": "SERVIDOR", "caixa_id": None}]
    for pdv in store_info.get("pdvs", []):
        targets.append({"ip": pdv["ip"], "tipo": "PDV", "caixa_id": pdv["caixa"]})

    log.info(f"[Loja {loja_id}] Iniciando scan SQL de {len(targets)} alvos...")

    resultados = []
    with _tracer.start_as_current_span("pc_scan.store") as store_span:
        store_span.set_attribute("loja.id", str(loja_id))
        store_span.set_attribute("pc_scan.target_count", len(targets))
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = {
                    submit_with_context(executor, scan_pc, t["ip"], t["tipo"], t["caixa_id"]): t
                    for t in targets
                }
                for future in concurrent.futures.as_completed(futures):
                    try:
                        res = future.result()
                        res["loja_id"] = loja_id
                        resultados.append(res)
                    except Exception as e:
                        log.error(f"Erro em future: {e}")

            online = sum(1 for r in resultados if r["status"] == "online")
            store_span.set_attribute("pc_scan.online_count", online)
            log.info(f"[Loja {loja_id}] Scan concluído: {online}/{len(resultados)} online")
            return resultados
        except Exception as exc:
            set_span_error(store_span, exc)
            raise
        finally:
            record_store_scan_duration("pc_inventory", time.perf_counter() - t0)
