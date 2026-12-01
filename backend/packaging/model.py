"""知识包的数据结构与规范化序列化。

设计要点
--------
1. **manifest 的字节就是被签名的对象**：签名对「manifest.json 落盘的那串字节」
   做 Ed25519，而不是对某个 Python 对象的再序列化。这样校验时不需要"按同样规则
   再序列化一遍"，避免字段顺序/浮点格式导致的验签失败。
2. **manifest 必须可复现**：不含构建时间、构建人、主机名。构建信息放在
   `build_info.json`（不参与签名与哈希），否则同一批文档两次构建哈希不同。
3. **package_id 由内容决定**：`pkg-<content_hash[:12]>`，同一批文档 + 同一版本
   必然得到同一个 id，客户可以拿它核对"我装的是不是同一个包"。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

#: 包内清单文件名
MANIFEST_NAME = "manifest.json"
#: 包内签名文件名
SIGNATURE_NAME = "signature.sig"
#: 包内变更说明
CHANGELOG_NAME = "CHANGELOG.md"
#: 构建信息（不参与签名与哈希，允许每次不同）
BUILD_INFO_NAME = "build_info.json"

#: 当前支持的包格式版本
SCHEMA_VERSION = "1.0"

_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")


class PackageError(Exception):
    """知识包相关错误（构建 / 校验 / 安装）。

    带 `code`，便于路由层映射成统一错误体：
        PACKAGE_INVALID_SIGNATURE / PACKAGE_HASH_MISMATCH / PACKAGE_DEVICE_MISMATCH
        / PACKAGE_VERSION_EXISTS / PACKAGE_NOT_FOUND / PACKAGE_INDEX_MISMATCH
    """

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


class FileEntry(BaseModel):
    """包内一个文件。"""

    path: str
    sha256: str
    size: int


class PackageManifest(BaseModel):
    """知识包清单（会被签名）。"""

    schema_version: str = SCHEMA_VERSION
    package_id: str
    version: str
    content_hash: str
    document_count: int = 0
    #: 该包适用的设备型号；空列表表示不限型号
    applicable_devices: list[str] = Field(default_factory=list)
    #: 要求的最低应用版本（如 "0.1.0"）；空表示不限制
    min_app_version: str = ""
    #: 变更说明摘要（完整说明在 CHANGELOG.md）
    summary: str = ""
    #: 变更级别：normal 普通更新 / security 安全类（导入后必须确认「已知悉」）
    severity: Literal["normal", "security"] = "normal"
    #: 安全通告正文（severity=security 时展示给客户管理员，确认后留痕）
    notice: str = ""
    files: list[FileEntry] = Field(default_factory=list)

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        if not _VERSION_RE.match(value or ""):
            raise ValueError(f"版本号不合法：{value!r}（允许字母数字 . _ -，不超过 64 字符）")
        return value


def canonical_bytes(payload: Any) -> bytes:
    """规范化 JSON 字节：排序键、无多余空白、UTF-8。

    被签名、被哈希的都是这份字节，保证「同样的内容 -> 同样的字节」。
    """

    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def content_hash(files: list[FileEntry], *, version: str) -> str:
    """按「版本 + 文件清单」算内容哈希。

    不含时间、不含签名，因此可复现；文件顺序在调用方排序，保证与 OS 无关。
    """

    payload = {
        "version": version,
        "files": [
            {"path": entry.path, "sha256": entry.sha256, "size": entry.size}
            for entry in sorted(files, key=lambda item: item.path)
        ],
    }
    return sha256_bytes(canonical_bytes(payload))


def make_package_id(content: str) -> str:
    return f"pkg-{content[:12]}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_manifest(
    *,
    version: str,
    files: list[FileEntry],
    applicable_devices: list[str] | None = None,
    min_app_version: str = "",
    summary: str = "",
    severity: str = "normal",
    notice: str = "",
) -> PackageManifest:
    """由文件清单组装 manifest（纯函数，方便测试）。"""

    ordered = sorted(files, key=lambda item: item.path)
    digest = content_hash(ordered, version=version)
    return PackageManifest(
        package_id=make_package_id(digest),
        version=version,
        content_hash=digest,
        document_count=sum(1 for item in ordered if item.path.lower().endswith((".md", ".pdf", ".txt", ".markdown"))),
        applicable_devices=[item.strip() for item in (applicable_devices or []) if item.strip()],
        min_app_version=min_app_version,
        summary=summary,
        severity=severity if severity in ("normal", "security") else "normal",
        notice=notice,
        files=ordered,
    )


def parse_manifest(raw: bytes) -> PackageManifest:
    """严格解析 manifest 字节（字段缺失/多余直接报错）。"""

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError("PACKAGE_INVALID_MANIFEST", f"manifest.json 无法解析：{exc}") from exc
    try:
        return PackageManifest.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - pydantic 报错信息对上层不友好
        raise PackageError("PACKAGE_INVALID_MANIFEST", f"manifest.json 字段不合法：{exc}") from exc


def version_key(version: str) -> tuple[int, ...]:
    """把版本号转成可排序的元组（非数字段落按 0 处理）。"""

    parts: list[int] = []
    for piece in re.split(r"[._-]", version):
        parts.append(int(piece) if piece.isdigit() else 0)
    return tuple(parts)
