"""Ed25519 签名与验签。

为什么用非对称而不是 HMAC
-------------------------
HMAC 的密钥既加密又验签，客户机上必然要放同一把密钥 —— 那么"客户能验"就等于
"客户能伪造"，签名就失去意义。Ed25519 是私钥签名、公钥验签，公钥公开也无所谓。

约定
----
- 私钥只出现在打包机（`scripts/gen_keys.py --private ...`），不入客户机；
- 客户机只放 `package_public.pem`；
- 被签名的对象是 **manifest.json 的原始字节**（不是重新序列化的对象）；
- Ed25519 签名是确定性的：同一私钥 + 同一消息 -> 同一签名，因此不破坏包的可复现性。
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .model import PackageError

_PRIVATE_HEADER = "-----BEGIN PRIVATE KEY-----"
_PUBLIC_HEADER = "-----BEGIN PUBLIC KEY-----"


def generate_keypair(
    private_path: str | Path,
    public_path: str | Path,
    *,
    overwrite: bool = False,
) -> tuple[Path, Path]:
    """生成一对 Ed25519 密钥（仅打包机执行一次）。

    返回 (私钥路径, 公钥路径)。私钥权限收紧到 0600（Windows 上尽力而为）。
    """

    private_path = Path(private_path)
    public_path = Path(public_path)
    if not overwrite:
        for path in (private_path, public_path):
            if path.exists():
                raise PackageError(
                    "PACKAGE_KEY_EXISTS",
                    f"密钥已存在：{path}（确认要覆盖请加 --overwrite）",
                )

    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    private_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    try:
        os.chmod(private_path, 0o600)
    except OSError:  # pragma: no cover - Windows 上可能不支持
        pass
    return private_path, public_path


def load_private_key(path: str | Path | bytes) -> Ed25519PrivateKey:
    raw = path if isinstance(path, bytes) else Path(path).read_bytes()
    if isinstance(raw, bytes) and not raw.strip().startswith(_PRIVATE_HEADER.encode()):
        raise PackageError("PACKAGE_INVALID_KEY", "私钥格式不正确（需要 PKCS8 PEM）")
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except Exception as exc:  # noqa: BLE001
        raise PackageError("PACKAGE_INVALID_KEY", f"加载私钥失败：{exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise PackageError("PACKAGE_INVALID_KEY", "私钥不是 Ed25519")
    return key


def load_public_key(path: str | Path | bytes) -> Ed25519PublicKey:
    raw = path if isinstance(path, bytes) else Path(path).read_bytes()
    if isinstance(raw, bytes) and not raw.strip().startswith(_PUBLIC_HEADER.encode()):
        raise PackageError("PACKAGE_INVALID_KEY", "公钥格式不正确（需要 SubjectPublicKeyInfo PEM）")
    try:
        key = serialization.load_pem_public_key(raw)
    except Exception as exc:  # noqa: BLE001
        raise PackageError("PACKAGE_INVALID_KEY", f"加载公钥失败：{exc}") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise PackageError("PACKAGE_INVALID_KEY", "公钥不是 Ed25519")
    return key


def sign_manifest(manifest_bytes: bytes, private_key: str | Path | Ed25519PrivateKey) -> str:
    """对 manifest 字节签名，返回 base64 文本。"""

    key = private_key if isinstance(private_key, Ed25519PrivateKey) else load_private_key(private_key)
    return base64.b64encode(key.sign(manifest_bytes)).decode("ascii")


def verify_signature(
    manifest_bytes: bytes,
    signature_b64: str,
    public_key: str | Path | Ed25519PublicKey,
) -> None:
    """验签；失败抛 PackageError（调用方不需要自己判真假）。"""

    key = public_key if isinstance(public_key, Ed25519PublicKey) else load_public_key(public_key)
    try:
        signature = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise PackageError("PACKAGE_INVALID_SIGNATURE", f"签名编码不合法：{exc}") from exc
    try:
        key.verify(signature, manifest_bytes)
    except InvalidSignature as exc:
        raise PackageError(
            "PACKAGE_INVALID_SIGNATURE",
            "包签名校验失败：manifest 与签名不匹配（包被修改或不是本厂签发）",
        ) from exc
