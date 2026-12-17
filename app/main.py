import os
from dotenv import load_dotenv

# Carrega as variáveis de ambiente antes de tudo
load_dotenv()

from fastapi import Depends, FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware

from app.core.database import create_tables, engine, get_db, SessionLocal
from app.core.security import get_password_hash, verify_password
from app.core.telemetry import setup_telemetry

from app.models.user import UserModel
from app.models.user_group import UserGroupModel # Garante criação da tabela de grupos
from app.models.script import ScriptModel # Garante criação da tabela de scripts
from app.models.audit import AuditRuleModel, AuditGroupModel  # Garante criação das tabelas audit_rules e audit_groups
from app.models.agent import PcStatusSnapshot  # Garante que a tabela seja criada
from app.models.execution_log import ExecutionLogModel  # Garante criação da tabela de logs de execução
from app.models.plugin import PluginConfigModel  # Garante criação da tabela de configuração de plugins
from app.models.mesh_device import MeshDeviceModel  # Garante criação da tabela de dispositivos MeshCentral

from app.api.auth import router as auth_router
from app.api.users import router as users_router
from app.api.audit import router as audit_router
from app.api.agent import router as agent_router
from app.api.routes import router as scripts_router
from app.api.plugins import router as plugins_router
from app.api.meshcentral import relay_meshcentral_websocket, router as meshcentral_router

# Cria todas as tabelas no banco de dados ao iniciar
create_tables()

# Popula banco e garante pelo menos um administrador ativo (Failsafe Auto-Recovery)
db = SessionLocal()
try:
    # ── 1. Seed de Grupos (só cria se ainda não existir) ────────────────────────
    # Grupos são criados apenas na primeira vez. Depois disso, o administrador
    # pode editar permissões livremente pelo frontend sem que o servidor sobrescreva.
    # EXCEÇÃO: Administradores sempre tem suas permissões garantidas como failsafe de segurança.

    def seed_grupo(nome, descricao, permissoes, parent_id=None):
        """Cria o grupo APENAS se não existir. Nunca sobrescreve grupos existentes."""
        grupo = db.query(UserGroupModel).filter(UserGroupModel.nome == nome).first()
        if not grupo:
            print(f"[SEED] Criando grupo inicial: {nome}...")
            grupo = UserGroupModel(
                nome=nome,
                descricao=descricao,
                permissoes=permissoes,
                parent_id=parent_id
            )
            db.add(grupo)
            db.commit()
            db.refresh(grupo)
        return grupo

    # Administradores: único grupo cujas permissões são SEMPRE garantidas pelo sistema
    # (failsafe de segurança — não pode ficar sem acesso total)
    administradores = db.query(UserGroupModel).filter(UserGroupModel.nome == "Administradores").first()
    if not administradores:
        print("[SEED] Criando grupo: Administradores...")
        administradores = UserGroupModel(
            nome="Administradores",
            descricao="Administração total da TI, infraestrutura, acessos e execução de scripts",
            permissoes=(
                "VER_DASHBOARD,EXECUTAR_SCRIPT,GERENCIAR_COFRE,GERENCIAR_AUDITORIA,"
                "VER_LOGS,EXECUTAR_BROADCAST,GERENCIAR_EQUIPE,"
                "MESHCENTRAL_DESKTOP,MESHCENTRAL_TERMINAL,MESHCENTRAL_FILES,"
                "MESHCENTRAL_REGISTRY,MESHCENTRAL_SOFTWARE,MESHCENTRAL_CONSOLE,MESHCENTRAL_CLASSIFICAR"
            ),
            parent_id=None
        )
        db.add(administradores)
        db.commit()
        db.refresh(administradores)
    else:
        # Só garante que Administradores nunca perde GERENCIAR_EQUIPE e permissões essenciais
        permissoes_admin = set(administradores.permissoes.split(","))
        permissoes_obrigatorias = {
            "VER_DASHBOARD", "EXECUTAR_SCRIPT", "GERENCIAR_COFRE",
            "GERENCIAR_AUDITORIA", "VER_LOGS", "EXECUTAR_BROADCAST", "GERENCIAR_EQUIPE",
            "MESHCENTRAL_DESKTOP", "MESHCENTRAL_TERMINAL", "MESHCENTRAL_FILES",
            "MESHCENTRAL_REGISTRY", "MESHCENTRAL_SOFTWARE", "MESHCENTRAL_CONSOLE", "MESHCENTRAL_CLASSIFICAR",
        }
        if not permissoes_obrigatorias.issubset(permissoes_admin):
            administradores.permissoes = ",".join(sorted(permissoes_admin | permissoes_obrigatorias))
            db.commit()
            db.refresh(administradores)

    # Grupos abaixo: criados apenas 1 vez. Edição posterior é livre pelo frontend.
    ti = seed_grupo(
        nome="TI",
        descricao="Tecnologia, sistemas e segurança",
        permissoes="VER_DASHBOARD,EXECUTAR_SCRIPT",
        parent_id=None
    )

    desenvolvimento = seed_grupo(
        nome="Desenvolvimento",
        descricao="Engenharia de Software e homologação de scripts SQL",
        permissoes="VER_DASHBOARD,GERENCIAR_COFRE,VER_LOGS,EXECUTAR_SCRIPT",
        parent_id=ti.id
    )

    infra = seed_grupo(
        nome="Infraestrutura",
        descricao="Gestão de servidores, bancos de dados e conectividade",
        permissoes="VER_DASHBOARD,EXECUTAR_BROADCAST,VER_LOGS",
        parent_id=ti.id
    )

    suporte = seed_grupo(
        nome="Suporte",
        descricao="Central de Serviços e atendimento a lojas",
        permissoes="VER_DASHBOARD,EXECUTAR_SCRIPT,VER_LOGS",
        parent_id=ti.id
    )

    suporte_n2 = seed_grupo(
        nome="Suporte N2",
        descricao="Suporte avançado e gestão de auditoria de lojas",
        permissoes="VER_DASHBOARD,EXECUTAR_SCRIPT,VER_LOGS,GERENCIAR_AUDITORIA",
        parent_id=suporte.id
    )

    suporte_n1 = seed_grupo(
        nome="Suporte N1",
        descricao="Monitoramento básico e suporte operacional de lojas",
        permissoes="VER_DASHBOARD",
        parent_id=suporte.id
    )

    # Busca o grupo de TI para usar no failsafe
    grupo_ti = db.query(UserGroupModel).filter(UserGroupModel.nome == "Administradores").first()
    grupo_ti_id = grupo_ti.id if grupo_ti else None

    grupo_n2 = db.query(UserGroupModel).filter(UserGroupModel.nome == "Suporte N2").first()
    grupo_n2_id = grupo_n2.id if grupo_n2 else None

    # Migração automática de legado: Vincula todos os usuários antigos sem grupo_id aos novos grupos
    usuarios_sem_grupo = db.query(UserModel).filter(UserModel.grupo_id == None).all()
    if usuarios_sem_grupo:
        print(f"[SEED] [MIGRAÇÃO] Vinculando {len(usuarios_sem_grupo)} usuários sem grupo aos grupos dinâmicos...")
        for u in usuarios_sem_grupo:
            if u.role == "Admin":
                u.grupo_id = grupo_ti_id
            else:
                u.grupo_id = grupo_n2_id
        db.commit()

    # Verificação de segurança: há algum administrador ativo no sistema?
    admin_ativo = db.query(UserModel).filter(
        UserModel.role == "Admin",
        UserModel.ativo == True
    ).first()


    admin_padrao = db.query(UserModel).filter(UserModel.email == "admin@empresa.com").first()

    # O administrador padrão deve trocar a senha inicial antes do primeiro acesso.
    # Essa verificação ocorre mesmo quando já existe outro administrador ativo,
    # pois o banco pode ter sido criado por uma versão anterior do sistema.
    if admin_padrao and not admin_padrao.exige_troca_senha and verify_password("Admin@123", admin_padrao.senha_hash):
        admin_padrao.exige_troca_senha = True
        db.commit()

    if not admin_ativo:
        print("[AVISO] [ADMIN FAILSAFE] Nenhum administrador ativo encontrado no banco! Criando/Reativando o super admin padrão...")
        if admin_padrao:
            # Reativa e reseta as credenciais do admin padrão
            admin_padrao.role = "Admin"
            admin_padrao.grupo_id = grupo_ti_id
            admin_padrao.ativo = True
            # Se o usuário ainda utiliza a senha inicial, obriga a troca no próximo login.
            if verify_password("Admin@123", admin_padrao.senha_hash):
                admin_padrao.exige_troca_senha = True
            print("[AVISO] [ADMIN FAILSAFE] Administrador padrão 'admin@empresa.com' reativado. A senha inicial deverá ser alterada no primeiro acesso.")
        else:
            # Cria o admin padrão do zero
            admin_padrao = UserModel(
                email="admin@empresa.com",
                senha_hash=get_password_hash("Admin@123"),
                role="Admin",
                grupo_id=grupo_ti_id,
                ativo=True,
                exige_troca_senha=True
            )
            db.add(admin_padrao)
            print("[AVISO] [ADMIN FAILSAFE] Administrador padrão 'admin@empresa.com' criado. A senha inicial deverá ser alterada no primeiro acesso.")
        db.commit()

except Exception as e:
    print(f"[ERRO] [ADMIN FAILSAFE] Falha ao executar o failsafe de administrador: {e}")
    db.rollback()
finally:
    db.close()

app = FastAPI(
    title="Operion API",
    description="API para o Gerenciador de Automações, Parametrizações e Monitor de Lojas",
    version="2.0.0"
)

_cors_origins_env = os.getenv("CORS_ORIGINS", "").strip()
_cors_origins = (
    [o.strip() for o in _cors_origins_env.split(",") if o.strip()]
    if _cors_origins_env
    else [
        "http://localhost",
        "http://localhost:80",
        "http://localhost:5173",
        "http://127.0.0.1",
        "http://127.0.0.1:5173",
    ]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=os.getenv("CORS_ORIGIN_REGEX") or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router,    prefix="/api/auth")
app.include_router(users_router,   prefix="/api/usuarios")
app.include_router(audit_router,   prefix="/api")
app.include_router(agent_router,   prefix="/api")
app.include_router(scripts_router, prefix="/api")
app.include_router(plugins_router, prefix="/api")
app.include_router(meshcentral_router, prefix="/api")

setup_telemetry(app, engine=engine)


@app.get("/")
def root():
    return {"message": "API Operion v2.0 Online. Acesse /docs para a documentação interativa."}


@app.websocket("/control.ashx")
async def meshcentral_root_control_ws(ws_client: WebSocket, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "control.ashx", db)


@app.websocket("/meshrelay.ashx")
async def meshcentral_root_relay_ws(ws_client: WebSocket, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "meshrelay.ashx", db)


@app.websocket("/mstscrelay.ashx")
async def meshcentral_root_mstscrelay_ws(ws_client: WebSocket, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "mstscrelay.ashx", db)


@app.websocket("/mstsc/relay.ashx")
async def meshcentral_root_mstsc_relay_ws(ws_client: WebSocket, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "mstsc/relay.ashx", db)


@app.websocket("/sshrelay.ashx")
async def meshcentral_root_sshrelay_ws(ws_client: WebSocket, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "sshrelay.ashx", db)


@app.websocket("/webrelay.ashx")
async def meshcentral_root_webrelay_ws(ws_client: WebSocket, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "webrelay.ashx", db)


@app.websocket("/{mesh_domain}/control.ashx")
async def meshcentral_domain_control_ws(ws_client: WebSocket, mesh_domain: str, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "control.ashx", db)


@app.websocket("/{mesh_domain}/meshrelay.ashx")
async def meshcentral_domain_relay_ws(ws_client: WebSocket, mesh_domain: str, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "meshrelay.ashx", db)


@app.websocket("/{mesh_domain}/mstscrelay.ashx")
async def meshcentral_domain_mstscrelay_ws(ws_client: WebSocket, mesh_domain: str, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "mstscrelay.ashx", db)


@app.websocket("/{mesh_domain}/mstsc/relay.ashx")
async def meshcentral_domain_mstsc_relay_ws(ws_client: WebSocket, mesh_domain: str, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "mstsc/relay.ashx", db)


@app.websocket("/{mesh_domain}/sshrelay.ashx")
async def meshcentral_domain_sshrelay_ws(ws_client: WebSocket, mesh_domain: str, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "sshrelay.ashx", db)


@app.websocket("/{mesh_domain}/webrelay.ashx")
async def meshcentral_domain_webrelay_ws(ws_client: WebSocket, mesh_domain: str, db=Depends(get_db)):
    await relay_meshcentral_websocket(ws_client, "webrelay.ashx", db)
