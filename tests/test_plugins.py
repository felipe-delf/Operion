"""
test_plugins.py — Testes para o sistema de Plugins (MeshCentral) e restrição exclusiva a administradores.
"""
import json
import ssl
from unittest.mock import MagicMock, patch

import websocket

from app.core.security import decrypt_secret, get_password_hash
from app.models.plugin import PluginConfigModel
from app.models.user import UserModel
from app.models.user_group import UserGroupModel
from tests.conftest import auth_headers


class TestPluginsPermissoes:
    """Garante que a gestão de plugins é exclusiva de administradores."""

    def test_acesso_sem_token_retorna_401(self, client):
        for method, path in [
            ("GET", "/api/plugins/status"),
            ("GET", "/api/plugins/"),
            ("GET", "/api/plugins/meshcentral"),
        ]:
            res = client.request(method, path)
            assert res.status_code == 401

        res_put = client.put("/api/plugins/meshcentral", json={"habilitado": False})
        assert res_put.status_code == 401

    def test_suporte_nao_acessa_gerenciamento_plugins(self, client, suporte_token):
        assert client.get("/api/plugins/", headers=auth_headers(suporte_token)).status_code == 403
        assert client.get("/api/plugins/meshcentral", headers=auth_headers(suporte_token)).status_code == 403
        assert (
            client.put(
                "/api/plugins/meshcentral",
                headers=auth_headers(suporte_token),
                json={"habilitado": False, "server_url": "https://mesh.local"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/plugins/meshcentral/test",
                headers=auth_headers(suporte_token),
                json={"server_url": "https://mesh.local", "username": "u", "password": "p"},
            ).status_code
            == 403
        )

    def test_grupo_nao_admin_mesmo_com_gerenciar_equipe_nao_acessa_plugins(self, client, db_session):
        grupo_ti = UserGroupModel(
            nome="TI",
            descricao="Equipe técnica não-administradora",
            permissoes="VER_DASHBOARD,GERENCIAR_EQUIPE",
        )
        db_session.add(grupo_ti)
        db_session.commit()
        db_session.refresh(grupo_ti)

        user_ti = UserModel(
            email="ti@teste.com",
            senha_hash=get_password_hash("Ti@12345"),
            role="User",
            grupo_id=grupo_ti.id,
            ativo=True,
            exige_troca_senha=False,
        )
        db_session.add(user_ti)
        db_session.commit()

        login_res = client.post("/api/auth/login", json={"email": "ti@teste.com", "senha": "Ti@12345"})
        assert login_res.status_code == 200
        ti_token = login_res.json()["access_token"]

        assert client.get("/api/plugins/meshcentral", headers=auth_headers(ti_token)).status_code == 403

    def test_usuario_autenticado_consulta_status_publico_sem_credenciais(self, client, admin_token, suporte_token):
        save_res = client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": True,
                "server_url": "https://mesh.empresa.local",
                "username": "meshadmin",
                "password": "SuperSecretPassword",
                "login_token": "TokenSecreto123",
                "verify_ssl": False,
            },
        )
        assert save_res.status_code == 200

        status_res = client.get("/api/plugins/status", headers=auth_headers(suporte_token))
        assert status_res.status_code == 200
        payload = status_res.json()
        assert payload["meshcentral"]["enabled"] is True
        assert payload["meshcentral"]["configured"] is True

        raw_text = json.dumps(payload)
        assert "SuperSecretPassword" not in raw_text
        assert "TokenSecreto123" not in raw_text
        assert "meshadmin" not in raw_text
        assert "mesh.empresa.local" not in raw_text


class TestMeshCentralConfiguracao:
    """Valida persistência, criptografia em repouso e regras do plugin MeshCentral."""

    def test_estado_inicial_desabilitado(self, client, admin_token):
        res = client.get("/api/plugins/meshcentral", headers=auth_headers(admin_token))
        assert res.status_code == 200
        data = res.json()
        assert data["plugin_key"] == "meshcentral"
        assert data["habilitado"] is False
        assert data["configured"] is False
        assert data["has_password"] is False
        assert data["has_login_token"] is False

    def test_nao_permite_habilitar_sem_credenciais(self, client, admin_token):
        res = client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": True,
                "server_url": "https://mesh.empresa.local",
                "username": "",
                "password": "",
            },
        )
        assert res.status_code == 400

    def test_url_invalida_retorna_400(self, client, admin_token):
        res = client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": False,
                "server_url": "ftp://mesh.empresa.local",
            },
        )
        assert res.status_code == 400

    def test_salvar_criptografa_segredos_e_preserva_senha_quando_omitida(self, client, admin_token, db_session):
        res = client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": True,
                "server_url": "https://mesh.empresa.local:443/",
                "domain": "loja",
                "username": "meshadmin",
                "password": "MinhaSenhaForte!99",
                "login_token": "MeuToken2FA",
                "verify_ssl": False,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["habilitado"] is True
        assert body["configured"] is True
        assert body["server_url"] == "https://mesh.empresa.local:443"
        assert body["domain"] == "loja"
        assert body["username"] == "meshadmin"
        assert body["has_password"] is True
        assert body["has_login_token"] is True
        assert body["verify_ssl"] is False
        assert "password" not in body
        assert "login_token" not in body

        # Verifica criptografia em repouso no banco
        record = db_session.query(PluginConfigModel).filter_by(plugin_key="meshcentral").first()
        assert record is not None
        assert "MinhaSenhaForte!99" not in record.config_json
        assert "MeuToken2FA" not in record.config_json
        stored = json.loads(record.config_json)
        assert decrypt_secret(stored["password_enc"]) == "MinhaSenhaForte!99"
        assert decrypt_secret(stored["login_token_enc"]) == "MeuToken2FA"

        # Atualiza domínio sem reenviar senha -> senha deve permanecer salva
        res2 = client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": True,
                "server_url": "https://mesh.empresa.local:443",
                "domain": "matriz",
                "username": "meshadmin",
                "verify_ssl": True,
            },
        )
        assert res2.status_code == 200
        assert res2.json()["has_password"] is True
        assert res2.json()["domain"] == "matriz"

        # Limpa senha explícita -> deve desabilitar ou falhar se tentar manter habilitado sem token
        res3 = client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": False,
                "server_url": "https://mesh.empresa.local:443",
                "username": "meshadmin",
                "clear_password": True,
                "clear_login_token": True,
            },
        )
        assert res3.status_code == 200
        assert res3.json()["has_password"] is False
        assert res3.json()["has_login_token"] is False
        assert res3.json()["configured"] is False


class TestMeshCentralConexao:
    """Valida teste de conexão WebSocket com o servidor MeshCentral (mockado)."""

    def test_teste_conexao_sem_credenciais_retorna_400(self, client, admin_token):
        res = client.post(
            "/api/plugins/meshcentral/test",
            headers=auth_headers(admin_token),
            json={"server_url": "https://mesh.empresa.local"},
        )
        assert res.status_code == 400

    def test_teste_conexao_sucesso_usa_x_meshauth_e_atualiza_status(self, client, admin_token):
        client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": False,
                "server_url": "https://mesh.empresa.local",
                "domain": "suporte",
                "username": "operion",
                "password": "Secret123",
                "verify_ssl": False,
            },
        )

        mock_ws = MagicMock()
        mock_ws.recv.side_effect = [
            json.dumps({"action": "serverinfo", "serverinfo": {"ver": "1.1.30", "name": "MeshCentral-Prod"}}),
            json.dumps({"action": "userinfo", "userinfo": {"name": "operion"}}),
        ]

        with patch("app.services.meshcentral.websocket.create_connection", return_value=mock_ws) as mock_conn:
            # Testa sem enviar senha no payload para confirmar uso da senha salva cifrada
            res = client.post(
                "/api/plugins/meshcentral/test",
                headers=auth_headers(admin_token),
                json={},
            )

        assert res.status_code == 200
        data = res.json()
        assert data["connected"] is True
        assert data["server_info"]["server_version"] == "1.1.30"
        assert data["server_info"]["server_name"] == "MeshCentral-Prod"
        assert data["server_info"]["connected_user"] == "operion"

        called_url = mock_conn.call_args.args[0]
        called_kwargs = mock_conn.call_args.kwargs
        assert called_url == "wss://mesh.empresa.local/suporte/control.ashx"
        assert called_kwargs["sslopt"] == {"cert_reqs": ssl.CERT_NONE}
        assert any(h.startswith("x-meshauth: ") for h in called_kwargs["header"])
        mock_ws.close.assert_called_once()

        cfg = client.get("/api/plugins/meshcentral", headers=auth_headers(admin_token)).json()
        assert cfg["ultimo_teste_status"] == "conectado"

    def test_teste_conexao_credenciais_invalidas_retorna_erro_amigavel(self, client, admin_token):
        client.put(
            "/api/plugins/meshcentral",
            headers=auth_headers(admin_token),
            json={
                "habilitado": False,
                "server_url": "https://mesh.empresa.local",
                "username": "operion",
                "password": "WrongPassword",
                "verify_ssl": True,
            },
        )

        exc = websocket.WebSocketBadStatusException("Handshake status 401 Unauthorized", 401)
        with patch("app.services.meshcentral.websocket.create_connection", side_effect=exc):
            res = client.post(
                "/api/plugins/meshcentral/test",
                headers=auth_headers(admin_token),
                json={},
            )

        assert res.status_code == 200
        data = res.json()
        assert data["connected"] is False
        assert "401/403" in data["message"]

        cfg = client.get("/api/plugins/meshcentral", headers=auth_headers(admin_token)).json()
        assert cfg["ultimo_teste_status"] == "erro"
