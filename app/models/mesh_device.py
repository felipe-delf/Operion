from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, DateTime, Integer, String
from app.models.base import Base


class MeshDeviceModel(Base):
    """Dispositivos sincronizados do MeshCentral, vinculados a lojas via grupo LOJA_NUMERO."""

    __tablename__ = "mesh_devices"

    id = Column(Integer, primary_key=True, index=True)
    node_id = Column(String(255), unique=True, index=True, nullable=False)
    group_name = Column(String(100), index=True, nullable=True)
    loja_id = Column(Integer, index=True, nullable=True)
    name = Column(String(255), nullable=False)
    tipo = Column(String(20), index=True, nullable=True)  # SERVIDOR, PDV, BALCAO, GERENCIA
    caixa_id = Column(Integer, nullable=True)
    ip = Column(String(50), nullable=True)
    online = Column(Boolean, default=False, nullable=True)
    last_seen = Column(DateTime, nullable=True)
    synced_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    os_version = Column(String(255), nullable=True)
    architecture = Column(String(30), nullable=True)
    cpu_model = Column(String(255), nullable=True)
    cpu_nucleos = Column(Integer, nullable=True)
    ram_total_mb = Column(Integer, nullable=True)
    ram_livre_mb = Column(Integer, nullable=True)
    disco_json = Column(String(10000), nullable=True)
    uptime_segundos = Column(Integer, nullable=True)
    ultima_inicializacao = Column(DateTime, nullable=True)
    dados_coletados_em = Column(DateTime, nullable=True)
