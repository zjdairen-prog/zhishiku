"""Make a minimized private review transfer for a named, authorized recipient.

No public release path invokes this command. A ledger is a decision record,
not a legal permission. Keep actual licence documents outside the deliverable.
"""

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path
from occupational_health.services.retrieval.local_reviews import registry
from occupational_health.services.retrieval.table_updates import (
    expected,
    checked_record,
    manifest,
)
from occupational_health.services.retrieval.table_corrections import _decode


def grants():
    return dict(
        recipient="",
        approved=False,
        scope="private-transfer",
        records=[
            dict(
                id=tid,
                sha256=r["key"][:64],
                pages=r["pages"],
                channel=r["mode"],
                approved=False,
                permission_reference="",
                valid_until="",
            )
            for tid, r in registry().items()
        ],
    )


def select_records(storage, ledger, today):
    if (
        ledger.get("scope") != "private-transfer"
        or ledger.get("approved") is not True
        or not ledger.get("recipient", "").strip()
    ):
        raise ValueError("必须先核实接收单位及逐条许可范围")
    source = manifest((storage / "reviewed_tables.json").read_bytes())["tables"]
    result = {}
    seen = set()
    verified = set()
    for row in ledger["records"]:
        tid = row["id"]
        if tid in seen or tid not in registry():
            raise ValueError("清单含重复或未知记录")
        seen.add(tid)
        if row.get("approved") is not True:
            continue
        rec = registry()[tid]
        key = rec["key"]
        h = key[:64]
        if (
            row["sha256"] != h
            or row["pages"] != rec["pages"]
            or not row["permission_reference"].strip()
            or date.fromisoformat(row["valid_until"]) < today
        ):
            raise ValueError("许可已过期、缺少许可依据，或登记的原件和页码不符")
        if h not in verified:
            pdf = storage / "objects" / h[:2] / (h + ".pdf")
            if storage.resolve() not in pdf.resolve().parents:
                raise ValueError("原件路径异常")
            with pdf.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != h:
                    raise ValueError("原件身份不匹配")
            verified.add(h)
        v = checked_record(key, source[key], expected()[tid])
        _decode(v["data"])
        result[key] = {"checksum": v["checksum"], "data": v["data"]}
    if not result:
        raise ValueError("没有经授权的记录，禁止生成空包")
    return {"format": 1, "tables": result}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("checklist", "export"))
    p.add_argument("--storage", type=Path)
    p.add_argument("--approval", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.out.exists() or a.out.suffix.lower() != ".json":
        p.error("请选择未使用的 JSON 文件名")
    if a.action == "checklist":
        data = grants()
    else:
        if not a.approval or not a.storage:
            p.error("须指定私有存储和经逐条确认的许可清单")
        data = select_records(
            a.storage, json.loads(a.approval.read_bytes()), date.today()
        )
    with a.out.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("仅供授权接收方使用。请通过受保护的渠道单独交付，禁止上传至公共发行目录。")


if __name__ == "__main__":
    main()
