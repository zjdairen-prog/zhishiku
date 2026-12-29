"""Private evidence gate for the two identified GB 39800.1 documents.

This verifies a local review record, expiry, scopes and file identities. It is
not a licence grant and cannot assess the legal validity of the evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from occupational_health.core.config import get_settings

NUMBER = "GB 39800.1-2020"
DIGESTS = frozenset(
    {
        "026f53b7fc8bcf26641e80cbcccc517d4fb8d993ca65d6269c985ed058a18067",
        "a46359c1344141ba5e1719cc41a6fd54844e5ed2154620a7e064846a87438ad6",
    }
)
NAME = "gb39800.1.json"
UNKNOWN = "GB 39800.1 的机构全文入库、检索和专业报告使用范围尚未核实。请依据获准的正版原件另行核查，不得由此推断防护装备符合要求。"
STANDARD_URL = "https://std.samr.gov.cn/gb/search/gbDetailedCNF?id=B7A9FA1FFC346818E05397BE0A0AB4AC"
DUTY_URL = "https://www.nhc.gov.cn/fzs/c100048/202101/81a8f966e5044befaa516cc6d6a713f7/files/1734000539442_32371.pdf#page=6"
_PATTERN = re.compile(r"(?i)(?<![A-Z])GB[\s+_-]*39800\s*[.．]\s*1(?!\d)")


def restricted(digest, number=None, title=None):
    return (isinstance(digest, str) and digest in DIGESTS) or any(
        isinstance(label, str) and _PATTERN.search(unicodedata.normalize("NFKC", label))
        for label in (number, title)
    )


def validate_record(doc, digest, today=None):
    if not isinstance(doc, dict) or doc.get("approved") is not True:
        raise ValueError("缺少机构人工审核结果")
    if (
        not isinstance(digest, str)
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
        or doc.get("sha256") != digest
        or doc.get("standard") != NUMBER
    ):
        raise ValueError("授权记录与标准或原件指纹不一致")
    for key in ("holder", "issuer", "reference", "reviewer"):
        if not isinstance(doc.get(key), str) or not doc[key].strip():
            raise ValueError("授权记录需要单位、授权方、凭据编号和审核人")
    if not all(
        isinstance(doc.get(key), str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", doc[key])
        for key in ("valid_from", "review_until")
    ):
        raise ValueError("请按 YYYY-MM-DD 登记许可起止日期")
    start = date.fromisoformat(doc["valid_from"])
    end = date.fromisoformat(doc["review_until"])
    # Use the same civil date on the Windows host and in a UTC container.
    if not start <= (today or datetime.now(timezone(timedelta(hours=8))).date()) <= end:
        raise ValueError("授权尚未生效、已过期或超过复核期限")
    if (
        not isinstance(doc.get("scope"), list)
        or not all(isinstance(v, str) for v in doc["scope"])
        or not {
            "local_storage",
            "index_search",
            "professional_report",
        }.issubset(doc["scope"])
    ):
        raise ValueError("授权范围未覆盖全文存储、索引检索和专业报告用途")
    if not isinstance(doc.get("evidence_sha256"), str) or not re.fullmatch(
        r"[a-f0-9]{64}", doc["evidence_sha256"]
    ):
        raise ValueError("未登记授权证明摘要")


def authorized(digest, root=None):
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        return False
    base = Path(root if root is not None else get_settings().storage_root).resolve()
    path = base / "permissions" / NAME
    try:
        if (
            path.parent.is_symlink()
            or path.is_symlink()
            or path.resolve() != base / "permissions" / NAME
            or not path.is_file()
            or path.stat().st_size > 16384
        ):
            return False
        validate_record(json.loads(path.read_bytes()), digest)
        return True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, OverflowError):
        return False


def allowed(digest, number=None, title=None, *, root=None):
    return not restricted(digest, number, title) or authorized(digest, root)


def import_record(folder, root):
    path = folder / NAME
    if not path.exists():
        return
    if path.is_symlink() or path.stat().st_size > 16384:
        raise ValueError("授权记录异常")
    doc = json.loads(path.read_bytes())
    validate_record(doc, doc.get("sha256") if isinstance(doc, dict) else None)
    proof = folder / "evidence.pdf"
    if not proof.is_file() or proof.is_symlink() or not 0 < proof.stat().st_size <= 32 * 1024**2:
        raise ValueError("请提供同目录的授权依据 evidence.pdf")
    with proof.open("rb") as fp:
        if fp.read(5) != b"%PDF-":
            raise ValueError("授权证明文件格式异常")
        fp.seek(0)
        if hashlib.file_digest(fp, "sha256").hexdigest() != doc["evidence_sha256"]:
            raise ValueError("授权证明文件摘要不符")
    # The proof stays with the operator. Only the explicit review fields are
    # persisted in the private volume. This runs on an inactive generation.
    dest = root / "permissions"
    dest.mkdir(exist_ok=True, mode=0o700)
    if dest.is_symlink() or dest.resolve().parent != root.resolve():
        raise ValueError("核验目录异常")
    target = dest / NAME
    if target.is_symlink():
        raise ValueError("授权记录位置异常")
    known = (
        "standard",
        "sha256",
        "approved",
        "holder",
        "issuer",
        "reference",
        "reviewer",
        "scope",
        "valid_from",
        "review_until",
        "evidence_sha256",
    )
    target.write_text(json.dumps({k: doc[k] for k in known}, ensure_ascii=False), "utf8")
