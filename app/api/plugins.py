import json
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    MESHCENTRAL_PERMISSION_KEYS,
    decrypt_secret,
    encrypt_secret,
    get_current_user,
    get_user_effective_permissions,
)
from app.models.plugin import PluginConfigModel
from app.schemas.plugin_schema import (
    MeshCentralConfigResponse,
    MeshCentralConfigUpdate,
    MeshCentralTestRequest,
    MeshCentralTestResponse,
    PluginPublicStatusItem,
    PluginsStatusResponse,
)
from app.services.meshcentral import (
    MeshCentralConfigError,
    normalize_server_url,
    test_meshcentral_connection,
)

router = APIRouter()

MESHCENTRAL_KEY = "meshcentral"
MESHCENTRAL_NAME = "MeshCentral"


def require_admin(current_user: dict) -> dict:
    """Restringe endpoints de gerenciamento de plugins exclusivamente a administradores."""
    if current_user.get("role") not in ("Admin", "Administradores"):
        raise HTTPException(
            status_code=403,
            detail="Acesso negado. Apenas administradores podem gerenciar plugins.",
        )
    return current_user


def _parse_config_json(raw_json: str | None) -> dict:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _is_meshcentral_configured(cfg: dict) -> bool:
    has_url = bool((cfg.get("server_url") or "").strip())
    has_user_pwd = bool((cfg.get("username") or "").strip()) and bool(cfg.get("password_enc"))
    has_token = bool(cfg.get("login_token_enc"))
    return has_url and (has_user_pwd or has_token)


def _get_or_default_meshcentral(db: Session) -> PluginConfigModel | None:
    return (
        db.query(PluginConfigModel)
        .filter(PluginConfigModel.plugin_key == MESHCENTRAL_KEY)
        .first()
    )


def _serialize_meshcentral(record: PluginConfigModel | None) -> MeshCentralConfigResponse:
    cfg = _parse_config_json(record.config_json if record else None)
    return MeshCentralConfigResponse(
        plugin_key=MESHCENTRAL_KEY,
        nome=record.nome if record else MESHCENTRAL_NAME,
        habilitado=bool(record.habilitado) if record else False,
        configured=_is_meshcentral_configured(cfg),
        server_url=cfg.get("server_url", ""),
        domain=cfg.get("domain", ""),
        username=cfg.get("username", ""),
        has_password=bool(cfg.get("password_enc")),
        has_login_token=bool(cfg.get("login_token_enc")),
        has_login_token_key=bool(cfg.get("login_token_key_enc")),
        verify_ssl=bool(cfg.get("verify_ssl", True)),
        ultimo_teste_status=record.ultimo_teste_status if record else None,
        ultimo_teste_mensagem=record.ultimo_teste_mensagem if record else None,
        ultimo_teste_em=record.ultimo_teste_em if record else None,
        atualizado_por=record.atualizado_por if record else None,
        atualizado_em=record.atualizado_em if record else None,
    )


@router.get("/plugins/status", response_model=PluginsStatusResponse, tags=["Plugins"])
def obter_status_plugins(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retorna apenas o estado ativo dos plugins (sem credenciais) e permissões MeshCentral do usuário."""
    record = _get_or_default_meshcentral(db)
    cfg = _parse_config_json(record.config_json if record else None)
    effective_perms = get_user_effective_permissions(current_user, db)
    mesh_perms = [p for p in MESHCENTRAL_PERMISSION_KEYS if p in effective_perms]
    return PluginsStatusResponse(
        meshcentral=PluginPublicStatusItem(
            enabled=bool(record.habilitado) if record else False,
            configured=_is_meshcentral_configured(cfg),
            ultimo_teste_status=record.ultimo_teste_status if record else None,
        ),
        meshcentral_permissions=mesh_perms,
    )


@router.get("/plugins/", tags=["Admin - Plugins"])
def listar_plugins(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Lista os plugins disponíveis no Operion e seus metadados (somente Administradores)."""
    require_admin(current_user)
    record = _get_or_default_meshcentral(db)
    return [_serialize_meshcentral(record)]


@router.get("/plugins/meshcentral", response_model=MeshCentralConfigResponse, tags=["Admin - Plugins"])
def obter_plugin_meshcentral(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Retorna a configuração sanitizada do plugin MeshCentral (somente Administradores)."""
    require_admin(current_user)
    record = _get_or_default_meshcentral(db)
    return _serialize_meshcentral(record)


@router.put("/plugins/meshcentral", response_model=MeshCentralConfigResponse, tags=["Admin - Plugins"])
def salvar_plugin_meshcentral(
    req: MeshCentralConfigUpdate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Salva credenciais e ativa/desativa o plugin MeshCentral (somente Administradores)."""
    require_admin(current_user)

    record = _get_or_default_meshcentral(db)
    cfg = _parse_config_json(record.config_json if record else None)

    server_url_raw = (req.server_url or "").strip()
    if server_url_raw:
        try:
            server_url_clean = normalize_server_url(server_url_raw)
        except MeshCentralConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        server_url_clean = ""

    if req.clear_password:
        password_enc = ""
    elif req.password is not None and req.password != "":
        password_enc = encrypt_secret(req.password)
    else:
        password_enc = cfg.get("password_enc", "")

    if req.clear_login_token:
        login_token_enc = ""
    elif req.login_token is not None and req.login_token != "":
        login_token_enc = encrypt_secret(req.login_token)
    else:
        login_token_enc = cfg.get("login_token_enc", "")

    if req.clear_login_token_key:
        login_token_key_enc = ""
    elif req.login_token_key is not None and req.login_token_key != "":
        login_token_key_enc = encrypt_secret(req.login_token_key.strip())
    else:
        login_token_key_enc = cfg.get("login_token_key_enc", "")

    new_cfg = {
        "server_url": server_url_clean,
        "domain": (req.domain or "").strip(),
        "username": (req.username or "").strip(),
        "password_enc": password_enc,
        "login_token_enc": login_token_enc,
        "login_token_key_enc": login_token_key_enc,
        "verify_ssl": bool(req.verify_ssl),
    }

    if req.habilitado and not _is_meshcentral_configured(new_cfg):
        raise HTTPException(
            status_code=400,
            detail="Configure a URL do servidor e as credenciais (Usuário/Senha ou Token) antes de habilitar o plugin MeshCentral.",
        )

    if not record:
        record = PluginConfigModel(
            plugin_key=MESHCENTRAL_KEY,
            nome=MESHCENTRAL_NAME,
        )
        db.add(record)

    record.habilitado = bool(req.habilitado)
    record.config_json = json.dumps(new_cfg)
    record.atualizado_por = current_user.get("email", "admin")
    record.atualizado_em = datetime.now(timezone.utc)

    db.commit()
    db.refresh(record)
    return _serialize_meshcentral(record)


@router.post("/plugins/meshcentral/test", response_model=MeshCentralTestResponse, tags=["Admin - Plugins"])
def testar_plugin_meshcentral(
    req: MeshCentralTestRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Testa a conexão com o servidor MeshCentral usando os dados informados ou salvos (somente Administradores)."""
    require_admin(current_user)

    record = _get_or_default_meshcentral(db)
    saved_cfg = _parse_config_json(record.config_json if record else None)

    server_url = (req.server_url if req.server_url is not None else saved_cfg.get("server_url", "")).strip()
    domain = (req.domain if req.domain is not None else saved_cfg.get("domain", "")).strip()
    username = (req.username if req.username is not None else saved_cfg.get("username", "")).strip()
    password = req.password if (req.password is not None and req.password != "") else decrypt_secret(saved_cfg.get("password_enc", ""))
    login_token = req.login_token if (req.login_token is not None and req.login_token != "") else decrypt_secret(saved_cfg.get("login_token_enc", ""))
    verify_ssl = req.verify_ssl if req.verify_ssl is not None else bool(saved_cfg.get("verify_ssl", True))

    try:
        result = test_meshcentral_connection(
            server_url=server_url,
            username=username,
            password=password,
            domain=domain,
            login_token=login_token,
            verify_ssl=verify_ssl,
        )
    except MeshCentralConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if record is not None:
        record.ultimo_teste_status = "conectado" if result["connected"] else "erro"
        record.ultimo_teste_mensagem = result["message"][:500]
        record.ultimo_teste_em = datetime.now(timezone.utc)
        db.commit()

    return MeshCentralTestResponse(**result)
