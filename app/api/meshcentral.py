import asyncio
import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import inspect
import json
import logging
import os
import re
import ssl
import threading
import time
from typing import Literal, Optional
from urllib.parse import parse_qsl, urlencode, urlparse

import httpx
import jwt
import websockets
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import case
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.telemetry import (
    change_meshcentral_ws_active,
    get_tracer,
    record_meshcentral_operation,
    record_meshcentral_proxy_cache,
    set_span_error,
    submit_with_context,
)
from app.core.security import (
    ALGORITHM,
    MESHCENTRAL_PERMISSION_KEYS,
    SECRET_KEY,
    get_current_user,
    get_user_effective_permissions,
    is_admin_user,
    require_meshcentral_permission,
)
from app.models.mesh_device import MeshDeviceModel
from app.models.user import UserModel
from app.services.meshcentral import (
    VALID_DEVICE_CATEGORIES,
    MeshCentralConfigError,
    _build_auth_headers_and_query,
    build_device_view_url,
    ensure_meshcentral_user_login_token,
    generate_meshcentral_user_login_token,
    get_meshcentral_runtime_config,
    get_meshcentral_user_runtime_config,
    get_meshcentral_web_session_cookies,
    provision_meshcentral_user,
    run_meshcentral_console_command,
    run_meshcentral_powershell,
    sync_meshcentral_devices,
    sync_meshcentral_user_memberships,
)

router = APIRouter()
logger = logging.getLogger("operion.meshcentral")

_sync_lock = threading.Lock()
_last_sync_at: float = 0.0
_last_sync_result: Optional[dict] = None


def _get_sync_cooldown_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("MESHCENTRAL_SYNC_COOLDOWN_SECONDS", "120").strip()))
    except (TypeError, ValueError):
        return 120.0


def reset_meshcentral_sync_cooldown() -> None:
    """Reinicia o estado de cooldown do sync MeshCentral (uso em testes)."""
    global _last_sync_at, _last_sync_result
    with _sync_lock:
        _last_sync_at = 0.0
        _last_sync_result = None

_MODE_PERMISSION_MAP = {
    "desktop": "MESHCENTRAL_DESKTOP",
    "terminal": "MESHCENTRAL_TERMINAL",
    "files": "MESHCENTRAL_FILES",
    "console": "MESHCENTRAL_CONSOLE",
}

_VALID_HIVES = {
    "HKLM": "HKLM:",
    "HKCU": "HKCU:",
    "HKCR": "Registry::HKEY_CLASSES_ROOT",
    "HKU": "Registry::HKEY_USERS",
    "HKCC": "Registry::HKEY_CURRENT_CONFIG",
}


class DeviceCategoryUpdate(BaseModel):
    tipo: Literal["SERVIDOR", "PDV", "BALCAO", "GERENCIA"]


class ConsoleCommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=2000)


class TerminalCommandRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=4000)
    cwd: Optional[str] = Field(default=None, max_length=500)


class FilesActionRequest(BaseModel):
    action: Literal["list", "read", "mkdir", "delete"] = "list"
    path: str = Field(default="", max_length=800)


class RegistryActionRequest(BaseModel):
    action: Literal["list", "set", "delete"] = "list"
    hive: Literal["HKLM", "HKCU", "HKCR", "HKU", "HKCC"] = "HKLM"
    subkey: str = Field(default="", max_length=600)
    name: Optional[str] = Field(default=None, max_length=255)
    value: Optional[str] = Field(default=None, max_length=4000)
    reg_type: Literal["String", "DWord", "QWord", "ExpandString"] = "String"


class SoftwareUninstallRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=500)


def _serialize_device(dev: MeshDeviceModel) -> dict:
    disks = None
    if dev.disco_json:
        try:
            disks = json.loads(dev.disco_json)
        except (json.JSONDecodeError, TypeError):
            disks = None

    return {
        "id": dev.id,
        "node_id": dev.node_id,
        "group_name": dev.group_name,
        "loja_id": dev.loja_id,
        "name": dev.name,
        "tipo": dev.tipo or "GERENCIA",
        "caixa_id": dev.caixa_id,
        "ip": dev.ip,
        "online": bool(dev.online),
        "last_seen": dev.last_seen,
        "synced_at": dev.synced_at,
        "os_version": dev.os_version,
        "architecture": dev.architecture,
        "cpu_model": dev.cpu_model,
        "cpu_nucleos": dev.cpu_nucleos,
        "ram_total_mb": dev.ram_total_mb,
        "ram_livre_mb": dev.ram_livre_mb,
        "discos": disks,
        "uptime_segundos": dev.uptime_segundos,
        "ultima_inicializacao": dev.ultima_inicializacao,
        "dados_coletados_em": dev.dados_coletados_em,
    }


def _get_device_or_404(device_id: int, db: Session) -> MeshDeviceModel:
    dev = db.query(MeshDeviceModel).filter(MeshDeviceModel.id == device_id).first()
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo MeshCentral não encontrado.")
    return dev


def _get_meshcentral_user(db: Session, current_user: dict) -> UserModel:
    user = db.query(UserModel).filter(UserModel.id == current_user.get("id")).first()
    if not user or not user.ativo:
        raise HTTPException(status_code=403, detail="Usuário Operion inativo ou não encontrado.")
    return user


def _get_meshcentral_user_config(db: Session, current_user: dict) -> dict:
    user = _get_meshcentral_user(db, current_user)
    try:
        cfg = get_meshcentral_runtime_config(db)
        if not user.meshcentral_username or not getattr(user, "meshcentral_user_id", None):
            return provision_meshcentral_user(db, user, cfg=cfg)
        return ensure_meshcentral_user_login_token(db, user, cfg)
    except MeshCentralConfigError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _ps_quote(value: str) -> str:
    return "'" + (value or "").replace("'", "''") + "'"


def _extract_json_from_ps_output(raw: str):
    text = (raw or "").strip()
    if not text:
        return None
    b64_match = re.search(
        r"__(?:SOFT|REG)_B64__:([A-Za-z0-9+/=\s]+):__END_(?:SOFT|REG)_B64__",
        text,
    )
    if b64_match:
        b64_clean = re.sub(r"\s+", "", b64_match.group(1))
        try:
            decoded = base64.b64decode(b64_clean).decode("utf-8", errors="replace")
            return json.loads(decoded)
        except Exception:
            pass
    for line in reversed(text.splitlines()):
        candidate = line.strip()
        if candidate.startswith(("{", "[")):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch in ("[", "{"):
            try:
                obj, _ = decoder.raw_decode(text[idx:])
                return obj
            except json.JSONDecodeError:
                continue
    return None


@router.get("/meshcentral/lojas/{loja_id}/devices", tags=["MeshCentral"])
def listar_dispositivos_loja(
    loja_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Lista dispositivos MeshCentral vinculados à loja (grupo LOJA_NUMERO) organizados por categoria."""
    if loja_id in (990, 900):
        raise HTTPException(status_code=400, detail="Acesso restrito para esta loja.")

    category_order = case(
        (MeshDeviceModel.tipo == "SERVIDOR", 1),
        (MeshDeviceModel.tipo == "PDV", 2),
        (MeshDeviceModel.tipo == "BALCAO", 3),
        (MeshDeviceModel.tipo == "GERENCIA", 4),
        else_=5,
    )
    devices = (
        db.query(MeshDeviceModel)
        .filter(MeshDeviceModel.loja_id == loja_id)
        .order_by(category_order, MeshDeviceModel.caixa_id, MeshDeviceModel.name)
        .all()
    )
    return [_serialize_device(d) for d in devices]


@router.get("/meshcentral/devices/{device_id}", tags=["MeshCentral"])
def obter_dispositivo_meshcentral(
    device_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retorna metadados de um dispositivo MeshCentral e permissões efetivas do usuário."""
    dev = _get_device_or_404(device_id, db)
    perms = get_user_effective_permissions(current_user, db)
    mesh_perms = [p for p in MESHCENTRAL_PERMISSION_KEYS if p in perms]
    if not mesh_perms:
        raise HTTPException(
            status_code=403,
            detail="Acesso negado. Você não possui permissões de gerenciamento remoto MeshCentral.",
        )
    data = _serialize_device(dev)
    data["allowed_permissions"] = mesh_perms
    return data


_mesh_sync_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mesh-sync")


def _sync_meshcentral_users_background() -> None:
    from app.core.database import SessionLocal

    bg_db = SessionLocal()
    try:
        sync_meshcentral_user_memberships(bg_db)
    except Exception as exc:
        logger.warning("[MeshSync] Falha ao sincronizar permissões de usuários em background: %s", exc)
    finally:
        bg_db.close()


@router.post("/meshcentral/sync", tags=["MeshCentral"])
def sincronizar_dispositivos_meshcentral(
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Sincroniza grupos LOJA_NUMERO e dispositivos do MeshCentral sem alterar grupos existentes."""
    global _last_sync_at, _last_sync_result
    perms = get_user_effective_permissions(current_user, db)
    if not is_admin_user(current_user) and "MESHCENTRAL_CLASSIFICAR" not in perms:
        raise HTTPException(
            status_code=403,
            detail="Acesso negado. Apenas administradores ou usuários autorizados podem sincronizar dispositivos.",
        )
    try:
        with _sync_lock:
            cooldown = _get_sync_cooldown_seconds()
            if (
                not force
                and cooldown > 0
                and _last_sync_result is not None
                and (time.monotonic() - _last_sync_at) < cooldown
            ):
                return {**_last_sync_result, "cached": True}
            if "sync_users" in inspect.signature(sync_meshcentral_devices).parameters:
                result = sync_meshcentral_devices(db, sync_users=False)
            else:
                result = sync_meshcentral_devices(db)
            _last_sync_result = dict(result)
            _last_sync_at = time.monotonic()
            submit_with_context(_mesh_sync_executor, _sync_meshcentral_users_background)
            return result
    except MeshCentralConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Falha ao sincronizar com MeshCentral: {exc}") from exc


@router.patch("/meshcentral/devices/{device_id}/categoria", tags=["MeshCentral"])
def atualizar_categoria_dispositivo(
    device_id: int,
    req: DeviceCategoryUpdate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Permite classificação administrativa do dispositivo (SERVIDOR, PDV, BALCAO, GERENCIA)."""
    require_meshcentral_permission("MESHCENTRAL_CLASSIFICAR", current_user, db)
    dev = _get_device_or_404(device_id, db)
    if req.tipo not in VALID_DEVICE_CATEGORIES:
        raise HTTPException(status_code=400, detail="Categoria inválida.")
    dev.tipo = req.tipo
    db.commit()
    db.refresh(dev)
    return _serialize_device(dev)


@router.get("/meshcentral/devices/{device_id}/session", tags=["MeshCentral"])
def obter_sessao_remota(
    device_id: int,
    request: Request,
    response: Response,
    mode: Literal["desktop", "terminal", "files", "console"] = Query(default="desktop"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Valida permissão da funcionalidade e gera URL autenticada do MeshCentral para o dispositivo."""
    perm_key = _MODE_PERMISSION_MAP[mode]
    require_meshcentral_permission(perm_key, current_user, db)
    dev = _get_device_or_404(device_id, db)
    user = _get_meshcentral_user(db, current_user)

    try:
        base_cfg = get_meshcentral_runtime_config(db)
    except MeshCentralConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        if not user.meshcentral_username or not getattr(user, "meshcentral_user_id", None):
            cfg = provision_meshcentral_user(db, user, cfg=base_cfg)
        else:
            cfg = ensure_meshcentral_user_login_token(db, user, base_cfg)
    except MeshCentralConfigError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    scheme, _, proxy_token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not proxy_token:
        raise HTTPException(status_code=401, detail="Sessão Operion não autenticada para o proxy MeshCentral.")

    login_token_key = (base_cfg.get("login_token_key") or "").strip()
    if login_token_key:
        domain_id = (base_cfg.get("domain") or "").strip().strip("/").lower()
        mesh_user_id = cfg.get("mesh_user_id") or f"user/{domain_id}/{cfg['username']}"
        print(
            f"[MeshSession] email={user.email} mesh_username={cfg.get('username')} mesh_user_id={mesh_user_id}",
            flush=True,
        )
        try:
            ephemeral_login = generate_meshcentral_user_login_token(login_token_key, mesh_user_id)
        except MeshCentralConfigError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        view_url = build_device_view_url(
            cfg, dev.node_id, mode=mode, auth_cookie="", login_token=ephemeral_login
        )
        parsed_view = urlparse(view_url)
    else:
        view_url = build_device_view_url(cfg, dev.node_id, mode=mode, auth_cookie="")
        parsed_view = urlparse(view_url)
        url_args = f"?{parsed_view.query}" if parsed_view.query else ""
        try:
            meshcentral_cookies = get_meshcentral_web_session_cookies(cfg, url_args)
        except MeshCentralConfigError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        for raw_cookie in meshcentral_cookies:
            response.headers.append(
                "set-cookie",
                _rewrite_meshcentral_cookie(raw_cookie, request.url.scheme == "https"),
            )

    response.set_cookie(
        key="operion_mesh_proxy",
        value=proxy_token,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )

    proxy_path = f"/api/meshcentral/proxy/?{parsed_view.query}" if parsed_view.query else "/api/meshcentral/proxy/"
    return {
        "device_id": dev.id,
        "node_id": dev.node_id,
        "mode": mode,
        "view_url": view_url,
        "proxy_path": proxy_path,
        # Iframes cross-site bloqueiam cookies SameSite=Lax (xid) no WebSocket do MeshCentral;
        # use o proxy same-origin no iframe e mantenha view_url para "Abrir direto".
        "prefer_direct": False,
    }


def _authenticate_proxy_token(token_str: str | None, db: Session) -> dict:
    if not token_str:
        raise HTTPException(status_code=401, detail="Sessão de proxy MeshCentral não autenticada.")
    try:
        payload = jwt.decode(token_str, SECRET_KEY, algorithms=[ALGORITHM])
        user = {
            "id": payload.get("id"),
            "role": payload.get("role"),
            "email": payload.get("sub"),
            "permissions": payload.get("permissions", ""),
        }
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Token de proxy inválido ou expirado.") from exc

    account = db.query(UserModel).filter(UserModel.id == user["id"]).first()
    if not account or not account.ativo:
        raise HTTPException(status_code=403, detail="Usuário Operion inativo ou não encontrado.")

    perms = get_user_effective_permissions(user, db)
    remote_permissions = set(MESHCENTRAL_PERMISSION_KEYS) - {"MESHCENTRAL_CLASSIFICAR"}
    if not any(p in perms for p in remote_permissions):
        raise HTTPException(status_code=403, detail="Sem permissão para acessar o proxy MeshCentral.")
    return user


_ALLOWED_DEVICE_VIEWMODES = {"11", "12", "13", "14"}


def _build_upstream_query(query_params, force_hide: bool = False) -> str:
    filtered = [
        (k, v)
        for k, v in query_params.multi_items()
        if k != "op_token" and not (force_hide and k == "hide")
    ]
    if force_hide:
        filtered.append(("hide", "31"))
    return urlencode(filtered, safe="@$")


def _rewrite_meshcentral_location(
    location: str,
    server_url: str,
    base_path: str,
    request_query_params,
) -> str:
    parsed_loc = urlparse(location)
    parsed_server = urlparse(server_url)
    if parsed_loc.scheme or parsed_loc.netloc:
        if parsed_loc.netloc.lower() != parsed_server.netloc.lower():
            return location
        rel_path = parsed_loc.path or "/"
    else:
        rel_path = parsed_loc.path or "/"

    if rel_path.startswith("/api/meshcentral/proxy"):
        rel_path = rel_path[len("/api/meshcentral/proxy"):] or "/"

    clean_base = (base_path or "").rstrip("/")
    if clean_base and (rel_path == clean_base or rel_path.startswith(f"{clean_base}/")):
        rel_path = rel_path[len(clean_base):] or "/"

    if not rel_path.startswith("/"):
        rel_path = f"/{rel_path}"

    query_str = parsed_loc.query
    if rel_path.lower() in ("/", "/index.html"):
        items = [
            (k, v)
            for k, v in parse_qsl(parsed_loc.query, keep_blank_values=True)
            if k not in ("op_token", "hide")
        ]
        param_keys = {k for k, _ in items}
        if "gotonode" not in param_keys:
            req_node = (request_query_params.get("gotonode") or "").strip()
            if req_node:
                items.append(("gotonode", req_node))
        loc_viewmode = next((v for k, v in items if k == "viewmode"), "").strip()
        if loc_viewmode not in _ALLOWED_DEVICE_VIEWMODES:
            items = [(k, v) for k, v in items if k != "viewmode"]
            req_viewmode = (request_query_params.get("viewmode") or "").strip()
            if req_viewmode in _ALLOWED_DEVICE_VIEWMODES:
                items.append(("viewmode", req_viewmode))
        items.append(("hide", "31"))
        query_str = urlencode(items, safe="@$")

    rewritten = f"/api/meshcentral/proxy{rel_path}"
    if query_str:
        rewritten = f"{rewritten}?{query_str}"
    if parsed_loc.fragment:
        rewritten = f"{rewritten}#{parsed_loc.fragment}"
    return rewritten


def _meshcentral_cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(
        f"{name}={value}"
        for name, value in cookies.items()
        if name != "operion_mesh_proxy"
    )


def _rewrite_meshcentral_cookie(raw_cookie: str, secure: bool) -> str:
    cleaned = re.sub(r";\s*domain=[^;]+", "", raw_cookie, flags=re.IGNORECASE)
    if re.search(r";\s*path=", cleaned, flags=re.IGNORECASE):
        cleaned = re.sub(
            r";\s*path=[^;]+",
            "; Path=/",
            cleaned,
            flags=re.IGNORECASE,
        )
    else:
        cleaned = f"{cleaned}; Path=/"
    if not secure:
        cleaned = re.sub(r";\s*secure", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(
            r";\s*samesite=none",
            "; SameSite=Lax",
            cleaned,
            flags=re.IGNORECASE,
        )
    return cleaned


def _meshcentral_base_path(cfg: dict) -> str:
    base_path = urlparse(cfg["server_url"]).path.rstrip("/")
    domain = (cfg.get("domain") or "").strip().strip("/")
    return f"{base_path}/{domain}" if domain else base_path


def _strip_meshcentral_base_path(clean_path: str, base_path: str) -> str:
    """Remove prefixo duplicado de base_path/domínio do caminho relativo encaminhado pelo proxy."""
    rel = (clean_path or "").lstrip("/")
    clean_base = (base_path or "").strip("/")
    if not clean_base:
        return rel
    lower_rel = rel.lower()
    lower_base = clean_base.lower()
    if lower_rel == lower_base:
        return ""
    if lower_rel.startswith(f"{lower_base}/"):
        return rel[len(clean_base) + 1 :]
    return rel


_MESHCENTRAL_ASHX_ENDPOINTS = (
    "control.ashx",
    "meshrelay.ashx",
    "mstscrelay.ashx",
    "mstsc/relay.ashx",
    "sshrelay.ashx",
    "webrelay.ashx",
)

_ASHX_PATTERN = re.compile(
    r"""(['"])/(?!api/meshcentral/proxy/)(control\.ashx|meshrelay\.ashx|mstscrelay\.ashx|mstsc/relay\.ashx|sshrelay\.ashx|webrelay\.ashx)(['"?])"""
)


def _build_mesh_shim(base_path: str = "") -> str:
    """Gera o shim HTML/JS injetado nas páginas do MeshCentral servidas pelo proxy."""
    base_prefix_json = json.dumps((base_path or "").rstrip("/"))
    return (
        "<style>#masthead,#leftbar,#footer,#p1,#p2,#p3,#p4,#p5{display:none!important;}</style>"
        "<script>"
        "(function(){"
        "var basePrefix=" + base_prefix_json + ";"
        "if(typeof window!=='undefined'&&typeof window.WebSocket==='function'&&!window.WebSocket.__operionWrapped){"
        "var OrigWS=window.WebSocket;"
        "var WrappedWS=function(url,protocols){"
        "try{"
        "var u=new URL(String(url),window.location.href);"
        "var sameHost=(u.host===window.location.host)||(u.hostname===window.location.hostname&&!u.port);"
        "if(sameHost&&/\\.ashx$/i.test(u.pathname)){"
        "u.protocol=(window.location.protocol==='https:'?'wss:':'ws:');"
        "u.host=window.location.host;"
        "if(u.pathname.indexOf('/api/meshcentral/proxy/')!==0){"
        "var rel=u.pathname;"
        "if(basePrefix&&rel.toLowerCase().indexOf(basePrefix.toLowerCase()+'/')===0){"
        "rel=rel.slice(basePrefix.length);"
        "}"
        "u.pathname='/api/meshcentral/proxy'+(rel.charAt(0)==='/'?rel:'/'+rel);"
        "}"
        "url=u.toString();"
        "}"
        "}catch(e){}"
        "return arguments.length>1?new OrigWS(url,protocols):new OrigWS(url);"
        "};"
        "WrappedWS.prototype=OrigWS.prototype;"
        "WrappedWS.CONNECTING=OrigWS.CONNECTING;"
        "WrappedWS.OPEN=OrigWS.OPEN;"
        "WrappedWS.CLOSING=OrigWS.CLOSING;"
        "WrappedWS.CLOSED=OrigWS.CLOSED;"
        "WrappedWS.__operionWrapped=true;"
        "window.WebSocket=WrappedWS;"
        "}"
        "if(typeof navigator!=='undefined'&&!navigator.clipboard){"
        "try{"
        "Object.defineProperty(navigator,'clipboard',{"
        "value:{"
        "readText:function(){return Promise.reject(new Error('Clipboard requires HTTPS'));},"
        "writeText:function(){return Promise.reject(new Error('Clipboard requires HTTPS'));}"
        "},"
        "configurable:true"
        "});"
        "}catch(e){}"
        "}"
        "if(typeof document!=='undefined'){"
        "document.addEventListener('click',function(e){"
        "var a=e.target&&e.target.closest?e.target.closest('a'):null;"
        "if(!a)return;"
        "var h=a.getAttribute('href');"
        "if(h===''||h==='#'||(h&&h.charAt(0)==='#')){e.preventDefault();return;}"
        "try{"
        "var p=a.pathname||'';"
        "if((p==='/api/meshcentral/proxy'||p==='/api/meshcentral/proxy/'||p==='/api/meshcentral/proxy/index.html')"
        "&&(a.search||'').indexOf('gotonode=')===-1){e.preventDefault();}"
        "}catch(err){}"
        "},true);"
        "var lockGo=function(){"
        "if(typeof window!=='undefined'&&typeof window.go==='function'&&!window.go.__operionLocked){"
        "var origGo=window.go;"
        "var wrappedGo=function(x){"
        "var n=Number(x);"
        "if(n>=1&&n<=5){return;}"
        "return origGo.apply(this,arguments);"
        "};"
        "wrappedGo.__operionLocked=true;"
        "window.go=wrappedGo;"
        "}"
        "};"
        "lockGo();"
        "document.addEventListener('DOMContentLoaded',lockGo);"
        "}"
        "})();"
        "</script>"
    )


def _rewrite_mesh_html(html: str, server_url: str, base_path: str = "") -> str:
    parsed = urlparse(server_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    ws_origin = f"{'wss' if parsed.scheme == 'https' else 'ws'}://{parsed.netloc}"

    head_injection = ""
    if "<base " not in html.lower():
        head_injection += '<base href="/api/meshcentral/proxy/">'
    head_injection += _build_mesh_shim(base_path)
    if re.search(r"<head[^>]*>", html, flags=re.IGNORECASE):
        html = re.sub(
            r"(<head[^>]*>)",
            rf"\1{head_injection}",
            html,
            count=1,
            flags=re.IGNORECASE,
        )
    else:
        html = f"{head_injection}{html}"
    if base_path:
        escaped_base = re.escape(base_path.rstrip("/"))
        html = re.sub(
            rf'(\b(?:href|src|action)=["\']){escaped_base}/',
            r'\1/api/meshcentral/proxy/',
            html,
        )
    html = re.sub(r'(\b(?:href|src|action)=["\'])/(?!api/meshcentral/proxy/)', r'\1/api/meshcentral/proxy/', html)
    if base_path:
        escaped_base = re.escape(base_path.rstrip("/"))
        html = re.sub(rf'url\((["\']?){escaped_base}/', r'url(\1/api/meshcentral/proxy/', html)
    html = html.replace(origin, "")
    html = html.replace(ws_origin, "")
    html = _rewrite_mesh_js(html, base_path=base_path)
    return html


def _rewrite_mesh_js(js_text: str, base_path: str = "") -> str:
    clean_base = base_path.rstrip("/")
    if clean_base:
        for ep in _MESHCENTRAL_ASHX_ENDPOINTS:
            js_text = re.sub(
                rf'(?<!/api/meshcentral/proxy){re.escape(f"{clean_base}/{ep}")}',
                f"/api/meshcentral/proxy/{ep}",
                js_text,
            )
    js_text = _ASHX_PATTERN.sub(r"\1/api/meshcentral/proxy/\2\3", js_text)
    return js_text


def _build_user_meshauth_header(user_cfg: dict) -> str | None:
    """Monta cabeçalho x-meshauth individual do usuário (token ou senha) para o proxy."""
    token_user = (user_cfg.get("token_user") or "").strip()
    token_pass = user_cfg.get("token_pass") or ""
    auth_user = token_user if (token_user and token_pass) else (user_cfg.get("username") or "").strip()
    auth_pass = token_pass if (token_user and token_pass) else (user_cfg.get("password") or "")
    if not auth_user or not auth_pass:
        return None
    headers, _ = _build_auth_headers_and_query(auth_user, auth_pass)
    for h in headers:
        if h.lower().startswith("x-meshauth:"):
            return h.split(":", 1)[1].strip()
    return None


def _get_meshcentral_user_proxy_config(db: Session, proxy_user: dict, cfg: dict) -> dict | None:
    """Lê credenciais MeshCentral do usuário no banco sem abrir WebSocket por requisição."""
    try:
        user = _get_meshcentral_user(db, proxy_user)
        return get_meshcentral_user_runtime_config(user, cfg)
    except (HTTPException, MeshCentralConfigError):
        return None


_STATIC_ASSET_EXTENSIONS = (
    ".js",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".woff",
    ".woff2",
    ".ttf",
    ".ico",
    ".map",
)
_STATIC_CACHE_TTL_SECONDS = 600.0
_STATIC_CACHE_MAX_ITEMS = 256
_proxy_http_clients: dict[bool, httpx.AsyncClient] = {}
_proxy_static_cache: OrderedDict[tuple[str, str], tuple[float, bytes, dict[str, str], Optional[str]]] = OrderedDict()


def _get_proxy_http_client(verify_ssl: bool) -> httpx.AsyncClient:
    """Retorna cliente HTTP assíncrono compartilhado (keep-alive/pool) para o proxy MeshCentral."""
    key = bool(verify_ssl)
    client = _proxy_http_clients.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            verify=key,
            follow_redirects=False,
            timeout=20.0,
            limits=httpx.Limits(
                max_connections=40,
                max_keepalive_connections=20,
                keepalive_expiry=60.0,
            ),
        )
        _proxy_http_clients[key] = client
    return client


def _is_cacheable_static_asset(method: str, clean_path: str, query_params) -> bool:
    if method.upper() != "GET":
        return False
    lower_path = clean_path.lower()
    if not lower_path or not lower_path.endswith(_STATIC_ASSET_EXTENSIONS):
        return False
    for param in ("gotonode", "login", "auth", "viewmode"):
        if param in query_params:
            return False
    return True


def _get_cached_static_asset(cache_key: tuple[str, str]):
    entry = _proxy_static_cache.get(cache_key)
    if not entry:
        return None
    expires_at, content, headers, media_type = entry
    if time.monotonic() > expires_at:
        _proxy_static_cache.pop(cache_key, None)
        return None
    _proxy_static_cache.move_to_end(cache_key)
    return content, dict(headers), media_type


def _set_cached_static_asset(
    cache_key: tuple[str, str],
    content: bytes,
    headers: dict[str, str],
    media_type: Optional[str],
) -> None:
    if len(content) > 2 * 1024 * 1024:
        return
    _proxy_static_cache[cache_key] = (
        time.monotonic() + _STATIC_CACHE_TTL_SECONDS,
        content,
        dict(headers),
        media_type,
    )
    _proxy_static_cache.move_to_end(cache_key)
    while len(_proxy_static_cache) > _STATIC_CACHE_MAX_ITEMS:
        _proxy_static_cache.popitem(last=False)


@router.api_route("/meshcentral/proxy", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"], include_in_schema=False)
@router.api_route("/meshcentral/proxy/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"], include_in_schema=False)
async def proxy_meshcentral_http(
    request: Request,
    path: str = "",
    db: Session = Depends(get_db),
):
    """Proxy HTTP reverso para embutir a interface do MeshCentral sem bloqueio de X-Frame-Options/CSP."""
    op_token = request.query_params.get("op_token") or request.cookies.get("operion_mesh_proxy")
    proxy_user = _authenticate_proxy_token(op_token, db)

    try:
        cfg = get_meshcentral_runtime_config(db)
    except MeshCentralConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    parsed_base = urlparse(cfg["server_url"])
    base_path = _meshcentral_base_path(cfg)
    base_url = f"{parsed_base.scheme}://{parsed_base.netloc}{base_path}"
    clean_path = _strip_meshcentral_base_path(path.lstrip("/"), base_path)
    is_root_page = request.method.upper() in ("GET", "HEAD") and clean_path.lower() in ("", "index.html")
    if is_root_page:
        if not (request.query_params.get("gotonode") or "").strip():
            raise HTTPException(
                status_code=403,
                detail="Acesso direto ao painel do MeshCentral não é permitido pelo Operion.",
            )
        if (request.query_params.get("viewmode") or "").strip() not in _ALLOWED_DEVICE_VIEWMODES:
            raise HTTPException(
                status_code=403,
                detail="Modo de visualização do MeshCentral não permitido pelo Operion.",
            )

    upstream_url = f"{base_url}/{clean_path}" if clean_path else f"{base_url}/"
    qs = _build_upstream_query(request.query_params, force_hide=is_root_page)
    if qs:
        upstream_url = f"{upstream_url}?{qs}"

    cacheable_static = _is_cacheable_static_asset(request.method, clean_path, request.query_params)
    cache_key = (upstream_url, base_path)
    t0_proxy = time.perf_counter()
    if cacheable_static:
        cached = _get_cached_static_asset(cache_key)
        if cached is not None:
            record_meshcentral_proxy_cache("hit")
            record_meshcentral_operation("http_proxy", (time.perf_counter() - t0_proxy) * 1000.0, "ok")
            cached_content, cached_headers, cached_media_type = cached
            return Response(
                content=cached_content,
                status_code=200,
                headers=cached_headers,
                media_type=cached_media_type,
            )
        record_meshcentral_proxy_cache("miss")

    user_cfg = None
    if not (cfg.get("login_token_key") or "").strip():
        user_cfg = _get_meshcentral_user_proxy_config(db, proxy_user, cfg)

    forward_headers = {}
    for h_name in ("cookie", "accept", "accept-language", "content-type", "user-agent"):
        if h_name == "cookie":
            cookie_header = _meshcentral_cookie_header(request.cookies)
            if cookie_header:
                forward_headers["cookie"] = cookie_header
        elif h_name in request.headers:
            forward_headers[h_name] = request.headers[h_name]
    if user_cfg:
        meshauth = _build_user_meshauth_header(user_cfg)
        if meshauth:
            forward_headers["x-meshauth"] = meshauth
    forward_headers["origin"] = f"{parsed_base.scheme}://{parsed_base.netloc}"
    forward_headers["referer"] = f"{base_url}/"

    body = await request.body()
    client = _get_proxy_http_client(cfg.get("verify_ssl", True))
    try:
        upstream_resp = await client.request(
            method=request.method,
            url=upstream_url,
            headers=forward_headers,
            content=body if body else None,
        )
    except httpx.TimeoutException as exc:
        logger.warning("[MeshProxy HTTP] Timeout ao acessar %s: %s", upstream_url, exc)
        record_meshcentral_operation("http_proxy", (time.perf_counter() - t0_proxy) * 1000.0, "upstream_timeout")
        raise HTTPException(status_code=504, detail="Tempo esgotado ao comunicar com o servidor MeshCentral.") from exc
    except httpx.HTTPError as exc:
        logger.warning("[MeshProxy HTTP] Erro upstream ao acessar %s: %s", upstream_url, exc)
        record_meshcentral_operation("http_proxy", (time.perf_counter() - t0_proxy) * 1000.0, "upstream_error")
        raise HTTPException(status_code=502, detail="Falha ao comunicar com o servidor MeshCentral.") from exc
    except Exception:
        record_meshcentral_operation("http_proxy", (time.perf_counter() - t0_proxy) * 1000.0, "upstream_error")
        raise
    proxy_outcome = (
        "http_5xx"
        if upstream_resp.status_code >= 500
        else ("http_4xx" if upstream_resp.status_code >= 400 else "ok")
    )
    record_meshcentral_operation("http_proxy", (time.perf_counter() - t0_proxy) * 1000.0, proxy_outcome)

    excluded = {
        "x-frame-options",
        "content-security-policy",
        "content-security-policy-report-only",
        "content-length",
        "transfer-encoding",
        "content-encoding",
        "connection",
        "set-cookie",
    }
    resp_headers = {k: v for k, v in upstream_resp.headers.items() if k.lower() not in excluded}
    for header_key in list(resp_headers.keys()):
        if header_key.lower() == "location":
            loc = resp_headers[header_key]
            resp_headers[header_key] = _rewrite_meshcentral_location(
                loc,
                cfg["server_url"],
                base_path,
                request.query_params,
            )
    content_type = upstream_resp.headers.get("content-type", "")
    content = upstream_resp.content

    if "text/html" in content_type.lower():
        text_body = _rewrite_mesh_html(upstream_resp.text, cfg["server_url"], base_path=base_path)
        content = text_body.encode("utf-8")
    elif "javascript" in content_type.lower():
        text_body = _rewrite_mesh_js(upstream_resp.text, base_path=base_path)
        content = text_body.encode("utf-8")

    media_type = content_type.split(";")[0] if content_type else None
    set_cookies = upstream_resp.headers.get_list("set-cookie")

    if cacheable_static and upstream_resp.status_code == 200 and not set_cookies:
        cc_existing = next((v for k, v in resp_headers.items() if k.lower() == "cache-control"), "")
        if "no-store" not in cc_existing.lower():
            if not cc_existing:
                resp_headers["Cache-Control"] = f"private, max-age={int(_STATIC_CACHE_TTL_SECONDS)}"
            _set_cached_static_asset(cache_key, content, resp_headers, media_type)

    resp = Response(
        content=content,
        status_code=upstream_resp.status_code,
        headers=resp_headers,
        media_type=media_type,
    )

    for raw_cookie in set_cookies:
        resp.headers.append(
            "set-cookie",
            _rewrite_meshcentral_cookie(raw_cookie, request.url.scheme == "https"),
        )

    if request.query_params.get("op_token"):
        resp.set_cookie(
            key="operion_mesh_proxy",
            value=op_token,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path="/",
        )

    return resp


async def relay_meshcentral_websocket(ws_client: WebSocket, path: str, db: Session):
    """Faz ponte WebSocket bidirecional entre o navegador e o MeshCentral."""
    op_token = ws_client.query_params.get("op_token") or ws_client.cookies.get("operion_mesh_proxy")
    try:
        proxy_user = _authenticate_proxy_token(op_token, db)
        cfg = get_meshcentral_runtime_config(db)
    except HTTPException as exc:
        logger.warning("[MeshProxy WS] Autenticação falhou (%s): %s", path, exc.detail)
        await ws_client.close(code=1008)
        return
    except MeshCentralConfigError as exc:
        logger.warning("[MeshProxy WS] Configuração inválida (%s): %s", path, exc)
        await ws_client.close(code=1011)
        return

    user_cfg = None
    if not (cfg.get("login_token_key") or "").strip():
        user_cfg = _get_meshcentral_user_proxy_config(db, proxy_user, cfg)

    parsed = urlparse(cfg["server_url"])
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = _meshcentral_base_path(cfg)
    clean_path = _strip_meshcentral_base_path(path.lstrip("/"), base_path)
    qs = _build_upstream_query(ws_client.query_params)
    upstream_ws_url = f"{ws_scheme}://{parsed.netloc}{base_path}/{clean_path}"
    if qs:
        upstream_ws_url = f"{upstream_ws_url}?{qs}"

    ssl_ctx = None
    if ws_scheme == "wss" and not cfg.get("verify_ssl", True):
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

    extra_headers = {"Origin": f"{parsed.scheme}://{parsed.netloc}"}
    cookie_header = _meshcentral_cookie_header(ws_client.cookies)
    if cookie_header:
        extra_headers["Cookie"] = cookie_header
    if user_cfg:
        meshauth = _build_user_meshauth_header(user_cfg)
        if meshauth:
            extra_headers["x-meshauth"] = meshauth

    await ws_client.accept()
    change_meshcentral_ws_active(clean_path, 1)
    ws_t0 = time.perf_counter()
    ws_outcome = "ok"
    ws_tracer = get_tracer("operion.meshcentral")

    try:
        with ws_tracer.start_as_current_span("meshcentral.ws_relay") as ws_span:
            ws_span.set_attribute("meshcentral.ws_endpoint", clean_path)
            async with websockets.connect(
                upstream_ws_url,
                ssl=ssl_ctx,
                additional_headers=extra_headers,
                max_size=None,
                compression=None,
                open_timeout=10.0,
            ) as ws_upstream:
                async def client_to_upstream():
                    try:
                        while True:
                            msg = await ws_client.receive()
                            if msg["type"] == "websocket.disconnect":
                                break
                            if msg.get("text") is not None:
                                await ws_upstream.send(msg["text"])
                            elif msg.get("bytes") is not None:
                                await ws_upstream.send(msg["bytes"])
                    except WebSocketDisconnect:
                        pass

                async def upstream_to_client():
                    try:
                        async for data in ws_upstream:
                            if isinstance(data, bytes):
                                await ws_client.send_bytes(data)
                            else:
                                await ws_client.send_text(data)
                    except Exception:
                        pass

                t1 = asyncio.create_task(client_to_upstream())
                t2 = asyncio.create_task(upstream_to_client())
                done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
    except Exception as exc:
        ws_outcome = "error"
        logger.exception("[MeshProxy WS] Falha ao conectar em %s: %s", upstream_ws_url, exc)
        try:
            await ws_client.close(code=1011)
        except Exception:
            pass
    finally:
        change_meshcentral_ws_active(clean_path, -1)
        record_meshcentral_operation("ws_relay", (time.perf_counter() - ws_t0) * 1000.0, ws_outcome)


@router.websocket("/meshcentral/proxy/{path:path}")
async def proxy_meshcentral_ws(ws_client: WebSocket, path: str, db: Session = Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, path, db)


@router.post("/meshcentral/devices/{device_id}/console", tags=["MeshCentral"])
def executar_console_meshcentral(
    device_id: int,
    req: ConsoleCommandRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Executa comando no Console do agente MeshCentral."""
    require_meshcentral_permission("MESHCENTRAL_CONSOLE", current_user, db)
    dev = _get_device_or_404(device_id, db)
    cfg = _get_meshcentral_user_config(db, current_user)
    return run_meshcentral_console_command(cfg, dev.node_id, req.command)


@router.post("/meshcentral/devices/{device_id}/terminal", tags=["MeshCentral"])
def executar_terminal_remoto(
    device_id: int,
    req: TerminalCommandRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Executa comando PowerShell/Shell no dispositivo remoto via MeshCentral."""
    require_meshcentral_permission("MESHCENTRAL_TERMINAL", current_user, db)
    dev = _get_device_or_404(device_id, db)
    cfg = _get_meshcentral_user_config(db, current_user)

    cwd_prefix = f"Set-Location -LiteralPath {_ps_quote(req.cwd)}; " if req.cwd else ""
    ps_script = f"{cwd_prefix}{req.command}\nWrite-Output ('__CWD__:' + (Get-Location).Path)"
    result = run_meshcentral_powershell(cfg, dev.node_id, ps_script)
    raw_out = result.get("output") or ""
    next_cwd = req.cwd
    clean_lines = []
    for line in raw_out.splitlines():
        if line.startswith("__CWD__:"):
            next_cwd = line.removeprefix("__CWD__:").strip()
        else:
            clean_lines.append(line)
    return {
        "ok": result.get("ok", False),
        "output": "\n".join(clean_lines).strip(),
        "cwd": next_cwd,
    }


@router.post("/meshcentral/devices/{device_id}/files", tags=["MeshCentral"])
def gerenciar_arquivos_remotos(
    device_id: int,
    req: FilesActionRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Lista, lê, cria diretório ou remove arquivos no dispositivo remoto via MeshCentral."""
    require_meshcentral_permission("MESHCENTRAL_FILES", current_user, db)
    dev = _get_device_or_404(device_id, db)
    cfg = _get_meshcentral_user_config(db, current_user)

    clean_path = (req.path or "").strip()

    if req.action == "list":
        if not clean_path:
            ps_script = (
                "Get-PSDrive -PSProvider FileSystem | "
                "Select-Object @{N='name';E={$_.Root}}, @{N='is_dir';E={$true}}, "
                "@{N='size';E={$null}}, @{N='modified';E={$null}} | "
                "ConvertTo-Json -Compress"
            )
        else:
            qpath = _ps_quote(clean_path)
            ps_script = (
                f"Get-ChildItem -LiteralPath {qpath} -Force -ErrorAction Stop | "
                "Sort-Object @{E={$_.PSIsContainer};Descending=$true}, Name | "
                "Select-Object @{N='name';E={$_.Name}}, @{N='is_dir';E={$_.PSIsContainer}}, "
                "@{N='size';E={if($_.PSIsContainer){$null}else{$_.Length}}}, "
                "@{N='modified';E={$_.LastWriteTime.ToString('s')}} | "
                "ConvertTo-Json -Compress"
            )
        res = run_meshcentral_powershell(cfg, dev.node_id, ps_script)
        parsed = _extract_json_from_ps_output(res.get("output", ""))
        items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
        return {"ok": res.get("ok", False), "path": clean_path, "items": items, "raw": res.get("output", "")}

    if not clean_path:
        raise HTTPException(status_code=400, detail="Informe o caminho do arquivo ou pasta.")

    qpath = _ps_quote(clean_path)
    if req.action == "read":
        ps_script = (
            f"$bytes = [System.IO.File]::ReadAllBytes({qpath}); "
            "if ($bytes.Length -gt 2097152) { throw 'Arquivo excede o limite de 2 MB para visualização.' }; "
            "[Convert]::ToBase64String($bytes)"
        )
        res = run_meshcentral_powershell(cfg, dev.node_id, ps_script)
        b64 = (res.get("output") or "").strip()
        try:
            content_bytes = base64.b64decode(b64)
            text_preview = content_bytes.decode("utf-8", errors="replace")
        except Exception:
            text_preview = b64
        return {"ok": res.get("ok", False), "path": clean_path, "base64": b64, "preview": text_preview}

    if req.action == "mkdir":
        ps_script = f"New-Item -ItemType Directory -Path {qpath} -Force | Out-Null; 'OK'"
        return run_meshcentral_powershell(cfg, dev.node_id, ps_script)

    if req.action == "delete":
        ps_script = f"Remove-Item -LiteralPath {qpath} -Force -ErrorAction Stop; 'OK'"
        return run_meshcentral_powershell(cfg, dev.node_id, ps_script)

    raise HTTPException(status_code=400, detail="Ação de arquivos inválida.")


@router.post("/meshcentral/devices/{device_id}/registry", tags=["MeshCentral"])
def gerenciar_registro_remoto(
    device_id: int,
    req: RegistryActionRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Consulta e altera chaves/valores do Registro do Windows no dispositivo remoto."""
    require_meshcentral_permission("MESHCENTRAL_REGISTRY", current_user, db)
    dev = _get_device_or_404(device_id, db)
    cfg = _get_meshcentral_user_config(db, current_user)

    hive_prefix = _VALID_HIVES[req.hive]
    subkey_clean = (req.subkey or "").strip().strip("\\")
    full_path = f"{hive_prefix}\\{subkey_clean}" if subkey_clean else f"{hive_prefix}\\"
    qpath = _ps_quote(full_path)

    if req.action == "list":
        ps_script = (
            f"$p = {qpath}; "
            "$subkeys = @(Get-ChildItem -LiteralPath $p -ErrorAction SilentlyContinue | Select-Object -ExpandProperty PSChildName); "
            "$item = Get-Item -LiteralPath $p -ErrorAction Stop; "
            "$vals = @($item.GetValueNames() | ForEach-Object { "
            "$n = $_; $k = $item.GetValueKind($n).ToString(); $v = $item.GetValue($n); "
            "[PSCustomObject]@{ name = if($n -eq ''){'(Padrão)'}else{$n}; type = $k; value = [string]$v } }); "
            "$json = @{ subkeys = $subkeys; values = $vals } | ConvertTo-Json -Depth 4 -Compress; "
            "$b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json)); "
            "Write-Output ('__REG_B64__:' + $b64 + ':__END_REG_B64__')"
        )
        res = run_meshcentral_powershell(
            cfg, dev.node_id, ps_script, done_markers=(":__END_REG_B64__",)
        )
        parsed = _extract_json_from_ps_output(res.get("output", "")) or {}
        return {
            "ok": res.get("ok", False),
            "hive": req.hive,
            "subkey": subkey_clean,
            "subkeys": parsed.get("subkeys") or [],
            "values": parsed.get("values") or [],
            "raw": res.get("output", ""),
        }

    if not req.name:
        raise HTTPException(status_code=400, detail="Informe o nome do valor de registro.")
    qname = _ps_quote(req.name)

    if req.action == "set":
        qval = _ps_quote(req.value or "")
        ps_script = (
            f"Set-ItemProperty -LiteralPath {qpath} -Name {qname} -Value {qval} -Type {req.reg_type} -Force; '__REG_OK__'"
        )
        return run_meshcentral_powershell(cfg, dev.node_id, ps_script, done_markers=("__REG_OK__",))

    if req.action == "delete":
        ps_script = f"Remove-ItemProperty -LiteralPath {qpath} -Name {qname} -Force; '__REG_OK__'"
        return run_meshcentral_powershell(cfg, dev.node_id, ps_script, done_markers=("__REG_OK__",))

    raise HTTPException(status_code=400, detail="Ação de registro inválida.")


@router.get("/meshcentral/devices/{device_id}/software", tags=["MeshCentral"])
def listar_software_instalado(
    device_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Lista os softwares instalados no dispositivo remoto via Registro do Windows."""
    require_meshcentral_permission("MESHCENTRAL_SOFTWARE", current_user, db)
    dev = _get_device_or_404(device_id, db)
    cfg = _get_meshcentral_user_config(db, current_user)

    ps_script = (
        "$ErrorActionPreference = 'SilentlyContinue'; "
        "$paths = @('HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*', "
        "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'); "
        "$items = @(Get-ItemProperty $paths | "
        "Where-Object { $_.DisplayName } | "
        "ForEach-Object { [PSCustomObject]@{ "
        "name = [string]$_.DisplayName; "
        "version = [string]$_.DisplayVersion; "
        "publisher = [string]$_.Publisher; "
        "install_date = [string]$_.InstallDate; "
        "can_uninstall = [bool]($_.QuietUninstallString -or $_.UninstallString) } } | "
        "Sort-Object name -Unique); "
        "$json = ConvertTo-Json -InputObject $items -Compress; "
        "if (-not $json) { $json = '[]' }; "
        "$b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json)); "
        "Write-Output ('__SOFT_B64__:' + $b64 + ':__END_SOFT_B64__')"
    )
    res = run_meshcentral_powershell(
        cfg, dev.node_id, ps_script, done_markers=(":__END_SOFT_B64__",)
    )
    if not res.get("ok"):
        raise HTTPException(
            status_code=502,
            detail=res.get("output") or "Não foi possível consultar os softwares do computador.",
        )
    output = res.get("output", "")
    parsed = _extract_json_from_ps_output(output)
    if parsed is None:
        logger.warning("[MeshSoftware] Saída inválida para device_id=%s: %r", device_id, output[:300])
        preview = output.strip()[:180]
        detail = (
            f"O computador retornou uma resposta inválida ao listar softwares ({preview})."
            if preview
            else "O computador retornou uma resposta inválida ao listar softwares."
        )
        raise HTTPException(status_code=502, detail=detail)
    items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    return {"ok": True, "items": items, "raw": output}


@router.post("/meshcentral/devices/{device_id}/software/uninstall", tags=["MeshCentral"])
def desinstalar_software_remoto(
    device_id: int,
    req: SoftwareUninstallRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Desinstala um aplicativo listado no Registro do Windows do dispositivo remoto."""
    require_meshcentral_permission("MESHCENTRAL_SOFTWARE", current_user, db)
    dev = _get_device_or_404(device_id, db)
    cfg = _get_meshcentral_user_config(db, current_user)

    qname = _ps_quote(req.name.strip())
    ps_script = (
        "$ErrorActionPreference = 'SilentlyContinue'; "
        "$paths = @('HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*', "
        "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'); "
        f"$app = Get-ItemProperty $paths | Where-Object {{ $_.DisplayName -eq {qname} }} | Select-Object -First 1; "
        "if (-not $app) { Write-Output '__UNINSTALL_NOT_FOUND__'; exit 1 }; "
        "$isQuiet = [bool]$app.QuietUninstallString; "
        "$cmd = if ($isQuiet) { [string]$app.QuietUninstallString } else { [string]$app.UninstallString }; "
        "$cmd = $cmd.Trim(); "
        "if (-not $cmd) { Write-Output '__UNINSTALL_NO_CMD__'; exit 1 }; "
        "if ($cmd -match '(?i)msiexec') { "
        "$cmd = $cmd -replace '(?i)/I', '/X'; "
        "if ($cmd -notmatch '(?i)/q') { $cmd = \"$cmd /qn /norestart\" } "
        "} elseif (-not $isQuiet -and $cmd -match '(?i)unins\\d*\\.exe' -and $cmd -notmatch '(?i)/(VERY)?SILENT') { "
        "$cmd = \"$cmd /VERYSILENT /SUPPRESSMSGBOXES /NORESTART\" "
        "} elseif (-not $isQuiet -and $cmd -match '(?i)^\"?[^\"]+\\.exe\"?$') { "
        "$cmd = \"$cmd /S\" "
        "}; "
        "if ($cmd.StartsWith('\"')) { "
        "$idx = $cmd.IndexOf('\"', 1); "
        "$exe = if ($idx -gt 1) { $cmd.Substring(1, $idx - 1) } else { $cmd }; "
        "$args = if ($idx -gt 1 -and $cmd.Length -gt $idx + 1) { $cmd.Substring($idx + 1).Trim() } else { '' }; "
        "} elseif ($cmd -match '(?i)^(.+?\\.exe)(?:\\s+(.*))?$') { "
        "$exe = $Matches[1]; $args = $Matches[2]; "
        "} else { $exe = 'cmd.exe'; $args = \"/d /s /c `\"$cmd`\"\" }; "
        "$psi = New-Object System.Diagnostics.ProcessStartInfo; "
        "$psi.FileName = $exe; "
        "if ($args) { $psi.Arguments = $args }; "
        "$psi.UseShellExecute = $false; "
        "$psi.CreateNoWindow = $true; "
        "$p = [System.Diagnostics.Process]::Start($psi); "
        "if (-not $p) { Write-Output '__UNINSTALL_START_FAILED__'; exit 1 }; "
        "if (-not $p.WaitForExit(45000)) { try { $p.Kill() } catch {}; Write-Output '__UNINSTALL_TIMEOUT__'; exit 0 }; "
        "Write-Output ('__UNINSTALL_DONE__:' + $p.ExitCode)"
    )
    res = run_meshcentral_powershell(
        cfg,
        dev.node_id,
        ps_script,
        timeout=55.0,
        done_markers=(
            "__UNINSTALL_DONE__:",
            "__UNINSTALL_TIMEOUT__",
            "__UNINSTALL_NOT_FOUND__",
            "__UNINSTALL_NO_CMD__",
            "__UNINSTALL_START_FAILED__",
        ),
    )
    output = (res.get("output") or "").strip()
    if not res.get("ok"):
        raise HTTPException(
            status_code=502,
            detail=output or "Não foi possível executar a desinstalação no computador.",
        )
    if "__UNINSTALL_NOT_FOUND__" in output:
        raise HTTPException(status_code=404, detail="Aplicativo não encontrado no registro do computador.")
    if "__UNINSTALL_NO_CMD__" in output:
        raise HTTPException(status_code=400, detail="Este aplicativo não possui comando de desinstalação registrado.")
    if "__UNINSTALL_START_FAILED__" in output:
        raise HTTPException(status_code=502, detail="Não foi possível iniciar o desinstalador no computador.")
    if "__UNINSTALL_TIMEOUT__" in output:
        raise HTTPException(
            status_code=504,
            detail="A desinstalação excedeu o tempo limite (o instalador pode exigir interação visual) e foi encerrada para não travar o agente.",
        )

    match = re.search(r"__UNINSTALL_DONE__:(-?\d+)", output)
    exit_code = int(match.group(1)) if match else 0
    if exit_code not in (0, 3010):
        raise HTTPException(
            status_code=502,
            detail=f"O desinstalador retornou código de saída {exit_code}.",
        )
    return {"ok": True, "exit_code": exit_code, "output": output}
