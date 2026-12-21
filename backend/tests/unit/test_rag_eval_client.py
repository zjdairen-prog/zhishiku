"""rag_eval.client：HTTP 检索接口客户端与 MCP 客户端（不连真实服务）。

- ApiClient 直接打仓库里真实的 FastAPI 应用（登录路由、Secure 会话 cookie、检索请求校验都是真的），
  检索服务换成返回固定数据的假实现。
- 重试、超时、限流用 httpx.MockTransport 模拟。
- McpClient 打仓库里真实的 MCP 服务（BearerGuard + FastMCP 无状态 HTTP），只把它访问后端的
  _request 换成假数据。
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolResult, TextContent
from rag_eval_samples import api_data, api_item, gbz21_table, golden

from occupational_health.api.main import create_app
from occupational_health.core.config import Settings
from occupational_health.core.security import MemoryAuthStore, PrincipalData
from occupational_health.domain.enums import ActorType, UserRole
from occupational_health.services.audit.service import MemoryAuditService
from rag_eval.client import (
    ApiClient,
    McpClient,
    classify_exception,
    parse_tool_result,
)
from rag_eval.matching import evaluate, results_from_api, results_from_mcp
from tests.conftest import StubHealthChecker, StubRateLimiter

BENZENE = dict(
    expect=[
        {"field": "PC-TWA", "value": "6", "unit": "mg/m³"},
        {"field": "PC-STEL", "value": "10", "unit": "mg/m³"},
    ]
)


class FakeRetrieval:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def search(self, principal, query, mode, top_k, filters, include_raw):
        self.calls.append({"query": query, "mode": mode, "top_k": top_k, "filters": filters})
        return api_data(api_item(table=gbz21_table(lead=None)))


class FakeApiClients:
    def limit_for(self, _client_id) -> int:
        return 600

    def authenticate(self, raw_key: str) -> PrincipalData:
        from occupational_health.core.errors import ApiError

        if raw_key != "good-key":
            raise ApiError(401, "API_KEY_EXPIRED", "密钥无效或过期")
        return PrincipalData(
            uuid.uuid4(), "rag-eval", ActorType.API_CLIENT, UserRole.SERVICE, ["search:read"]
        )


class StarletteBridge(httpx.BaseTransport):
    """把 httpx 的请求转给 starlette TestClient（它基于 httpx2），再把响应转回 httpx。

    TestClient 自己的 cookie 罐每次清空：会话 cookie 只能靠 ApiClient 显式带上，
    这样才能测到“Secure cookie 在 http:// 上不会被自动回传”的真实情况。
    """

    def __init__(self, test_client: TestClient) -> None:
        self.test_client = test_client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.test_client.cookies.clear()
        headers = [
            (name, value)
            for name, value in request.headers.multi_items()
            if name.lower() not in {"host", "content-length"}
        ]
        response = self.test_client.request(
            request.method, str(request.url), headers=headers, content=request.read()
        )
        return httpx.Response(
            response.status_code,
            headers=list(response.headers.multi_items()),
            content=response.content,
            request=request,
        )


@pytest.fixture
def real_app() -> tuple[httpx.BaseTransport, FakeRetrieval]:
    store = MemoryAuthStore()
    store.add_user("admin", "correct-horse-admin", UserRole.ADMIN)
    retrieval = FakeRetrieval()
    app = create_app(
        settings=Settings(
            _env_file=None,
            session_secret="test-only-secret-with-at-least-32-characters",
            cookie_secure=True,
        ),
        auth_store=store,
        audit_service=MemoryAuditService(),
        health_checker=StubHealthChecker(),
        document_service=object(),
        retrieval_service=retrieval,
        api_client_service=FakeApiClients(),
        rate_limiter=StubRateLimiter(),
    )
    test_client = TestClient(app, base_url="http://testserver")
    return StarletteBridge(test_client), retrieval


def test_login_session_cookie_and_search_against_real_app(real_app) -> None:
    transport, retrieval = real_app
    with ApiClient(
        "http://testserver",
        login="admin",
        password="correct-horse-admin",
        transport=transport,
        backoff=0,
    ) as client:
        assert client.health().ok
        login = client.login()
        assert login.ok and login.data["role"] == "admin"
        record = client.search("苯的PC-TWA和PC-STEL是多少", top_k=5)
    assert record.ok and record.status == 200 and record.request_id
    assert retrieval.calls[0]["top_k"] == 5 and retrieval.calls[0]["mode"] == "hybrid"
    outcome = evaluate(results_from_api(record.data), golden(**BENZENE))
    assert outcome["found_rank"] == 1


def test_wrong_password_and_api_key_mode(real_app) -> None:
    transport, _ = real_app
    bad = ApiClient("http://testserver", login="admin", password="wrong", transport=transport)
    record = bad.search("苯")
    assert not record.ok and record.error == "http_401"
    with ApiClient("http://testserver", api_key="good-key", transport=transport) as keyed:
        assert keyed.search("苯").ok
    with ApiClient("http://testserver", api_key="bad-key", transport=transport, backoff=0) as wrong:
        failed = wrong.search("苯")
        assert failed.error == "http_401" and failed.attempts == 1
        assert "API_KEY_EXPIRED" in failed.message


def test_server_rejects_top_k_above_limit(real_app) -> None:
    transport, _ = real_app
    with ApiClient("http://testserver", api_key="good-key", transport=transport) as client:
        record = client.search("苯", top_k=6)
    assert record.error == "http_400" and record.attempts == 1


def envelope(data=None, code: str = "OK", message: str = "success") -> dict:
    return {"code": code, "message": message, "data": data, "request_id": "req-1"}


def mock_client(handler, **kwargs) -> ApiClient:
    options = {"api_key": "k", "backoff": 0, "max_retries": 2}
    options.update(kwargs)
    return ApiClient("http://kb.local", transport=httpx.MockTransport(handler), **options)


def test_retry_on_5xx_then_success() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) < 3:
            return httpx.Response(
                503, json=envelope(None, "INDEX_UNAVAILABLE", "检索服务暂时不可用")
            )
        return httpx.Response(200, json=envelope(api_data()))

    record = mock_client(handler).search("苯", mode="keyword", top_k=3)
    assert record.ok and record.attempts == 3
    assert record.retried_errors == ["http_503", "http_503"]
    assert seen[0].headers["authorization"] == "Bearer k"
    assert seen[0].url.path == "/api/v1/search"
    assert json.loads(seen[0].content) == {
        "query": "苯",
        "mode": "keyword",
        "top_k": 3,
        "filters": {},
    }


def test_rate_limit_honours_retry_after_and_gives_up() -> None:
    count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        count["n"] += 1
        return httpx.Response(
            429, headers={"Retry-After": "0"}, json=envelope(None, "RATE_LIMITED", "请求过于频繁")
        )

    record = mock_client(handler).search("苯")
    assert not record.ok and record.error == "rate_limited" and count["n"] == 3
    assert record.retried_errors == ["rate_limited", "rate_limited"]


def test_client_errors_are_not_retried_and_timeouts_are() -> None:
    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=envelope(None, "VALIDATION_ERROR", "请求参数不符合要求"))

    record = mock_client(bad_request).search("苯")
    assert record.attempts == 1 and record.error == "http_400"
    assert "VALIDATION_ERROR" in record.message

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    record = mock_client(slow, max_retries=1).search("苯")
    assert record.error == "timeout" and record.attempts == 2

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert mock_client(refused, max_retries=0).search("苯").error == "connect_error"


def test_secure_cookie_over_http_and_relogin_after_expiry() -> None:
    state = {"logins": 0, "expired_once": False}
    cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/login"):
            state["logins"] += 1
            token = f"tok{state['logins']}"
            return httpx.Response(
                200,
                headers={
                    "Set-Cookie": f"oh_session={token}; HttpOnly; Path=/; SameSite=strict; Secure"
                },
                json=envelope({"role": "admin"}),
            )
        cookies.append(request.headers.get("cookie"))
        if not state["expired_once"]:
            state["expired_once"] = True
            return httpx.Response(401, json=envelope(None, "SESSION_EXPIRED", "会话已过期"))
        return httpx.Response(200, json=envelope(api_data()))

    client = mock_client(handler, api_key=None, login="admin", password="pw")
    record = client.search("苯")
    assert record.ok and state["logins"] == 2
    assert cookies == ["oh_session=tok1", "oh_session=tok2"]


def test_parse_tool_result_variants() -> None:
    payload = {"results": [], "total": 0, "query": "苯"}
    text = CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))], isError=False
    )
    assert parse_tool_result(text) == (payload, None, None)
    wrapped = CallToolResult(content=[], structuredContent={"result": payload}, isError=False)
    assert parse_tool_result(wrapped)[0] == payload
    failure = CallToolResult(content=[TextContent(type="text", text="boom")], isError=True)
    assert parse_tool_result(failure) == (None, "tool_exception", "boom")
    limited = {"error": "rate_limited", "status": 429, "message": "该接入方已超出每分钟调用额度"}
    tool_error = CallToolResult(content=[TextContent(type="text", text=json.dumps(limited))])
    data, error, message = parse_tool_result(tool_error)
    assert error == "tool_error:rate_limited" and "额度" in message and data["status"] == 429
    garbage = CallToolResult(content=[TextContent(type="text", text="not json")])
    assert parse_tool_result(garbage)[1] == "invalid_response"


def test_classify_exception_unwraps_groups() -> None:
    request = httpx.Request("POST", "http://kb.local/mcp/")
    unauthorized = httpx.HTTPStatusError(
        "401", request=request, response=httpx.Response(401, request=request)
    )
    code, status, retryable, message = classify_exception(
        BaseExceptionGroup("tg", [ExceptionGroup("inner", [unauthorized])])
    )
    assert (code, status, retryable) == ("http_401", 401, False) and "API 密钥" in message
    assert classify_exception(TimeoutError())[:3] == ("timeout", None, True)
    assert classify_exception(httpx.ConnectError("x"))[0] == "connect_error"
    assert classify_exception(ValueError("x"))[2] is False


@pytest.fixture
def mcp_backend(monkeypatch: pytest.MonkeyPatch):
    import occupational_health.mcp.server as server_module

    calls: list[tuple] = []

    async def fake_request(method, path, token, body=None):
        calls.append((method, path, token, body))
        if path == "/categories":
            return [], None
        return api_data(api_item(table=gbz21_table(lead=None))), None

    monkeypatch.setattr(server_module, "_request", fake_request)
    return server_module, calls


async def test_mcp_client_against_real_mcp_server(mcp_backend) -> None:
    from starlette.applications import Starlette
    from starlette.routing import Mount

    server_module, calls = mcp_backend
    guard, sessions = server_module.mcp_app()
    app = Starlette(routes=[Mount("/mcp", app=guard)])
    async with sessions.run():
        client = McpClient(
            "http://testserver",
            "test-key",
            transport=httpx.ASGITransport(app=app),
            backoff=0,
            max_retries=0,
            timeout=20,
        )
        tools = await client.list_tools()
        assert tools.ok and "search_knowledge" in tools.data["tools"]
        full = await client.search("苯的PC-TWA和PC-STEL是多少", detail="full")
        brief = await client.search("苯的PC-TWA和PC-STEL是多少", detail="brief")

        no_key = McpClient("http://testserver", "x", transport=httpx.ASGITransport(app=app))
        no_key._headers = lambda: {}  # 模拟没带 Authorization
        rejected = await no_key.search("苯")
    assert full.ok and full.data["detail"]["effective"] == "full"
    search_calls = [call for call in calls if call[1] == "/search"]
    assert search_calls[0][2] == "test-key"  # Bearer 原样透传给后端
    assert search_calls[0][3]["top_k"] == 5
    found = evaluate(results_from_mcp(full.data), golden(**BENZENE))
    assert found["found_rank"] == 1
    assert brief.ok and brief.data["results"][0]["table_preview"]["row_window"] is True
    assert not rejected.ok and rejected.error == "http_401" and rejected.attempts == 1


def test_rejected_login_is_not_retried_to_avoid_account_lock() -> None:
    logins = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/login"):
            logins["n"] += 1
            return httpx.Response(401, json=envelope(None, "UNAUTHORIZED", "账号或密码错误"))
        return httpx.Response(401, json=envelope(None, "UNAUTHORIZED", "请先登录"))

    client = mock_client(handler, api_key=None, login="admin", password="wrong")
    first, second = client.search("苯"), client.search("苯")
    assert first.error == "http_401" and second.error == "login_blocked"
    assert logins["n"] == 1
