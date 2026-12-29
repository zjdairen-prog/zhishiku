"""Offline check, migration and rollback of local table annotations."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from occupational_health.core.config import get_settings
from occupational_health.services.retrieval.table_corrections import _decode, _pdf_matches
from occupational_health.services.retrieval.table_updates import (
    checked_record,
    expected,
    manifest,
    logical_digest,
    parse,
    release,
)

FILE = "reviewed_tables.json"
LIMIT = 64 * 1024 * 1024
KEY = re.compile(r"([a-f0-9]{64}):[1-9]\d*:[1-9]\d*:[a-f0-9]{64}")


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path):
    if path.is_symlink():
        raise ValueError("请使用实际校订文件，不能替换符号链接")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > LIMIT:
        raise ValueError("校订文件类型异常或过大")
    return path.read_bytes()


def inspect(raw: bytes | None, root: Path, *, complete=False, verify_pdfs=False):
    """Verify the entire input before any write. Preserve local extras and metadata."""
    tracked = set(expected().values())
    version, _ = release()
    doc = manifest(raw) if raw is not None else {"tables": {}}
    matched = set()
    checked = set()
    pending = 0
    for key, record in doc["tables"].items():
        parts = KEY.fullmatch(key)
        if not parts:
            raise ValueError("校订数据的页段或来源键异常")
        updated = checked_record(key, record)
        _decode(updated["data"])
        if updated is not record:
            pending += 1
            doc["tables"][key] = updated
        signature = logical_digest(key, updated["checksum"])
        if signature in tracked:
            matched.add(signature)
        digest = parts[1]
        if verify_pdfs and digest not in checked:
            pdf = (root / "objects" / digest[:2] / (digest + ".pdf")).resolve()
            if root.resolve() not in pdf.parents or not _pdf_matches(pdf, digest):
                raise ValueError("原件摘要不匹配，请核实 PDF 备份")
            checked.add(digest)
    missing = len(tracked - matched)
    if complete and missing:
        raise ValueError(f"缺少 {missing} 个已登记的校订记录，完整库校验未通过")
    state = (
        "absent"
        if raw is None
        else "partial"
        if missing
        else "compatible"
        if pending
        else "current"
    )
    report = dict(
        version=version,
        state=state,
        records=len(doc["tables"]),
        registered=len(tracked),
        matched=len(matched),
        pending=pending,
        missing=missing,
        custom=len(doc["tables"]) - len(matched),
        pdfs_checked=len(checked),
    )
    if not pending:
        return report, raw
    text = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if b"\r\n" in raw:
        text = text.replace("\n", "\r\n")
    result = text.encode()
    if len(result) > LIMIT or manifest(result) != doc:
        raise ValueError("校订增量写入前复核失败")
    return report, result


@contextmanager
def _lock(root):
    path = root / ".reviewed_tables.lock"
    try:
        handle = path.open("xb")
    except FileExistsError as exc:
        raise ValueError("校订升级正在运行或上次锁未清理，请先检查其他进程") from exc
    try:
        with handle:
            yield
    finally:
        path.unlink(missing_ok=True)


def _unpack(archive):
    with ZipFile(archive) as z:
        if sorted(z.namelist()) != sorted([FILE, "receipt.json"]):
            raise ValueError("备份成员不匹配")
        if z.getinfo(FILE).file_size > LIMIT or z.getinfo("receipt.json").file_size > 4096:
            raise ValueError("备份超出预计大小")
        meta = parse(z.read("receipt.json"))
        raw = z.read(FILE)
    if (
        meta.get("format") != 1
        or _hash(raw) != meta["before"]
        or not re.fullmatch("[a-f0-9]{64}", meta["after"])
    ):
        raise ValueError("备份摘要校验失败")
    return raw, meta


def _backup(root, old, new):
    folder = root / "reviewed_table_backups"
    if folder.is_symlink() or root not in folder.resolve().parents:
        raise ValueError("备份目录异常")
    folder.mkdir(mode=0o700, exist_ok=True)
    receipt = dict(format=1, version=release()[0], before=_hash(old), after=_hash(new))
    destination = folder / f"tables-{uuid4().hex}.zip"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with tmp.open("wb") as stream:
            with ZipFile(stream, "w") as z:
                z.writestr(FILE, old)
                z.writestr("receipt.json", json.dumps(receipt))
            stream.flush()
            os.fsync(stream.fileno())
        if _unpack(tmp) != (old, receipt):
            raise ValueError("备份与原文件不一致")
        os.replace(tmp, destination)
    finally:
        tmp.unlink(missing_ok=True)
    return destination


def _replace(path, old, new):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with tmp.open("wb") as stream:
            stream.write(new)
            stream.flush()
            os.fsync(stream.fileno())
        if tmp.read_bytes() != new or _read(path) != old:
            raise ValueError("写入前校验失败或文件已被修改，取消覆盖")
        os.replace(tmp, path)
        if _read(path) != new:
            raise ValueError("写入后校验失败，请检查备份")
    finally:
        tmp.unlink(missing_ok=True)


def run(root: Path, action="check", *, archive=None, complete=False, verify_pdfs=False):
    root = root.resolve()
    path = root / FILE
    if action not in {"check", "backup", "apply", "restore"}:
        raise ValueError("未知操作")
    if action == "restore" and archive is None:
        raise ValueError("恢复操作需指定 --archive")
    if action != "restore" and archive:
        raise ValueError("--archive 仅用于恢复")
    options = dict(complete=complete, verify_pdfs=verify_pdfs)
    if action == "check" or (action == "apply" and not path.exists()):
        return inspect(_read(path), root, **options)[0]
    if action == "restore":
        restored, meta = _unpack(archive)
        status, _ = inspect(restored, root, **options)
        root.mkdir(parents=True, exist_ok=True)
    with _lock(root):
        raw = _read(path)
        if action == "restore":
            if raw == restored:
                return dict(status, restored=False)
            if raw is not None and _hash(raw) != meta["after"]:
                raise ValueError("现有文件与备份登记的升级结果不同，不能覆盖，请先在空目录恢复")
            _replace(path, raw, restored)
            return dict(status, restored=True)
        if raw is None:
            raise ValueError("未找到可备份的本地校订文件")
        status, target = inspect(raw, root, **options)
        if action == "backup":
            return dict(status, backup=str(_backup(root, raw, raw)))
        if not status["pending"]:
            return dict(status, updated=0)
        after, _ = inspect(target, root, **options)
        if after["pending"]:
            raise ValueError("升级未收敛，原文件未更改")
        backup = _backup(root, raw, target)
        _replace(path, raw, target)
        return dict(after, updated=status["pending"], backup=str(backup))


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查、备份、升级或恢复已核对的本地校注")
    parser.add_argument(
        "action", choices=("check", "apply", "backup", "restore"), nargs="?", default="check"
    )
    parser.add_argument("--root", type=Path, help="校订文件所在的 OH_STORAGE_ROOT")
    parser.add_argument("--archive", type=Path, help="本工具生成的校订备份包")
    parser.add_argument("--require-complete", action="store_true", help="要求包含全部已登记的校订")
    parser.add_argument("--verify-pdfs", action="store_true", help="附加核对校订涉及的原件")
    args = parser.parse_args(argv)
    try:
        result = run(
            args.root or get_settings().storage_root,
            args.action,
            archive=args.archive,
            complete=args.require_complete,
            verify_pdfs=args.verify_pdfs,
        )
    except (
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        OSError,
        BadZipFile,
        RuntimeError,
        OverflowError,
    ) as exc:
        parser.error(f"校订操作中止，请检查原件与备份。{exc}")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
