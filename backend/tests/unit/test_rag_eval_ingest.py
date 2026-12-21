"""rag_eval.ingest：上传→待确认→自动确认→完成→doc_map；重跑跳过；建密钥只写文件不显示。"""

from __future__ import annotations

import json

import httpx
import pytest
from rag_eval_samples import work_dir

import rag_eval.ingest as ingest_module
from rag_eval.client import ApiClient


def envelope(data=None, code: str = "OK", message: str = "success") -> dict:
    return {"code": code, "message": message, "data": data, "request_id": "req"}


class FakeServer:
    """按仓库路由的真实路径和返回字段模拟服务端。"""

    def __init__(self) -> None:
        self.uploads: list[str] = []
        self.confirmed: list[str] = []
        self.polls: dict[str, int] = {}
        self.created_clients: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if path == "/auth/login":
            return httpx.Response(
                200,
                headers={"Set-Cookie": "oh_session=tok; HttpOnly; Path=/; Secure"},
                json=envelope({"role": "admin"}),
            )
        assert request.headers.get("cookie") == "oh_session=tok"
        if path == "/documents" and request.method == "GET":
            meta = {"page": 1, "page_size": 100, "total": 0, "total_pages": 0}
            return httpx.Response(200, json=envelope({"items": [], "meta": meta}))
        if path == "/documents" and request.method == "POST":
            body = request.read().decode("utf-8", errors="ignore")
            name = "a.pdf" if 'filename="a.pdf"' in body else "b.md"
            self.uploads.append(name)
            job = f"job-{name}"
            return httpx.Response(
                200,
                json=envelope(
                    {
                        "document_id": f"doc-{name}",
                        "version_id": "v1",
                        "job_id": job,
                        "duplicate": False,
                        "status": "queued",
                    }
                ),
            )
        if path.startswith("/jobs/") and path.endswith("/confirm"):
            job = path.split("/")[2]
            self.confirmed.append(job)
            return httpx.Response(
                200, json=envelope({"job_id": job, "status": "embedding", "chunk_count": 7})
            )
        if path.startswith("/jobs/"):
            job = path.split("/")[2]
            self.polls[job] = self.polls.get(job, 0) + 1
            status = "parsing"
            if job in self.confirmed:
                status = "completed"
            elif self.polls[job] >= 2:
                status = "pending_confirmation"
            return httpx.Response(
                200,
                json=envelope(
                    {
                        "id": job,
                        "status": status,
                        "processed_pages": 3,
                        "total_pages": 3,
                        "error": None,
                    }
                ),
            )
        if path.endswith("/quality-report"):
            return httpx.Response(200, json=envelope({"page_count": 3, "chunk_count": 7}))
        if path.startswith("/documents/"):
            return httpx.Response(200, json=envelope({"id": "x", "status": "searchable"}))
        if path == "/access/clients" and request.method == "POST":
            payload = json.loads(request.content)
            self.created_clients.append(payload)
            detail = {
                "id": "client-1",
                "name": payload["name"],
                "scopes": payload["scopes"],
                "rate_limit_per_minute": payload["rate_limit_per_minute"],
                "key": "oh_SECRET_VALUE_123",
            }
            return httpx.Response(200, json=envelope(detail))
        return httpx.Response(404, json=envelope(None, "NOT_FOUND", path))


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    fake = FakeServer()

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(fake)
        kwargs["backoff"] = 0
        return ApiClient(*args, **kwargs)

    monkeypatch.setattr(ingest_module, "ApiClient", factory)
    monkeypatch.setattr(ingest_module.time, "sleep", lambda _seconds: None)
    return fake


def test_upload_confirm_and_resume(server: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    with work_dir() as folder:
        corpus = folder / "corpus"
        corpus.mkdir()
        (corpus / "a.pdf").write_bytes(b"%PDF-1.4 fake")
        (corpus / "b.md").write_text("# 标题\n正文", encoding="utf-8")
        (corpus / "00-说明.txt").write_text("说明", encoding="utf-8")
        password = folder / "pw.txt"
        password.write_text("secret-pw", encoding="utf-8")
        doc_map = folder / "doc_map.json"
        argv = [
            "upload",
            "--base-url", "http://kb.local",
            "--login", "admin",
            "--password-file", str(password),
            "--corpus", str(corpus),
            "--doc-map", str(doc_map),
        ]  # fmt: skip
        assert ingest_module.main(argv) == 0
        data = json.loads(doc_map.read_text(encoding="utf-8"))["documents"]
        assert set(data) == {"a.pdf", "b.md"}  # 说明 txt 默认不传
        entry = data["a.pdf"]
        assert entry["status"] == "completed" and entry["confirmed"] is True
        assert entry["document_id"] == "doc-a.pdf" and entry["job_id"] == "job-a.pdf"
        assert entry["pages"] == 3 and entry["chunks"] == 7 and entry["elapsed_s"] >= 0
        assert sorted(server.confirmed) == ["job-a.pdf", "job-b.md"]
        assert "secret-pw" not in capsys.readouterr().out
        # 重跑：doc_map 里已完成且 sha256 未变的文件直接跳过
        assert ingest_module.main(argv) == 0
        assert server.uploads.count("a.pdf") == 1
        assert "跳过（doc_map 里已完成）" in capsys.readouterr().out


def test_create_key_writes_file_only(
    server: FakeServer, capsys: pytest.CaptureFixture[str]
) -> None:
    with work_dir() as folder:
        password = folder / "pw.txt"
        password.write_text("secret-pw", encoding="utf-8")
        key_file = folder / "keys" / "mcp_key.txt"
        argv = [
            "create-key",
            "--base-url", "http://kb.local",
            "--login", "admin",
            "--password-file", str(password),
            "--key-file", str(key_file),
        ]  # fmt: skip
        assert ingest_module.main(argv) == 0
        assert key_file.read_text(encoding="ascii") == "oh_SECRET_VALUE_123"
        output = capsys.readouterr().out
        assert "oh_SECRET_VALUE_123" not in output and "已建好接入方" in output
        assert server.created_clients[0]["scopes"] == ["search:read"]
        assert server.created_clients[0]["rate_limit_per_minute"] == 600
        with pytest.raises(SystemExit, match="已存在"):
            ingest_module.main(argv)  # 不覆盖已有密钥文件
