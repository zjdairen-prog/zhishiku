"""Run MCP -> HTTP -> FastAPI -> report workflow in memory, without a live index."""

from contextlib import asynccontextmanager
from functools import partial
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from occupational_health.api.main import create_app
from occupational_health.core.config import Settings
from occupational_health.core.errors import ApiError
from occupational_health.core.security import MemoryAuthStore, PrincipalData
from occupational_health.domain.enums import ActorType, UserRole
from occupational_health.mcp import server
from occupational_health.services.audit.service import MemoryAuditService
from occupational_health.services.reporting.catalog import assess_version
from rag_eval.client import McpClient
from tests.conftest import StubHealthChecker, StubRateLimiter

AS_OF = "2026-01-01"
FACTS = "现场记录第3页，机械制造企业位于南京市。检修岗位噪声明显，工人每天工作10小时，已配耳塞。"
EXTRA = {
    "id": "extra_log",
    "topic": "测试用记录",
    "query": "检修岗位测试记录",
    "trigger": "检修岗位",
    "standards": ["GBZ/T 9999"],
}
PROJECT = {
    "project_facts": FACTS,
    "report_type": "现状评价",
    "as_of": AS_OF,
    "extra_checks": [EXTRA],
}
# Synthetic identifier and text, with no numerical exposure recommendation.
NUMBER = "GBZ/T 9999-2025"
QUOTE = "示例条款要求保存测试记录。"
CHUNK = uuid4()


class Services:
    """Only storage, index, credentials and quotas are simulated."""

    def __init__(self):
        self.key = str(uuid4())
        self.keys = []
        self.searches = []
        self.reads = []
        self.principal = PrincipalData(
            uuid4(), "evaluation-test", ActorType.API_CLIENT, UserRole.SERVICE, ["search:read"]
        )

    def authenticate(self, key):
        self.keys.append(key)
        if key != self.key:
            raise ApiError(401, "UNAUTHORIZED", "测试密钥无效")
        return self.principal

    def limit_for(self, client_id):
        assert client_id == self.principal.id
        return 100

    def list_categories(self):
        return []

    def _source(self, as_of):
        metadata = {
            "standard_no": NUMBER,
            "lifecycle_status": "current",
            "effective_date": "2025-12-01",
        }
        return {
            **metadata,
            "chunk_id": str(CHUNK),
            "id": str(CHUNK),
            "document_name": "测试专用原件.pdf",
            "kind": "text",
            "block_type": "text",
            "text": "4.2 " + QUOTE + "\n4.3 本段为另一项测试条款。",
            "page_start": 3,
            "page_end": 4,
            "version_check": assess_version(metadata, as_of),
        }

    def search(self, principal, query, mode, top_k, filters, include_raw):
        assert principal is self.principal and include_raw is False
        self.searches.append((query, filters["as_of"]))
        items = [self._source(filters["as_of"])] if query == EXTRA["query"] else []
        return {"items": items, "total": len(items), "degraded": False, "mode": mode}

    def get_chunk(self, chunk_id, as_of):
        assert isinstance(chunk_id, UUID)
        self.reads.append((chunk_id, as_of))
        if chunk_id != CHUNK:
            raise ApiError(404, "NOT_FOUND", "片段失效")
        return self._source(as_of)


@asynccontextmanager
async def stack(monkeypatch):
    services = Services()
    monkeypatch.setenv("OH_MCP_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv("OH_API_TOKEN", "must-not-use-fallback")
    app = create_app(
        settings=Settings(_env_file=None),
        auth_store=MemoryAuthStore(),
        audit_service=MemoryAuditService(),
        health_checker=StubHealthChecker(),
        rate_limiter=StubRateLimiter(),
        document_service=services,
        retrieval_service=services,
        chunk_review_service=services,
        api_client_service=services,
    )
    transport = httpx.ASGITransport(app=app)
    # Keep the production request builder and auth headers. Replace only its network hop.
    monkeypatch.setattr(server, "API_BASE", "http://testserver/api/v1")
    monkeypatch.setattr(
        server,
        "httpx",
        SimpleNamespace(
            AsyncClient=partial(httpx.AsyncClient, transport=transport), HTTPError=httpx.HTTPError
        ),
    )
    client = McpClient(
        "http://testserver", services.key, transport=transport, max_retries=0, timeout=10
    )
    async with app.router.lifespan_context(app):
        yield client, services, transport


async def call(client, name, **arguments):
    result = await client.call_tool(name, arguments)
    assert result.ok, (result.error, result.message)
    return result.data


@pytest.mark.asyncio
async def test_search_hint_then_collect_all_pages_without_skipping_unmatched_items(monkeypatch):
    async with stack(monkeypatch) as (client, services, _):
        tools = await client.list_tools()
        assert tools.ok and {"prepare_evaluation", "review_evaluation"} <= set(tools.data["tools"])
        catalog = await call(client, "list_standard_requirements", keyword="家具", as_of=AS_OF)
        assert catalog["total"] == 5 and catalog["unique_numbered"] == 536
        assert {r["row"] for r in catalog["items"]} == {248, 259, 264, 337, 355}
        query = FACTS + "请判断防护是否合格，撰写现状评价报告。"
        hit = await call(client, "search_knowledge", query=query, as_of=AS_OF)
        assert hit["results"] == []
        assert "prepare_evaluation" in hit["evaluation_plan"]["next_action"]
        ids = {i["id"] for i in hit["evaluation_plan"]["items"]}
        assert {"noise_limit", "noise_method", "extended_shift"} <= ids
        assert services.searches == [(query, AS_OF)]

        plan = await call(client, "prepare_evaluation", **PROJECT, batch_size=0)
        assert plan["searched_ids"] == [] and len(services.searches) == 1
        expected = [item["id"] for item in plan["items"]]
        assert plan["total"] == len(expected) > 2 and expected[-1] == EXTRA["id"]
        seen = []
        for offset in range(0, len(expected), 2):
            page = await call(client, "prepare_evaluation", **PROJECT, offset=offset, batch_size=2)
            assert page["searched_ids"] == expected[offset : offset + 2]
            searched = [item for item in page["items"] if "evidence" in item]
            assert [item["id"] for item in searched] == page["searched_ids"]
            seen.extend(page["searched_ids"])
            assert page["next_offset"] == (len(seen) if len(seen) < len(expected) else None)
            for item in searched:
                if item["id"] == "ppe":
                    decision = item["evidence"]
                    assert decision["state"] == "review" and not decision["sources"]
                    assert (
                        decision["permission_required"]
                        and decision["reference_only"]["standard"] == "GB 39800.1-2020"
                    )
                elif item["id"] == EXTRA["id"]:
                    assert item["evidence"]["sources"][0]["pages"] == "3-4"
                else:
                    assert item["evidence"]["state"] == "review"
        assert seen == expected
        open_items = [item for item in plan["items"] if item["id"] != "ppe"]
        assert len(open_items) == len(expected) - 1
        assert services.searches[1:] == [(item["query"], AS_OF) for item in open_items]
        for invalid_args in ({"offset": len(seen) + 1}, {"batch_size": 6}):
            invalid = await client.call_tool("prepare_evaluation", {**PROJECT, **invalid_args})
            assert not invalid.ok and invalid.status == 400
        assert len(services.searches) == len(open_items) + 1
        lookup = await call(client, "search_knowledge", query=EXTRA["query"], as_of=AS_OF)
        assert not lookup.get("evaluation_plan")
        assert lookup["results"][0]["version_check"]["status"] == "eligible"
        assert set(services.keys) == {services.key}


@pytest.mark.asyncio
async def test_review_reopens_published_chunk_checks_pages_date_and_missing_work(monkeypatch):
    async with stack(monkeypatch) as (client, services, _):
        chunk = await call(client, "get_chunk", chunk_id=str(CHUNK), as_of=AS_OF)
        assert QUOTE in chunk["text"] and chunk["version_check"]["status"] == "eligible"
        citation = {
            "chunk_id": chunk["chunk_id"],
            "standard_no": chunk["standard_no"],
            "pages": chunk["pages"],
            "locator": "4.2",
            "quote": QUOTE,
        }
        finding = {
            "item_id": EXTRA["id"],
            "fact": "检修岗位噪声明显",
            "fact_source": "现场记录第3页",
            "comparison": "检修岗位有现场记录，仍需核对测试记录",
            "conclusion": "补充测试记录",
            "citations": [citation],
        }
        review = await call(client, "review_evaluation", **PROJECT, findings=[finding])
        assert review["stage"] == "incomplete"
        assert "noise_limit" in review["outstanding_ids"]
        assert review["counts"]["missing"] == review["total"] - 1
        assert review["items"][-1]["state"] == "traceable"
        assert services.reads == [(CHUNK, AS_OF), (CHUNK, AS_OF)]

        for changes, expected in [
            ({"pages": "3"}, "页"),
            ({"locator": "4.3"}, "条款"),
            ({"standard_no": "GBZ/T 9999-2007"}, "版次"),
            ({"quote": "此处替换为原件不存在的摘录。"}, "摘录"),
            ({"chunk_id": str(uuid4())}, "片段"),
        ]:
            changed = dict(finding, citations=[{**citation, **changes}])
            data = await call(client, "review_evaluation", **PROJECT, findings=[changed])
            last = data["items"][-1]
            assert last["state"] == "review"
            assert any(expected in s for s in last["citations"][0]["issues"])
        earlier = dict(PROJECT, as_of="2025-11-30")
        data = await call(client, "review_evaluation", **earlier, findings=[finding])
        assert services.reads[-1] == (CHUNK, earlier["as_of"])
        assert any("尚未实施" in s for s in data["items"][-1]["issues"])
        invented = dict(finding, fact="已完成全部测试")
        invalid = await call(client, "review_evaluation", **PROJECT, findings=[invented])
        assert any("项目事实" in s for s in invalid["items"][-1]["issues"])
        assert set(services.keys) == {services.key}


@pytest.mark.asyncio
async def test_bearer_required_for_both_tools_and_raw_is_never_allowed(monkeypatch):
    async with stack(monkeypatch) as (_, services, transport):
        denied = McpClient("http://testserver", "invalid", transport=transport, max_retries=0)
        for tool, params in (
            ("prepare_evaluation", PROJECT),
            ("review_evaluation", dict(PROJECT, findings=[])),
        ):
            rejected = await denied.call_tool(tool, params)
            assert not rejected.ok and rejected.status == 401
        assert services.keys == ["invalid", "invalid"]
        monkeypatch.setattr(denied, "_headers", lambda: {})
        unsigned = await denied.call_tool("prepare_evaluation", PROJECT)
        assert unsigned.status == 401 and not unsigned.ok
        assert services.keys == ["invalid", "invalid"]
        async with httpx.AsyncClient(
            base_url="http://testserver/api/v1/",
            transport=transport,
            headers={"Authorization": f"Bearer {services.key}"},
        ) as api:
            response = await api.post("search", json={"query": FACTS, "include_raw": True})
            assert response.status_code == 403
            for path in ("search/evaluation", "search/review"):
                response = await api.post(path, json={**PROJECT, "include_raw": True})
                assert response.status_code == 400 and response.json()["code"] == "VALIDATION_ERROR"
        assert not services.searches and not services.reads


@pytest.mark.asyncio
async def test_invalid_date_is_never_substituted_by_today(monkeypatch):
    async with stack(monkeypatch) as (client, services, _):
        invalid = dict(PROJECT, as_of="2026-02-30")
        result = await client.call_tool(
            "search_knowledge", dict(query=FACTS, as_of=invalid["as_of"])
        )
        assert not result.ok and result.status == 400
        plan = await call(client, "prepare_evaluation", **invalid, batch_size=0)
        review = await call(client, "review_evaluation", **invalid, findings=[])
        for report in (plan, review):
            assert report["as_of"] == ""
            assert any("基准日" in s for s in report["missing_inputs"])
        assert review["stage"] == "incomplete"
        assert not services.searches and not services.reads


@pytest.mark.asyncio
async def test_materials_through_mcp_and_http_keep_sites_and_jobs_separate(monkeypatch):
    materials = [
        {
            "name": "现场调查.tsv",
            "segments": [
                {"locator": "第2行", "text": "车间：织布车间；岗位：上料；危害因素：噪声"},
                {"locator": "第3行", "text": "车间：纺纱车间；岗位：上料；危害因素：噪声"},
            ],
        }
    ]
    payload = {"materials": materials, "report_type": "现状评价", "as_of": AS_OF}
    async with stack(monkeypatch) as (client, services, _):
        plan = await call(client, "prepare_evaluation", **payload, batch_size=0)
        jobs = plan["project_analysis"]["jobs"]
        assert len(jobs) == 2
        idx = next(n for n, it in enumerate(plan["items"]) if it["id"] == "noise_limit")
        page = await call(client, "prepare_evaluation", **payload, batch_size=1, offset=idx)
        assert page["items"][idx]["job_ids"] == [j["id"] for j in jobs]
        assert len(page["items"][idx]["job_assessments"]) == 2
        assert all("车间" not in q and "上料" not in q for q, _ in services.searches)
        result = await call(
            client,
            "review_evaluation",
            **payload,
            findings=[{"item_id": "noise_limit", "job_id": jobs[0]["id"], "status": "pending"}],
        )
        states = [t["state"] for t in result["items"] if t["item_id"] == "noise_limit"]
        assert states == ["pending", "missing"] and result["stage"] == "incomplete"


@pytest.mark.asyncio
async def test_review_many_jobs_batches_without_losing_omissions(monkeypatch):
    materials = [
        {
            "name": "现场调查.tsv",
            "segments": [
                {
                    "locator": f"第{n}行",
                    "text": f"车间：机加工车间；岗位：车床{n}；危害因素：噪声；工艺：切割",
                }
                for n in range(1, 27)
            ],
        }
    ]
    project = dict(materials=materials, report_type="现状评价", as_of="2026-12-25")
    async with stack(monkeypatch) as (client, services, _):
        plan = await call(client, "prepare_evaluation", **project, batch_size=0)
        findings = [
            dict(item_id=it["id"], job_id=k, status="pending")
            for it in plan["items"]
            for k in it["job_ids"] or [""]
        ]
        assert len(findings) > 161
        findings.pop(24)
        result = await call(client, "review_evaluation", **project, findings=findings)
        assert result["counts"] == {"pending": len(findings), "missing": 1}
        assert result["stage"] == "incomplete"
        assert len(services.keys) == 3
