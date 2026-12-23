"""凭据加密（设计书 §5.10.1 跨平台密钥矩阵）。

线格式：``enc:v1:<wire>:<b64url(nonce||ciphertext)>``，``wire ∈ {dpapi, aesgcm}``。
- DPAPI：Windows 当前用户 + 本机绑定；``field`` 作为 optional entropy。
- AES-GCM：key 来自 ``WAPI_MASTER_KEY`` / keyring / ``<数据目录>/master.key``；
  ``field`` 作为 AAD（``b"webai2api.cred.v1:" + field``）。

选择顺序：``WAPI_SECRET_BACKEND`` 显式 → Windows dpapi → ``WAPI_MASTER_KEY``
→ keyring（只读探测）→ file → 失败抛 ``SecretsUnavailable``（调用方 exit 77）。
``encrypt/decrypt`` 的 ``field`` 是必需参数：同一密文换列名不能解开。

回滚开关：
- ``WAPI_ALLOW_PLAINTEXT_CREDS=1``：允许读 ``enc:v0:`` 明文（迁移前旧包）。
- 未带 ``enc:`` 前缀的值（存量明文列）一律按原值返回，由 bootstrap 的
  ``encrypt_credentials()`` 一次性迁移；解密失败不回退明文。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets as _secrets
import threading
from pathlib import Path

log = logging.getLogger("webai2api.platform.secrets")

PREFIX = "enc:v1:"
PLAINTEXT_PREFIX = "enc:v0:"
AAD_PREFIX = b"webai2api.cred.v1:"
MASTER_KEY_ENV = "WAPI_MASTER_KEY"
MASTER_PASSPHRASE_ENV = "WAPI_MASTER_PASSPHRASE"
BACKEND_ENV = "WAPI_SECRET_BACKEND"

CRED_FIELDS = ("auth_token", "device_id", "settings_token", "cookie")

_lock = threading.RLock()
_cached_key: dict[str, bytes] = {}
_cached_backend = ""


class SecretsError(RuntimeError):
    """凭据加解密基类。"""


class SecretsDecryptError(SecretsError):
    """密文无法解开（换机/换用户/密钥丢失）。"""


class SecretsUnavailable(SecretsError):
    """没有任何可用密钥后端。"""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def is_encrypted(value: str | None) -> bool:
    return str(value or "").startswith(PREFIX)


def _field_aad(field: str) -> bytes:
    if not field:
        raise ValueError("field 不能为空")
    return AAD_PREFIX + field.encode("utf-8")


# ── DPAPI（Windows） ─────────────────────────────────────
def _dpapi(data: bytes, *, field: str, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]

    def blob_of(raw: bytes) -> tuple[Blob, ctypes.Array]:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return Blob(len(raw), ctypes.cast(buf, ctypes.c_void_p)), buf

    entropy = _field_aad(field)
    in_blob, in_buf = blob_of(data)
    ent_blob, ent_buf = blob_of(entropy)
    out_blob = Blob()
    crypt32 = ctypes.windll.crypt32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.restype = wintypes.BOOL
    if protect:
        args = (ctypes.byref(in_blob), None, ctypes.byref(ent_blob),
                None, None, 0, ctypes.byref(out_blob))
    else:
        args = (ctypes.byref(in_blob), None, ctypes.byref(ent_blob),
                None, None, 0, ctypes.byref(out_blob))
    if not fn(*args):
        raise SecretsDecryptError("DPAPI 调用失败（密文/用户/机器不匹配）")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        try:
            ctypes.windll.kernel32.LocalFree(out_blob.pbData)
        except Exception:  # noqa: BLE001
            pass


# ── 主密钥来源 ───────────────────────────────────────────
def _data_dir() -> Path:
    from ..paths import user_data_dir

    return Path(user_data_dir())


def master_key_path() -> Path:
    return _data_dir() / "master.key"


def _env_master_key() -> bytes | None:
    raw = os.environ.get(MASTER_KEY_ENV, "").strip()
    if not raw:
        return None
    for decode in (
        lambda s: bytes.fromhex(s) if len(s) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in s) else None,
        lambda s: _b64d(s),
        lambda s: s.encode("utf-8"),
    ):
        try:
            val = decode(raw)
        except Exception:  # noqa: BLE001
            val = None
        if val:
            return _normalize_key(val)
    raise SecretsUnavailable(f"{MASTER_KEY_ENV} 格式不可识别")


def _normalize_key(raw: bytes) -> bytes:
    import hashlib

    if len(raw) == 32:
        return raw
    return hashlib.sha256(raw).digest()


def _load_key_file(path: Path | None = None) -> bytes:
    """读取/创建 master.key（0600）。文件格式 JSON：{v,salt,key?,pass?}。"""
    import hashlib

    path = path or master_key_path()
    with _lock:
        if path.exists():
            try:
                obj = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise SecretsDecryptError(f"master.key 损坏: {exc}") from exc
            key_b64 = str(obj.get("key") or "")
            wrapped = str(obj.get("wrapped") or "")
            salt = str(obj.get("salt") or "")
            passphrase = os.environ.get(MASTER_PASSPHRASE_ENV, "")
            if wrapped and salt:
                if not passphrase:
                    raise SecretsDecryptError(
                        f"master.key 需要 {MASTER_PASSPHRASE_ENV} 解锁"
                    )
                dk = hashlib.scrypt(passphrase.encode(), salt=_b64d(salt),
                                    n=2 ** 15, r=8, p=1, dklen=32)
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM

                plain = AESGCM(dk).decrypt(_b64d(obj["nonce"]), _b64d(wrapped),
                                           b"webai2api.master.v1")
                return _normalize_key(plain)
            if key_b64:
                return _normalize_key(_b64d(key_b64))
            raise SecretsDecryptError("master.key 缺少 key 字段")
        path.parent.mkdir(parents=True, exist_ok=True)
        key = _secrets.token_bytes(32)
        obj: dict = {"v": 1, "key": _b64e(key)}
        passphrase = os.environ.get(MASTER_PASSPHRASE_ENV, "")
        if passphrase:
            salt = _secrets.token_bytes(16)
            dk = hashlib.scrypt(passphrase.encode(), salt=salt, n=2 ** 15, r=8, p=1, dklen=32)
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            nonce = _secrets.token_bytes(12)
            obj = {
                "v": 1,
                "salt": _b64e(salt),
                "nonce": _b64e(nonce),
                "wrapped": _b64e(AESGCM(dk).encrypt(nonce, key, b"webai2api.master.v1")),
            }
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(path, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(obj, fh)
        except FileExistsError:
            return _load_key_file(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        try:
            from .paths import apply_windows_acl

            apply_windows_acl(path, private=True)
        except Exception:  # noqa: BLE001
            pass
        return key


def _keyring_key(*, create: bool) -> bytes | None:
    try:
        import keyring  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    service, account = "webai2api", "master-key"
    try:
        stored = keyring.get_password(service, account)
    except Exception:  # noqa: BLE001
        return None
    if stored:
        try:
            return _normalize_key(_b64d(stored))
        except Exception:  # noqa: BLE001
            return None
    if not create:
        return None
    key = _secrets.token_bytes(32)
    try:
        keyring.set_password(service, account, _b64e(key))
        return key
    except Exception:  # noqa: BLE001
        return None


def backend() -> str:
    """解析并缓存后端名；只读探测，不每次写密钥。"""
    global _cached_backend
    with _lock:
        if _cached_backend:
            return _cached_backend
        explicit = os.environ.get(BACKEND_ENV, "").strip().lower()
        if explicit:
            if explicit not in ("dpapi", "aesgcm", "file", "env", "keyring"):
                raise SecretsUnavailable(f"{BACKEND_ENV}={explicit} 非法")
            _cached_backend = explicit
            return explicit
        if os.name == "nt":
            _cached_backend = "dpapi"
            return "dpapi"
        if _env_master_key() is not None:
            _cached_backend = "env"
            return "env"
        try:
            import keyring  # noqa: F401

            if _keyring_key(create=False) is not None:
                _cached_backend = "keyring"
                return "keyring"
        except Exception:  # noqa: BLE001
            pass
        _cached_backend = "file"
        return "file"


def _aes_key() -> bytes:
    name = backend()
    with _lock:
        if name in _cached_key:
            return _cached_key[name]
    if name == "env":
        key = _env_master_key()
        if key is None:
            raise SecretsUnavailable(f"缺少 {MASTER_KEY_ENV}")
    elif name == "keyring":
        key = _keyring_key(create=True)
        if key is None:
            key = _load_key_file()
    elif name == "file":
        key = _load_key_file()
    elif name == "aesgcm":
        key = _env_master_key() or _load_key_file()
    else:
        raise SecretsUnavailable(f"后端 {name} 不支持 AES-GCM")
    with _lock:
        _cached_key[name] = key
    return key


def reset_cache() -> None:
    """测试/切换数据目录用：清空后端与密钥缓存。"""
    global _cached_backend
    with _lock:
        _cached_key.clear()
        _cached_backend = ""


def probe() -> str:
    """启动探针：返回后端名；无可用后端抛 SecretsUnavailable（bootstrap exit 77）。"""
    name = backend()
    if name == "dpapi" and os.name != "nt":
        raise SecretsUnavailable("dpapi 仅 Windows 可用")
    if name in ("aesgcm", "file", "env", "keyring"):
        _aes_key()  # 读取/生成一次，失败即抛
    return name


# ── 对外 API ────────────────────────────────────────────
def encrypt(value: str, *, field: str) -> str:
    raw = str(value or "")
    if not raw or is_encrypted(raw):
        return raw
    if not field:
        raise ValueError("field 不能为空")
    name = backend()
    if name == "dpapi":
        blob = _dpapi(raw.encode("utf-8"), field=field, protect=True)
        return PREFIX + "dpapi:" + _b64e(blob)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _aes_key()
    nonce = _secrets.token_bytes(12)
    blob = AESGCM(key).encrypt(nonce, raw.encode("utf-8"), _field_aad(field))
    return PREFIX + "aesgcm:" + _b64e(nonce + blob)


def decrypt(value: str, *, field: str) -> str:
    raw = str(value or "")
    if not raw:
        return ""
    if not raw.startswith("enc:"):
        return raw  # 存量明文；由 encrypt_credentials() 迁移
    if raw.startswith(PLAINTEXT_PREFIX):
        if os.environ.get("WAPI_ALLOW_PLAINTEXT_CREDS", "") == "1":
            return raw[len(PLAINTEXT_PREFIX):]
        raise SecretsDecryptError("明文 enc:v0 已禁用（WAPI_ALLOW_PLAINTEXT_CREDS != 1）")
    if not raw.startswith(PREFIX):
        raise SecretsDecryptError("未知密文版本")
    rest = raw[len(PREFIX):]
    wire, _, payload = rest.partition(":")
    if wire == "dpapi":
        return _dpapi(_b64d(payload), field=field, protect=False).decode("utf-8")
    if wire == "aesgcm":
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        blob = _b64d(payload)
        if len(blob) < 13:
            raise SecretsDecryptError("密文长度非法")
        try:
            return AESGCM(_aes_key()).decrypt(
                blob[:12], blob[12:], _field_aad(field)
            ).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            raise SecretsDecryptError("AES-GCM 解密失败（密钥或列名不匹配）") from exc
    raise SecretsDecryptError(f"未知 wire 类型: {wire}")


def encrypt_fields(row: dict) -> dict:
    """把账号行四个凭据列加密（原地返回新 dict）。"""
    out = dict(row)
    for field in CRED_FIELDS:
        val = out.get(field)
        if val:
            out[field] = encrypt(str(val), field=field)
    return out


# ── 身份摘要（§7.6） ────────────────────────────────────
def identity_key_path() -> Path:
    return _data_dir() / "identity.key"


def identity_key() -> bytes:
    path = identity_key_path()
    with _lock:
        if path.exists():
            try:
                return _normalize_key(_b64d(path.read_text(encoding="utf-8").strip()))
            except Exception as exc:  # noqa: BLE001
                raise SecretsDecryptError(f"identity.key 损坏: {exc}") from exc
        key = _secrets.token_bytes(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(_b64e(key))
            os.chmod(path, 0o600)
        except FileExistsError:
            return identity_key()
        return key


def digest_identity(raw: str) -> dict:
    """原始身份串 → {v, algo, digest(32hex), src}；原值不落库。"""
    import hashlib
    import hmac

    text = str(raw or "")
    if not text:
        return {}
    mac = hmac.new(identity_key(), text.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"v": 1, "algo": "hmac-sha256", "digest": mac[:32]}
