# Operion

[![CI — Testes Automatizados](https://github.com/felipe-delf/Operion/actions/workflows/ci.yml/badge.svg)](https://github.com/felipe-delf/Operion/actions/workflows/ci.yml)

**Operion** é uma plataforma open-source de parametrização, auditoria e monitoramento para redes de varejo. Permite executar scripts SQL remotos em Servidores e PDVs das lojas, com controle granular de acesso (RBAC), dashboard em tempo real e auditoria de execuções.

## ✨ Funcionalidades

- 🔒 **Autenticação JWT** com controle de acesso por grupos (RBAC dinâmico)
- 🗃️ **Cofre SQL** — crie, versione e publique scripts para as lojas
- 🖥️ **Monitor de Lojas** — veja CPU, RAM, Disco e versão SQL em tempo real via ODBC
- 📋 **Auditoria** — defina regras SQL para validar a saúde dos PDVs
- 📡 **Broadcast** — dispare scripts em múltiplas lojas simultaneamente
- 👥 **Gerenciamento de Equipe** — grupos com permissões customizadas (N1, N2, Desenvolvimento, etc.)
- 📊 **Logs de Execução** — histórico completo de todos os disparos
- 🔌 **Plugin MeshCentral** — Área de Trabalho remota, Terminal, Arquivos, Registro do Windows, Softwares instalados (com desinstalação) e Console do agente diretamente pelo Operion, com RBAC granular por equipe

## 🛠️ Tecnologias

| Camada | Stack |
|---|---|
| Backend | FastAPI, SQLAlchemy, PyMySQL (MariaDB), PyODBC (SQL Server), PyJWT |
| Frontend | React 19, Vite, React Router |
| Banco do Sistema | MariaDB (usuários, grupos, regras, scripts, logs) |
| Infra | Docker, Docker Compose, GitHub Actions (CI) |
| Testes | Pytest, TestClient (FastAPI) |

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

Edite o `.env`:

```env
# JWT & Segurança
SECRET_KEY=sua_secret_key_aleatoria_aqui
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=600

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

# Lojas (PDVs e Servidores)
LOJAS_UID=SA
LOJAS_PWD=sua_senha_lojas
```

### 2. Rodar com Docker (Recomendado para Produção)

Os dados de usuários, scripts, auditoria e logs são persistidos no MariaDB configurado no `.env`.

Atualize o código e recrie o container:

```bash
git pull
docker compose up -d --build
```

A inicialização cria apenas tabelas/colunas ausentes e aplica migrações aditivas. Ela não apaga usuários, scripts, grupos, auditoria ou logs.

```bash
docker-compose up -d --build
```

| Serviço | URL |
|---|---|
| Frontend | http://localhost:80 |
| Backend API | http://localhost:8080/docs |

### 3. Rodar Localmente (Desenvolvimento)

**Backend:**
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8080
```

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

O Operion integra-se ao servidor **MeshCentral** via WebSocket (`/control.ashx`) e proxy reverso HTTP/WS (`/api/meshcentral/proxy/`), permitindo acesso remoto integrado aos computadores das lojas sem expor credenciais administrativas aos técnicos.

### 1. Organização esperada no MeshCentral

- **Grupos de dispositivos**: crie os grupos das lojas no padrão `LOJA_NUMERO` (ex.: `LOJA_04`, `LOJA_06`, `LOJA_103`). Os grupos `LOJA_900` e `LOJA_990` são ignorados por restrição de acesso.
- **Classificação automática por nome**:
  - `SERVIDOR` / `SRV` → **Servidor**
  - `PDV` / `CAIXA` / `CX` (ex.: `04PDV01`) → **Caixas (PDVs)** (associado automaticamente ao respectivo PDV pelo número)
  - `BALCAO` / `BLC` → **Balcões**
  - Demais ou `GERENCIA` / `ADM` / `FIN` → **Gerência**
- **(Opcional — recomendado) `loginTokenKey` para SSO instantâneo**: no servidor MeshCentral, gere uma chave com `node meshcentral --logintokenkey` e adicione-a no `config.json` do MeshCentral. Com ela configurada no Operion, a abertura de sessões remotas gera tokens efêmeros `?login=` localmente em milissegundos (estilo Tactical RMM).

### 2. Como configurar no Operion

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

### 3. Permissões RBAC do MeshCentral

Na aba **Equipe**, atribua apenas as funcionalidades desejadas para cada grupo (ex.: N1, N2, Admin):

| Permissão | Funcionalidade liberada |
|---|---|
| `MESHCENTRAL_DESKTOP` | Área de Trabalho remota (via proxy MeshCentral) |
| `MESHCENTRAL_TERMINAL` | Terminal remoto |
| `MESHCENTRAL_FILES` | Gerenciador de Arquivos remoto |
| `MESHCENTRAL_REGISTRY` | Editor de Registro do Windows (consultar, adicionar, editar e excluir) |
| `MESHCENTRAL_SOFTWARE` | Listagem e desinstalação de aplicativos instalados |
| `MESHCENTRAL_CONSOLE` | Console direto do agente MeshCentral |
| `MESHCENTRAL_CLASSIFICAR` | Sincronização de dispositivos e alteração de categoria |

## 🧪 Testes Automatizados

```bash
pip install -r requirements.txt
python -m pytest tests/ -v
```

O CI/CD via GitHub Actions executa os testes a cada `push` ou `pull_request` para as branches `main`, `master` ou `develop`.

## 📁 Estrutura do Projeto

```
├── app/
│   ├── api/          # Rotas FastAPI (auth, users, scripts, audit, agent, plugins, meshcentral)
│   ├── core/         # Segurança JWT, criptografia, banco de dados, configurações
│   ├── models/       # Models SQLAlchemy
│   ├── schemas/      # Schemas Pydantic V2
│   └── services/     # Workers ODBC, scan WMI e integração MeshCentral
├── frontend/
│   └── src/
│       └── components/  # Componentes React
├── tests/            # Suite de testes Pytest (47 testes)
├── .github/
│   └── workflows/    # Pipeline CI/CD GitHub Actions
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

## 📄 Licença

MIT License — veja [LICENSE](LICENSE) para detalhes.
