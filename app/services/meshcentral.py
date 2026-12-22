import base64
import json
import os
import re
import secrets
import socket
import ssl
import string
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote, urlencode, urlparse

import httpx
import websocket

from app.core.telemetry import get_tracer, record_meshcentral_operation, set_span_error

_tracer = get_tracer("operion.meshcentral")

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover - fallback when cryptography wheel is unavailable locally
    AESGCM = None


class MeshCentralConfigError(ValueError):
    """Erro de validação nos parâmetros de conexão do MeshCentral."""


def normalize_server_url(server_url: str) -> str:
    """Valida e normaliza a URL base do servidor MeshCentral (http:// ou https://)."""
    cleaned = (server_url or "").strip().rstrip("/")
    if not cleaned:
        raise MeshCentralConfigError("Informe a URL do servidor MeshCentral.")

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise MeshCentralConfigError(
            "URL inválida. Utilize http:// ou https:// seguido do endereço do servidor."
        )
    return cleaned


def build_control_ws_url(server_url: str, domain: str = "", auth_query: str = "") -> str:
    """Monta a URL WebSocket (/control.ashx) para o servidor e domínio MeshCentral."""
    normalized = normalize_server_url(server_url)
    parsed = urlparse(normalized)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = parsed.path.rstrip("/")
    clean_domain = (domain or "").strip().strip("/")
    domain_segment = f"/{clean_domain}" if clean_domain else ""
    query = f"?auth={quote(auth_query, safe='')}" if auth_query else ""
    return f"{ws_scheme}://{parsed.netloc}{base_path}{domain_segment}/control.ashx{query}"


def _encode_b64(value: str) -> str:
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def _build_auth_headers_and_query(
    username: str,
    password: str,
    login_token: str = "",
) -> tuple[list[str], str]:
    """Prepara cabeçalho x-meshauth ou parâmetro auth conforme credenciais informadas."""
    clean_user = (username or "").strip()
    clean_token = (login_token or "").strip()

    if clean_user and password:
        parts = [_encode_b64(clean_user), _encode_b64(password)]
        if clean_token:
            parts.append(_encode_b64(clean_token))
        return [f"x-meshauth: {','.join(parts)}"], ""

    if clean_token:
        return [], clean_token

    raise MeshCentralConfigError(
        "Informe Usuário e Senha, ou um Token de Login válido para conectar ao MeshCentral."
    )


def _extract_error_message(exc: Exception) -> str:
    """Traduz exceções de rede/WebSocket/SSL em mensagens diagnósticas claras."""
    if isinstance(exc, websocket.WebSocketBadStatusException):
        status_code = getattr(exc, "status_code", None)
        if status_code in (401, 403):
            return "Credenciais recusadas pelo MeshCentral (HTTP 401/403). Verifique usuário, senha ou token."
        if status_code == 404:
            return "Endpoint /control.ashx não encontrado (HTTP 404). Verifique a URL e o domínio informados."
        return f"Servidor MeshCentral respondeu com erro HTTP {status_code}."
    if isinstance(exc, ssl.SSLError):
        return (
            "Falha na validação do certificado SSL. Se o servidor usa certificado autoassinado, "
            "marque a opção para ignorar a verificação SSL."
        )
    if isinstance(exc, (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException)):
        return "Tempo esgotado ao tentar conectar ao servidor MeshCentral."
    if isinstance(exc, websocket.WebSocketConnectionClosedException):
        return "Conexão encerrada pelo servidor MeshCentral (verifique usuário, senha, domínio ou 2FA)."
    return f"Não foi possível conectar ao servidor MeshCentral: {exc}"


def test_meshcentral_connection(
    server_url: str,
    username: str = "",
    password: str = "",
    domain: str = "",
    login_token: str = "",
    verify_ssl: bool = True,
    timeout: float = 8.0,
) -> dict:
    """
    Testa a conexão e autenticação WebSocket (/control.ashx) com o servidor MeshCentral.
    Retorna {"connected": bool, "message": str, "server_info": dict | None}.
    """
    headers, auth_query = _build_auth_headers_and_query(username, password, login_token)
    ws_url = build_control_ws_url(server_url, domain=domain, auth_query=auth_query)
    sslopt = None if verify_ssl else {"cert_reqs": ssl.CERT_NONE}

    ws = None
    try:
        ws = websocket.create_connection(
            ws_url,
            header=headers or None,
            timeout=timeout,
            sslopt=sslopt,
        )
        ws.settimeout(3.0)

        server_info = {}
        authenticated = False

        # O MeshCentral envia frames iniciais (serverinfo / userinfo) logo após autenticar.
        for _ in range(6):
            try:
                raw = ws.recv()
            except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
                break
            except websocket.WebSocketConnectionClosedException:
                if not authenticated:
                    return {
                        "connected": False,
                        "message": "Autenticação rejeitada pelo MeshCentral. Verifique usuário, senha, token ou domínio.",
                        "server_info": None,
                    }
                break

            if not raw or not isinstance(raw, str):
                continue

            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            action = msg.get("action")
            if action == "close":
                cause = msg.get("cause") or msg.get("msg") or "Conexão recusada pelo servidor."
                return {
                    "connected": False,
                    "message": f"MeshCentral recusou a conexão: {cause}",
                    "server_info": None,
                }
            if action == "serverinfo":
                info = msg.get("serverinfo") or {}
                server_info["server_version"] = info.get("ver") or info.get("version")
                server_info["server_name"] = info.get("name") or info.get("hostname")
                authenticated = True
            elif action == "userinfo":
                uinfo = msg.get("userinfo") or {}
                server_info["connected_user"] = uinfo.get("name") or uinfo.get("id")
                authenticated = True

            if "server_version" in server_info and "connected_user" in server_info:
                break

        if authenticated:
            return {
                "connected": True,
                "message": "Conexão com o servidor MeshCentral autenticada com sucesso!",
                "server_info": server_info or None,
            }

        return {
            "connected": False,
            "message": "Conexão aberta, mas o MeshCentral não confirmou a autenticação.",
            "server_info": None,
        }
    except Exception as exc:
        return {
            "connected": False,
            "message": _extract_error_message(exc),
            "server_info": None,
        }
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


VALID_DEVICE_CATEGORIES = ("SERVIDOR", "PDV", "BALCAO", "GERENCIA")
_LOJA_GROUP_RE = re.compile(r"^LOJA[_\-\s]*0*(\d+)$", re.IGNORECASE)
_TRAILING_NUM_RE = re.compile(r"(\d+)\s*$")
_NAMED_NUM_RE = re.compile(r"(?:PDV|CAIXA|CX|BALCAO|BALCÃO|BLC|SRV|SERVIDOR)[_\-\s]*0*(\d+)", re.IGNORECASE)


def parse_loja_id_from_group(group_name: str | None) -> int | None:
    """Extrai o ID numérico da loja a partir do padrão LOJA_NUMERO (ex: LOJA_04 -> 4)."""
    if not group_name:
        return None
    match = _LOJA_GROUP_RE.match(group_name.strip())
    if not match:
        return None
    return int(match.group(1))


def extract_device_number(name: str | None) -> int | None:
    """Extrai o número do equipamento (ex: 04PDV02 -> 2, 06PDV01.local -> 1)."""
    if not name:
        return None
    cleaned = name.strip()
    match = _TRAILING_NUM_RE.search(cleaned)
    if match:
        return int(match.group(1))
    named_match = _NAMED_NUM_RE.search(cleaned)
    return int(named_match.group(1)) if named_match else None


def classify_mesh_device(
    name: str | None,
    os_version: str | None = "",
    existing_tipo: str | None = None,
) -> str:
    """
    Classifica o dispositivo em SERVIDOR, PDV, BALCAO ou GERENCIA.
    Preserva classificação administrativa prévia quando válida.
    """
    if existing_tipo and existing_tipo.upper() in VALID_DEVICE_CATEGORIES:
        return existing_tipo.upper()

    upper_name = (name or "").upper()
    upper_os = (os_version or "").upper()

    if "SERVIDOR" in upper_name or "SRV" in upper_name or "SERVER" in upper_os:
        return "SERVIDOR"
    if "PDV" in upper_name or "CAIXA" in upper_name or "CX" in upper_name:
        return "PDV"
    if "BALCAO" in upper_name or "BALCÃO" in upper_name or "BLC" in upper_name:
        return "BALCAO"
    if any(token in upper_name for token in ("GERENCIA", "GERÊNCIA", "GER", "ADM", "FIN")):
        return "GERENCIA"
    return "GERENCIA"


def get_meshcentral_runtime_config(db) -> dict:
    """Carrega e descriptografa a configuração ativa do plugin MeshCentral."""
    from app.core.security import decrypt_secret
    from app.models.plugin import PluginConfigModel

    record = (
        db.query(PluginConfigModel)
        .filter(PluginConfigModel.plugin_key == "meshcentral")
        .first()
    )
    if not record or not record.habilitado:
        raise MeshCentralConfigError("O plugin MeshCentral não está habilitado.")

    try:
        cfg = json.loads(record.config_json or "{}")
    except (json.JSONDecodeError, TypeError):
        cfg = {}

    server_url = (cfg.get("server_url") or "").strip()
    username = (cfg.get("username") or "").strip()
    password = decrypt_secret(cfg.get("password_enc", ""))
    login_token = decrypt_secret(cfg.get("login_token_enc", ""))
    login_token_key = decrypt_secret(cfg.get("login_token_key_enc", ""))
    domain = (cfg.get("domain") or "").strip()
    verify_ssl = bool(cfg.get("verify_ssl", True))

    if not server_url or (not (username and password) and not login_token):
        raise MeshCentralConfigError("Credenciais do MeshCentral incompletas.")

    return {
        "server_url": normalize_server_url(server_url),
        "username": username,
        "password": password,
        "login_token": login_token,
        "login_token_key": login_token_key,
        "domain": domain,
        "verify_ssl": verify_ssl,
    }


def is_meshcentral_plugin_enabled(db) -> bool:
    from app.models.plugin import PluginConfigModel

    record = (
        db.query(PluginConfigModel)
        .filter(PluginConfigModel.plugin_key == "meshcentral")
        .first()
    )
    return bool(record and record.habilitado)


_MESH_REMOTE_PERMISSIONS = {
    "MESHCENTRAL_DESKTOP",
    "MESHCENTRAL_TERMINAL",
    "MESHCENTRAL_FILES",
    "MESHCENTRAL_REGISTRY",
    "MESHCENTRAL_SOFTWARE",
    "MESHCENTRAL_CONSOLE",
}


def meshcentral_rights_for_permissions(permissions: set[str]) -> int:
    """Converte as permissões remotas Operion em direitos MeshCentral mínimos."""
    remote_control = 0x00000008
    agent_console = 0x00000010
    remote_command = 0x00020000
    no_terminal = 0x00000200
    no_files = 0x00000400
    no_desktop = 0x00010000
    no_registry = 0x00400000
    no_software = 0x00800000

    allowed = permissions & _MESH_REMOTE_PERMISSIONS
    if not allowed:
        return 0

    rights = remote_control
    if allowed & {
        "MESHCENTRAL_TERMINAL",
        "MESHCENTRAL_FILES",
        "MESHCENTRAL_REGISTRY",
        "MESHCENTRAL_SOFTWARE",
        "MESHCENTRAL_CONSOLE",
    }:
        rights |= agent_console | remote_command
    if "MESHCENTRAL_DESKTOP" not in allowed:
        rights |= no_desktop
    if "MESHCENTRAL_TERMINAL" not in allowed:
        rights |= no_terminal
    if "MESHCENTRAL_FILES" not in allowed:
        rights |= no_files
    if "MESHCENTRAL_REGISTRY" not in allowed:
        rights |= no_registry
    if "MESHCENTRAL_SOFTWARE" not in allowed:
        rights |= no_software
    return rights


def _meshcentral_username_from_email(email: str) -> str:
    normalized = (email or "").strip().lower()
    local_part, separator, domain = normalized.partition("@")
    if (
        not separator
        or not local_part
        or not domain
        or len(local_part) > 64
        or re.search(r"[\s/\\\x00-\x1f]", local_part)
    ):
        raise MeshCentralConfigError(
            "O e-mail do usuário não pode ser convertido em um nome de usuário MeshCentral válido."
        )
    return local_part


def _new_meshcentral_password() -> str:
    lowercase = string.ascii_lowercase
    uppercase = string.ascii_uppercase
    digits = string.digits
    symbols = "!@#$%_-"
    alphabet = lowercase + uppercase + digits + symbols
    characters = [
        secrets.choice(lowercase),
        secrets.choice(uppercase),
        secrets.choice(digits),
        secrets.choice(symbols),
    ]
    characters.extend(secrets.choice(alphabet) for _ in range(44))
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def _meshcentral_request(ws, message: dict, expected_action: str, timeout: float = 20.0) -> dict:
    response_id = f"operion-{uuid.uuid4().hex}"
    request_message = {**message, "responseid": response_id}
    ws.send(json.dumps(request_message))
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        ws.settimeout(min(4.0, max(0.1, deadline - time.monotonic())))
        try:
            raw = ws.recv()
        except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
            continue
        if not raw or not isinstance(raw, str):
            continue
        try:
            response = json.loads(raw)
        except json.JSONDecodeError:
            continue

        if response.get("action") == "close":
            detail = response.get("cause") or response.get("msg") or "requisição recusada"
            raise MeshCentralConfigError(f"O MeshCentral recusou a operação: {detail}")
        if response.get("action") != expected_action:
            continue
        received_id = response.get("responseid")
        if received_id and received_id != response_id:
            continue
        return response

    raise MeshCentralConfigError(
        f"O MeshCentral não respondeu à operação '{expected_action}' dentro do prazo."
    )


def _check_meshcentral_action_result(response: dict, action: str) -> None:
    try:
        failed = int(response.get("failed") or 0)
        success = int(response.get("success") or 0)
    except (TypeError, ValueError):
        raise MeshCentralConfigError(f"O MeshCentral retornou uma resposta inválida para '{action}'.")

    if failed or (action == "addmeshuser" and success < 1):
        result = response.get("result") or "permissão ou associação recusada"
        raise MeshCentralConfigError(f"Falha ao executar '{action}' no MeshCentral: {result}")

    if action == "removemeshuser":
        result = str(response.get("result") or "").strip().lower()
        if result not in ("ok", "user not in group"):
            detail = response.get("result") or "resposta sem confirmação"
            raise MeshCentralConfigError(f"Falha ao remover usuário do grupo MeshCentral: {detail}")

    if action == "adduser":
        result = str(response.get("result") or "").strip().lower()
        if result not in ("ok", "success"):
            detail = response.get("result") or "resposta sem confirmação"
            raise MeshCentralConfigError(f"Falha ao criar usuário no MeshCentral: {detail}")


def _parse_user_login_token_secret(raw_enc: str | None) -> tuple[str, str]:
    """Descriptografa e extrai o par (token_user, token_pass) individual do usuário."""
    if not raw_enc:
        return "", ""
    from app.core.security import decrypt_secret

    raw_json = decrypt_secret(raw_enc)
    if not raw_json:
        return "", ""
    try:
        data = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    token_user = (data.get("token_user") or "").strip()
    token_pass = data.get("token_pass") or ""
    if not token_user or not token_pass:
        return "", ""
    return token_user, token_pass


def _decode_login_token_key(login_token_key: str) -> bytes:
    """Decodifica a chave mestra loginTokenKey (hex ou base64) para AES-256."""
    cleaned = (login_token_key or "").strip()
    if not cleaned:
        raise MeshCentralConfigError("loginTokenKey do MeshCentral não configurada.")
    try:
        if len(cleaned) >= 64 and re.fullmatch(r"[0-9a-fA-F]+", cleaned):
            raw = bytes.fromhex(cleaned)
        else:
            raw = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise MeshCentralConfigError("Formato inválido para loginTokenKey do MeshCentral.") from exc

    aes_key = raw[:32]
    if len(aes_key) != 32:
        raise MeshCentralConfigError("loginTokenKey do MeshCentral deve possuir ao menos 32 bytes.")
    return aes_key


def generate_meshcentral_user_login_token(login_token_key: str, mesh_user_id: str) -> str:
    """
    Gera token de login efêmero por usuário no formato `encodeCookie` do MeshCentral
    (estilo Tactical RMM), compatível com o parâmetro `?login=`.
    """
    aes_key = _decode_login_token_key(login_token_key)
    payload = json.dumps(
        {"a": 3, "u": mesh_user_id, "time": int(time.time())},
        separators=(",", ":"),
    ).encode("utf-8")
    iv = os.urandom(12)
    if AESGCM is not None:
        ct_and_tag = AESGCM(aes_key).encrypt(iv, payload, None)
        ciphertext, tag = ct_and_tag[:-16], ct_and_tag[-16:]
    else:
        from app.core.aes_gcm import aes_256_gcm_encrypt

        ciphertext, tag = aes_256_gcm_encrypt(aes_key, iv, payload)
    token_bytes = iv + tag + ciphertext
    return base64.b64encode(token_bytes).decode("ascii").replace("+", "@").replace("/", "$")


def create_meshcentral_user_token(
    cfg: dict,
    username: str,
    password: str,
    token_name: str = "operion",
) -> tuple[str, str] | None:
    """
    Autentica no WebSocket do MeshCentral como o próprio usuário e solicita um
    Login Token individual (`createlogintoken`). Retorna `(tokenUser, tokenPass)` ou `None`.
    """
    if not username or not password:
        return None
    user_ws_cfg = {
        **cfg,
        "username": username,
        "password": password,
        "login_token": "",
        "token_user": "",
        "token_pass": "",
    }
    ws = None
    try:
        ws = _open_meshcentral_ws(user_ws_cfg, timeout=10.0)
        resp = _meshcentral_request(
            ws,
            {"action": "createlogintoken", "name": token_name, "expire": 0},
            "createlogintoken",
            timeout=10.0,
        )
        token_user = (resp.get("tokenUser") or "").strip()
        token_pass = resp.get("tokenPass") or ""
        if token_user and token_pass:
            return token_user, token_pass
    except Exception:
        return None
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
    return None


def ensure_meshcentral_user_login_token(db, user, cfg: dict) -> dict:
    """Garante que o usuário possua um Login Token individual salvo no Operion."""
    from app.core.security import encrypt_secret

    if (cfg.get("login_token_key") or "").strip():
        return get_meshcentral_user_runtime_config(user, cfg)

    token_user, token_pass = _parse_user_login_token_secret(
        getattr(user, "meshcentral_login_token_enc", "")
    )
    if token_user and token_pass:
        return get_meshcentral_user_runtime_config(user, cfg)

    user_cfg = get_meshcentral_user_runtime_config(user, cfg)
    if not user_cfg["password"]:
        return user_cfg
    created = create_meshcentral_user_token(cfg, user_cfg["username"], user_cfg["password"])
    if created:
        tu, tp = created
        user.meshcentral_login_token_enc = encrypt_secret(
            json.dumps({"token_user": tu, "token_pass": tp})
        )
        db.add(user)
        db.commit()
    return get_meshcentral_user_runtime_config(user, cfg)


def get_meshcentral_user_runtime_config(user, cfg: dict) -> dict:
    """Aplica as credenciais MeshCentral do usuário à configuração do servidor."""
    from app.core.security import decrypt_secret

    username = (user.meshcentral_username or "").strip().lower()
    password = decrypt_secret(user.meshcentral_password_enc or "")
    token_user, token_pass = _parse_user_login_token_secret(
        getattr(user, "meshcentral_login_token_enc", "")
    )
    has_login_token_key = bool((cfg.get("login_token_key") or "").strip())
    if not username:
        raise MeshCentralConfigError(
            "A conta MeshCentral individual ainda não foi provisionada para este usuário."
        )
    if not password and not (token_user and token_pass) and not has_login_token_key:
        raise MeshCentralConfigError(
            "Usuário vinculado por e-mail ao MeshCentral. Configure a loginTokenKey no plugin MeshCentral para login automático."
        )
    return {
        **cfg,
        "username": username,
        "mesh_user_id": (getattr(user, "meshcentral_user_id", "") or "").strip(),
        "password": password,
        "login_token": "",
        "token_user": token_user,
        "token_pass": token_pass,
    }


def _sync_user_store_memberships(
    ws,
    cfg: dict,
    username: str,
    mesh_rights: int,
    meshes: list[dict],
) -> None:
    """Sincroniza um usuário MeshCentral com todos os grupos de lojas disponíveis (LOJA_NUMERO)."""
    domain_id = (cfg.get("domain") or "").strip().strip("/").lower()
    mesh_user_id = f"user/{domain_id}/{username}"
    processed_mesh_ids: set[str] = set()
    for mesh in meshes:
        mesh_id = mesh.get("_id")
        if not mesh_id or mesh_id in processed_mesh_ids:
            continue
        loja_id = parse_loja_id_from_group(mesh.get("name") or "")
        if loja_id is None or loja_id in (900, 990):
            continue
        if mesh.get("mtype") not in (None, 2, "2"):
            continue
        processed_mesh_ids.add(mesh_id)
        links = mesh.get("links")
        if isinstance(links, dict):
            user_link = links.get(mesh_user_id)
            if user_link is None:
                lower_id = mesh_user_id.lower()
                user_link = next(
                    (v for k, v in links.items() if isinstance(k, str) and k.lower() == lower_id),
                    None,
                )
            current_rights = user_link.get("rights") if isinstance(user_link, dict) else None
            if mesh_rights and current_rights == mesh_rights:
                continue
            if not mesh_rights and user_link is None:
                continue
        action = "addmeshuser" if mesh_rights else "removemeshuser"
        membership_request = {
            "action": action,
            "meshid": mesh_id,
            "userid": mesh_user_id,
        }
        if mesh_rights:
            membership_request["meshadmin"] = mesh_rights
        membership_response = _meshcentral_request(ws, membership_request, action)
        _check_meshcentral_action_result(membership_response, action)


def _find_existing_meshcentral_user(
    ws,
    email: str,
    fallback_username: str,
    domain_id: str,
) -> dict | None:
    """Procura usuário já existente no MeshCentral pelo campo e-mail (ou pelo nome antes do @)."""
    users_response = _meshcentral_request(ws, {"action": "users"}, "users")
    mesh_users = users_response.get("users")
    if not isinstance(mesh_users, list):
        return None

    target_email = (email or "").strip().lower()
    target_username = (fallback_username or "").strip().lower()
    target_id = f"user/{domain_id}/{target_username}"

    for mu in mesh_users:
        if not isinstance(mu, dict):
            continue
        mu_email = (mu.get("email") or "").strip().lower()
        if target_email and mu_email == target_email:
            return mu

    for mu in mesh_users:
        if not isinstance(mu, dict):
            continue
        mu_name = (mu.get("name") or "").strip().lower()
        mu_id = (mu.get("_id") or "").strip().lower()
        if mu_name == target_username or mu_id == target_id:
            return mu

    return None


def provision_meshcentral_user(
    db,
    user,
    permissions: set[str] | None = None,
    cfg: dict | None = None,
) -> dict:
    """Cria/vincula (por e-mail) a conta MeshCentral individual e seus direitos nos grupos de lojas."""
    from app.core.security import decrypt_secret, encrypt_secret, get_user_effective_permissions
    from app.models.user import UserModel

    cfg = cfg or get_meshcentral_runtime_config(db)
    username = (user.meshcentral_username or "").strip().lower()
    password = decrypt_secret(user.meshcentral_password_enc or "")
    has_username = bool(username)

    if not username:
        username = _meshcentral_username_from_email(user.email)

    for existing in db.query(UserModel).filter(UserModel.id != user.id).all():
        existing_username = (existing.meshcentral_username or "").strip().lower()
        if not existing_username:
            try:
                existing_username = _meshcentral_username_from_email(existing.email)
            except MeshCentralConfigError:
                continue
        if existing_username == username:
            raise MeshCentralConfigError(
                f"Não foi possível provisionar '{username}': outro usuário Operion já utiliza esse nome."
            )

    if permissions is None:
        permissions = get_user_effective_permissions(
            {"id": user.id, "role": user.role, "permissions": ""},
            db,
        )
    if not user.ativo:
        permissions = set()
    mesh_rights = meshcentral_rights_for_permissions(permissions)

    ws = None
    created_mesh_user = False
    try:
        ws = _open_meshcentral_ws(cfg, timeout=12.0)
        domain_id = (cfg.get("domain") or "").strip().strip("/").lower()
        has_user_id = bool((getattr(user, "meshcentral_user_id", "") or "").strip())
        if not has_username or not has_user_id:
            existing_mesh_user = _find_existing_meshcentral_user(
                ws, user.email, username, domain_id
            )
            if existing_mesh_user is not None:
                matched_id = (existing_mesh_user.get("_id") or "").strip()
                matched_name = (
                    existing_mesh_user.get("name")
                    or matched_id.split("/")[-1]
                    or username
                ).strip().lower()
                if matched_name != username:
                    user.meshcentral_password_enc = None
                    user.meshcentral_login_token_enc = None
                    password = ""
                username = matched_name
                user.meshcentral_username = username
                user.meshcentral_user_id = matched_id or f"user/{domain_id}/{username}"
                db.add(user)
                db.commit()
            elif not has_username:
                password = _new_meshcentral_password()
                create_response = _meshcentral_request(
                    ws,
                    {
                        "action": "adduser",
                        "username": username,
                        "email": user.email,
                        "pass": password,
                        "siteadmin": 0,
                        "emailVerified": True,
                    },
                    "adduser",
                )
                _check_meshcentral_action_result(create_response, "adduser")
                user.meshcentral_username = username
                user.meshcentral_user_id = f"user/{domain_id}/{username}"
                user.meshcentral_password_enc = encrypt_secret(password)
                db.add(user)
                db.commit()
                created_mesh_user = True
            else:
                user.meshcentral_user_id = f"user/{domain_id}/{username}"
                db.add(user)
                db.commit()

        if mesh_rights or not created_mesh_user:
            meshes_response = _meshcentral_request(ws, {"action": "meshes"}, "meshes")
            meshes = meshes_response.get("meshes")
            if not isinstance(meshes, list):
                raise MeshCentralConfigError("O MeshCentral retornou uma lista de grupos inválida.")

            _sync_user_store_memberships(ws, cfg, username, mesh_rights, meshes)
    except MeshCentralConfigError:
        raise
    except (websocket.WebSocketBadStatusException, ssl.SSLError, TimeoutError, socket.timeout,
            websocket.WebSocketTimeoutException, websocket.WebSocketConnectionClosedException) as exc:
        raise MeshCentralConfigError(_extract_error_message(exc)) from exc
    except Exception as exc:
        raise MeshCentralConfigError(
            "Não foi possível provisionar a conta e as permissões do usuário no MeshCentral."
        ) from exc
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    if user.ativo and mesh_rights and password and not _parse_user_login_token_secret(
        getattr(user, "meshcentral_login_token_enc", "")
    )[0]:
        created_token = create_meshcentral_user_token(cfg, username, password)
        if created_token:
            tu, tp = created_token
            user.meshcentral_login_token_enc = encrypt_secret(
                json.dumps({"token_user": tu, "token_pass": tp})
            )
            db.add(user)
            db.commit()

    return get_meshcentral_user_runtime_config(user, cfg)


def _meshcentral_domain_url(cfg: dict) -> str:
    base = normalize_server_url(cfg["server_url"])
    domain = (cfg.get("domain") or "").strip().strip("/")
    return f"{base}/{domain}" if domain else base


def get_meshcentral_web_session_cookies(cfg: dict, url_args: str) -> list[str]:
    """Autentica na interface web do MeshCentral usando o token individual ou conta do usuário."""
    token_user = (cfg.get("token_user") or "").strip()
    token_pass = cfg.get("token_pass") or ""
    using_user_token = bool(token_user and token_pass)

    username = token_user if using_user_token else (cfg.get("username") or "").strip()
    password = token_pass if using_user_token else (cfg.get("password") or "")
    if not username or not password:
        raise MeshCentralConfigError(
            "Configure usuário e senha do MeshCentral no plugin para abrir a conexão remota."
        )

    login_url = f"{_meshcentral_domain_url(cfg)}/"
    target_url = f"{login_url}{url_args}"
    parsed = urlparse(login_url)
    form_data = {
        "action": "login",
        "username": username,
        "password": password,
        "urlargs": url_args,
    }
    login_token = "" if using_user_token else (cfg.get("login_token") or "").strip()
    if login_token:
        form_data["token"] = login_token

    try:
        with httpx.Client(
            verify=cfg.get("verify_ssl", True),
            follow_redirects=False,
            timeout=15.0,
        ) as client:
            initial_response = client.get(target_url)
            if initial_response.status_code >= 400:
                raise MeshCentralConfigError(
                    f"Não foi possível abrir a interface web do MeshCentral (HTTP {initial_response.status_code})."
                )

            cookies = initial_response.headers.get_list("set-cookie")
            response = client.post(
                target_url,
                data=form_data,
                headers={
                    "Origin": f"{parsed.scheme}://{parsed.netloc}",
                    "Referer": target_url,
                },
            )
            cookies.extend(response.headers.get_list("set-cookie"))
            if response.status_code >= 400:
                raise MeshCentralConfigError(
                    f"Falha no login web do MeshCentral (HTTP {response.status_code})."
                )

            if _meshcentral_login_form_present(response.text):
                raise MeshCentralConfigError(_meshcentral_web_login_failure(response))

            verification = client.get(target_url)
            cookies.extend(verification.headers.get_list("set-cookie"))
            if verification.status_code >= 400:
                raise MeshCentralConfigError(
                    f"Não foi possível confirmar a sessão web do MeshCentral (HTTP {verification.status_code})."
                )
            if _meshcentral_login_form_present(verification.text):
                raise MeshCentralConfigError(_meshcentral_web_login_failure(verification))
    except httpx.HTTPError as exc:
        raise MeshCentralConfigError(
            "Não foi possível autenticar na interface web do MeshCentral."
        ) from exc

    if not cookies:
        raise MeshCentralConfigError(
            "O MeshCentral não forneceu cookies para a sessão autenticada."
        )
    return cookies


def _meshcentral_login_form_present(page: str) -> bool:
    return bool(re.search(r"\bid\s*=\s*[\"']?loginuserpassdiv\b", page, re.IGNORECASE))


def _meshcentral_web_login_failure(response: httpx.Response) -> str:
    message_match = re.search(
        r"messageid\s*=\s*parseInt\(\s*['\"](\d+)['\"]",
        response.text,
        re.IGNORECASE,
    )
    message_id = int(message_match.group(1)) if message_match else None
    messages = {
        3: "O MeshCentral exige confirmação do e-mail da conta.",
        108: "O MeshCentral exige um token 2FA válido; confira o token salvo no plugin.",
        110: "A conta do MeshCentral está bloqueada por tentativas de login.",
        111: "O MeshCentral negou acesso à conta.",
        112: "O MeshCentral recusou o usuário ou a senha configurados no plugin.",
        113: "O MeshCentral exige a troca da senha da conta antes de entrar.",
        114: "O MeshCentral bloqueou temporariamente o endereço do servidor Operion.",
    }
    if message_id in messages:
        return messages[message_id]
    return (
        "O MeshCentral manteve a página de autenticação. Verifique usuário, senha, "
        "token 2FA e eventuais requisitos de login."
    )


def _open_meshcentral_ws(cfg: dict, timeout: float = 10.0):
    token_user = (cfg.get("token_user") or "").strip()
    token_pass = cfg.get("token_pass") or ""
    if token_user and token_pass:
        ws_user, ws_pass, ws_token = token_user, token_pass, ""
    else:
        ws_user = cfg.get("username", "")
        ws_pass = cfg.get("password", "")
        ws_token = cfg.get("login_token", "")
    headers, auth_query = _build_auth_headers_and_query(ws_user, ws_pass, ws_token)
    ws_url = build_control_ws_url(
        cfg["server_url"], domain=cfg.get("domain", ""), auth_query=auth_query
    )
    sslopt = None if cfg.get("verify_ssl", True) else {"cert_reqs": ssl.CERT_NONE}
    ws = websocket.create_connection(
        ws_url,
        header=headers or None,
        timeout=timeout,
        sslopt=sslopt,
    )
    ws.settimeout(4.0)
    return ws


_VIEWMODE_MAP = {
    "desktop": 11,
    "terminal": 12,
    "files": 13,
    "console": 14,
}


def build_device_view_url(
    cfg: dict,
    node_id: str,
    mode: str = "desktop",
    auth_cookie: str | None = None,
    login_token: str | None = None,
) -> str:
    """Monta a URL direta do MeshCentral para o dispositivo e modo solicitados."""
    prefix = _meshcentral_domain_url(cfg)
    viewmode = _VIEWMODE_MAP.get(mode, 11)
    short_node_id = node_id.split("/")[-1] if (node_id or "").startswith("node/") else node_id
    params = {
        "gotonode": short_node_id,
        "viewmode": viewmode,
        "hide": 31,
    }
    if login_token:
        params["login"] = login_token
    token_param = cfg.get("login_token") if auth_cookie is None else auth_cookie
    if token_param:
        params["auth"] = token_param
    return f"{prefix}/?{urlencode(params, safe='@$')}"


def sync_meshcentral_devices(db, sync_users: bool = True) -> dict:
    """
    Sincroniza dispositivos do MeshCentral para `mesh_devices` sem criar nem alterar grupos no MeshCentral.
    Relaciona grupos no padrão LOJA_NUMERO às lojas cadastradas no Operion.
    """
    from app.models.mesh_device import MeshDeviceModel

    t0 = time.perf_counter()
    outcome = "ok"
    with _tracer.start_as_current_span("meshcentral.sync_devices") as span:
        try:
            cfg = get_meshcentral_runtime_config(db)
            ws = None
            meshes_by_id: dict[str, dict] = {}
            nodes_list: list[dict] = []

            try:
                ws = _open_meshcentral_ws(cfg, timeout=12.0)
                ws.send(json.dumps({"action": "meshes"}))
                ws.send(json.dumps({"action": "nodes"}))

                got_meshes = False
                got_nodes = False
                for _ in range(25):
                    try:
                        raw = ws.recv()
                    except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
                        break
                    if not raw or not isinstance(raw, str):
                        continue
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue

                    action = msg.get("action")
                    if action == "meshes":
                        for m in msg.get("meshes") or []:
                            if m.get("_id"):
                                meshes_by_id[m["_id"]] = m
                        got_meshes = True
                    elif action == "nodes":
                        nodes_obj = msg.get("nodes") or {}
                        if isinstance(nodes_obj, dict):
                            for mesh_id_key, mesh_nodes in nodes_obj.items():
                                if isinstance(mesh_nodes, list):
                                    for n in mesh_nodes:
                                        if isinstance(n, dict):
                                            if not n.get("meshid") and mesh_id_key:
                                                n = {**n, "meshid": mesh_id_key}
                                            nodes_list.append(n)
                        elif isinstance(nodes_obj, list):
                            nodes_list.extend(nodes_obj)
                        got_nodes = True

                    if got_meshes and got_nodes:
                        break
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass

            now = datetime.now(timezone.utc)
            synced_count = 0
            matched_lojas = set()
            seen_node_ids: set[str] = set()
            existing_by_node_id = {
                d.node_id: d for d in db.query(MeshDeviceModel).all()
            }
            updates: list[dict] = []
            new_devices: list[MeshDeviceModel] = []

            for node in nodes_list:
                node_id = node.get("_id")
                if not node_id or node_id in seen_node_ids:
                    continue
                mesh = meshes_by_id.get(node.get("meshid"), {})
                group_name = (mesh.get("name") or "").strip()
                loja_id = parse_loja_id_from_group(group_name)
                if loja_id is None:
                    continue

                matched_lojas.add(loja_id)
                seen_node_ids.add(node_id)
                name = (node.get("name") or node.get("host") or node_id).strip()
                os_version = (node.get("osdesc") or "").strip() or None
                ip = (node.get("ip") or node.get("host") or "").strip() or None
                online = bool((node.get("conn") or 0) & 1)

                existing = existing_by_node_id.get(node_id)
                if existing:
                    new_tipo = classify_mesh_device(name, os_version, existing.tipo)
                    new_caixa_id = (
                        existing.caixa_id
                        if existing.caixa_id is not None
                        else extract_device_number(name)
                    )
                    new_ip = ip or existing.ip
                    new_os_version = os_version if os_version else existing.os_version
                    changed = (
                        existing.group_name != group_name
                        or existing.loja_id != loja_id
                        or existing.name != name
                        or existing.tipo != new_tipo
                        or existing.caixa_id != new_caixa_id
                        or existing.ip != new_ip
                        or bool(existing.online) != online
                        or existing.os_version != new_os_version
                    )
                    if changed:
                        updates.append(
                            {
                                "id": existing.id,
                                "group_name": group_name,
                                "loja_id": loja_id,
                                "name": name,
                                "tipo": new_tipo,
                                "caixa_id": new_caixa_id,
                                "ip": new_ip,
                                "online": online,
                                "last_seen": now if online else existing.last_seen,
                                "synced_at": now,
                                "os_version": new_os_version,
                            }
                        )
                else:
                    device = MeshDeviceModel(
                        node_id=node_id,
                        group_name=group_name,
                        loja_id=loja_id,
                        name=name,
                        tipo=classify_mesh_device(name, os_version),
                        caixa_id=extract_device_number(name),
                        ip=ip,
                        online=online,
                        last_seen=now if online else None,
                        synced_at=now,
                        os_version=os_version,
                    )
                    new_devices.append(device)
                    existing_by_node_id[node_id] = device
                synced_count += 1

            if updates:
                db.bulk_update_mappings(MeshDeviceModel, updates)
            if new_devices:
                db.add_all(new_devices)

            if got_nodes and seen_node_ids:
                db.query(MeshDeviceModel).filter(
                    ~MeshDeviceModel.node_id.in_(seen_node_ids)
                ).delete(synchronize_session=False)
                db.query(MeshDeviceModel).update({"synced_at": now}, synchronize_session=False)
                db.query(MeshDeviceModel).filter(MeshDeviceModel.online.is_(True)).update(
                    {"last_seen": now}, synchronize_session=False
                )

            db.commit()

            synced_users = 0
            if sync_users and meshes_by_id:
                synced_users = sync_meshcentral_user_memberships(db, cfg=cfg, meshes_list=list(meshes_by_id.values()))

            span.set_attribute("meshcentral.synced_devices", synced_count)
            span.set_attribute("meshcentral.updated_devices", len(updates))
            span.set_attribute("meshcentral.new_devices", len(new_devices))
            span.set_attribute("meshcentral.lojas_count", len(matched_lojas))
            return {
                "synced_devices": synced_count,
                "lojas_count": len(matched_lojas),
                "synced_users": synced_users,
            }
        except Exception as exc:
            outcome = "error"
            set_span_error(span, exc)
            raise
        finally:
            record_meshcentral_operation("sync_devices", (time.perf_counter() - t0) * 1000.0, outcome)


def sync_meshcentral_user_memberships(
    db,
    cfg: dict | None = None,
    meshes_list: list[dict] | None = None,
) -> int:
    """Sincroniza permissões dos usuários ativos nos grupos LOJA_NUMERO no MeshCentral."""
    from app.core.security import get_user_effective_permissions
    from app.models.user import UserModel

    t0 = time.perf_counter()
    outcome = "ok"
    with _tracer.start_as_current_span("meshcentral.sync_users") as span:
        try:
            cfg = cfg or get_meshcentral_runtime_config(db)
            active_mesh_users = (
                db.query(UserModel)
                .filter(
                    UserModel.ativo.is_(True),
                    UserModel.meshcentral_username.isnot(None),
                )
                .all()
            )
            users_to_sync = []
            for u in active_mesh_users:
                perms = get_user_effective_permissions(
                    {"id": u.id, "role": u.role, "permissions": ""},
                    db,
                )
                rights = meshcentral_rights_for_permissions(perms)
                if rights:
                    users_to_sync.append((u.meshcentral_username.strip().lower(), rights))

            if not users_to_sync:
                span.set_attribute("meshcentral.synced_users", 0)
                return 0

            synced_users = 0
            ws = None
            try:
                ws = _open_meshcentral_ws(cfg, timeout=12.0)
                if meshes_list is None:
                    meshes_resp = _meshcentral_request(ws, {"action": "meshes"}, "meshes")
                    meshes_list = [m for m in (meshes_resp.get("meshes") or []) if m.get("_id")]
                if not meshes_list:
                    span.set_attribute("meshcentral.synced_users", 0)
                    return 0
                for mesh_username, rights in users_to_sync:
                    _sync_user_store_memberships(ws, cfg, mesh_username, rights, meshes_list)
                    synced_users += 1
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
            span.set_attribute("meshcentral.synced_users", synced_users)
            return synced_users
        except Exception as exc:
            outcome = "error"
            set_span_error(span, exc)
            raise
        finally:
            record_meshcentral_operation("sync_users", (time.perf_counter() - t0) * 1000.0, outcome)


def run_meshcentral_console_command(
    cfg: dict,
    node_id: str,
    command: str,
    timeout: float = 10.0,
) -> dict:
    """Executa um comando no Console do agente MeshCentral via WebSocket /control.ashx."""
    clean_cmd = (command or "").strip()
    if not clean_cmd:
        raise MeshCentralConfigError("Informe um comando para executar no console.")

    ws = None
    outputs: list[str] = []
    try:
        ws = _open_meshcentral_ws(cfg, timeout=timeout)
        ws.settimeout(3.0)
        ws.send(json.dumps({
            "action": "msg",
            "type": "console",
            "nodeid": node_id,
            "value": clean_cmd,
        }))

        for _ in range(12):
            try:
                raw = ws.recv()
            except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
                break
            if not raw or not isinstance(raw, str):
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("action") == "msg" and msg.get("type") == "console":
                if msg.get("nodeid") in (None, node_id):
                    val = msg.get("value")
                    if val is not None:
                        outputs.append(str(val))
                        break
        return {
            "ok": True,
            "output": "\n".join(outputs).strip() if outputs else "Comando enviado ao agente.",
        }
    except Exception as exc:
        return {"ok": False, "output": _extract_error_message(exc)}
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


_DEFAULT_PS_DONE_MARKERS = (
    ":__END_SOFT_B64__",
    ":__END_REG_B64__",
    "__REG_OK__",
    "__UNINSTALL_DONE__:",
    "__UNINSTALL_TIMEOUT__",
    "__UNINSTALL_NOT_FOUND__",
    "__UNINSTALL_NO_CMD__",
    "__UNINSTALL_START_FAILED__",
    "__CWD__:",
)


def run_meshcentral_powershell(
    cfg: dict,
    node_id: str,
    script: str,
    timeout: float = 15.0,
    done_markers: tuple[str, ...] | None = None,
) -> dict:
    """
    Executa um comando PowerShell no dispositivo remoto via MeshCentral (`runcommands`).
    Usado para Terminal, Arquivos, Registro e Software.
    """
    ws = None
    response_id = f"operion-{uuid.uuid4().hex[:10]}"
    outputs: list[str] = []
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    cmd = f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encoded}"
    markers = done_markers if done_markers is not None else _DEFAULT_PS_DONE_MARKERS

    try:
        ws = _open_meshcentral_ws(cfg, timeout=timeout)
        deadline = time.monotonic() + timeout
        max_busy_retries = 4

        for attempt in range(max_busy_retries + 1):
            outputs.clear()
            response_id = f"operion-{uuid.uuid4().hex[:10]}"
            ws.send(json.dumps({
                "action": "runcommands",
                "nodeids": [node_id],
                "type": 1,
                "cmds": cmd,
                "runAsUser": 0,
                "responseid": response_id,
                "reply": True,
            }))

            retry_busy = False
            for _ in range(200):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                ws.settimeout(min(4.0, remaining))
                try:
                    raw = ws.recv()
                except (TimeoutError, socket.timeout, websocket.WebSocketTimeoutException):
                    break
                if not raw or not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                action = msg.get("action")
                if action == "runcommands" and msg.get("responseid") == response_id:
                    res_val = msg.get("result")
                    if res_val is not None:
                        res_str = str(res_val).strip()
                        res_low = res_str.lower().rstrip(".")
                        is_ack = res_low in {"ok", "done", "completed"} or res_low.startswith((
                            "sent command",
                            "command(s) sent",
                            "command sent",
                            "command queued",
                        ))
                        if res_str and not is_ack:
                            outputs.append(res_str)
                            break
                elif action == "msg" and msg.get("type") == "console" and msg.get("nodeid") == node_id:
                    val = msg.get("value")
                    if val is not None:
                        text_val = str(val)
                        if "already busy" in text_val.lower():
                            retry_busy = True
                            break
                        outputs.append(text_val)
                        joined = "".join(outputs)
                        if any(m in joined for m in markers):
                            break

            if outputs and "already busy" in "\n".join(outputs).lower():
                retry_busy = True

            if retry_busy and attempt < max_busy_retries and time.monotonic() + 1.5 < deadline:
                time.sleep(1.5)
                continue
            if retry_busy:
                return {
                    "ok": False,
                    "output": "O agente MeshCentral está ocupado executando outro comando. Aguarde alguns segundos e tente novamente.",
                }
            break

        output = "\n".join(outputs).strip()
        if not outputs:
            return {
                "ok": False,
                "output": "O MeshCentral não retornou resposta do computador.",
            }
        return {"ok": True, "output": output}
    except Exception as exc:
        return {"ok": False, "output": _extract_error_message(exc)}
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
