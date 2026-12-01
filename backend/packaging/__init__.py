"""知识包（Knowledge Package）：可复现构建、签名校验、版本绑定、安装与回滚。

为什么需要这一层
----------------
系统原来是「就地建库」：`data/raw` 里的文档直接灌进 `data/chroma`。
这在开发期够用，但原厂把系统交付给客户时有三件事必须成立：

1. **可复现**：同一批文档构建两次，包哈希必须一致（客户要能核对）；
2. **可验证**：包被改一个字节就要拒绝，不能靠"看起来一样"；
3. **可回滚**：升级出问题时，5 分钟内回到上一版，且索引与包版本不能错配。

因此本模块只做「交付层」，不碰检索与生成：

    builder.py    文档 -> 包（manifest + 签名 + zip，确定性输出）
    verifier.py   包 -> 校验（签名 / 文件哈希 / 设备指纹 / 版本）
    installer.py  包 -> 本地索引（构建 / 激活 / 回滚 / 审计）
    signing.py    Ed25519 密钥与签名
    model.py      manifest 数据结构与规范化序列化

边界
----
- 包内**只带文档**，索引在客户侧构建。原因：索引与 embedding 模型强绑定，
  换台机器、换模型版本都会失效；文档才是可长期保存的交付物。
- 私钥只应存在于打包机；客户侧只放公钥。**签名验证失败一律拒绝导入**。
"""

from __future__ import annotations

from .builder import build_package
from .installer import (
    ack_notice,
    uninstall_version,
    activate_version,
    apply_pending_activation,
    install_package,
    installed_versions,
    package_status,
    pending_activation,
    read_audit,
    rollback_to,
    verify_binding,
)
from .model import (
    MANIFEST_NAME,
    SIGNATURE_NAME,
    PackageError,
    PackageManifest,
    sha256_file,
)
from .signing import generate_keypair, sign_manifest, verify_signature
from .receipt import deliver as deliver_receipt
from .receipt import outbox_status, flush as flush_receipts
from .sync import fetch_index, sync_package, sync_package_async
from .verifier import verify_package, verify_package_file

__all__ = [
    "MANIFEST_NAME",
    "SIGNATURE_NAME",
    "PackageError",
    "PackageManifest",
    "ack_notice",
    "deliver_receipt",
    "flush_receipts",
    "outbox_status",
    "activate_version",
    "apply_pending_activation",
    "build_package",
    "fetch_index",
    "generate_keypair",
    "install_package",
    "installed_versions",
    "package_status",
    "pending_activation",
    "read_audit",
    "rollback_to",
    "sha256_file",
    "sign_manifest",
    "sync_package",
    "uninstall_version",
    "sync_package_async",
    "verify_binding",
    "verify_package",
    "verify_package_file",
    "verify_signature",
]
