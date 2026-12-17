from passlib.context import CryptContext
import base64
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
import jwt

from app.core.database import get_db

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - fallback when cryptography wheel is unavailable locally
    Fernet = None
    InvalidToken = Exception

_DEFAULT_DEV_SECRET_KEY = "94b7e8d6f5c3a1b2e9d8c7b6a5f4e3d2c1b0a9f8e7d6c5b4a3f2e1d0c9b8a7f6"
SECRET_KEY = os.getenv("SECRET_KEY", _DEFAULT_DEV_SECRET_KEY)
if SECRET_KEY == _DEFAULT_DEV_SECRET_KEY:
    logging.getLogger("operion.security").warning(
        "SECRET_KEY não definida no ambiente; utilizando chave padrão de desenvolvimento."
    )
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))  # 24 hours

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def _derive_keys() -> tuple[bytes, bytes]:
    enc_key = hashlib.sha256(f"enc:{SECRET_KEY}".encode("utf-8")).digest()
    mac_key = hashlib.sha256(f"mac:{SECRET_KEY}".encode("utf-8")).digest()
    return enc_key, mac_key


def _xor_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    stream = bytearray()
    counter = 0
    while len(stream) < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        stream.extend(block)
        counter += 1
    return bytes(stream[:length])


def _get_fernet():
    """Deriva chave Fernet determinística a partir do SECRET_KEY para cifrar segredos de plugins."""
    if Fernet is None:
        return None
    digest = hashlib.sha256(SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plain_text: str) -> str:
    """Criptografa uma credencial sensível para armazenamento em banco."""
    if not plain_text:
        return ""
    fernet = _get_fernet()
    if fernet is not None:
        return "fernet:" + fernet.encrypt(plain_text.encode("utf-8")).decode("utf-8")

    enc_key, mac_key = _derive_keys()
    nonce = secrets.token_bytes(16)
    plain_bytes = plain_text.encode("utf-8")
    keystream = _xor_keystream(enc_key, nonce, len(plain_bytes))
    cipher_bytes = bytes(a ^ b for a, b in zip(plain_bytes, keystream))
    mac = hmac.new(mac_key, nonce + cipher_bytes, hashlib.sha256).digest()
    blob = base64.urlsafe_b64encode(nonce + mac + cipher_bytes).decode("ascii")
    return f"enc1:{blob}"


def decrypt_secret(cipher_text: str) -> str:
    """Descriptografa uma credencial armazenada; retorna vazio se inválida."""
    if not cipher_text:
        return ""
    if cipher_text.startswith("fernet:"):
        fernet = _get_fernet()
        if fernet is None:
            return ""
        try:
            return fernet.decrypt(cipher_text.removeprefix("fernet:").encode("utf-8")).decode("utf-8")
        except (InvalidToken, ValueError, TypeError):
            return ""

    if cipher_text.startswith("enc1:"):
        try:
            raw = base64.urlsafe_b64decode(cipher_text.removeprefix("enc1:").encode("ascii"))
            if len(raw) < 48:
                return ""
            nonce, mac, cipher_bytes = raw[:16], raw[16:48], raw[48:]
            enc_key, mac_key = _derive_keys()
            expected_mac = hmac.new(mac_key, nonce + cipher_bytes, hashlib.sha256).digest()
            if not hmac.compare_digest(mac, expected_mac):
                return ""
            keystream = _xor_keystream(enc_key, nonce, len(cipher_bytes))
            plain_bytes = bytes(a ^ b for a, b in zip(cipher_bytes, keystream))
            return plain_bytes.decode("utf-8")
        except Exception:
            return ""

    fernet = _get_fernet()
    if fernet is not None:
        try:
            return fernet.decrypt(cipher_text.encode("utf-8")).decode("utf-8")
        except (InvalidToken, ValueError, TypeError):
            return ""
    return ""

def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def create_password_change_token(user_id: int, email: str) -> str:
    """Gera token temporário (10 min) exclusivo para troca de senha obrigatória."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=10)
    return jwt.encode(
        {"sub": email, "id": user_id, "purpose": "password_change", "exp": expire},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


def verify_password_change_token(token: str, expected_user_id: int) -> bool:
    """Valida token temporário de troca de senha para o usuário informado."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return (
            payload.get("purpose") == "password_change"
            and payload.get("id") == expected_user_id
        )
    except jwt.PyJWTError:
        return False

from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

def get_current_user(token: str = Depends(oauth2_scheme), db=Depends(get_db)):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("purpose") == "password_change":
            raise HTTPException(status_code=401, detail="Token inválido para acesso à API")
        user_id = payload.get("id")
        role    = payload.get("role")
        email   = payload.get("sub")  # "sub" guarda o e-mail no token
        permissions = payload.get("permissions", "")
        if user_id is None:
            raise HTTPException(status_code=401, detail="Token inválido")
        from app.models.user import UserModel

        user = db.query(UserModel).filter(UserModel.id == user_id).first()
        if not user or not user.ativo:
            raise HTTPException(status_code=401, detail="Usuário inativo ou inexistente")
        resolved_role = user.grupo.nome if user.grupo else (user.role or role)
        return {"id": user.id, "role": resolved_role, "email": user.email or email, "permissions": permissions}
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Token expirado ou inválido")


MESHCENTRAL_PERMISSION_KEYS = (
    "MESHCENTRAL_DESKTOP",
    "MESHCENTRAL_TERMINAL",
    "MESHCENTRAL_FILES",
    "MESHCENTRAL_REGISTRY",
    "MESHCENTRAL_SOFTWARE",
    "MESHCENTRAL_CONSOLE",
    "MESHCENTRAL_CLASSIFICAR",
)


def is_admin_user(current_user: dict) -> bool:
    return current_user.get("role") in ("Admin", "Administradores")


def get_user_effective_permissions(current_user: dict, db) -> set[str]:
    """Resolve permissões efetivas em tempo real a partir do grupo do usuário no banco (com fallback do token)."""
    if is_admin_user(current_user):
        return {
            "VER_DASHBOARD", "EXECUTAR_SCRIPT", "GERENCIAR_COFRE",
            "GERENCIAR_AUDITORIA", "VER_LOGS", "EXECUTAR_BROADCAST", "GERENCIAR_EQUIPE",
            *MESHCENTRAL_PERMISSION_KEYS,
        }

    from app.models.user import UserModel
    from app.models.user_group import UserGroupModel

    token_perms = {p.strip() for p in (current_user.get("permissions") or "").split(",") if p.strip()}
    user_id = current_user.get("id")
    if not user_id or db is None:
        return token_perms

    user = db.query(UserModel).filter(UserModel.id == user_id).first()
    if not user or not user.grupo_id:
        return token_perms

    perms: set[str] = set()
    visited: set[int] = set()
    curr_gid = user.grupo_id
    while curr_gid and curr_gid not in visited:
        visited.add(curr_gid)
        grp = db.query(UserGroupModel).filter(UserGroupModel.id == curr_gid).first()
        if not grp:
            break
        for p in (grp.permissoes or "").split(","):
            clean = p.strip()
            if clean:
                perms.add(clean)
        curr_gid = grp.parent_id
    return perms


def require_permission(
    permission_key: str,
    current_user: dict,
    db,
    detail: str | None = None,
) -> set[str]:
    """Valida se o usuário possui a permissão informada em tempo real no banco; lança HTTP 403 caso contrário."""
    perms = get_user_effective_permissions(current_user, db)
    if permission_key not in perms:
        raise HTTPException(
            status_code=403,
            detail=detail or f"Acesso negado. Permissão '{permission_key}' necessária para esta funcionalidade.",
        )
    return perms


def require_meshcentral_permission(permission_key: str, current_user: dict, db) -> set[str]:
    """Valida se o usuário possui a permissão específica do MeshCentral; lança HTTP 403 caso contrário."""
    return require_permission(permission_key, current_user, db)

