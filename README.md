# Operion

[![CI — Testes Automatizados](https://github.com/felipe-delf/Operion/actions/workflows/ci.yml/badge.svg)](https://github.com/felipe-delf/Operion/actions/workflows/ci.yml)

**Operion** é uma plataforma open-source de parametrização, auditoria e monitoramento para redes de varejo. Permite executar scripts SQL remotos em Servidores e PDVs das lojas, com controle granular de acesso (RBAC), dashboard em tempo real e auditoria de execuções.

## ✨ Funcionalidades

- 🔒 **Autenticação JWT** com controle de acesso por grupos (RBAC dinâmico) e proteção de login contra força bruta (`rate limiting`)
- 🗃️ **Cofre SQL** — crie, versione e publique scripts para as lojas
- 🖥️ **Monitor de Lojas** — veja CPU, RAM, Disco e versão SQL em tempo real via ODBC e WMI (com cache/cooldown configurável)
- 📋 **Auditoria** — defina regras SQL para validar a saúde dos PDVs
- 📡 **Broadcast** — dispare scripts em múltiplas lojas simultaneamente
- 👥 **Gerenciamento de Equipe** — grupos com permissões customizadas (N1, N2, Desenvolvimento, etc.)
- 📊 **Logs de Execução** — histórico completo de todos os disparos
- 🔌 **Plugin MeshCentral** — Área de Trabalho remota, **Web-RDP no iframe** (tela cheia e área de transferência), Terminal, Arquivos, Registro do Windows, Softwares instalados (com desinstalação) e Console do agente diretamente pelo Operion, com RBAC granular por equipe
- 📈 **Observabilidade** — telemetria OpenTelemetry (traces, métricas e correlação de logs via OTLP/HTTP ou gRPC) com dashboard pronto para Grafana (`monitoring/grafana/operion-dashboard.json`)

## 🛠️ Tecnologias

| Camada | Stack |
|---|---|
| Backend | FastAPI, SQLAlchemy, PyMySQL (MariaDB), PyODBC (SQL Server), PyJWT, HTTPX, WebSockets, OpenTelemetry |
| Frontend | React 19, Vite, React Router |
| Banco do Sistema | MariaDB (usuários, grupos, regras, scripts, logs) |
| Observabilidade | OpenTelemetry (OTLP HTTP/gRPC), Grafana |
| Infra | Docker, Docker Compose, GitHub Actions (CI) |
| Testes | Pytest, TestClient (FastAPI), Vitest, Testing Library |

## 🚀 Como Rodar

### Pré-requisitos

- Docker e Docker Compose **ou** Python 3.11+ e Node.js 20+
- Acesso de rede à porta **1433** dos Servidores/PDVs das lojas (SQL Server)
- Microsoft ODBC Driver 18 for SQL Server (instalado automaticamente no Docker)

### 1. Configurar as variáveis de ambiente

Copie o arquivo de exemplo e edite com suas credenciais:

```bash
cp .env.example .env
```

Edite o `.env` (veja o modelo completo em [.env.example](.env.example)):

```env
# JWT & Segurança (não altere SECRET_KEY após salvar credenciais de plugins)
SECRET_KEY=sua_secret_key_aleatoria_aqui
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=20

# Rate limit de login
LOGIN_RATE_WINDOW_SECONDS=300
LOGIN_RATE_MAX_FAILURES=5
LOGIN_RATE_BLOCK_SECONDS=180

# Banco de Dados do Backend (MariaDB)
DB_HOST=SEU_SERVIDOR_MARIADB
DB_PORT=3306
DB_NAME=OPERION
DB_USER=seu_usuario_mariadb
DB_PASSWORD=sua_senha_mariadb

# Banco central da sua rede
RETAGUARDA_IP=IP_DO_SERVIDOR_CENTRAL
RETAGUARDA_DB=NOME_DO_BANCO_CENTRAL
RETAGUARDA_USER=usuario_sql
RETAGUARDA_PWD=senha_sql

# Lojas (PDVs e Servidores — ODBC e WMI remoto opcional)
LOJAS_UID=SA
LOJAS_PWD=sua_senha_lojas
LOJAS_WMI_USER=
LOJAS_WMI_PWD=

# Cache / Cooldown de desempenho (em segundos)
MESHCENTRAL_SYNC_COOLDOWN_SECONDS=120
STORE_INFO_CACHE_TTL_SECONDS=120
```

As variáveis `OTEL_*` para envio de traces e métricas ao Grafana/OTel Collector estão detalhadas na seção [Observabilidade (OpenTelemetry & Grafana)](#-observabilidade-opentelemetry--grafana).

### 2. Rodar com Docker (Recomendado para Produção)

Os dados de usuários, scripts, auditoria e logs são persistidos no MariaDB configurado no `.env`.

Atualize o código e recrie os containers:

```bash
git pull
docker compose up -d --build
```

A inicialização cria apenas tabelas/colunas ausentes e aplica migrações aditivas. Ela não apaga usuários, scripts, grupos, auditoria ou logs.

| Serviço | URL |
|---|---|
| Frontend | http://localhost:80 |
| Backend API | http://localhost:8080/docs |

### 3. Rodar Localmente (Desenvolvimento)

**Backend:**
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

> Caso prefira subir o backend na porta `8080`, defina `VITE_API_PROXY_TARGET=http://127.0.0.1:8080` antes de iniciar o Vite.

**Frontend** (em outro terminal):
```bash
cd frontend
npm install
npm run dev
# → http://localhost:5173
```

## 🔐 Primeiro Acesso

Ao iniciar pela primeira vez, o sistema cria automaticamente um usuário administrador padrão:

- **E-mail:** `admin@empresa.com`
- **Senha:** `Admin@123`

> ⚠️ **Troque imediatamente** a senha após o primeiro login!

## 🔌 Plugin MeshCentral (Gerenciamento Remoto)

O Operion integra-se ao servidor **MeshCentral** via WebSocket e proxy reverso HTTP/WS (`/api/meshcentral/proxy/`), com pool/cache de assets estáticos, reescrita automática de rotas e normalização de esquema WebSocket (`ws:` em HTTP e `wss:` em HTTPS) para os relays `control.ashx`, `meshrelay.ashx`, `mstscrelay.ashx` (`mstsc/relay.ashx`), `sshrelay.ashx` e `webrelay.ashx`. Isso permite acesso remoto integrado aos computadores das lojas sem expor credenciais administrativas aos técnicos.

### 1. Organização esperada no MeshCentral

- **Grupos de dispositivos**: crie os grupos das lojas no padrão `LOJA_NUMERO` (ex.: `LOJA_04`, `LOJA_06`, `LOJA_103`). Os grupos `LOJA_900` e `LOJA_990` são ignorados por restrição de acesso.
- **Classificação automática por nome**:
  - `SERVIDOR` / `SRV` → **Servidor**
  - `PDV` / `CAIXA` / `CX` (ex.: `04PDV01`) → **Caixas (PDVs)** (associado automaticamente ao respectivo PDV pelo número)
  - `BALCAO` / `BLC` → **Balcões**
  - Demais ou `GERENCIA` / `ADM` / `FIN` → **Gerência**
- **(Opcional — recomendado) `loginTokenKey` para SSO instantâneo**: no servidor MeshCentral, gere uma chave com `node meshcentral --logintokenkey` e adicione-a no `config.json` do MeshCentral. Com ela configurada no Operion, a abertura de sessões remotas gera tokens efêmeros `?login=` localmente em milissegundos (estilo Tactical RMM).

### 2. Conexão Web-RDP no iframe

Para utilizar a opção **Conexão RDP** diretamente na aba **Área de Trabalho** embutida no Operion:

- Ative a **Área de Trabalho Remota (RDP)** no Windows da máquina de destino (porta `3389` liberada localmente para o MeshAgent).
- Habilite `"mstsc": true` no bloco `"domains"` do `config.json` do servidor MeshCentral e reinicie o MeshCentral.
- O proxy do Operion realiza automaticamente o relay WebSocket de `mstscrelay.ashx` (e `mstsc/relay.ashx`) tanto na raiz quanto em domínios customizados.

### 3. Como configurar no Operion

1. Acesse o sistema com um usuário do grupo **Administradores** e abra a aba **Plugins → MeshCentral** (`/plugins`).
2. Preencha os campos:
   - **URL do Servidor MeshCentral**: endereço completo com `http://` ou `https://` (sem `/control.ashx` no final).
   - **Usuário** e **Senha**: conta administrativa do MeshCentral usada para sincronizar dispositivos e provisionar contas individuais por usuário.
   - **Domínio MeshCentral (opcional)**: preencha apenas se utilizar domínio customizado no `config.json` do MeshCentral.
   - **Token de Login / 2FA (opcional)** e **Chave `loginTokenKey` (opcional)**.
   - **Ignorar verificação de certificado SSL**: marque se o MeshCentral usar certificado autoassinado em rede interna.
3. Clique em **Testar Conexão** para validar a autenticação WebSocket.
4. Ative a opção **Habilitado** e clique em **Salvar Configurações**.
5. Clique em **Atualizar Computadores** (na própria aba Plugins) ou **Atualizar PCs** (dentro de uma loja) para importar os dispositivos e exibir o botão **Conexões remotas** nos cards.

> 💡 As credenciais do plugin são armazenadas criptografadas no banco de dados utilizando a `SECRET_KEY` do `.env`. Não altere a `SECRET_KEY` após salvar as configurações sem reconfigurar as senhas/chaves no plugin.

### 4. Permissões RBAC do MeshCentral

Na aba **Equipe**, atribua apenas as funcionalidades desejadas para cada grupo (ex.: N1, N2, Admin):

| Permissão | Funcionalidade liberada |
|---|---|
| `MESHCENTRAL_DESKTOP` | Área de Trabalho remota e Web-RDP (via proxy MeshCentral) |
| `MESHCENTRAL_TERMINAL` | Terminal remoto |
| `MESHCENTRAL_FILES` | Gerenciador de Arquivos remoto |
| `MESHCENTRAL_REGISTRY` | Editor de Registro do Windows (consultar, adicionar, editar e excluir) |
| `MESHCENTRAL_SOFTWARE` | Listagem e desinstalação de aplicativos instalados |
| `MESHCENTRAL_CONSOLE` | Console direto do agente MeshCentral |
| `MESHCENTRAL_CLASSIFICAR` | Sincronização de dispositivos e alteração de categoria |

## 📈 Observabilidade (OpenTelemetry & Grafana)

O backend possui instrumentação OpenTelemetry em [app/core/telemetry.py](app/core/telemetry.py) para exportar traces, métricas e correlação de logs compatível com Grafana Alloy, OpenTelemetry Collector ou Zabbix APM:

```env
OTEL_ENABLED=false
OTEL_SERVICE_NAME=operion-backend
OTEL_ENVIRONMENT=production
# Protocolo OTLP: http/protobuf (:4318) ou grpc (:4317)
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_EXPORTER_OTLP_ENDPOINT=http://SEU_SERVIDOR_GRAFANA:4318
# OTEL_EXPORTER_OTLP_INSECURE=true
OTEL_EXPORTER_OTLP_HEADERS=
OTEL_TRACES_SAMPLER_ARG=1.0
OTEL_METRICS_EXPORT_INTERVAL_MS=30000
OTEL_EXCLUDED_URLS=/api/execucoes/.*/status,/api/agentes/scan/.*/status
```

Um dashboard pronto para importação está disponível em [monitoring/grafana/operion-dashboard.json](monitoring/grafana/operion-dashboard.json).

## 🧪 Testes Automatizados

**Backend (Pytest):**
```bash
pip install -r requirements.txt
python -m pytest tests/ -v
```

**Frontend (Vitest, ESLint e Build):**
```bash
cd frontend
npm ci
npm run test
npm run lint
npm run build
```

O CI/CD via GitHub Actions (`.github/workflows/ci.yml`) executa dois jobs a cada `push` ou `pull_request` para as branches `main`, `master` ou `develop`:
- `backend-tests`: executa a suíte `pytest` em Python 3.11.
- `frontend-build`: executa `npm run lint`, `npm run test` (Vitest) e `npm run build` em Node.js 20.

## 📁 Estrutura do Projeto

```
├── app/
│   ├── api/             # Rotas FastAPI (auth, users, scripts, audit, agent, plugins, meshcentral)
│   ├── core/            # Segurança JWT, criptografia, rate_limit.py, telemetry.py, banco e config
│   ├── models/          # Models SQLAlchemy
│   ├── schemas/         # Schemas Pydantic V2
│   └── services/        # Workers ODBC, scan WMI e integração MeshCentral
├── frontend/
│   └── src/
│       ├── components/  # Componentes React
│       └── *.test.jsx   # Testes unitários Vitest
├── monitoring/
│   └── grafana/         # Dashboard Grafana (operion-dashboard.json)
├── tests/               # Suíte de testes Pytest (131 testes)
├── .github/
│   └── workflows/       # Pipeline CI/CD GitHub Actions
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

## 📄 Licença

MIT License — veja [LICENSE](LICENSE) para detalhes.
