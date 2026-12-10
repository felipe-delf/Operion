from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Boolean, Text, DateTime
from app.models.base import Base


class PluginConfigModel(Base):
    """Armazena estado e configurações (com credenciais criptografadas) dos plugins do Operion."""

    __tablename__ = "plugins_config"

    id = Column(Integer, primary_key=True, index=True)
    plugin_key = Column(String(64), unique=True, index=True, nullable=False)
    nome = Column(String(100), nullable=False)
    habilitado = Column(Boolean, default=False, nullable=False)
    config_json = Column(Text, default="{}", nullable=False)
    ultimo_teste_status = Column(String(30), nullable=True)
    ultimo_teste_mensagem = Column(String(500), nullable=True)
    ultimo_teste_em = Column(DateTime, nullable=True)
    atualizado_por = Column(String(100), nullable=True)
    atualizado_em = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
