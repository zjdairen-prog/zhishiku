"""把语料目录里的原件逐个上传到知识库，等处理完（需要时自动“确认切分”），写 doc_map.json；
另有子命令给 MCP 建 API 密钥。

    # 上传（可中断，重跑会跳过已完成的文件）
    .venv\\Scripts\\python.exe -X utf8 -m rag_eval.ingest upload ^
        --corpus D:\\职业健康知识库原件 --base-url http://127.0.0.1:58000 ^
        --login admin --password-file 密码.txt --doc-map runs\\doc_map.json

    # 刷新 doc_map 里各文件的处理状态
    .venv\\Scripts\\python.exe -X utf8 -m rag_eval.ingest status --doc-map runs\\doc_map.json ...

    # 给 MCP 建 API 密钥（密钥只写进 --key-file，不在屏幕上显示）
    .venv\\Scripts\\python.exe -X utf8 -m rag_eval.ingest create-key ^
        --base-url http://127.0.0.1:58000 --login admin --password-file 密码.txt ^
        --key-file runs\\mcp_key.txt

接口（以仓库代码为准）：
- 上传 POST /api/v1/documents（multipart：file，可选 title、tags、chunk_mode…；需要管理员），
  返回 {document_id, version_id, job_id, duplicate, status}；
  同一文件（sha256 相同）再传返回 duplicate=true。
- 任务 GET /api/v1/jobs/{job_id} → status：queued/parsing/pending_confirmation/embedding/
  completed/partial_success/failed/cancelled。
- 服务端默认 require_chunk_confirmation=true：切分完停在 pending_confirmation，
  要 POST /api/v1/jobs/{job_id}/confirm 才会向量化入库。
- 页数、片段数：GET /api/v1/documents/{id}/quality-report（page_count、chunk_count）。
- 建密钥：POST /api/v1/access/clients {name, scopes, rate_limit_per_minute, upload_limit_per_minute}
  返回里带一次性明文 key；同名已存在时 409，可加 --rotate 换新密钥（旧密钥立即作废）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from rag_eval.client import ApiClient, CallRecord, read_secret

SUPPORTED = {".pdf", ".md", ".docx", ".txt"}
DEFAULT_SUFFIXES = {".pdf", ".md", ".docx"}
TERMINAL_JOB = {"completed", "partial_success", "failed", "cancelled"}
DONE = {"completed", "partial_success", "exists"}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _say(message: str) -> None:
    print(message, flush=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def corpus_files(corpus: Path, suffixes: set[str], only: list[str] | None = None) -> list[Path]:
    files = sorted(
        (
            entry
            for entry in corpus.iterdir()
            if entry.is_file() and entry.suffix.lower() in suffixes
        ),
        key=lambda entry: entry.name,
    )
    if only:
        wanted = set(only)
        missing = wanted - {entry.name for entry in files}
        if missing:
            raise SystemExit(f"语料目录里没有这些文件：{'、'.join(sorted(missing))}")
        files = [entry for entry in files if entry.name in wanted]
    return files


class DocMap:
    """doc_map.json：文件名 → document_id、状态、页数、片段数、耗时、错误。每次变化立即落盘。"""

    def __init__(self, path: Path, base_url: str, corpus: str | None) -> None:
        self.path = path
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
        else:
            self.data = {"documents": {}}
        self.data.setdefault("documents", {})
        self.data["base_url"] = base_url
        if corpus:
            self.data["corpus_dir"] = corpus

    @property
    def documents(self) -> dict[str, dict]:
        return self.data["documents"]

    def update(self, name: str, **fields: Any) -> dict:
        entry = self.documents.setdefault(name, {"file": name})
        entry.update(fields)
        self.save()
        return entry

    def save(self) -> None:
        self.data["updated_at"] = _now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)


def make_client(args: argparse.Namespace, *, timeout: float = 120.0) -> ApiClient:
    api_key = read_secret(getattr(args, "api_key_file", None), "OH_EVAL_API_KEY")
    password = read_secret(getattr(args, "password_file", None), "OH_EVAL_PASSWORD")
    if args.login and password:
        return ApiClient(
            args.base_url, login=args.login, password=password, timeout=timeout, max_retries=3
        )
    if api_key:
        return ApiClient(args.base_url, api_key=api_key, timeout=timeout, max_retries=3)
    raise SystemExit(
        "需要 --login 加 --password-file（管理员），或 --api-key-file（带 documents:write 的密钥）"
    )


def _login_or_exit(client: ApiClient) -> None:
    record = client.login()
    if not record.ok:
        raise SystemExit(
            f"登录失败：{record.error} {record.message or ''}"
            "（连续输错 5 次密码账号会被锁 15 分钟）"
        )


def server_documents_by_sha(client: ApiClient) -> dict[str, dict]:
    """服务端已有文档：当前版本的 content_sha256 → 文档信息（只有已发布过的文档才有当前版本）。"""
    found: dict[str, dict] = {}
    page = 1
    while True:
        record = client.list_documents(page=page, page_size=100)
        if not record.ok or not isinstance(record.data, dict):
            break
        for document in record.data.get("items") or []:
            version = document.get("current_version") or {}
            digest = version.get("content_sha256")
            if digest:
                found[digest] = document
        meta = record.data.get("meta") or {}
        if page >= int(meta.get("total_pages") or 1):
            break
        page += 1
    return found


def _counts(
    client: ApiClient, document_id: str | None, job_id: str | None
) -> tuple[int | None, int | None]:
    pages = chunks = None
    if document_id:
        report = client.quality_report(document_id)
        if report.ok and isinstance(report.data, dict):
            pages, chunks = report.data.get("page_count"), report.data.get("chunk_count")
    if chunks is None and job_id:
        listing = client.job_chunks(job_id)
        if listing.ok and isinstance(listing.data, dict):
            chunks = len(listing.data.get("items") or [])
            pages = pages or (listing.data.get("job") or {}).get("total_pages")
    return pages, chunks


class Tracker:
    """一个正在处理的文件。"""

    def __init__(self, name: str, path: Path, started: float) -> None:
        self.name = name
        self.path = path
        self.started = started
        self.job_id: str | None = None
        self.document_id: str | None = None
        self.confirmed = False
        self.last_status: str | None = None


def _start(
    client: ApiClient,
    doc_map: DocMap,
    path: Path,
    args: argparse.Namespace,
    existing: dict[str, dict],
) -> Tracker | None:
    name = path.name
    digest = sha256_file(path)
    entry = doc_map.documents.get(name) or {}
    if entry.get("status") in DONE and entry.get("sha256") == digest and not args.recheck:
        _say(f"  跳过（doc_map 里已完成）：{name}")
        return None
    started = time.perf_counter()
    server_doc = existing.get(digest)
    if server_doc and server_doc.get("status") == "searchable":
        pages, chunks = _counts(client, server_doc.get("id"), None)
        doc_map.update(
            name,
            sha256=digest,
            size_bytes=path.stat().st_size,
            document_id=server_doc.get("id"),
            title=server_doc.get("title"),
            duplicate=True,
            status="exists",
            document_status=server_doc.get("status"),
            pages=pages,
            chunks=chunks,
            error=None,
            finished_at=_now(),
        )
        _say(f"  已存在（同一文件已入库，跳过上传）：{name}")
        return None
    doc_map.update(
        name,
        sha256=digest,
        size_bytes=path.stat().st_size,
        status="uploading",
        started_at=_now(),
        error=None,
    )
    record = client.upload(path, chunk_mode=args.chunk_mode)
    if not record.ok or not isinstance(record.data, dict):
        doc_map.update(
            name,
            status="error",
            error=_error_text(record),
            elapsed_s=round(time.perf_counter() - started, 1),
            finished_at=_now(),
        )
        _say(f"  上传失败：{name}：{_error_text(record)}")
        return None
    data = record.data
    tracker = Tracker(name, path, started)
    tracker.document_id = data.get("document_id")
    tracker.job_id = data.get("job_id")
    doc_map.update(
        name,
        document_id=tracker.document_id,
        version_id=data.get("version_id"),
        job_id=tracker.job_id,
        duplicate=bool(data.get("duplicate")),
        status="processing",
        job_status=data.get("status"),
    )
    _say(f"  已上传{'（服务端判定为重复文件）' if data.get('duplicate') else ''}：{name}")
    if not tracker.job_id:
        _finish(
            client,
            doc_map,
            tracker,
            "exists" if data.get("duplicate") else "error",
            None if data.get("duplicate") else "服务端没有返回任务编号",
        )
        return None
    return tracker


def _error_text(record: CallRecord) -> str:
    return f"{record.error or ''} {record.message or ''}".strip()[:300]


def _finish(
    client: ApiClient, doc_map: DocMap, tracker: Tracker, status: str, error: str | None
) -> None:
    pages, chunks = _counts(client, tracker.document_id, tracker.job_id)
    document_status = None
    if tracker.document_id:
        document = client.get_document(tracker.document_id)
        if document.ok and isinstance(document.data, dict):
            document_status = document.data.get("status")
    doc_map.update(
        tracker.name,
        status=status,
        job_status=tracker.last_status,
        document_status=document_status,
        pages=pages,
        chunks=chunks,
        confirmed=tracker.confirmed,
        error=error,
        elapsed_s=round(time.perf_counter() - tracker.started, 1),
        finished_at=_now(),
    )
    _say(
        f"  完成：{tracker.name} → {status}（页数 {pages}，片段 {chunks}）"
        + (f"：{error}" if error else "")
    )


def _poll(client: ApiClient, doc_map: DocMap, tracker: Tracker, args: argparse.Namespace) -> bool:
    """查一次任务状态；处理完返回 True。"""
    assert tracker.job_id is not None
    record = client.get_job(tracker.job_id)
    if not record.ok or not isinstance(record.data, dict):
        doc_map.update(tracker.name, last_poll_error=_error_text(record))
        return False
    job = record.data
    status = job.get("status")
    if status != tracker.last_status:
        _say(
            f"  {tracker.name}：{status}"
            f"（{job.get('processed_pages')}/{job.get('total_pages')} 页）"
        )
    tracker.last_status = status
    doc_map.update(tracker.name, job_status=status, last_poll_error=None)
    if status == "pending_confirmation":
        if args.no_confirm:
            _finish(
                client, doc_map, tracker, "pending_confirmation", "切分待人工确认（--no-confirm）"
            )
            return True
        if not tracker.confirmed:
            confirm = client.confirm_job(tracker.job_id)
            if confirm.ok:
                tracker.confirmed = True
                _say(
                    f"  已确认切分：{tracker.name}"
                    f"（{(confirm.data or {}).get('chunk_count')} 个片段）"
                )
            elif confirm.status == 409:
                tracker.confirmed = True  # 已被确认过或状态已变，继续等
            else:
                doc_map.update(tracker.name, last_poll_error=f"确认失败：{_error_text(confirm)}")
        return False
    if status in TERMINAL_JOB:
        error = None
        if status in {"failed", "cancelled", "partial_success"} and job.get("error"):
            error = f"{job['error'].get('code')} {job['error'].get('message')}"
        _finish(client, doc_map, tracker, status, error)
        return True
    if time.perf_counter() - tracker.started > args.job_timeout:
        _finish(
            client, doc_map, tracker, "timeout", f"超过 {args.job_timeout} 秒仍未处理完（{status}）"
        )
        return True
    return False


def cmd_upload(args: argparse.Namespace) -> int:
    corpus = Path(args.corpus)
    suffixes = {
        suffix.lower() if suffix.startswith(".") else f".{suffix.lower()}"
        for suffix in args.suffixes
    }
    unsupported = suffixes - SUPPORTED
    if unsupported:
        raise SystemExit(f"服务端不支持这些格式：{'、'.join(sorted(unsupported))}")
    files = corpus_files(corpus, suffixes, args.only)
    doc_map = DocMap(Path(args.doc_map), args.base_url, str(corpus))
    client = make_client(args, timeout=args.upload_timeout)
    _login_or_exit(client)
    existing = server_documents_by_sha(client)
    _say(f"语料 {len(files)} 个文件；服务端已有可检索文档 {len(existing)} 份。")
    pending = list(files)
    in_flight: list[Tracker] = []
    try:
        while pending or in_flight:
            while pending and len(in_flight) < max(1, args.parallel):
                tracker = _start(client, doc_map, pending.pop(0), args, existing)
                if tracker is not None:
                    in_flight.append(tracker)
            if not in_flight:
                continue
            time.sleep(max(1.0, args.poll))
            in_flight = [
                tracker for tracker in in_flight if not _poll(client, doc_map, tracker, args)
            ]
    except KeyboardInterrupt:
        _say("已中断；doc_map 已保存，重跑同一命令会跳过已完成的文件、继续等未完成的。")
        return 130
    finally:
        client.close()
    return _summary(doc_map)


def _summary(doc_map: DocMap) -> int:
    documents = doc_map.documents
    by_status: dict[str, int] = {}
    for entry in documents.values():
        by_status[str(entry.get("status"))] = by_status.get(str(entry.get("status")), 0) + 1
    pages = sum(int(entry.get("pages") or 0) for entry in documents.values())
    chunks = sum(int(entry.get("chunks") or 0) for entry in documents.values())
    _say(
        f"\n汇总：{json.dumps(by_status, ensure_ascii=False)}；页数合计 {pages}，片段合计 {chunks}"
    )
    _say(f"doc_map：{doc_map.path.resolve()}")
    problems = [name for name, entry in documents.items() if entry.get("status") not in DONE]
    for name in problems:
        entry = documents[name]
        _say(f"  未完成：{name}：{entry.get('status')} {entry.get('error') or ''}")
    return 0 if not problems else 1


def cmd_status(args: argparse.Namespace) -> int:
    doc_map = DocMap(Path(args.doc_map), args.base_url, None)
    client = make_client(args)
    _login_or_exit(client)
    try:
        for name, entry in doc_map.documents.items():
            job_id = entry.get("job_id")
            if job_id and entry.get("status") not in DONE:
                record = client.get_job(job_id)
                if record.ok and isinstance(record.data, dict):
                    status = record.data.get("status")
                    fields: dict[str, Any] = {"job_status": status}
                    if status in TERMINAL_JOB:
                        fields["status"] = status
                    doc_map.update(name, **fields)
            if entry.get("document_id"):
                pages, chunks = _counts(client, entry.get("document_id"), job_id)
                document = client.get_document(entry["document_id"])
                doc_map.update(
                    name,
                    pages=pages,
                    chunks=chunks,
                    document_status=(document.data or {}).get("status") if document.ok else None,
                )
    finally:
        client.close()
    return _summary(doc_map)


def cmd_create_key(args: argparse.Namespace) -> int:
    key_file = Path(args.key_file)
    if key_file.exists() and not args.force:
        raise SystemExit(f"{key_file} 已存在；不想覆盖就换个 --key-file，确认覆盖加 --force")
    scopes = [scope.strip() for scope in args.scopes.split(",") if scope.strip()]
    client = make_client(args)
    _login_or_exit(client)
    try:
        record = client.create_client(args.name, scopes, args.rpm, args.upload_rpm)
        client_id = (record.data or {}).get("id") if isinstance(record.data, dict) else None
        if not record.ok and record.status == 409:
            if not args.rotate:
                raise SystemExit(
                    f"接入方“{args.name}”已存在。换一个 --name；或加 --rotate 给它换新密钥"
                    "（旧密钥会立即作废，正在用旧密钥的地方会失效）。"
                )
            listing = client.list_clients()
            matches = [
                item
                for item in (listing.data or [])
                if isinstance(item, dict) and item.get("name") == args.name
            ]
            if not matches:
                raise SystemExit(f"找不到接入方“{args.name}”")
            client_id = matches[0]["id"]
            record = client.rotate_key(client_id)
        if not record.ok or not isinstance(record.data, dict) or not record.data.get("key"):
            raise SystemExit(f"建密钥失败：{_error_text(record)}")
        key = str(record.data["key"])
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_text(key, encoding="ascii")
        data = record.data
        _say(
            f"已建好接入方：{data.get('name')}（id {client_id or data.get('id')}），"
            f"权限 {','.join(data.get('scopes') or [])}，"
            f"每分钟 {data.get('rate_limit_per_minute')} 次。"
        )
        _say(f"密钥已写入：{key_file.resolve()}（屏幕上不显示；请勿提交到代码仓库或发给别人）")
    finally:
        client.close()
    return 0


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-url", default="http://127.0.0.1:58000")
    parser.add_argument("--login", help="管理员账号")
    parser.add_argument("--password-file", help="存管理员密码的文本文件")
    parser.add_argument("--api-key-file", help="或者：带 documents:write 权限的 API 密钥文件")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m rag_eval.ingest", description="评测语料入库与建密钥"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    upload = sub.add_parser("upload", help="上传语料目录里的原件并等待处理完成")
    _common(upload)
    upload.add_argument("--corpus", required=True, help="原件目录（只读）")
    upload.add_argument("--doc-map", required=True, help="输出的 doc_map.json")
    upload.add_argument(
        "--suffixes", nargs="+", default=sorted(DEFAULT_SUFFIXES), help="要上传的扩展名"
    )
    upload.add_argument("--only", nargs="+", help="只传这些文件名")
    upload.add_argument("--parallel", type=int, default=2, help="同时在处理中的文件数（默认 2）")
    upload.add_argument("--poll", type=float, default=10.0, help="查询任务状态的间隔秒数")
    upload.add_argument("--job-timeout", type=float, default=10800.0, help="单个文件最长等待秒数")
    upload.add_argument("--upload-timeout", type=float, default=600.0, help="单次上传请求超时秒数")
    upload.add_argument("--chunk-mode", help="切分方式（默认用服务端默认 parent_child）")
    upload.add_argument("--no-confirm", action="store_true", help="不自动确认切分（留给人工确认）")
    upload.add_argument("--recheck", action="store_true", help="doc_map 里已完成的也重新核对一遍")
    upload.set_defaults(func=cmd_upload)

    status = sub.add_parser("status", help="刷新 doc_map 里各文件的处理状态")
    _common(status)
    status.add_argument("--doc-map", required=True)
    status.set_defaults(func=cmd_status)

    key = sub.add_parser("create-key", help="给 MCP/评测建 API 密钥（只写入文件，不显示）")
    _common(key)
    key.add_argument("--key-file", required=True, help="密钥写到这个文件")
    key.add_argument("--name", default="rag-eval", help="接入方名称（默认 rag-eval）")
    key.add_argument("--scopes", default="search:read", help="权限，逗号分隔（默认 search:read）")
    key.add_argument(
        "--rpm", type=int, default=600, help="每分钟调用上限（默认 600，服务端上限 6000）"
    )
    key.add_argument("--upload-rpm", type=int, default=0, help="每分钟上传上限（默认 0）")
    key.add_argument(
        "--rotate", action="store_true", help="同名接入方已存在时，换新密钥（旧密钥作废）"
    )
    key.add_argument("--force", action="store_true", help="允许覆盖已有的密钥文件")
    key.set_defaults(func=cmd_create_key)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
