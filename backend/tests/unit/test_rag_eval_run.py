"""rag_eval.run 端到端。

在线流程（HTTP、MCP 都换成假的传输层）→ 成绩单；再用 raw.jsonl 离线复算并对比基线。
"""

from __future__ import annotations

import json

import httpx
import pytest
from mcp.types import CallToolResult, TextContent
from rag_eval_samples import (
    BACKEND,
    api_data,
    api_item,
    cell,
    gbz21_table,
    mcp_payload,
    mcp_result_from_api,
    table_payload,
    work_dir,
)

import rag_eval.run as run_module
from rag_eval.client import ApiClient, McpClient

SAMPLE = BACKEND / "rag_eval" / "examples" / "golden_sample.jsonl"


def amendment_item() -> dict:
    header = [
        cell("序号", 2),
        cell("中文名", 2),
        cell("英文名", 2),
        cell("化学文摘号CAS号", 2),
        cell("OELs mg/m3", 1, 3),
        cell("临界不良健康效应", 2),
        cell("备注", 2),
    ]
    row = ["12", "苯", "Benzene", "71-43-2", "—", "3", "6", "神经系统损害；血液毒性", "皮，G1"]
    table = table_payload(
        [header, [cell("MAC"), cell("PC-TWA"), cell("PC-STEL")], [cell(text) for text in row]],
        "第1号修改单 表1 序号12",
    )
    return api_item("GBZ2.1修改单（第1号）.pdf", table=table, document_id="doc-am1")


SEARCH_ITEMS = [api_item(table=gbz21_table()), amendment_item()]


def envelope(data) -> dict:
    return {"code": "OK", "message": "success", "data": data, "request_id": "req"}


def api_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/health"):
        return httpx.Response(200, json=envelope({"status": "ready", "dependencies": []}))
    if request.url.path.endswith("/search"):
        assert request.headers["authorization"] == "Bearer good-key"
        return httpx.Response(200, json=envelope(api_data(*SEARCH_ITEMS)))
    return httpx.Response(404, json={"code": "NOT_FOUND", "message": "x", "data": None})


class FakeMcp(McpClient):
    async def _call_once(self, name: str, arguments: dict):
        if name == "__list_tools__":
            return {"tools": ["search_knowledge", "get_chunk"]}, 1.0
        detail = "full" if arguments.get("detail") == "full" else "brief"
        results = [
            mcp_result_from_api(item, query=arguments["query"], detail=detail)
            for item in SEARCH_ITEMS
        ]
        payload = mcp_payload(*results, query=arguments["query"])
        text = json.dumps(payload, ensure_ascii=False)
        return CallToolResult(content=[TextContent(type="text", text=text)]), 2.0


@pytest.fixture
def fake_services(monkeypatch: pytest.MonkeyPatch) -> None:
    def api_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(api_handler)
        return ApiClient(*args, **kwargs)

    monkeypatch.setattr(run_module, "ApiClient", api_factory)
    monkeypatch.setattr(run_module, "McpClient", FakeMcp)
    monkeypatch.delenv("RAGAS_LLM", raising=False)


def read_jsonl(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_online_run_then_offline_rescore_with_baseline(fake_services) -> None:
    with work_dir() as folder:
        key_file = folder / "key.txt"
        key_file.write_text("good-key\n", encoding="utf-8")
        first = folder / "run1"
        code = run_module.main(
            [
                "--golden", str(SAMPLE),
                "--base-url", "http://kb.local",
                "--api-key-file", str(key_file),
                "--out", str(first),
                "--label", "第一次",
            ]
        )  # fmt: skip
        assert code == 0
        raw = read_jsonl(first / "raw.jsonl")
        items = read_jsonl(first / "items.jsonl")
        # 5 题：4 道各 1 个主问法 + 2 个改写，反例题 1 + 1，共 14 个问法 × 两个接口
        assert len(raw) == len(items) == 28
        assert "good-key" not in (first / "raw.jsonl").read_text(encoding="utf-8")
        by_key = {item["key"]: item for item in items}
        benzene = by_key["ex-benzene-amendment#api#q"]
        assert benzene["found_rank"] == 2  # 修改单在第 2 条
        assert benzene["forbidden_hit"] is True  # 第 1 条原表把 6 当 PC-TWA 给出，且没有修改单标注
        assert by_key["ex-lead-tiered#api#q"]["found_rank"] == 1
        assert by_key["ex-silica-dust#api#q"]["found_rank"] is None
        assert by_key["ex-formula-a4#mcp#q"]["formula_rank"] is None
        assert by_key["ex-negative-gb39800#api#q"]["negative"]["result_count"] == 2
        assert benzene["ragas"]["context_recall"] == 1.0
        scorecard = json.loads((first / "scorecard.json").read_text(encoding="utf-8"))
        assert scorecard["run"]["preflight"]["mcp_tools"]["ok"] is True
        assert scorecard["run"]["preflight"]["same_backend"]["overlap"] is True
        assert scorecard["run"]["warnings"] == []
        # 开跑前的完美检索自检：ex-formula-a4 的参考原文里没有公式本身（缺 PC-TWA、≤1），
        # 拿原文去判也判不完整 → 题目无效（不计分），它的 3 个问法 × 2 个接口不计入比例
        assert (first / "selfcheck.json").exists()
        assert set(scorecard["invalid_questions"]) == {"ex-formula-a4"}
        assert by_key["ex-formula-a4#api#q"]["invalid"] is True
        assert by_key["ex-lead-tiered#api#q"]["invalid"] is False
        assert scorecard["groups"]["overall"]["all"]["samples"] == 22
        assert scorecard["groups"]["overall"]["all"]["invalid_samples"] == 6
        assert scorecard["run"]["selfcheck"]["total"] == {"pass": 3, "fail": 1, "skip": 1}
        markdown = (first / "scorecard.md").read_text(encoding="utf-8")
        assert markdown.startswith("# 检索正确性评测成绩单：第一次")
        assert "## 结论" in markdown and "## 误导值明细" in markdown
        assert "## 题目无效（不计分）：1 道" in markdown and "ex-formula-a4" in markdown
        assert "## 参考指标（RAGAS）\n\nRAGAS 只作参考、不作验收" in markdown
        assert "## 按文档（题目出处原件）" in markdown
        assert by_key["ex-benzene-amendment#api#q"]["source_doc"] == "GBZ2.1修改单（第1号）.pdf"

        # 不覆盖已有成绩单
        assert (
            run_module.main(
                ["--golden", str(SAMPLE), "--api-key-file", str(key_file), "--out", str(first)]
            )
            == run_module.EXIT_CONFIG
        )

        # 把一条原始返回改坏（铅尘 0.05 → 0.5），离线复算并与第一次对比
        broken = folder / "raw_broken.jsonl"
        lines = []
        for record in raw:
            if record["key"] == "ex-lead-tiered#api#q":
                text = json.dumps(record, ensure_ascii=False).replace("0.05\\n0.03", "0.5\\n0.03")
                record = json.loads(text)
            lines.append(json.dumps(record, ensure_ascii=False))
        broken.write_text("\n".join(lines) + "\n", encoding="utf-8")
        second = folder / "run2"
        code = run_module.main(
            [
                "--golden", str(SAMPLE),
                "--from-raw", str(broken),
                "--baseline", str(first / "scorecard.json"),
                "--out", str(second),
                "--no-ragas",
                "--label", "第二次",
            ]
        )  # fmt: skip
        assert code == 0
        second_card = json.loads((second / "scorecard.json").read_text(encoding="utf-8"))
        comparison = second_card["comparison"]
        assert comparison["same_golden"] is True
        assert [entry["key"] for entry in comparison["regressions"]] == ["ex-lead-tiered#api#q"]
        assert "1 个问法退步、0 个进步" in (second / "scorecard.md").read_text(encoding="utf-8")


def test_only_selected_ids_and_offline_missing_keys(fake_services) -> None:
    with work_dir() as folder:
        empty_raw = folder / "raw.jsonl"
        empty_raw.write_text("", encoding="utf-8")
        out = folder / "out"
        code = run_module.main(
            [
                "--golden", str(SAMPLE),
                "--from-raw", str(empty_raw),
                "--ids", "ex-lead-tiered,ex-formula-a4",
                "--no-alt",
                "--interfaces", "api",
                "--no-ragas",
                "--out", str(out),
            ]
        )  # fmt: skip
        assert code == 0
        items = read_jsonl(out / "items.jsonl")
        assert [item["key"] for item in items] == ["ex-lead-tiered#api#q", "ex-formula-a4#api#q"]
        assert all(item["error"] == "missing_in_raw" for item in items)
        assert items[0]["diagnosis"].startswith("接口出错：missing_in_raw")


def test_config_errors(fake_services, capsys: pytest.CaptureFixture[str]) -> None:
    with work_dir() as folder:
        with pytest.raises(SystemExit):
            run_module.main(["--golden", str(SAMPLE), "--ids", "no-such-id", "--out", str(folder)])
        assert (
            run_module.main(
                ["--golden", str(SAMPLE), "--interfaces", "web", "--out", str(folder / "x")]
            )
            == run_module.EXIT_CONFIG
        )
        assert (
            run_module.main(["--golden", str(SAMPLE), "--top-k", "9", "--out", str(folder / "y")])
            == run_module.EXIT_CONFIG
        )
        with pytest.raises(SystemExit, match="测 MCP 需要 API 密钥"):
            run_module.main(["--golden", str(SAMPLE), "--out", str(folder / "z")])


class OtherBackendMcp(FakeMcp):
    """MCP 回调到了另一个知识库：文档 ID 全都不同。"""

    async def _call_once(self, name: str, arguments: dict):
        raw, latency = await super()._call_once(name, arguments)
        if name == "__list_tools__":
            return raw, latency
        payload = json.loads(raw.content[0].text)
        for result in payload["results"]:
            result["document_id"] = "other-" + str(result["document_id"])
        text = json.dumps(payload, ensure_ascii=False)
        return CallToolResult(content=[TextContent(type="text", text=text)]), latency


def test_warns_when_mcp_talks_to_another_backend(
    fake_services, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_module, "McpClient", OtherBackendMcp)
    with work_dir() as folder:
        key_file = folder / "key.txt"
        key_file.write_text("good-key", encoding="utf-8")
        out = folder / "out"
        code = run_module.main(
            [
                "--golden", str(SAMPLE),
                "--api-key-file", str(key_file),
                "--ids", "ex-lead-tiered",
                "--no-alt",
                "--no-ragas",
                "--out", str(out),
            ]
        )  # fmt: skip
        assert code == 0
        card = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
        assert card["run"]["preflight"]["same_backend"]["overlap"] is False
        assert "MCP 可能连到了别的后端" in (out / "scorecard.md").read_text(encoding="utf-8")
