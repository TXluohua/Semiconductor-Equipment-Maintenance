"""把一批文档打成可复现的知识包。

可复现的四个条件（缺一个哈希就会变）
----------------------------------
1. 文件顺序按路径排序；
2. zip 内每个条目的时间戳固定为 1980-01-01（zip 能表示的最小值）；
3. 压缩参数固定（deflate，固定 level）；
4. manifest 里不含构建时间/构建人 —— 这些放 `build_info.json`，且**不放进 zip**。

包内结构
--------
    manifest.json     被签名的清单（含每个文件的 sha256）
    signature.sig     Ed25519 签名（base64）
    CHANGELOG.md      变更说明（发版必须写）
    docs/...          原始文档（md/pdf/txt）

**包内不带索引**：索引与 embedding 模型强绑定，换机器/换模型即失效；客户侧
用同一批文档重建索引，反而更可靠（导入时按 manifest 校验文档哈希）。
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from ..rag.ingest import SUPPORTED_SUFFIXES
from .model import (
    BUILD_INFO_NAME,
    CHANGELOG_NAME,
    MANIFEST_NAME,
    SIGNATURE_NAME,
    FileEntry,
    PackageError,
    PackageManifest,
    build_manifest,
    canonical_bytes,
    sha256_bytes,
    sha256_file,
)
from .signing import sign_manifest

#: 固定时间戳：1980-01-01 00:00:00（zip 格式允许的最小值）
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)
#: 固定外部属性（普通文件 0644）
_FIXED_ATTR = 0o644 << 16


@dataclass(slots=True)
class BuildResult:
    path: Path
    manifest: PackageManifest
    zip_sha256: str
    build_info_path: Path


def _iter_docs(docs_dir: Path) -> list[Path]:
    if not docs_dir.exists():
        raise PackageError("PACKAGE_DOCS_NOT_FOUND", f"文档目录不存在：{docs_dir}")
    files = [
        path
        for path in docs_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    ]
    if not files:
        raise PackageError(
            "PACKAGE_NO_DOCUMENTS",
            f"{docs_dir} 下没有可打包的文档（支持 {', '.join(sorted(SUPPORTED_SUFFIXES))}）",
        )
    # 排序保证与文件系统枚举顺序无关
    return sorted(files, key=lambda item: item.as_posix())


def _write_entry(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(filename=name, date_time=_FIXED_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = _FIXED_ATTR
    info.create_system = 0
    archive.writestr(info, data)


def build_package(
    docs_dir: str | Path,
    out_dir: str | Path,
    *,
    version: str,
    private_key: str | Path,
    applicable_devices: Iterable[str] | None = None,
    min_app_version: str = "",
    summary: str = "",
    changelog: str | Path | None = None,
    severity: str = "normal",
    notice: str = "",
) -> BuildResult:
    """打包并签名，返回产物信息。

    参数
    ----
    docs_dir     原始文档目录（递归收集 md/pdf/txt）
    out_dir      输出目录；产物 `<package_id>.zip` 与 `<package_id>.build.json`
    version      包版本（如 "2026.11.1"）
    private_key  签名私钥路径（仅打包机持有）
    """

    docs_dir = Path(docs_dir)
    out_dir = Path(out_dir)
    paths = _iter_docs(docs_dir)

    entries: list[FileEntry] = []
    for path in paths:
        rel = path.relative_to(docs_dir).as_posix()
        entries.append(
            FileEntry(
                path=f"docs/{rel}",
                sha256=sha256_file(path),
                size=path.stat().st_size,
            )
        )

    manifest = build_manifest(
        version=version,
        files=entries,
        applicable_devices=list(applicable_devices or []),
        min_app_version=min_app_version,
        summary=summary,
        severity=severity,
        notice=notice,
    )
    manifest_bytes = canonical_bytes(manifest.model_dump())
    signature = sign_manifest(manifest_bytes, private_key)

    if changelog is None:
        changelog_text = (
            f"# {version}\n\n"
            f"- 包 ID：{manifest.package_id}\n"
            f"- 文档数：{manifest.document_count}\n"
            f"- 适用设备：{', '.join(manifest.applicable_devices) or '不限'}\n"
        )
    elif isinstance(changelog, Path) or (
        isinstance(changelog, str) and Path(changelog).is_file()
    ):
        changelog_text = Path(changelog).read_text(encoding="utf-8")
    else:
        changelog_text = str(changelog)

    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / f"{manifest.package_id}.zip"

    # 先写临时文件，成功后再改名 —— 避免半成品被当成可用的包
    tmp_path = zip_path.with_suffix(".zip.part")
    with zipfile.ZipFile(
        tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as archive:
        _write_entry(archive, MANIFEST_NAME, manifest_bytes)
        _write_entry(archive, SIGNATURE_NAME, signature.encode("ascii"))
        _write_entry(archive, CHANGELOG_NAME, changelog_text.encode("utf-8"))
        for path, entry in zip(paths, entries):
            _write_entry(archive, entry.path, path.read_bytes())
    tmp_path.replace(zip_path)

    build_info = {
        "package_id": manifest.package_id,
        "version": manifest.version,
        "content_hash": manifest.content_hash,
        "zip_sha256": sha256_file(zip_path),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "docs_dir": str(docs_dir),
        "note": "本文件不参与签名与内容哈希，仅用于打包记录",
    }
    import json

    build_info_path = out_dir / f"{manifest.package_id}.{BUILD_INFO_NAME}"
    build_info_path.write_text(
        json.dumps(build_info, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return BuildResult(
        path=zip_path,
        manifest=manifest,
        zip_sha256=sha256_bytes(zip_path.read_bytes()),
        build_info_path=build_info_path,
    )
