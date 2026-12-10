from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field


class MeshCentralConfigUpdate(BaseModel):
    """Payload para salvar credenciais e estado de ativação do plugin MeshCentral."""

    habilitado: bool = False
    server_url: str = Field(default="", max_length=300)
    domain: str = Field(default="", max_length=120)
    username: str = Field(default="", max_length=150)
    password: Optional[str] = Field(default=None, max_length=300)
    login_token: Optional[str] = Field(default=None, max_length=500)
    login_token_key: Optional[str] = Field(default=None, max_length=500)
    verify_ssl: bool = True
    clear_password: bool = False
    clear_login_token: bool = False
    clear_login_token_key: bool = False


class MeshCentralTestRequest(BaseModel):
    """Payload opcional para testar conexão MeshCentral (usa valores salvos se omitidos)."""

    server_url: Optional[str] = Field(default=None, max_length=300)
    domain: Optional[str] = Field(default=None, max_length=120)
    username: Optional[str] = Field(default=None, max_length=150)
    password: Optional[str] = Field(default=None, max_length=300)
    login_token: Optional[str] = Field(default=None, max_length=500)
    verify_ssl: Optional[bool] = None


class MeshCentralConfigResponse(BaseModel):
    """Resposta sanitizada do plugin MeshCentral (nunca expõe segredos)."""

    plugin_key: str
    nome: str
    habilitado: bool
    configured: bool
    server_url: str
    domain: str
    username: str
    has_password: bool
    has_login_token: bool
    has_login_token_key: bool = False
    verify_ssl: bool
    ultimo_teste_status: Optional[str] = None
    ultimo_teste_mensagem: Optional[str] = None
    ultimo_teste_em: Optional[datetime] = None
    atualizado_por: Optional[str] = None
    atualizado_em: Optional[datetime] = None


class MeshCentralTestResponse(BaseModel):
    connected: bool
    message: str
    server_info: Optional[dict] = None


class PluginPublicStatusItem(BaseModel):
    enabled: bool
    configured: bool
    ultimo_teste_status: Optional[str] = None


class PluginsStatusResponse(BaseModel):
    meshcentral: PluginPublicStatusItem
    meshcentral_permissions: list[str] = []
