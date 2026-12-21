"""访问知识库的两条路：HTTP 检索接口（ApiClient）和 MCP 工具（McpClient）。

两者都只做有限次重试（默认 2 次，指数退避、遵守 Retry-After，单次等待最多 30 秒），
每次调用都记录耗时、HTTP 状态、错误类别，供成绩单里的“稳定性”统计。

鉴权：

- ApiClient：管理员账号登录（POST /api/v1/auth/login，拿 oh_session 会话），或 Bearer API 密钥。
  会话 cookie 在服务端默认带 Secure 标记，httpx 不会在 http:// 上自动回传，所以这里自己
  从 Set-Cookie 取出令牌、每次请求显式带上；会话过期（401）时自动重新登录一次。
- McpClient：只能用 Bearer API 密钥（MCP 入口有 BearerGuard，没有密钥直接 401）。

密钥和密码只放在内存里，不写日志、不写结果文件。
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
USER_AGENT = "rag-eval/1.0 (occupational-health knowledge base evaluator)"


@dataclass
class CallRecord:
    interface: str
    operation: str
    ok: bool = False
    status: int | None = None
    error: str | None = None
    message: str | None = None
    data: Any = None
    latency_ms: float | None = None
    elapsed_ms: float = 0.0
    attempts: int = 0
    retried_errors: list[str] = field(default_factory=list)
    request_id: str | None = None

    def to_dict(self, *, include_data: bool = True) -> dict:
        payload = asdict(self)
        if not include_data:
            payload.pop("data", None)
        return payload


class Pacer:
    """简单限速：两次请求之间至少间隔 60/rpm 秒（rpm=0 表示不限）。HTTP 与 MCP 可共用一个。"""

    def __init__(self, rpm: float = 0) -> None:
        self.interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._next = 0.0
        self._lock = threading.Lock()

    def _reserve(self) -> float:
        with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.interval
            return wait

    def wait(self) -> None:
        if self.interval:
            delay = self._reserve()
            if delay:
                time.sleep(delay)

    async def wait_async(self) -> None:
        if self.interval:
            delay = self._reserve()
            if delay:
                await asyncio.sleep(delay)


def _retry_after(response: httpx.Response | None) -> float | None:
    if response is None:
        return None
    value = response.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _backoff(attempt: int, base: float, cap: float, hint: float | None) -> float:
    if hint is not None:
        return max(0.0, min(cap, hint))
    return max(0.0, min(cap, base * (2**attempt)))


_COOKIE_RE = re.compile(r"(?:^|[;,]\s*)oh_session=([^;,\s]+)")


def _session_token(response: httpx.Response) -> str | None:
    token = response.cookies.get("oh_session")
    if token:
        return token
    for header in response.headers.get_list("set-cookie"):
        match = _COOKIE_RE.search(header)
        if match:
            return match.group(1)
    return None


def _api_base(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/mcp"):
        base = base[: -len("/mcp")]
    return base if base.endswith("/api/v1") else f"{base}/api/v1"


def _site_base(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    for suffix in ("/api/v1", "/mcp"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return base


class ApiClient:
    """同步 HTTP 客户端（ingest 与 run 共用）。"""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        login: str | None = None,
        password: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 2,
        backoff: float = 1.0,
        max_backoff: float = 30.0,
        pacer: Pacer | None = None,
        transport: httpx.BaseTransport | None = None,
        verify: bool = True,
    ) -> None:
        if not api_key and not (login and password):
            raise ValueError("需要 API 密钥，或者管理员账号 + 密码")
        self.base_url = _site_base(base_url)
        self.api_base = _api_base(base_url)
        self.api_key = api_key
        self.login_name = login
        self._password = password
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff = backoff
        self.max_backoff = max_backoff
        self.pacer = pacer or Pacer(0)
        self._session: str | None = None
        # 登录被拒（账号或密码错）后不再自动重试：服务端连续错 5 次会锁号 15 分钟。
        self._login_blocked: str | None = None
        self._client = httpx.Client(
            base_url=self.api_base,
            timeout=httpx.Timeout(timeout),
            transport=transport,
            verify=verify,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
        )

    # -- 生命周期 ---------------------------------------------------------
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def auth_mode(self) -> str:
        return "api_key" if self.api_key else "login"

    def _auth_headers(self) -> dict[str, str]:
        if self.api_key:
            return {"Authorization": f"Bearer {self.api_key}"}
        if self._session:
            return {"Cookie": f"oh_session={self._session}"}
        return {}

    # -- 登录 -------------------------------------------------------------
    def login(self) -> CallRecord:
        record = CallRecord("api", "login")
        if self.api_key:
            record.ok = True
            return record
        if self._login_blocked:
            record.error, record.message = "login_blocked", self._login_blocked
            return record
        started = time.perf_counter()
        try:
            response = self._client.post(
                "/auth/login",
                json={"login_name": self.login_name, "password": self._password},
            )
        except httpx.HTTPError as exc:
            record.error, record.message = _transport_error(exc)
            record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            record.attempts = 1
            return record
        record.attempts = 1
        record.status = response.status_code
        record.latency_ms = record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        payload = _json(response)
        if response.status_code != 200:
            record.error = f"http_{response.status_code}"
            record.message = (payload or {}).get("message") if isinstance(payload, dict) else None
            if response.status_code in {401, 403}:
                reason = record.message or record.error
                self._login_blocked = f"登录被拒（{reason}），已停止自动重新登录，避免账号被锁"
            return record
        token = _session_token(response)
        if not token:
            record.error, record.message = "login_no_cookie", "登录成功但响应里没有 oh_session 会话"
            return record
        self._session = token
        record.ok = True
        record.data = (payload or {}).get("data") if isinstance(payload, dict) else None
        return record

    def ensure_auth(self) -> CallRecord | None:
        if self.api_key or self._session:
            return None
        record = self.login()
        return None if record.ok else record

    # -- 通用请求 ---------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        *,
        operation: str,
        json_body: Any = None,
        params: dict | None = None,
        files_factory: Callable[[], dict] | None = None,
        data: dict | None = None,
        timeout: float | None = None,
        retries: int | None = None,
    ) -> CallRecord:
        record = CallRecord("api", operation)
        failure = self.ensure_auth()
        if failure is not None:
            failure.operation = operation
            return failure
        max_retries = self.max_retries if retries is None else max(0, retries)
        started = time.perf_counter()
        relogged = False
        attempt = 0
        while True:
            self.pacer.wait()
            record.attempts += 1
            response: httpx.Response | None = None
            opened: list[Any] = []
            attempt_started = time.perf_counter()
            try:
                files = None
                if files_factory is not None:
                    files = files_factory()
                    opened = [value[1] for value in files.values() if isinstance(value, tuple)]
                response = self._client.request(
                    method,
                    path,
                    json=json_body,
                    params=params,
                    files=files,
                    data=data,
                    headers=self._auth_headers(),
                    timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT,
                )
            except httpx.HTTPError as exc:
                error, message = _transport_error(exc)
                retryable = True
            finally:
                for handle in opened:
                    close = getattr(handle, "close", None)
                    if close:
                        close()
            record.latency_ms = round((time.perf_counter() - attempt_started) * 1000, 1)
            if response is not None:
                record.status = response.status_code
                payload = _json(response)
                envelope = payload if isinstance(payload, dict) else {}
                record.request_id = envelope.get("request_id") or response.headers.get(
                    "x-request-id"
                )
                if (
                    response.status_code == 401
                    and not self.api_key
                    and not relogged
                    and operation != "login"
                ):
                    relogged = True
                    self._session = None
                    login = self.login()
                    if login.ok:
                        continue  # 会话过期，重新登录后重发（不计入重试次数）
                if 200 <= response.status_code < 300:
                    if payload is None:
                        error, message, retryable = "invalid_response", "响应不是 JSON", True
                    else:
                        record.ok = True
                        record.error = None
                        record.message = None
                        record.data = envelope.get("data", payload)
                        record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
                        return record
                else:
                    error = (
                        "rate_limited"
                        if response.status_code == 429
                        else f"http_{response.status_code}"
                    )
                    code = envelope.get("code")
                    message = (
                        " ".join(str(part) for part in (code, envelope.get("message")) if part)
                        or response.reason_phrase
                    )
                    retryable = response.status_code in RETRYABLE_STATUS
                    if isinstance(envelope.get("data"), (dict, list)):
                        record.data = envelope.get("data")
            record.error, record.message = error, message
            if retryable and attempt < max_retries:
                record.retried_errors.append(error)
                time.sleep(
                    _backoff(attempt, self.backoff, self.max_backoff, _retry_after(response))
                )
                attempt += 1
                continue
            record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            return record

    # -- 具体接口 ---------------------------------------------------------
    def health(self) -> CallRecord:
        record = CallRecord("api", "health")
        started = time.perf_counter()
        try:
            response = self._client.get("/health")
        except httpx.HTTPError as exc:
            record.error, record.message = _transport_error(exc)
            return record
        record.attempts = 1
        record.status = response.status_code
        record.latency_ms = record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        payload = _json(response)
        record.data = payload.get("data") if isinstance(payload, dict) else None
        record.ok = response.status_code == 200
        if not record.ok:
            record.error = f"http_{response.status_code}"
        return record

    def search(
        self,
        query: str,
        *,
        mode: str = "hybrid",
        top_k: int = 5,
        filters: dict | None = None,
    ) -> CallRecord:
        body = {"query": query, "mode": mode, "top_k": int(top_k), "filters": dict(filters or {})}
        return self.request("POST", "/search", operation="search", json_body=body)

    def categories(self) -> CallRecord:
        return self.request("GET", "/categories", operation="categories")

    def list_documents(self, page: int = 1, page_size: int = 100) -> CallRecord:
        return self.request(
            "GET",
            "/documents",
            operation="list_documents",
            params={"page": page, "page_size": page_size, "sort": "-created_at"},
        )

    def get_document(self, document_id: str) -> CallRecord:
        return self.request("GET", f"/documents/{document_id}", operation="get_document")

    def quality_report(self, document_id: str) -> CallRecord:
        return self.request(
            "GET", f"/documents/{document_id}/quality-report", operation="quality_report", retries=0
        )

    def get_job(self, job_id: str) -> CallRecord:
        return self.request("GET", f"/jobs/{job_id}", operation="get_job")

    def job_chunks(self, job_id: str) -> CallRecord:
        return self.request("GET", f"/jobs/{job_id}/chunks", operation="job_chunks")

    def confirm_job(self, job_id: str) -> CallRecord:
        # 确认会入队向量化任务；服务端在任务不处于“待确认”时返回 409，因此重试是安全的。
        return self.request("POST", f"/jobs/{job_id}/confirm", operation="confirm_job")

    def retry_job(self, job_id: str) -> CallRecord:
        return self.request("POST", f"/jobs/{job_id}/retry", operation="retry_job", retries=0)

    def upload(
        self,
        path: str | Path,
        *,
        title: str | None = None,
        chunk_mode: str | None = None,
        tags: str | None = None,
        timeout: float = 600.0,
    ) -> CallRecord:
        file_path = Path(path)
        content_type = {
            ".pdf": "application/pdf",
            ".md": "text/markdown",
            ".txt": "text/plain",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }.get(file_path.suffix.lower(), "application/octet-stream")
        form: dict[str, str] = {}
        if title:
            form["title"] = title
        if chunk_mode:
            form["chunk_mode"] = chunk_mode
        if tags:
            form["tags"] = tags

        def files() -> dict:
            return {"file": (file_path.name, file_path.open("rb"), content_type)}

        # 同一文件重复上传会被服务端按 sha256 识别为重复，所以超时后重传是安全的。
        return self.request(
            "POST",
            "/documents",
            operation="upload",
            files_factory=files,
            data=form or None,
            timeout=timeout,
        )

    def list_clients(self) -> CallRecord:
        return self.request("GET", "/access/clients", operation="list_clients")

    def create_client(
        self,
        name: str,
        scopes: list[str],
        rate_limit_per_minute: int,
        upload_limit_per_minute: int = 0,
    ) -> CallRecord:
        body = {
            "name": name,
            "scopes": scopes,
            "rate_limit_per_minute": rate_limit_per_minute,
            "upload_limit_per_minute": upload_limit_per_minute,
        }
        return self.request(
            "POST", "/access/clients", operation="create_client", json_body=body, retries=0
        )

    def rotate_key(self, client_id: str) -> CallRecord:
        return self.request(
            "POST", f"/access/clients/{client_id}/keys", operation="rotate_key", retries=0
        )


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _transport_error(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout", f"{type(exc).__name__}"
    if isinstance(exc, httpx.HTTPError):
        return "connect_error", f"{type(exc).__name__}: {exc}"[:300]
    return "exception", f"{type(exc).__name__}: {exc}"[:300]


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------


def _leaf_exception(exc: BaseException) -> BaseException:
    """anyio 任务组会把异常包进 ExceptionGroup，这里取出最里面有意义的那个。"""
    current: BaseException = exc
    while isinstance(current, BaseExceptionGroup) and current.exceptions:
        preferred = [
            item
            for item in current.exceptions
            if not isinstance(item, (asyncio.CancelledError, GeneratorExit))
        ]
        current = (preferred or list(current.exceptions))[0]
    return current


def classify_exception(exc: BaseException) -> tuple[str, int | None, bool, str]:
    """→ (错误类别, HTTP 状态, 是否值得重试, 说明)"""
    leaf = _leaf_exception(exc)
    if isinstance(leaf, httpx.HTTPStatusError):
        status = leaf.response.status_code
        code = "rate_limited" if status == 429 else f"http_{status}"
        message = "MCP 鉴权失败（API 密钥无效、过期或缺失）" if status == 401 else str(leaf)[:300]
        return code, status, status in RETRYABLE_STATUS, message
    if isinstance(leaf, (httpx.TimeoutException, TimeoutError)):
        return "timeout", None, True, type(leaf).__name__
    if isinstance(leaf, httpx.TransportError):
        return "connect_error", None, True, f"{type(leaf).__name__}: {leaf}"[:300]
    name = type(leaf).__name__
    if name == "McpError":
        return "mcp_error", None, True, str(leaf)[:300]
    return "exception", None, False, f"{name}: {leaf}"[:300]


def parse_tool_result(result: Any) -> tuple[Any, str | None, str | None]:
    """MCP CallToolResult → (返回的字典, 错误类别, 说明)。

    search_knowledge 的返回注解是 dict，FastMCP 不生成结构化输出，返回内容是
    一段 JSON 文本（TextContent）；兼容将来改成 structuredContent 的情况。
    工具内部出错时（如后端 401/429）返回 {"error": ..., "message": ...}，不抛异常。
    """
    texts = [
        getattr(block, "text", "")
        for block in (getattr(result, "content", None) or [])
        if getattr(block, "type", "") == "text"
    ]
    if getattr(result, "isError", False):
        return None, "tool_exception", "".join(texts)[:500]
    payload = getattr(result, "structuredContent", None)
    if (
        isinstance(payload, dict)
        and set(payload) == {"result"}
        and isinstance(payload["result"], dict)
    ):
        payload = payload["result"]
    if not isinstance(payload, dict):
        joined = "".join(texts)
        try:
            payload = json.loads(joined)
        except ValueError:
            return None, "invalid_response", joined[:300]
    if isinstance(payload, dict) and payload.get("error") and "results" not in payload:
        return (
            payload,
            f"tool_error:{payload.get('error')}",
            str(payload.get("message") or "")[:300],
        )
    return payload, None, None


def _tool_error_retryable(error: str | None, payload: Any) -> bool:
    if not error or not error.startswith("tool_error:"):
        return False
    code = error.split(":", 1)[1]
    if code in {"rate_limited", "backend_unavailable"}:
        return True
    status = payload.get("status") if isinstance(payload, dict) else None
    return code == "backend_error" and (status is None or int(status) >= 500)


@asynccontextmanager
async def _mcp_streams(
    url: str, http_client: httpx.AsyncClient, headers: dict, read_seconds: float
):
    try:
        from mcp.client.streamable_http import streamable_http_client
    except ImportError:  # mcp < 1.24 只有旧名字
        streamable_http_client = None
    if streamable_http_client is not None:
        async with streamable_http_client(
            url, http_client=http_client, terminate_on_close=False
        ) as streams:
            yield streams
        return
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(
        url, headers=headers, timeout=read_seconds, terminate_on_close=False
    ) as streams:
        yield streams


class McpClient:
    """异步 MCP 客户端：每次调用新建一个 MCP 会话（服务端是无状态 HTTP），出错互不影响。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 60.0,
        max_retries: int = 2,
        backoff: float = 1.0,
        max_backoff: float = 30.0,
        rate_limit_wait: float = 10.0,
        pacer: Pacer | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("MCP 需要 API 密钥（Bearer）")
        self.url = f"{_site_base(base_url)}/mcp/"
        self._api_key = api_key
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff = backoff
        self.max_backoff = max_backoff
        self.rate_limit_wait = rate_limit_wait
        self.pacer = pacer or Pacer(0)
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}", "User-Agent": USER_AGENT}

    def _http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers=self._headers(),
            timeout=httpx.Timeout(self.timeout, read=self.timeout),
            transport=self._transport,
            follow_redirects=False,
        )

    async def _call_once(self, name: str, arguments: dict) -> tuple[Any, float]:
        from mcp import ClientSession

        read_timeout = timedelta(seconds=self.timeout)
        async with self._http_client() as http_client:
            async with _mcp_streams(
                self.url, http_client, self._headers(), self.timeout
            ) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(
                    read_stream, write_stream, read_timeout_seconds=read_timeout
                ) as session:
                    await session.initialize()
                    started = time.perf_counter()
                    if name == "__list_tools__":
                        listed = await session.list_tools()
                        result: Any = {"tools": [tool.name for tool in listed.tools]}
                    else:
                        result = await session.call_tool(
                            name, arguments, read_timeout_seconds=read_timeout
                        )
                    latency = round((time.perf_counter() - started) * 1000, 1)
        return result, latency

    async def call_tool(
        self, name: str, arguments: dict, *, operation: str | None = None
    ) -> CallRecord:
        record = CallRecord("mcp", operation or name)
        started = time.perf_counter()
        attempt = 0
        while True:
            await self.pacer.wait_async()
            record.attempts += 1
            hint: float | None = None
            try:
                raw, latency = await asyncio.wait_for(
                    self._call_once(name, arguments), timeout=self.timeout * 2 + 10
                )
                record.latency_ms = latency
                if name == "__list_tools__":
                    payload, error, message = raw, None, None
                else:
                    payload, error, message = parse_tool_result(raw)
                record.status = 200
                retryable = error in {"invalid_response"} or _tool_error_retryable(error, payload)
                if error and error.endswith(":rate_limited"):
                    hint = self.rate_limit_wait
                if isinstance(payload, dict) and isinstance(payload.get("status"), int) and error:
                    record.status = payload["status"]
            except Exception as exc:  # noqa: BLE001 - 分类后记入稳定性统计
                payload = None
                error, status, retryable, message = classify_exception(exc)
                record.status = status
                record.latency_ms = round((time.perf_counter() - started) * 1000, 1)
                if status == 429:
                    hint = self.rate_limit_wait
            record.data = payload
            if not error:
                record.ok = True
                record.error = record.message = None
                record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
                return record
            record.error, record.message = error, message
            if retryable and attempt < self.max_retries:
                record.retried_errors.append(error)
                await asyncio.sleep(_backoff(attempt, self.backoff, self.max_backoff, hint))
                attempt += 1
                continue
            record.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            return record

    async def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        mode: str = "hybrid",
        detail: str = "auto",
        **extra: Any,
    ) -> CallRecord:
        arguments = {"query": query, "mode": mode, "top_k": int(top_k), "detail": detail}
        arguments.update({key: value for key, value in extra.items() if value is not None})
        return await self.call_tool("search_knowledge", arguments, operation="search")

    async def list_tools(self) -> CallRecord:
        return await self.call_tool("__list_tools__", {}, operation="list_tools")


def read_secret(path: str | Path | None, env_name: str | None = None) -> str | None:
    """从文件读密钥/密码（去掉首尾空白和 BOM）；没给文件时读环境变量。不打印。"""
    import os

    if path:
        text = Path(path).read_text(encoding="utf-8-sig").strip()
        return text or None
    if env_name:
        value = os.environ.get(env_name, "").strip()
        return value or None
    return None
