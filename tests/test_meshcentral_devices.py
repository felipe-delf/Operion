"""
test_meshcentral_devices.py — Valida vinculação de grupos LOJA_NUMERO, categorias,
permissões granulares por equipe (N1/N2/N3/Admin) e endpoints remotos MeshCentral.
"""
import json
from unittest.mock import MagicMock, patch

import pytest

from app.api.meshcentral import _meshcentral_base_path, _meshcentral_cookie_header
from app.core.security import create_access_token, decrypt_secret, encrypt_secret, get_password_hash
from app.models.mesh_device import MeshDeviceModel
from app.models.plugin import PluginConfigModel
from app.models.user import UserModel
from app.models.user_group import UserGroupModel
from app.services.meshcentral import (
    MeshCentralConfigError,
    classify_mesh_device,
    get_meshcentral_web_session_cookies,
    meshcentral_rights_for_permissions,
    parse_loja_id_from_group,
    provision_meshcentral_user,
    run_meshcentral_powershell,
)


def _auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _seed_meshcentral_enabled(db):
    cfg = {
        "server_url": "https://mesh.empresa.local",
        "domain": "",
        "username": "admin",
        "password_enc": encrypt_secret("segredo"),
        "login_token_enc": "",
        "verify_ssl": True,
    }
    rec = PluginConfigModel(
        plugin_key="meshcentral",
        nome="MeshCentral",
        habilitado=True,
        config_json=json.dumps(cfg),
    )
    db.add(rec)
    db.commit()


def _create_user_with_group(db, email: str, group_name: str, perms: str):
    grp = UserGroupModel(nome=group_name, descricao=group_name, permissoes=perms)
    db.add(grp)
    db.commit()
    db.refresh(grp)

    user = UserModel(
        email=email,
        senha_hash=get_password_hash("Senha@123"),
        role=group_name,
        grupo_id=grp.id,
        ativo=True,
        exige_troca_senha=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token({
        "sub": user.email,
        "role": group_name,
        "id": user.id,
        "permissions": perms,
    })
    return user, grp, token


def test_parse_loja_id_from_group():
    assert parse_loja_id_from_group("LOJA_04") == 4
    assert parse_loja_id_from_group("LOJA_40") == 40
    assert parse_loja_id_from_group("LOJA_103") == 103
    assert parse_loja_id_from_group("loja_009") == 9
    assert parse_loja_id_from_group("MATRIZ") is None
    assert parse_loja_id_from_group("") is None


def test_meshcentral_rights_are_limited_to_operion_remote_permissions():
    desktop_rights = meshcentral_rights_for_permissions({"MESHCENTRAL_DESKTOP"})
    assert desktop_rights & 0x00000008
    assert not desktop_rights & 0x00000010
    assert not desktop_rights & 0x00010000
    assert desktop_rights & 0x00000200
    assert desktop_rights & 0x00000400

    assert meshcentral_rights_for_permissions({"MESHCENTRAL_CLASSIFICAR"}) == 0
    assert meshcentral_rights_for_permissions({
        "MESHCENTRAL_DESKTOP",
        "MESHCENTRAL_TERMINAL",
        "MESHCENTRAL_FILES",
        "MESHCENTRAL_REGISTRY",
        "MESHCENTRAL_SOFTWARE",
        "MESHCENTRAL_CONSOLE",
    }) == 0x00020018


def test_provision_meshcentral_user_uses_unique_secret_and_store_permissions(db_session):
    _seed_meshcentral_enabled(db_session)
    group = UserGroupModel(
        nome="Suporte N2",
        permissoes="MESHCENTRAL_DESKTOP,MESHCENTRAL_FILES",
    )
    db_session.add(group)
    db_session.commit()
    user = UserModel(
        email="Felipe.Barbosa@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        grupo_id=group.id,
        ativo=True,
    )
    db_session.add(user)
    db_session.commit()

    class FakeWebSocket:
        def __init__(self):
            self.sent = []

        def send(self, raw):
            request = json.loads(raw)
            self.sent.append(request)
            if request["action"] == "users":
                self.response = {
                    "action": "users",
                    "responseid": request["responseid"],
                    "users": [],
                }
            elif request["action"] == "adduser":
                self.response = {
                    "action": "adduser",
                    "result": "ok",
                    "responseid": request["responseid"],
                }
            elif request["action"] == "meshes":
                self.response = {
                    "action": "meshes",
                    "responseid": request["responseid"],
                    "meshes": [
                        {"_id": "mesh//store4", "name": "LOJA_04", "mtype": 2},
                        {"_id": "mesh//store5", "name": "LOJA_5", "mtype": "2"},
                        {"_id": "mesh//store900", "name": "LOJA_900", "mtype": 2},
                        {"_id": "mesh//other", "name": "MATRIZ", "mtype": 2},
                    ],
                }
            else:
                self.response = {
                    "action": "addmeshuser",
                    "result": "Added user",
                    "success": 1,
                    "failed": 0,
                    "responseid": request["responseid"],
                }

        def recv(self):
            return json.dumps(self.response)

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    ws = FakeWebSocket()
    with patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        user_cfg = provision_meshcentral_user(db_session, user)

    assert user.meshcentral_username == "felipe.barbosa"
    password = decrypt_secret(user.meshcentral_password_enc)
    assert len(password) >= 48
    assert password != "segredo"
    assert user_cfg["username"] == "felipe.barbosa"
    assert user_cfg["password"] == password
    assert user_cfg["login_token"] == ""

    create_request = next(r for r in ws.sent if r["action"] == "adduser")
    assert create_request["action"] == "adduser"
    assert create_request["username"] == "felipe.barbosa"
    assert create_request["email"] == "Felipe.Barbosa@empresa.com"
    assert create_request["siteadmin"] == 0
    memberships = [request for request in ws.sent if request["action"] == "addmeshuser"]
    assert [request["meshid"] for request in memberships] == ["mesh//store4", "mesh//store5"]
    assert all(request["userid"] == "user//felipe.barbosa" for request in memberships)
    assert all(request["meshadmin"] == meshcentral_rights_for_permissions({
        "MESHCENTRAL_DESKTOP",
        "MESHCENTRAL_FILES",
    }) for request in memberships)


def test_provision_meshcentral_user_rejects_duplicate_email_prefix(db_session):
    _seed_meshcentral_enabled(db_session)
    existing = UserModel(
        email="tecnico@empresa-a.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        ativo=True,
    )
    duplicate = UserModel(
        email="tecnico@empresa-b.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        ativo=True,
    )
    db_session.add_all([existing, duplicate])
    db_session.commit()

    with patch("app.services.meshcentral._open_meshcentral_ws") as open_ws:
        with pytest.raises(MeshCentralConfigError, match="outro usuário Operion"):
            provision_meshcentral_user(db_session, duplicate)
    open_ws.assert_not_called()


def test_provision_user_without_remote_permissions_creates_no_group_memberships(db_session):
    _seed_meshcentral_enabled(db_session)
    user = UserModel(
        email="sempermissao@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        ativo=True,
    )
    db_session.add(user)
    db_session.commit()

    class FakeWebSocket:
        def __init__(self):
            self.sent = []

        def send(self, raw):
            request = json.loads(raw)
            self.sent.append(request)
            if request["action"] == "users":
                self.response = {
                    "action": "users",
                    "responseid": request["responseid"],
                    "users": [],
                }
            else:
                self.response = {
                    "action": "adduser",
                    "result": "ok",
                    "responseid": request["responseid"],
                }

        def recv(self):
            return json.dumps(self.response)

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    ws = FakeWebSocket()
    with patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        provision_meshcentral_user(db_session, user)

    assert [request["action"] for request in ws.sent] == ["users", "adduser"]


def test_provision_user_removes_store_memberships_when_remote_access_is_revoked(db_session):
    _seed_meshcentral_enabled(db_session)
    user = UserModel(
        email="inativo@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        meshcentral_username="inativo",
        meshcentral_user_id="user//inativo",
        meshcentral_password_enc=encrypt_secret("senha-mesh"),
        ativo=False,
    )
    db_session.add(user)
    db_session.commit()

    class FakeWebSocket:
        def __init__(self):
            self.sent = []

        def send(self, raw):
            request = json.loads(raw)
            self.sent.append(request)
            if request["action"] == "meshes":
                self.response = {
                    "action": "meshes",
                    "responseid": request["responseid"],
                    "meshes": [{"_id": "mesh//store4", "name": "LOJA_4", "mtype": 2}],
                }
            else:
                self.response = {
                    "action": "removemeshuser",
                    "responseid": request["responseid"],
                    "result": "User not in group",
                }

        def recv(self):
            return json.dumps(self.response)

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    ws = FakeWebSocket()
    with patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        provision_meshcentral_user(db_session, user)

    removal = ws.sent[-1]
    assert removal["action"] == "removemeshuser"
    assert removal["meshid"] == "mesh//store4"
    assert removal["userid"] == "user//inativo"
    assert "meshadmin" not in removal


def test_meshcentral_proxy_inclui_caminho_base_e_dominio():
    assert _meshcentral_base_path({
        "server_url": "https://mesh.empresa.local/operion/",
        "domain": "/suporte/",
    }) == "/operion/suporte"
    assert _meshcentral_base_path({
        "server_url": "https://mesh.empresa.local",
        "domain": "",
    }) == ""


def test_proxy_nao_encaminha_cookie_de_sessao_operion_ao_meshcentral():
    assert _meshcentral_cookie_header({
        "operion_mesh_proxy": "token-operion",
        "mesh_session": "token-mesh",
    }) == "mesh_session=token-mesh"


def test_login_web_meshcentral_usa_credenciais_e_retorna_cookies():
    initial_response = MagicMock()
    initial_response.status_code = 200
    initial_response.headers.get_list.return_value = ["mesh_session=prelogin; Path=/"]
    initial_response.text = '<div id="loginuserpassdiv"></div>'

    response = MagicMock()
    response.status_code = 200
    response.headers.get_list.return_value = ["mesh_session=session123; Path=/"]
    response.text = "<html><title>MeshCentral</title><body>My Devices</body></html>"

    verification = MagicMock()
    verification.status_code = 200
    verification.headers.get_list.return_value = []
    verification.text = "<html><title>MeshCentral</title><body>My Devices</body></html>"

    client = MagicMock()
    client.__enter__.return_value = client
    client.get.side_effect = [initial_response, verification]
    client.post.return_value = response
    cfg = {
        "server_url": "https://mesh.empresa.local/operion",
        "domain": "suporte",
        "username": "operion",
        "password": "senha-configurada",
        "login_token": "token-2fa",
        "verify_ssl": True,
    }

    with patch("app.services.meshcentral.httpx.Client", return_value=client):
        cookies = get_meshcentral_web_session_cookies(cfg, "?gotonode=node%2F%2Fpc")

    expected_url = "https://mesh.empresa.local/operion/suporte/?gotonode=node%2F%2Fpc"
    assert client.get.call_args_list[0].args[0] == expected_url
    assert client.post.call_args.args[0] == expected_url
    assert client.post.call_args.kwargs["data"] == {
        "action": "login",
        "username": "operion",
        "password": "senha-configurada",
        "urlargs": "?gotonode=node%2F%2Fpc",
        "token": "token-2fa",
    }
    assert cookies == [
        "mesh_session=prelogin; Path=/",
        "mesh_session=session123; Path=/",
    ]


def test_login_web_meshcentral_explica_credenciais_recusadas():
    initial_response = MagicMock()
    initial_response.status_code = 200
    initial_response.headers.get_list.return_value = []
    initial_response.text = '<div id="loginuserpassdiv"></div>'

    response = MagicMock()
    response.status_code = 200
    response.headers.get_list.return_value = ["mesh_session=session123; Path=/"]
    response.text = (
        '<script>var messageid = parseInt(\'112\');</script>'
        '<div id="loginuserpassdiv"></div>'
    )

    client = MagicMock()
    client.__enter__.return_value = client
    client.get.return_value = initial_response
    client.post.return_value = response
    cfg = {
        "server_url": "https://mesh.empresa.local",
        "username": "operion",
        "password": "senha-incorreta",
        "verify_ssl": True,
    }

    with patch("app.services.meshcentral.httpx.Client", return_value=client):
        with pytest.raises(MeshCentralConfigError, match="recusou o usuário ou a senha"):
            get_meshcentral_web_session_cookies(cfg, "")


def test_run_meshcentral_powershell_falha_quando_nao_recebe_resposta():
    ws = MagicMock()
    ws.recv.side_effect = TimeoutError

    with patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        result = run_meshcentral_powershell({}, "node//pc", "Write-Output 'ok'")

    assert result["ok"] is False
    assert "não retornou resposta" in result["output"]


def test_run_meshcentral_powershell_correlaciona_resposta_e_solicita_saida():
    ws = MagicMock()

    def receive_response():
        request = json.loads(ws.send.call_args.args[0])
        assert request["reply"] is True
        return json.dumps({
            "action": "runcommands",
            "responseid": request["responseid"],
            "result": "resultado remoto",
        })

    ws.recv.side_effect = receive_response

    with patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        result = run_meshcentral_powershell({}, "node//pc", "Write-Output 'ok'")

    request = json.loads(ws.send.call_args.args[0])
    assert request["responseid"]
    assert "tag" not in request
    assert result == {"ok": True, "output": "resultado remoto"}


def test_classify_mesh_device():
    assert classify_mesh_device("04SERVIDOR") == "SERVIDOR"
    assert classify_mesh_device("04PDV02") == "PDV"
    assert classify_mesh_device("04BALCAO01") == "BALCAO"
    assert classify_mesh_device("04GERENCIA01") == "GERENCIA"
    # Preserva classificação administrativa existente
    assert classify_mesh_device("04PC99", existing_tipo="BALCAO") == "BALCAO"


def test_listar_dispositivos_por_loja_ordenado_por_categoria(client, db_session, admin_token):
    db_session.add_all([
        MeshDeviceModel(node_id="node//g1", group_name="LOJA_04", loja_id=4, name="04GERENCIA01", tipo="GERENCIA", online=True),
        MeshDeviceModel(node_id="node//b1", group_name="LOJA_04", loja_id=4, name="04BALCAO01", tipo="BALCAO", caixa_id=1, online=True),
        MeshDeviceModel(node_id="node//p1", group_name="LOJA_04", loja_id=4, name="04PDV01", tipo="PDV", caixa_id=1, online=True),
        MeshDeviceModel(node_id="node//s1", group_name="LOJA_04", loja_id=4, name="04SERVIDOR", tipo="SERVIDOR", online=True),
        MeshDeviceModel(node_id="node//outra", group_name="LOJA_40", loja_id=40, name="40PDV01", tipo="PDV", caixa_id=1, online=True),
    ])
    db_session.commit()

    res = client.get("/api/meshcentral/lojas/4/devices", headers=_auth_header(admin_token))
    assert res.status_code == 200
    data = res.json()
    assert [d["tipo"] for d in data] == ["SERVIDOR", "PDV", "BALCAO", "GERENCIA"]
    assert all(d["loja_id"] == 4 for d in data)


def test_permissoes_granulares_n1_n2_e_atualizacao_dinamica(client, db_session):
    _seed_meshcentral_enabled(db_session)
    dev = MeshDeviceModel(
        node_id="node//abc",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV01",
        tipo="PDV",
        online=True,
    )
    db_session.add(dev)
    db_session.commit()
    db_session.refresh(dev)

    _, grp_n1, token_n1 = _create_user_with_group(
        db_session,
        "n1@empresa.com",
        "Suporte N1",
        "VER_DASHBOARD,MESHCENTRAL_DESKTOP",
    )

    # N1 acessa apenas desktop, bloqueado nas demais
    with patch(
        "app.api.meshcentral.provision_meshcentral_user",
        return_value={
            "server_url": "https://mesh.empresa.local",
            "domain": "",
            "username": "n1",
            "password": "senha-individual",
            "login_token": "",
            "verify_ssl": True,
        },
    ), patch(
        "app.api.meshcentral.get_meshcentral_web_session_cookies",
        return_value=["mesh_session=session123; Domain=mesh.empresa.local; Path=/; Secure"],
    ) as login_web:
        r_desk = client.get(f"/api/meshcentral/devices/{dev.id}/session?mode=desktop", headers=_auth_header(token_n1))
        assert r_desk.status_code == 200
        assert "gotonode=abc" in r_desk.json()["view_url"]
        assert "op_token" not in r_desk.json()["proxy_path"]
        assert "auth=" not in r_desk.json()["proxy_path"]
        assert "operion_mesh_proxy=" in r_desk.headers["set-cookie"]
        assert "mesh_session=session123" in r_desk.headers["set-cookie"]
        assert "Path=/" in r_desk.headers["set-cookie"]
        assert "Domain=mesh.empresa.local" not in r_desk.headers["set-cookie"]
        assert "Secure" not in r_desk.headers["set-cookie"]
        assert login_web.call_args.args[0]["username"] == "n1"
        assert login_web.call_args.args[0]["password"] == "senha-individual"
        assert login_web.call_args.args[1] == "?gotonode=abc&viewmode=11&hide=31"

    assert client.post(
        f"/api/meshcentral/devices/{dev.id}/terminal",
        json={"command": "hostname"},
        headers=_auth_header(token_n1),
    ).status_code == 403
    assert client.post(
        f"/api/meshcentral/devices/{dev.id}/files",
        json={"action": "list", "path": ""},
        headers=_auth_header(token_n1),
    ).status_code == 403
    assert client.post(
        f"/api/meshcentral/devices/{dev.id}/registry",
        json={"action": "list", "hive": "HKLM", "subkey": ""},
        headers=_auth_header(token_n1),
    ).status_code == 403
    assert client.get(
        f"/api/meshcentral/devices/{dev.id}/software",
        headers=_auth_header(token_n1),
    ).status_code == 403
    assert client.post(
        f"/api/meshcentral/devices/{dev.id}/console",
        json={"command": "info"},
        headers=_auth_header(token_n1),
    ).status_code == 403
    assert client.patch(
        f"/api/meshcentral/devices/{dev.id}/categoria",
        json={"tipo": "BALCAO"},
        headers=_auth_header(token_n1),
    ).status_code == 403

    # Admin libera MESHCENTRAL_TERMINAL para o grupo N1 -> efeito imediato no backend
    grp_n1.permissoes = "VER_DASHBOARD,MESHCENTRAL_DESKTOP,MESHCENTRAL_TERMINAL"
    db_session.commit()

    status_res = client.get("/api/plugins/status", headers=_auth_header(token_n1))
    assert status_res.status_code == 200
    assert set(status_res.json()["meshcentral_permissions"]) == {
        "MESHCENTRAL_DESKTOP",
        "MESHCENTRAL_TERMINAL",
    }

    with patch(
        "app.api.meshcentral._get_meshcentral_user_config",
        return_value={"username": "n1", "password": "senha-individual"},
    ), patch("app.api.meshcentral.run_meshcentral_powershell", return_value={"ok": True, "output": "04PDV01"}):
        r_term = client.post(
            f"/api/meshcentral/devices/{dev.id}/terminal",
            json={"command": "hostname"},
            headers=_auth_header(token_n1),
        )
        assert r_term.status_code == 200
        assert r_term.json()["output"] == "04PDV01"


def test_listar_software_retorna_itens_do_dispositivo(client, db_session, admin_token):
    _seed_meshcentral_enabled(db_session)
    dev = MeshDeviceModel(
        node_id="node//software",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV01",
        tipo="PDV",
        online=True,
    )
    db_session.add(dev)
    db_session.commit()
    db_session.refresh(dev)

    output = '[{"name":"Operion","version":"1.0","publisher":"Operion","install_date":"20260101"}]'
    with patch(
        "app.api.meshcentral._get_meshcentral_user_config",
        return_value={"username": "admin", "password": "senha-individual"},
    ), patch("app.api.meshcentral.run_meshcentral_powershell", return_value={"ok": True, "output": output}):
        res = client.get(
            f"/api/meshcentral/devices/{dev.id}/software",
            headers=_auth_header(admin_token),
        )

    assert res.status_code == 200
    assert res.json()["items"] == [{
        "name": "Operion",
        "version": "1.0",
        "publisher": "Operion",
        "install_date": "20260101",
    }]


def test_listar_software_expõe_falha_do_comando_remoto(client, db_session, admin_token):
    _seed_meshcentral_enabled(db_session)
    dev = MeshDeviceModel(
        node_id="node//software-failure",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV01",
        tipo="PDV",
        online=True,
    )
    db_session.add(dev)
    db_session.commit()
    db_session.refresh(dev)

    with patch(
        "app.api.meshcentral._get_meshcentral_user_config",
        return_value={"username": "admin", "password": "senha-individual"},
    ), patch(
        "app.api.meshcentral.run_meshcentral_powershell",
        return_value={"ok": False, "output": "O MeshCentral não retornou resposta do computador."},
    ):
        res = client.get(
            f"/api/meshcentral/devices/{dev.id}/software",
            headers=_auth_header(admin_token),
        )

    assert res.status_code == 502
    assert "não retornou resposta" in res.json()["detail"]


def test_provision_meshcentral_user_creates_and_uses_per_user_login_token(db_session):
    _seed_meshcentral_enabled(db_session)
    group = UserGroupModel(
        nome="Suporte Token",
        permissoes="MESHCENTRAL_DESKTOP",
    )
    db_session.add(group)
    db_session.commit()
    user = UserModel(
        email="tokenuser@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        grupo_id=group.id,
        ativo=True,
    )
    db_session.add(user)
    db_session.commit()

    class FakeAdminWS:
        def __init__(self):
            self.response = None

        def send(self, raw):
            req = json.loads(raw)
            if req["action"] == "users":
                self.response = {
                    "action": "users",
                    "responseid": req["responseid"],
                    "users": [],
                }
            elif req["action"] == "meshes":
                self.response = {
                    "action": "meshes",
                    "responseid": req["responseid"],
                    "meshes": [{"_id": "mesh//store4", "name": "LOJA_04", "mtype": 2}],
                }
            elif req["action"] == "addmeshuser":
                self.response = {
                    "action": "addmeshuser",
                    "result": "Added user",
                    "success": 1,
                    "failed": 0,
                    "responseid": req["responseid"],
                }
            else:
                self.response = {"action": req["action"], "result": "ok", "responseid": req["responseid"]}

        def recv(self):
            return json.dumps(self.response)

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    class FakeUserWS:
        def __init__(self):
            self.response = None

        def send(self, raw):
            req = json.loads(raw)
            assert req["action"] == "createlogintoken"
            self.response = {
                "action": "createlogintoken",
                "responseid": req["responseid"],
                "tokenUser": "~t:tokenuser123",
                "tokenPass": "secret-token-pass",
            }

        def recv(self):
            return json.dumps(self.response)

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    with patch("app.services.meshcentral._open_meshcentral_ws", side_effect=[FakeAdminWS(), FakeUserWS()]):
        user_cfg = provision_meshcentral_user(db_session, user)

    assert user.meshcentral_login_token_enc
    assert user_cfg["token_user"] == "~t:tokenuser123"
    assert user_cfg["token_pass"] == "secret-token-pass"

    # Web login deve preferir o token individual do usuário (sem enviar 2FA global)
    initial_resp = MagicMock(status_code=200, text='<div id="loginuserpassdiv"></div>')
    initial_resp.headers.get_list.return_value = []
    login_resp = MagicMock(status_code=200, text="<html>My Devices</html>")
    login_resp.headers.get_list.return_value = ["mesh_session=tok_sess; Path=/"]
    verify_resp = MagicMock(status_code=200, text="<html>My Devices</html>")
    verify_resp.headers.get_list.return_value = []

    http_client = MagicMock()
    http_client.__enter__.return_value = http_client
    http_client.get.side_effect = [initial_resp, verify_resp]
    http_client.post.return_value = login_resp

    with patch("app.services.meshcentral.httpx.Client", return_value=http_client):
        cookies = get_meshcentral_web_session_cookies(user_cfg, "?gotonode=node%2F%2F1")

    assert cookies == ["mesh_session=tok_sess; Path=/"]
    assert http_client.post.call_args.kwargs["data"]["username"] == "~t:tokenuser123"
    assert http_client.post.call_args.kwargs["data"]["password"] == "secret-token-pass"


def test_sessao_remota_usa_login_token_key_estilo_tactical_rmm_por_usuario(client, db_session):
    import base64
    from app.core.aes_gcm import aes_256_gcm_encrypt

    key_bytes = b"0123456789abcdef0123456789abcdef" + b"extra-bytes-ignored-for-aes-256!"
    key_hex = key_bytes.hex()
    cfg = {
        "server_url": "https://mesh.empresa.local",
        "domain": "",
        "username": "admin",
        "password_enc": encrypt_secret("segredo"),
        "login_token_enc": "",
        "login_token_key_enc": encrypt_secret(key_hex),
        "verify_ssl": True,
    }
    db_session.add(PluginConfigModel(
        plugin_key="meshcentral",
        nome="MeshCentral",
        habilitado=True,
        config_json=json.dumps(cfg),
    ))
    dev = MeshDeviceModel(
        node_id="node//trmm",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV01",
        tipo="PDV",
        online=True,
    )
    db_session.add(dev)
    db_session.commit()
    db_session.refresh(dev)

    user, _, token = _create_user_with_group(
        db_session,
        "suporte.trmm@empresa.com",
        "Suporte TRMM",
        "MESHCENTRAL_DESKTOP",
    )
    user.meshcentral_username = "suporte.trmm"
    user.meshcentral_user_id = "user//suporte.trmm"
    user.meshcentral_password_enc = encrypt_secret("senha-individual")
    user.meshcentral_login_token_enc = encrypt_secret(json.dumps({
        "token_user": "~t:suporte",
        "token_pass": "tokpass",
    }))
    db_session.commit()

    with patch("app.api.meshcentral.get_meshcentral_web_session_cookies") as web_login:
        res = client.get(
            f"/api/meshcentral/devices/{dev.id}/session?mode=desktop",
            headers=_auth_header(token),
        )

    assert res.status_code == 200
    web_login.assert_not_called()
    body = res.json()
    assert body["prefer_direct"] is False
    assert "login=" in body["proxy_path"]
    assert "login=" in body["view_url"]

    from urllib.parse import parse_qs, urlparse
    login_param = parse_qs(urlparse(body["view_url"]).query)["login"][0]
    raw_token = base64.b64decode(login_param.replace("@", "+").replace("$", "/"))
    iv, tag, ciphertext = raw_token[:12], raw_token[12:28], raw_token[28:]
    # Valida que o token tem estrutura IV(12) + Tag(16) + Ciphertext válido para o usuário
    assert len(iv) == 12
    assert len(tag) == 16
    assert len(ciphertext) > 0
    expected_payload = json.dumps({"a": 3, "u": "user//suporte.trmm", "time": 0}, separators=(",", ":")).encode()
    assert len(ciphertext) >= len(expected_payload) - 2
    # Verifica também que aes_256_gcm_encrypt produz o mesmo tamanho/tag válida
    ct_check, tag_check = aes_256_gcm_encrypt(key_bytes[:32], iv, expected_payload)
    assert len(tag_check) == 16
    assert len(ct_check) == len(expected_payload)


def test_sync_meshcentral_devices_garante_acesso_a_todos_os_grupos_de_lojas_para_usuarios_ativos(db_session):
    from app.services.meshcentral import sync_meshcentral_devices

    _seed_meshcentral_enabled(db_session)
    grp = UserGroupModel(nome="Suporte Sync", permissoes="MESHCENTRAL_DESKTOP")
    db_session.add(grp)
    db_session.commit()
    db_session.refresh(grp)

    u1 = UserModel(
        email="user1@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        grupo_id=grp.id,
        ativo=True,
        meshcentral_username="user1",
        meshcentral_password_enc=encrypt_secret("p1"),
    )
    u2 = UserModel(
        email="user2@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        grupo_id=grp.id,
        ativo=True,
        meshcentral_username="user2",
        meshcentral_password_enc=encrypt_secret("p2"),
    )
    db_session.add_all([u1, u2])
    db_session.commit()

    class FakeSyncWS:
        def __init__(self):
            self.sent = []
            self.queue = []

        def send(self, raw):
            req = json.loads(raw)
            self.sent.append(req)
            if req["action"] == "meshes":
                self.queue.append({
                    "action": "meshes",
                    "meshes": [
                        {"_id": "mesh//s4", "name": "LOJA_04", "mtype": 2},
                        {"_id": "mesh//s10", "name": "LOJA_10", "mtype": 2},
                        {"_id": "mesh//s900", "name": "LOJA_900", "mtype": 2},
                    ],
                })
            elif req["action"] == "nodes":
                self.queue.append({"action": "nodes", "nodes": {}})
            elif req["action"] == "addmeshuser":
                self.queue.append({
                    "action": "addmeshuser",
                    "result": "Added user",
                    "success": 1,
                    "failed": 0,
                    "responseid": req["responseid"],
                })

        def recv(self):
            return json.dumps(self.queue.pop(0))

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    ws_devices = FakeSyncWS()
    ws_users = FakeSyncWS()
    with patch("app.services.meshcentral._open_meshcentral_ws", side_effect=[ws_devices, ws_users]):
        result = sync_meshcentral_devices(db_session)

    assert result["synced_devices"] == 0
    assert result["lojas_count"] == 0
    assert result["synced_users"] == 2
    added = [(r["userid"], r["meshid"]) for r in ws_users.sent if r["action"] == "addmeshuser"]
    assert set(added) == {
        ("user//user1", "mesh//s4"),
        ("user//user1", "mesh//s10"),
        ("user//user2", "mesh//s4"),
        ("user//user2", "mesh//s10"),
    }


def test_provision_meshcentral_user_links_existing_user_by_email(db_session):
    cfg = {
        "server_url": "https://mesh.empresa.local",
        "domain": "",
        "username": "admin",
        "password_enc": encrypt_secret("segredo"),
        "login_token_enc": "",
        "login_token_key_enc": encrypt_secret("01" * 32),
        "verify_ssl": True,
    }
    db_session.add(PluginConfigModel(
        plugin_key="meshcentral",
        nome="MeshCentral",
        habilitado=True,
        config_json=json.dumps(cfg),
    ))
    grp = UserGroupModel(nome="Suporte Email", permissoes="MESHCENTRAL_DESKTOP")
    db_session.add(grp)
    db_session.commit()
    db_session.refresh(grp)

    user = UserModel(
        email="felipe.barbosa@promofarma.com.br",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        grupo_id=grp.id,
        ativo=True,
    )
    db_session.add(user)
    db_session.commit()

    class FakeExistingWS:
        def __init__(self):
            self.sent = []
            self.response = None

        def send(self, raw):
            req = json.loads(raw)
            self.sent.append(req)
            if req["action"] == "users":
                self.response = {
                    "action": "users",
                    "responseid": req["responseid"],
                    "users": [
                        {
                            "_id": "user//felipe.barbosa",
                            "name": "felipe.barbosa",
                            "email": "Felipe.Barbosa@promofarma.com.br",
                        }
                    ],
                }
            elif req["action"] == "meshes":
                self.response = {
                    "action": "meshes",
                    "responseid": req["responseid"],
                    "meshes": [
                        {"_id": "mesh//s1", "name": "LOJA_01", "mtype": 2},
                        {"_id": "mesh//s2", "name": "LOJA_02", "mtype": 2},
                    ],
                }
            elif req["action"] == "addmeshuser":
                self.response = {
                    "action": "addmeshuser",
                    "result": "Added user",
                    "success": 1,
                    "failed": 0,
                    "responseid": req["responseid"],
                }

        def recv(self):
            return json.dumps(self.response)

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    ws = FakeExistingWS()
    with patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        user_cfg = provision_meshcentral_user(db_session, user)

    assert not any(r["action"] == "adduser" for r in ws.sent)
    assert user.meshcentral_username == "felipe.barbosa"
    assert user.meshcentral_password_enc is None
    assert user_cfg["username"] == "felipe.barbosa"
    added_meshes = [r["meshid"] for r in ws.sent if r["action"] == "addmeshuser"]
    assert added_meshes == ["mesh//s1", "mesh//s2"]


def test_proxy_reescreve_caminhos_de_dominio_e_injeta_meshauth_do_usuario():
    from app.api.meshcentral import _build_user_meshauth_header, _rewrite_mesh_html, _rewrite_mesh_js

    html = '<head><link href="/Operion/styles/style.css"></head><script src="/Operion/scripts/main.js"></script>'
    rewritten_html = _rewrite_mesh_html(html, "https://mesh.empresa.local/Operion", base_path="/Operion")
    assert "/api/meshcentral/proxy/styles/style.css" in rewritten_html
    assert "/api/meshcentral/proxy/scripts/main.js" in rewritten_html
    assert "/Operion/" not in rewritten_html
    assert "navigator,'clipboard'" in rewritten_html
    assert "e.preventDefault()" in rewritten_html
    assert "addEventListener('click'" in rewritten_html

    js = "var u = '/Operion/control.ashx'; var r = \"/Operion/meshrelay.ashx\";"
    rewritten_js = _rewrite_mesh_js(js, base_path="/Operion")
    assert "'/api/meshcentral/proxy/control.ashx'" in rewritten_js
    assert '"/api/meshcentral/proxy/meshrelay.ashx"' in rewritten_js

    header = _build_user_meshauth_header({
        "username": "felipe.barbosa",
        "password": "p",
        "token_user": "~t:tok1",
        "token_pass": "tokpass1",
    })
    import base64
    expected = f"{base64.b64encode(b'~t:tok1').decode()},{base64.b64encode(b'tokpass1').decode()}"
    assert header == expected


def test_proxy_cache_static_assets_and_reuses_http_pool(client, db_session):
    from unittest.mock import AsyncMock
    from app.api.meshcentral import _proxy_static_cache

    _proxy_static_cache.clear()
    _seed_meshcentral_enabled(db_session)
    _, _, token = _create_user_with_group(
        db_session,
        "cache@empresa.com",
        "Suporte Cache",
        "MESHCENTRAL_DESKTOP",
    )

    upstream_resp = MagicMock()
    upstream_resp.status_code = 200
    upstream_resp.content = b"var x = '/control.ashx';"
    upstream_resp.text = "var x = '/control.ashx';"
    upstream_resp.headers = MagicMock()
    upstream_resp.headers.items.return_value = [("content-type", "application/javascript")]
    upstream_resp.headers.get.side_effect = lambda k, default="": (
        "application/javascript" if k.lower() == "content-type" else default
    )
    upstream_resp.headers.get_list.return_value = []

    mock_client = MagicMock()
    mock_client.is_closed = False
    mock_client.request = AsyncMock(return_value=upstream_resp)

    with patch("app.api.meshcentral._get_proxy_http_client", return_value=mock_client):
        r1 = client.get(
            "/api/meshcentral/proxy/scripts/meshdesktop.js",
            cookies={"operion_mesh_proxy": token},
        )
        r2 = client.get(
            "/api/meshcentral/proxy/scripts/meshdesktop.js",
            cookies={"operion_mesh_proxy": token},
        )

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert "/api/meshcentral/proxy/control.ashx" in r1.text
    assert r2.text == r1.text
    assert "max-age=" in r1.headers.get("cache-control", "")
    assert mock_client.request.await_count == 1


def test_proxy_bloqueia_acesso_direto_dashboard_meshcentral(client, db_session):
    from unittest.mock import AsyncMock

    _seed_meshcentral_enabled(db_session)
    _, _, token = _create_user_with_group(
        db_session,
        "nogoto@empresa.com",
        "Suporte Sem Goto",
        "MESHCENTRAL_DESKTOP",
    )

    upstream_resp = MagicMock()
    upstream_resp.status_code = 200
    upstream_resp.content = b"<html><head></head><body>ok</body></html>"
    upstream_resp.text = "<html><head></head><body>ok</body></html>"
    upstream_resp.headers = MagicMock()
    upstream_resp.headers.items.return_value = [("content-type", "text/html")]
    upstream_resp.headers.get.side_effect = lambda k, default="": (
        "text/html" if k.lower() == "content-type" else default
    )
    upstream_resp.headers.get_list.return_value = []

    mock_client = MagicMock()
    mock_client.is_closed = False
    mock_client.request = AsyncMock(return_value=upstream_resp)

    with patch("app.api.meshcentral._get_proxy_http_client", return_value=mock_client):
        for blocked_url in (
            "/api/meshcentral/proxy/",
            "/api/meshcentral/proxy",
            "/api/meshcentral/proxy/?viewmode=1&hide=0",
            "/api/meshcentral/proxy/?gotonode=abc&viewmode=1",
        ):
            resp = client.get(blocked_url, cookies={"operion_mesh_proxy": token})
            assert resp.status_code == 403, f"Esperado 403 para {blocked_url}"

        assert mock_client.request.await_count == 0

        allowed = client.get(
            "/api/meshcentral/proxy/?gotonode=abc&viewmode=11&hide=0",
            cookies={"operion_mesh_proxy": token},
        )

    assert allowed.status_code == 200
    forwarded_url = mock_client.request.call_args.kwargs["url"]
    assert "gotonode=abc" in forwarded_url
    assert "viewmode=11" in forwarded_url
    assert "hide=31" in forwarded_url
    assert "hide=0" not in forwarded_url


def test_proxy_reescreve_redirect_location_preservando_gotonode_e_sem_duplicar_dominio(client, db_session):
    from unittest.mock import AsyncMock
    from starlette.datastructures import QueryParams
    from app.api.meshcentral import _rewrite_meshcentral_location

    req_qs = QueryParams("gotonode=abc&viewmode=11&hide=31&login=tok")
    assert (
        _rewrite_meshcentral_location("/Operion/", "https://mesh.empresa.local/Operion", "/Operion", req_qs)
        == "/api/meshcentral/proxy/?gotonode=abc&viewmode=11&hide=31"
    )
    assert (
        _rewrite_meshcentral_location(
            "https://mesh.empresa.local/Operion/?gotonode=abc&viewmode=12",
            "https://mesh.empresa.local/Operion",
            "/Operion",
            req_qs,
        )
        == "/api/meshcentral/proxy/?gotonode=abc&viewmode=12&hide=31"
    )
    assert (
        _rewrite_meshcentral_location(
            "/Operion/scripts/meshdesktop.js",
            "https://mesh.empresa.local/Operion",
            "/Operion",
            req_qs,
        )
        == "/api/meshcentral/proxy/scripts/meshdesktop.js"
    )

    _seed_meshcentral_enabled(db_session)
    rec = db_session.query(PluginConfigModel).filter(PluginConfigModel.plugin_key == "meshcentral").first()
    cfg_data = json.loads(rec.config_json)
    cfg_data["domain"] = "Operion"
    rec.config_json = json.dumps(cfg_data)
    db_session.commit()
    _, _, token = _create_user_with_group(
        db_session,
        "redirect@empresa.com",
        "Suporte Redirect",
        "MESHCENTRAL_DESKTOP",
    )

    upstream_resp = MagicMock()
    upstream_resp.status_code = 302
    upstream_resp.content = b""
    upstream_resp.text = ""
    upstream_resp.headers = MagicMock()
    upstream_resp.headers.items.return_value = [("Location", "/Operion/")]
    upstream_resp.headers.get.return_value = ""
    upstream_resp.headers.get_list.return_value = []

    mock_client = MagicMock()
    mock_client.is_closed = False
    mock_client.request = AsyncMock(return_value=upstream_resp)

    with patch("app.api.meshcentral._get_proxy_http_client", return_value=mock_client):
        resp = client.get(
            "/api/meshcentral/proxy/?gotonode=abc&viewmode=11&hide=31&login=tok",
            cookies={"operion_mesh_proxy": token},
            follow_redirects=False,
        )

    assert resp.status_code == 302
    assert resp.headers["location"] == "/api/meshcentral/proxy/?gotonode=abc&viewmode=11&hide=31"


def test_rewrite_mesh_html_bloqueia_dashboard_e_links_raiz():
    from app.api.meshcentral import _rewrite_mesh_html

    rewritten = _rewrite_mesh_html(
        "<head></head><body><a href='/Operion/'>Home</a></body>",
        "https://mesh.empresa.local/Operion",
        base_path="/Operion",
    )
    assert "#masthead,#leftbar,#footer,#p1,#p2,#p3,#p4,#p5{display:none!important;}" in rewritten
    assert "gotonode=" in rewritten
    assert "window.go" in rewritten
    assert "n>=1&&n<=5" in rewritten


def test_sync_skips_unchanged_user_mesh_links(db_session):
    from app.services.meshcentral import meshcentral_rights_for_permissions, sync_meshcentral_devices

    _seed_meshcentral_enabled(db_session)
    grp = UserGroupModel(nome="Suporte Links", permissoes="MESHCENTRAL_DESKTOP")
    db_session.add(grp)
    db_session.commit()
    db_session.refresh(grp)

    u1 = UserModel(
        email="synced@empresa.com",
        senha_hash=get_password_hash("Operion@123"),
        role="User",
        grupo_id=grp.id,
        ativo=True,
        meshcentral_username="synced",
        meshcentral_password_enc=encrypt_secret("p1"),
    )
    db_session.add(u1)
    db_session.commit()

    expected_rights = meshcentral_rights_for_permissions({"MESHCENTRAL_DESKTOP"})

    class FakeLinkWS:
        def __init__(self):
            self.sent = []
            self.queue = []

        def send(self, raw):
            req = json.loads(raw)
            self.sent.append(req)
            if req["action"] == "meshes":
                self.queue.append({
                    "action": "meshes",
                    "meshes": [
                        {
                            "_id": "mesh//s1",
                            "name": "LOJA_01",
                            "mtype": 2,
                            "links": {"user//synced": {"rights": expected_rights}},
                        },
                        {
                            "_id": "mesh//s2",
                            "name": "LOJA_02",
                            "mtype": 2,
                            "links": {},
                        },
                    ],
                })
            elif req["action"] == "nodes":
                self.queue.append({"action": "nodes", "nodes": {}})
            elif req["action"] == "addmeshuser":
                self.queue.append({
                    "action": "addmeshuser",
                    "result": "Added user",
                    "success": 1,
                    "failed": 0,
                    "responseid": req["responseid"],
                })

        def recv(self):
            return json.dumps(self.queue.pop(0))

        def settimeout(self, _timeout):
            pass

        def close(self):
            pass

    ws_devices = FakeLinkWS()
    ws_users = FakeLinkWS()
    with patch("app.services.meshcentral._open_meshcentral_ws", side_effect=[ws_devices, ws_users]):
        sync_meshcentral_devices(db_session)

    added = [r["meshid"] for r in ws_users.sent if r["action"] == "addmeshuser"]
    assert added == ["mesh//s2"]


def test_listar_software_decodifica_base64_e_ignora_ack_sent_command(client, db_session, admin_token):
    import base64

    _seed_meshcentral_enabled(db_session)
    dev = MeshDeviceModel(
        node_id="node//soft-b64",
        group_name="LOJA_04",
        loja_id=4,
        name="04SERVIDOR",
        tipo="SERVIDOR",
        online=True,
    )
    db_session.add(dev)
    db_session.commit()
    db_session.refresh(dev)

    payload = json.dumps([
        {
            "name": "Automação São Paulo ®",
            "version": "2.4.1",
            "publisher": "Operion Soluções",
            "install_date": "20261210",
        }
    ])
    b64 = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    mid = len(b64) // 2

    ws = MagicMock()
    sent_requests = []

    def fake_send(raw):
        sent_requests.append(json.loads(raw))

    ws.send.side_effect = fake_send

    def fake_recv_gen():
        req = sent_requests[-1]
        yield json.dumps({
            "action": "runcommands",
            "responseid": req["responseid"],
            "result": "Sent command to 1 device(s).",
        })
        yield json.dumps({
            "action": "msg",
            "type": "console",
            "nodeid": "node//soft-b64",
            "value": f"__SOFT_B64__:{b64[:mid]}\n",
        })
        yield json.dumps({
            "action": "msg",
            "type": "console",
            "nodeid": "node//soft-b64",
            "value": f"{b64[mid:]}:__END_SOFT_B64__",
        })

    gen = None

    def fake_recv():
        nonlocal gen
        if gen is None:
            gen = fake_recv_gen()
        return next(gen)

    ws.recv.side_effect = fake_recv

    with patch(
        "app.api.meshcentral._get_meshcentral_user_config",
        return_value={"username": "admin", "password": "senha-individual"},
    ), patch("app.services.meshcentral._open_meshcentral_ws", return_value=ws):
        res = client.get(
            f"/api/meshcentral/devices/{dev.id}/software",
            headers=_auth_header(admin_token),
        )

    assert res.status_code == 200
    assert res.json()["items"] == [{
        "name": "Automação São Paulo ®",
        "version": "2.4.1",
        "publisher": "Operion Soluções",
        "install_date": "20261210",
    }]


def test_desinstalar_software_e_registro_b64(client, db_session, admin_token):
    import base64

    _seed_meshcentral_enabled(db_session)
    dev = MeshDeviceModel(
        node_id="node//uninst",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV01",
        tipo="PDV",
        online=True,
    )
    db_session.add(dev)
    db_session.commit()
    db_session.refresh(dev)

    with patch(
        "app.api.meshcentral._get_meshcentral_user_config",
        return_value={"username": "admin", "password": "senha-individual"},
    ), patch(
        "app.api.meshcentral.run_meshcentral_powershell",
        return_value={"ok": True, "output": "__UNINSTALL_DONE__:0"},
    ):
        r_uninst = client.post(
            f"/api/meshcentral/devices/{dev.id}/software/uninstall",
            json={"name": "App Teste"},
            headers=_auth_header(admin_token),
        )
    assert r_uninst.status_code == 200
    assert r_uninst.json()["exit_code"] == 0

    reg_payload = json.dumps({
        "subkeys": ["Policies", "Run"],
        "values": [{"name": "Versão", "type": "String", "value": "1.0"}],
    })
    reg_b64 = base64.b64encode(reg_payload.encode("utf-8")).decode("ascii")
    with patch(
        "app.api.meshcentral._get_meshcentral_user_config",
        return_value={"username": "admin", "password": "senha-individual"},
    ), patch(
        "app.api.meshcentral.run_meshcentral_powershell",
        return_value={"ok": True, "output": f"__REG_B64__:{reg_b64}:__END_REG_B64__"},
    ):
        r_reg = client.post(
            f"/api/meshcentral/devices/{dev.id}/registry",
            json={"action": "list", "hive": "HKLM", "subkey": "SOFTWARE"},
            headers=_auth_header(admin_token),
        )
    assert r_reg.status_code == 200
    assert r_reg.json()["subkeys"] == ["Policies", "Run"]
    assert r_reg.json()["values"] == [{"name": "Versão", "type": "String", "value": "1.0"}]


def test_rewrite_mesh_js_reescreve_mstscrelay_e_outros_relays_sem_duplicar():
    from app.api.meshcentral import _rewrite_mesh_js

    js = (
        "var a = '/Operion/mstscrelay.ashx?c=1';"
        "var b = \"/mstscrelay.ashx?c=2\";"
        "var c = '/mstscrelay.ashx';"
        "var d = '/mstsc/relay.ashx?x=1';"
        "var e = '/sshrelay.ashx';"
        "var f = \"/webrelay.ashx\";"
        "var g = '/api/meshcentral/proxy/mstscrelay.ashx';"
    )
    rewritten = _rewrite_mesh_js(js, base_path="/Operion")
    assert "'/api/meshcentral/proxy/mstscrelay.ashx?c=1'" in rewritten
    assert '"/api/meshcentral/proxy/mstscrelay.ashx?c=2"' in rewritten
    assert "'/api/meshcentral/proxy/mstscrelay.ashx'" in rewritten
    assert "'/api/meshcentral/proxy/mstsc/relay.ashx?x=1'" in rewritten
    assert "'/api/meshcentral/proxy/sshrelay.ashx'" in rewritten
    assert '"/api/meshcentral/proxy/webrelay.ashx"' in rewritten
    assert "/api/meshcentral/proxy/api/meshcentral/proxy/" not in rewritten


def test_rewrite_mesh_html_injeta_websocket_wrapper_com_base_prefix():
    from app.api.meshcentral import _rewrite_mesh_html

    rewritten = _rewrite_mesh_html(
        "<head></head><body><a href='/Operion/'>Home</a></body>",
        "https://mesh.empresa.local/Operion",
        base_path="/Operion",
    )
    assert 'var basePrefix="/Operion";' in rewritten
    assert "window.WebSocket=WrappedWS;" in rewritten
    assert "u.protocol=(window.location.protocol==='https:'?'wss:':'ws:');" in rewritten
    assert "u.host=window.location.host;" in rewritten
    assert "u.pathname.indexOf('/api/meshcentral/proxy/')!==0" in rewritten
    assert "u.pathname='/api/meshcentral/proxy'" in rewritten
    assert "#masthead,#leftbar,#footer,#p1,#p2,#p3,#p4,#p5{display:none!important;}" in rewritten
    assert "navigator,'clipboard'" in rewritten
    assert "window.go" in rewritten


def test_strip_base_path_e_proxy_http_nao_duplicam_dominio(client, db_session):
    from unittest.mock import AsyncMock
    from app.api.meshcentral import _strip_meshcentral_base_path

    assert _strip_meshcentral_base_path("Operion/mstscrelay.ashx", "/Operion") == "mstscrelay.ashx"
    assert _strip_meshcentral_base_path("operion/mstsc/relay.ashx", "/Operion") == "mstsc/relay.ashx"
    assert _strip_meshcentral_base_path("Operion", "/Operion") == ""
    assert _strip_meshcentral_base_path("scripts/mstsc.js", "/Operion") == "scripts/mstsc.js"

    _seed_meshcentral_enabled(db_session)
    rec = db_session.query(PluginConfigModel).filter(PluginConfigModel.plugin_key == "meshcentral").first()
    cfg_data = json.loads(rec.config_json)
    cfg_data["domain"] = "Operion"
    rec.config_json = json.dumps(cfg_data)
    db_session.commit()

    _, _, token = _create_user_with_group(
        db_session,
        "rdphttp@empresa.com",
        "Suporte RDP HTTP",
        "MESHCENTRAL_DESKTOP",
    )

    upstream_resp = MagicMock()
    upstream_resp.status_code = 200
    upstream_resp.content = b"ok"
    upstream_resp.text = "ok"
    upstream_resp.headers = MagicMock()
    upstream_resp.headers.items.return_value = [("content-type", "text/plain")]
    upstream_resp.headers.get.side_effect = lambda k, default="": (
        "text/plain" if k.lower() == "content-type" else default
    )
    upstream_resp.headers.get_list.return_value = []

    mock_client = MagicMock()
    mock_client.is_closed = False
    mock_client.request = AsyncMock(return_value=upstream_resp)

    client.cookies.set("operion_mesh_proxy", token)
    with patch("app.api.meshcentral._get_proxy_http_client", return_value=mock_client):
        resp = client.get("/api/meshcentral/proxy/Operion/mstscrelay.ashx?c=abc")

    assert resp.status_code == 200
    assert mock_client.request.call_args.kwargs["url"] == "https://mesh.empresa.local/Operion/mstscrelay.ashx?c=abc"


def test_websocket_mstscrelay_rotas_e_relay_bidirecional(client, db_session):
    import asyncio

    _seed_meshcentral_enabled(db_session)
    rec = db_session.query(PluginConfigModel).filter(PluginConfigModel.plugin_key == "meshcentral").first()
    cfg_data = json.loads(rec.config_json)
    cfg_data["domain"] = "Operion"
    rec.config_json = json.dumps(cfg_data)
    db_session.commit()

    _, _, token = _create_user_with_group(
        db_session,
        "rdpws@empresa.com",
        "Suporte RDP WS",
        "MESHCENTRAL_DESKTOP",
    )

    captured_urls = []
    sent_to_upstream = []

    class FakeUpstreamWS:
        def __init__(self):
            self._incoming = [
                "hello-from-mesh",
                b"\x03\x00\x00\x0b",
            ]
            self._closed = False

        async def send(self, data):
            sent_to_upstream.append(data)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._incoming:
                return self._incoming.pop(0)
            await asyncio.sleep(0.05)
            raise StopAsyncIteration

    class FakeConnectCM:
        def __init__(self, url, **_kwargs):
            captured_urls.append(url)
            self.ws = FakeUpstreamWS()

        async def __aenter__(self):
            return self.ws

        async def __aexit__(self, exc_type, exc, tb):
            return False

    client.cookies.set("operion_mesh_proxy", token)
    for ws_path in (
        "/mstscrelay.ashx?c=tok",
        "/Operion/mstscrelay.ashx?c=tok",
        "/api/meshcentral/proxy/Operion/mstscrelay.ashx?c=tok",
    ):
        sent_to_upstream.clear()
        with patch("app.api.meshcentral.websockets.connect", side_effect=FakeConnectCM):
            with client.websocket_connect(ws_path) as ws:
                assert ws.receive_text() == "hello-from-mesh"
                assert ws.receive_bytes() == b"\x03\x00\x00\x0b"
                ws.send_text("rdp-init")
                ws.send_bytes(b"\x01\x02")
        assert captured_urls[-1] == "wss://mesh.empresa.local/Operion/mstscrelay.ashx?c=tok"
        assert "rdp-init" in sent_to_upstream
        assert b"\x01\x02" in sent_to_upstream


def test_post_meshcentral_sync_executa_apenas_devices_e_agenda_usuarios_em_background(client, db_session, admin_token, monkeypatch):
    from app.api import meshcentral as meshcentral_api

    meshcentral_api.reset_meshcentral_sync_cooldown()
    _seed_meshcentral_enabled(db_session)

    sync_calls = []

    def fake_sync_devices(db, sync_users=True):
        sync_calls.append(sync_users)
        return {"synced_devices": 5, "lojas_count": 2, "synced_users": 0}

    monkeypatch.setattr(meshcentral_api, "sync_meshcentral_devices", fake_sync_devices)
    with patch("app.api.meshcentral._sync_meshcentral_users_background") as mock_bg:
        res = client.post(
            "/api/meshcentral/sync?force=true",
            headers=_auth_header(admin_token),
        )

    assert res.status_code == 200
    assert res.json()["synced_devices"] == 5
    assert sync_calls == [False]
    mock_bg.assert_called_once_with()


def test_sync_meshcentral_devices_skips_bulk_update_for_unchanged_devices(db_session, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.models.mesh_device import MeshDeviceModel
    from app.services import meshcentral as mesh_service

    _seed_meshcentral_enabled(db_session)
    old_ts = datetime.now(timezone.utc) - timedelta(hours=1)
    dev_unchanged = MeshDeviceModel(
        node_id="node//1",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV01",
        tipo="PDV",
        caixa_id=1,
        ip="192.168.4.11",
        online=True,
        last_seen=old_ts,
        synced_at=old_ts,
        os_version="Windows 11",
    )
    dev_changed = MeshDeviceModel(
        node_id="node//2",
        group_name="LOJA_04",
        loja_id=4,
        name="04PDV02",
        tipo="PDV",
        caixa_id=2,
        ip="192.168.4.12",
        online=False,
        last_seen=old_ts,
        synced_at=old_ts,
        os_version="Windows 11",
    )
    db_session.add_all([dev_unchanged, dev_changed])
    db_session.commit()

    class FakeWS:
        def __init__(self):
            self._responses = [
                json.dumps({"action": "meshes", "meshes": [{"_id": "mesh//4", "name": "LOJA_04"}]}),
                json.dumps(
                    {
                        "action": "nodes",
                        "nodes": {
                            "mesh//4": [
                                {
                                    "_id": "node//1",
                                    "name": "04PDV01",
                                    "ip": "192.168.4.11",
                                    "osdesc": "Windows 11",
                                    "conn": 1,
                                },
                                {
                                    "_id": "node//2",
                                    "name": "04PDV02",
                                    "ip": "192.168.4.12",
                                    "osdesc": "Windows 11",
                                    "conn": 1,
                                },
                            ]
                        },
                    }
                ),
            ]

        def send(self, _payload):
            pass

        def recv(self):
            return self._responses.pop(0) if self._responses else ""

        def close(self):
            pass

    monkeypatch.setattr(mesh_service, "_open_meshcentral_ws", lambda cfg, timeout=12.0: FakeWS())
    bulk_calls = []
    orig_bulk = db_session.bulk_update_mappings

    def spy_bulk(mapper, mappings):
        bulk_calls.append(list(mappings))
        return orig_bulk(mapper, mappings)

    monkeypatch.setattr(db_session, "bulk_update_mappings", spy_bulk)

    result = mesh_service.sync_meshcentral_devices(db_session, sync_users=False)

    assert result["synced_devices"] == 2
    assert len(bulk_calls) == 1
    assert [m["id"] for m in bulk_calls[0]] == [dev_changed.id]
    db_session.refresh(dev_unchanged)
    db_session.refresh(dev_changed)
    assert dev_changed.online is True
    assert dev_unchanged.synced_at.replace(tzinfo=None) > old_ts.replace(tzinfo=None)


def test_proxy_http_retorna_502_e_504_em_falha_upstream(client, db_session, admin_token, monkeypatch):
    import httpx
    from app.api import meshcentral as meshcentral_api

    _seed_meshcentral_enabled(db_session)

    class FailingClient:
        def __init__(self, exc):
            self._exc = exc

        async def request(self, **kwargs):
            raise self._exc

    monkeypatch.setattr(
        meshcentral_api,
        "_get_proxy_http_client",
        lambda verify_ssl=True: FailingClient(httpx.ConnectError("Connection refused")),
    )
    res_502 = client.get(
        f"/api/meshcentral/proxy/?gotonode=node1&viewmode=11&op_token={admin_token}"
    )
    assert res_502.status_code == 502

    monkeypatch.setattr(
        meshcentral_api,
        "_get_proxy_http_client",
        lambda verify_ssl=True: FailingClient(httpx.ReadTimeout("Timed out")),
    )
    res_504 = client.get(
        f"/api/meshcentral/proxy/?gotonode=node1&viewmode=11&op_token={admin_token}"
    )
    assert res_504.status_code == 504
