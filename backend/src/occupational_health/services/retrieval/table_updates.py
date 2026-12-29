"""Verified, note-only changes to private review records. No PDF or table body is shipped."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

_ALTERNATE = "0395a78ffcf62e8e55bbd1cd84ba006f9a13e1ad8c1f82a9412eebb975a25d56"


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("校订文件出现重复字段")
        result[key] = value
    return result


def parse(content: bytes) -> dict:
    doc = json.loads(content.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(doc, dict):
        raise ValueError("校订文件必须为对象")
    return doc


def manifest(content: bytes) -> dict:
    doc = parse(content)
    if (
        type(doc.get("format")) is not int
        or doc["format"] != 1
        or not isinstance(doc.get("tables"), dict)
    ):
        raise ValueError("未知校订格式")
    return doc


def checksum(key: str, data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(key.encode() + raw).hexdigest()


@lru_cache(maxsize=1)
def expected() -> dict[str, str]:
    values = parse(Path(__file__).with_name("reviewed_table_checksums.json").read_bytes())
    if (
        not values
        or len(set(values.values())) != len(values)
        or any(not re.fullmatch("[0-9a-f]{64}", v) for v in values.values())
    ):
        raise ValueError("校订摘要清单无效")
    return values


@lru_cache(maxsize=1)
def public_base():
    """Only an explicitly packaged public build may omit the private files."""
    path = Path(__file__).with_name("public_base.json")
    if not path.exists():
        return None
    doc = parse(path.read_bytes())
    previous, variants = doc.get("old_checksums"), doc.get("variants")
    if (
        doc.get("format") != 1
        or doc.get("distribution") != "public-base-v1"
        or not isinstance(previous, list)
        or not isinstance(variants, dict)
        or not variants.keys() <= expected().keys()
    ):
        raise ValueError("公开基础版校订核验清单无效")
    signatures = [*previous, *variants.values()]
    if (
        any(not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v) for v in signatures)
        or len(set(signatures)) != len(signatures)
        or set(signatures).intersection(expected().values())
    ):
        raise ValueError("公开基础版校订摘要重复或无效")
    return doc


@lru_cache(maxsize=1)
def page_variants():
    """Extra physical bindings for the same logical review, never new review IDs."""
    public = public_base()
    if public:
        return {
            tid: {"sha256": _ALTERNATE, "checksum": digest}
            for tid, digest in public["variants"].items()
        }
    variants = parse(Path(__file__).with_name("verified_page_variants.json").read_bytes())
    for tid, row in variants.items():
        if (
            tid not in expected()
            or not re.fullmatch("[a-f0-9]{64}", row["checksum"])
            or row["checksum"] in expected().values()
            or not row["key"].startswith(row["sha256"] + ":")
            or row["sha256"] != _ALTERNATE
            or len(row["text"]) != row["pages"][1] - row["pages"][0] + 1
            or any(row["pages"][0] <= p <= row["pages"][1] for p in (4, 14))
        ):
            raise ValueError("同版校订与核对范围不符")
    if len({r["checksum"] for r in variants.values()}) != len(variants):
        raise ValueError("重复的同版校订")
    return variants


def binding_digest(tid, digest):
    v = page_variants().get(tid)
    return v["checksum"] if v and digest == v["sha256"] else expected().get(tid)


def logical_digest(key, signature):
    for tid, v in page_variants().items():
        # Each checksum already covers the entire key and the local record.
        if (
            v["checksum"] == signature
            and key.startswith(v["sha256"] + ":")
            and v.get("key", key) == key
        ):
            return expected()[tid]
    return signature


@lru_cache(maxsize=1)
def release() -> tuple[str, dict[str, dict]]:
    if public_base():
        return "public-base-v1", {}
    doc = parse(Path(__file__).with_name("reviewed_table_updates.json").read_bytes())
    if doc.get("format") != 1 or not doc.get("version") or not doc.get("updates"):
        raise ValueError("缺少有效的校订升级说明")
    updates = {}
    for patch in doc["updates"]:
        old = patch["before"]
        if (
            not re.fullmatch("[0-9a-f]{64}", old)
            or old in updates
            or old in expected().values()
            or patch["after"] != expected()[patch["table_id"]]
            or not patch["changes"]
        ):
            raise ValueError("校订升级与本版本摘要清单不一致")
        updates[old] = patch
    return doc["version"], updates


def _apply(data: dict, changes: list[dict]) -> dict:
    new = copy.deepcopy(data)
    seen = set()
    for change in changes:
        path, value = change["path"], change["value"]
        if not isinstance(path, list) or not isinstance(value, str) or not value.strip():
            raise ValueError("校注增量无效")
        # Numerical cells, warnings, row numbers and usage restrictions are not
        # editable through arbitrary JSON paths. Only reviewed text leaves qualify.
        if path in (["note"], ["usage"]):
            parent = new
        elif (
            len(path) == 3
            and path[0] == "cautions"
            and type(path[1]) is int
            and path[1] >= 0
            and path[2] == "note"
        ):
            parent = new["cautions"][path[1]]
        else:
            raise ValueError("仅允许修改已审核的文字校注")
        if tuple(path) in seen or not isinstance(parent.get(path[-1]), str):
            raise ValueError("原校注不存在或更新重复")
        seen.add(tuple(path))
        parent[path[-1]] = value
    return new


def checked_record(key: str, record: dict, required: str | None = None) -> dict:
    """Return the original or a verified copy. Never mutate the shared read cache."""
    old = record["checksum"]
    if checksum(key, record["data"]) != old:
        raise ValueError("原校订记录校验失败")
    public = public_base()
    if public and old in public["old_checksums"]:
        raise ValueError(
            "公开基础版不含旧校订转换数据，未覆盖原记录。请在具备对应校订的旧版环境完成升级并核验后，再导入本人有权使用的最新版备份。"
        )
    if old != required:
        patch = release()[1].get(old)
        if patch:
            updated = _apply(record["data"], patch["changes"])
            if checksum(key, updated) != patch["after"]:
                raise ValueError("增量回放结果与发布摘要不符")
            record = dict(record, data=updated, checksum=patch["after"])
    if required and record["checksum"] != required:
        raise ValueError("校订记录与当前版本不符")
    return record
