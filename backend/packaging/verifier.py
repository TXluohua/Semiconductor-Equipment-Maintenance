"""知识包校验：签名 -> 文件哈希 -> 适用性。

校验顺序是有意为之
------------------
1. 先验签名：manifest 被改过一个字节，后面所有哈希校验都没有意义；
2. 再逐个文件核 sha256：防止"清单没动、文档被换"；
3. 最后看适用性（设备型号、最低应用版本）：这类不匹配是"包没坏，但不该装"，
   所以放在完整性之后，报错也更准确。

任何一步失败都抛 `PackageError`，调用方不需要自己判断返回值真假。
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .model import (
    CHANGELOG_NAME,
    MANIFEST_NAME,
    SIGNATURE_NAME,
    PackageError,
    PackageManifest,
    parse_manifest,
    sha256_bytes,
    version_key,
)
from .signing import verify_signature

#: 包内允许存在但不进入 manifest 的文件（说明性文件）
_EXTRA_ALLOWED = {MANIFEST_NAME, SIGNATURE_NAME, CHANGELOG_NAME}


@dataclass(slots=True)
class VerifiedPackage:
    """校验通过的包（尚未解压）。"""

    manifest: PackageManifest
    changelog: str
    members: list[str] = field(default_factory=list)
    signature_verified: bool = False


def _normalize(name: str) -> str:
    return name.replace("\\", "/")


def _check_member_name(name: str) -> str:
    """防止 zip slip：拒绝绝对路径、盘符、`..`。"""

    normalized = _normalize(name)
    if normalized.startswith("/") or ".." in Path(normalized).parts:
        raise PackageError("PACKAGE_UNSAFE_PATH", f"包内路径不合法：{name!r}")
    if ":" in normalized.split("/")[0]:
        raise PackageError("PACKAGE_UNSAFE_PATH", f"包内路径不合法：{name!r}")
    return normalized


def _compare_version(left: str, right: str) -> int:
    a, b = version_key(left), version_key(right)
    return (a > b) - (a < b)


def verify_package(
    source: str | Path | bytes,
    *,
    public_key: str | Path | bytes,
    device_models: list[str] | None = None,
    app_version: str = "",
    require_signature: bool = True,
) -> VerifiedPackage:
    """校验包并返回清单。

    source 可以是 zip 文件路径，也可以是 zip 字节（接口上传的场景）。
    """

    try:
        if isinstance(source, (str, Path)):
            archive_ctx = zipfile.ZipFile(Path(source))
        else:
            import io

            archive_ctx = zipfile.ZipFile(io.BytesIO(source))
    except zipfile.BadZipFile as exc:
        raise PackageError("PACKAGE_INVALID_ZIP", f"不是合法的 zip 包：{exc}") from exc

    with archive_ctx as archive:
        names = [_normalize(info.filename) for info in archive.infolist() if not info.is_dir()]
        for name in names:
            _check_member_name(name)
        if MANIFEST_NAME not in names:
            raise PackageError("PACKAGE_INVALID_MANIFEST", "包内缺少 manifest.json")

        manifest_bytes = archive.read(MANIFEST_NAME)
        manifest = parse_manifest(manifest_bytes)

        signature_verified = False
        if SIGNATURE_NAME in names:
            try:
                signature_b64 = archive.read(SIGNATURE_NAME).decode("ascii").strip()
            except UnicodeDecodeError as exc:
                raise PackageError(
                    "PACKAGE_INVALID_SIGNATURE",
                    "签名文件不是合法的 base64 文本（包可能被修改过）",
                ) from exc
            verify_signature(manifest_bytes, signature_b64, public_key)
            signature_verified = True
        elif require_signature:
            raise PackageError(
                "PACKAGE_INVALID_SIGNATURE",
                "包内缺少 signature.sig（严格模式下拒绝导入未签名包）",
            )

        # ---- 完整性 ----
        listed = {entry.path: entry for entry in manifest.files}
        if not listed:
            raise PackageError("PACKAGE_EMPTY", "manifest 中没有列出任何文件")

        unexpected = sorted(set(names) - set(listed) - _EXTRA_ALLOWED)
        if unexpected:
            raise PackageError(
                "PACKAGE_UNEXPECTED_FILE",
                f"包内存在未登记文件：{unexpected[:5]}",
                {"files": unexpected[:20]},
            )

        missing = sorted(set(listed) - set(names))
        if missing:
            raise PackageError(
                "PACKAGE_MISSING_FILE",
                f"manifest 登记但包内缺失：{missing[:5]}",
                {"files": missing[:20]},
            )

        for name, entry in listed.items():
            data = archive.read(name)
            digest = sha256_bytes(data)
            if digest != entry.sha256:
                raise PackageError(
                    "PACKAGE_HASH_MISMATCH",
                    f"文件哈希不匹配：{name}（期望 {entry.sha256[:12]}…，实际 {digest[:12]}…）",
                    {"file": name},
                )
            if entry.size and len(data) != entry.size:
                raise PackageError(
                    "PACKAGE_HASH_MISMATCH",
                    f"文件大小不匹配：{name}（期望 {entry.size}，实际 {len(data)}）",
                    {"file": name},
                )

        # ---- 适用性 ----
        targets = [item for item in (device_models or []) if item]
        if manifest.applicable_devices and targets:
            allowed = {item.strip().lower() for item in manifest.applicable_devices}
            if not any(item.strip().lower() in allowed for item in targets):
                raise PackageError(
                    "PACKAGE_DEVICE_MISMATCH",
                    f"该包适用于 {manifest.applicable_devices}，本机为 {targets}",
                    {"applicable": manifest.applicable_devices, "local": targets},
                )

        if manifest.min_app_version and app_version:
            if _compare_version(app_version, manifest.min_app_version) < 0:
                raise PackageError(
                    "PACKAGE_APP_TOO_OLD",
                    f"当前应用版本 {app_version} 低于包要求 {manifest.min_app_version}",
                )

        changelog = ""
        if CHANGELOG_NAME in names:
            changelog = archive.read(CHANGELOG_NAME).decode("utf-8", errors="replace")

        return VerifiedPackage(
            manifest=manifest,
            changelog=changelog,
            members=[name for name in names if name in listed],
            signature_verified=signature_verified,
        )


def verify_package_file(
    path: str | Path,
    *,
    public_key: str | Path | bytes,
    device_models: list[str] | None = None,
    app_version: str = "",
    require_signature: bool = True,
) -> VerifiedPackage:
    """便捷入口：校验磁盘上的包文件。"""

    return verify_package(
        path,
        public_key=public_key,
        device_models=device_models,
        app_version=app_version,
        require_signature=require_signature,
    )
