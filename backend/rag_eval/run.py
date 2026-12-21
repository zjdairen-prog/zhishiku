"""评测主程序：把题库里的每个问法发给知识库（HTTP 检索接口 + MCP），打分并出成绩单。

    .venv\\Scripts\\python.exe -X utf8 -m rag_eval.run --golden 题库.jsonl ^
        --base-url http://127.0.0.1:58000 --login admin --password-file 密码.txt ^
        --api-key-file mcp密钥.txt --out runs\\2026-12-21 [--baseline runs\\上次\\scorecard.json]

输出（--out 目录）：
    raw.jsonl       每次检索的原始返回（不含密钥/密码）
    items.jsonl     每道题每个问法每个接口的判定结果
    selfcheck.json  开跑前的“完美检索自检”（判不中/永远判对的题标为“题目无效（不计分）”）
    scorecard.json  汇总指标 + 每个问法的对错（供下次 --baseline 对比）
    scorecard.md    中文成绩单（先写结论，再给表格）

不联网复算：--from-raw 旧目录\\raw.jsonl（改了题库标准答案或判分规则后，用上次的原始返回重新打分）。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from rag_eval import __version__
from rag_eval.client import ApiClient, CallRecord, McpClient, Pacer, read_secret
from rag_eval.matching import evaluate, results_from_api, results_from_mcp
from rag_eval.ragas_metrics import (
    LlmScorer,
    build_inputs,
    llm_metrics_status,
    ragas_version,
    score_inputs,
)
from rag_eval.schema import GoldenItem, GoldenValidationError, load_many
from rag_eval.scorecard import build_scorecard, render_markdown
from rag_eval.selfcheck import check_items, invalid_map, summarize

INTERFACES = ("api", "mcp")
EXIT_CONFIG = 2
EXIT_PREFLIGHT = 3


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _say(message: str) -> None:
    print(message, flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m rag_eval.run",
        description="职业健康知识库检索正确性评测（关键数值/公式/出处 + RAGAS 非 LLM 指标）",
    )
    parser.add_argument("--golden", required=True, nargs="+", help="题库 JSONL，可给多个")
    parser.add_argument(
        "--base-url", default="http://127.0.0.1:58000", help="服务地址（不带 /api/v1）"
    )
    parser.add_argument("--login", help="管理员账号（HTTP 接口用会话登录时）")
    parser.add_argument("--password-file", help="存管理员密码的文本文件（不要把密码写在命令行里）")
    parser.add_argument("--api-key-file", help="存 API 密钥的文本文件；MCP 必须用密钥")
    parser.add_argument("--out", required=True, help="输出目录（每次评测用一个新目录）")
    parser.add_argument(
        "--interfaces", default="api,mcp", help="api、mcp 或 api,mcp（默认两个都测）"
    )
    parser.add_argument("--top-k", type=int, default=5, help="每次取前几条（服务端上限 5）")
    parser.add_argument("--mode", default="hybrid", choices=["hybrid", "semantic", "keyword"])
    parser.add_argument(
        "--detail", default="auto", choices=["auto", "brief", "full"], help="MCP detail 参数"
    )
    parser.add_argument("--baseline", help="上一次的 scorecard.json，用来列出退步/进步的题")
    parser.add_argument("--limit", type=int, help="只测前 N 道题（调试用）")
    parser.add_argument("--ids", nargs="+", help="只测这些题号（空格或逗号分隔）")
    parser.add_argument("--no-alt", action="store_true", help="只问主问法，不问 alt_queries")
    parser.add_argument("--timeout", type=float, default=60.0, help="单次请求超时秒数")
    parser.add_argument("--retries", type=int, default=2, help="失败后最多重试几次（默认 2）")
    parser.add_argument(
        "--rpm",
        type=float,
        default=None,
        help="每分钟最多发几次请求；默认：会话登录的 HTTP 接口 55（服务端会话限额 60），用密钥不限",
    )
    parser.add_argument(
        "--doc-map", help="ingest 生成的 doc_map.json：按 document_id 判定出处，更准"
    )
    parser.add_argument("--corpus", help="原件目录：核对题库 expected_docs 文件名是否都存在")
    parser.add_argument("--label", help="这次评测的说明，如“修复多层表头之后”")
    parser.add_argument("--from-raw", help="不联网：用以前的 raw.jsonl 重新打分")
    parser.add_argument("--no-ragas", action="store_true", help="不算 RAGAS 指标（省时间）")
    parser.add_argument(
        "--no-selfcheck",
        action="store_true",
        help="不做开跑前的完美检索自检（默认会做，自检不过的题不计分）",
    )
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖输出目录里已有的成绩单")
    parser.add_argument("--max-list", type=int, default=60, help="成绩单里每个清单最多列几条")
    return parser


def _parse_ids(values: list[str] | None) -> list[str]:
    ids: list[str] = []
    for value in values or []:
        ids.extend(part.strip() for part in value.split(",") if part.strip())
    return ids


def _golden_sha256(paths: list[str]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(Path(path).read_bytes())
    return digest.hexdigest()


def _repo_commit() -> str | None:
    try:
        completed = subprocess.run(  # noqa: S603 - 固定参数，只读取当前提交号
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = completed.stdout.strip()
    return commit or None


def load_doc_map(path: str | None) -> tuple[dict[str, str], dict[str, str]]:
    """doc_map.json → (文件名→document_id, document_id→文件名)。"""
    if not path:
        return {}, {}
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    documents = payload.get("documents", payload) if isinstance(payload, dict) else {}
    by_name: dict[str, str] = {}
    for name, entry in documents.items():
        if isinstance(entry, dict) and entry.get("document_id"):
            by_name[name] = str(entry["document_id"])
    return by_name, {doc_id: name for name, doc_id in by_name.items()}


def load_raw(path: str) -> dict[str, dict]:
    records: dict[str, dict] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            records[record["key"]] = record
    return records


def select_items(items: list[GoldenItem], ids: list[str], limit: int | None) -> list[GoldenItem]:
    if ids:
        known = {item.id for item in items}
        missing = [ident for ident in ids if ident not in known]
        if missing:
            raise SystemExit(f"题库里没有这些题号：{', '.join(missing)}")
        wanted = set(ids)
        items = [item for item in items if item.id in wanted]
    if limit is not None:
        items = items[: max(0, limit)]
    return items


def make_item(
    golden: GoldenItem,
    interface: str,
    variant: str,
    query: str,
    call: dict,
    response: Any,
    expected_ids: set[str],
    invalid: dict | None = None,
) -> tuple[dict, list]:
    ok = bool(call.get("ok"))
    if ok and interface == "api":
        results = results_from_api(response if isinstance(response, dict) else {})
    elif ok:
        results = results_from_mcp(response if isinstance(response, dict) else {})
    else:
        results = []
    outcome = evaluate(results, golden, query=query, expected_ids=expected_ids)
    if not ok:
        outcome["diagnosis"] = f"接口出错：{call.get('error')} {call.get('message') or ''}".strip()
    item = {
        "key": f"{golden.id}#{interface}#{variant}",
        "id": golden.id,
        "group": golden.group,
        "category": golden.category,
        "doc_type": golden.doc_type,
        "source_doc": (golden.source.file if golden.source and golden.source.file else None)
        or (golden.expected_docs[0] if golden.expected_docs else None),
        "difficulty_tags": list(golden.difficulty_tags),
        "invalid": bool(invalid),
        "invalid_status": (invalid or {}).get("status"),
        "invalid_reasons": (invalid or {}).get("reasons") or [],
        "interface": interface,
        "variant": variant,
        "variant_type": "main" if variant == "q" else "alt",
        "query": query,
        "ok": ok,
        "status": call.get("status"),
        "error": call.get("error"),
        "message": call.get("message"),
        "latency_ms": call.get("latency_ms"),
        "elapsed_ms": call.get("elapsed_ms"),
        "attempts": call.get("attempts"),
        "retried_errors": call.get("retried_errors") or [],
        "degraded": bool(response.get("degraded")) if isinstance(response, dict) else None,
        "mcp_detail": (
            (response.get("detail") or {}).get("effective")
            if interface == "mcp"
            and isinstance(response, dict)
            and isinstance(response.get("detail"), dict)
            else None
        ),
        **outcome,
    }
    return item, results


class Evaluator:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.interfaces = [name.strip() for name in args.interfaces.split(",") if name.strip()]
        self.api: ApiClient | None = None
        self.mcp: McpClient | None = None
        self.doc_ids_by_name, self.doc_names_by_id = load_doc_map(args.doc_map)
        self.llm: LlmScorer | None = None
        self.llm_status = llm_metrics_status()

    # -- 准备 -------------------------------------------------------------
    def setup_clients(self) -> None:
        args = self.args
        api_key = read_secret(args.api_key_file, "OH_EVAL_API_KEY")
        password = read_secret(args.password_file, "OH_EVAL_PASSWORD")
        if "mcp" in self.interfaces and not api_key:
            raise SystemExit(
                "测 MCP 需要 API 密钥：先运行 python -m rag_eval.ingest create-key "
                "--key-file <文件>，再加 --api-key-file <文件>（或只测 --interfaces api）"
            )
        if "api" in self.interfaces and not api_key and not (args.login and password):
            raise SystemExit("测 HTTP 接口需要 --login 加 --password-file，或者 --api-key-file")
        use_login = bool(args.login and password)
        if args.rpm is not None:
            api_pacer = mcp_pacer = Pacer(args.rpm)
        else:
            api_pacer = Pacer(55) if use_login else Pacer(0)
            mcp_pacer = Pacer(0)
        if "api" in self.interfaces:
            self.api = ApiClient(
                args.base_url,
                api_key=None if use_login else api_key,
                login=args.login if use_login else None,
                password=password if use_login else None,
                timeout=args.timeout,
                max_retries=args.retries,
                pacer=api_pacer,
            )
        if "mcp" in self.interfaces and api_key:
            self.mcp = McpClient(
                args.base_url,
                api_key,
                timeout=args.timeout,
                max_retries=args.retries,
                pacer=mcp_pacer,
            )
        if self.llm_status[0]:
            self.llm = LlmScorer()

    async def preflight(self, probe_query: str | None = None) -> dict:
        info: dict[str, Any] = {}
        probe = self.api or ApiClient(
            self.args.base_url, api_key="probe-only", timeout=15, max_retries=0
        )
        health = await asyncio.to_thread(probe.health)
        info["health"] = {
            "ok": health.ok,
            "status": health.status,
            "error": health.error,
            "data": health.data,
        }
        if probe is not self.api:
            probe.close()
        if health.error in {"connect_error", "timeout"}:
            raise PreflightError(
                f"连不上服务 {self.args.base_url}（{health.error}）：请先启动 API 服务"
            )
        if self.api is not None:
            auth = await asyncio.to_thread(self.api.login)
            info["api_auth"] = {"mode": self.api.auth_mode, "ok": auth.ok, "error": auth.error}
            if not auth.ok:
                raise PreflightError(
                    f"HTTP 接口登录失败（{auth.error} {auth.message or ''}）。"
                    "注意：连续输错 5 次密码账号会被锁 15 分钟。"
                )
        if self.mcp is not None:
            tools = await self.mcp.list_tools()
            info["mcp_tools"] = {
                "ok": tools.ok,
                "error": tools.error,
                "message": tools.message,
                "tools": (tools.data or {}).get("tools") if tools.ok else None,
            }
            if not tools.ok:
                raise PreflightError(f"MCP 连接失败（{tools.error}：{tools.message}）")
            if "search_knowledge" not in (tools.data or {}).get("tools", []):
                raise PreflightError("MCP 服务里没有 search_knowledge 工具")
        if self.api is not None and self.mcp is not None and probe_query:
            info["same_backend"] = await self.same_backend(probe_query)
        return info

    async def same_backend(self, query: str) -> dict:
        """同一个问题分别问 HTTP 和 MCP，看返回的文档是否有交集。

        MCP 服务按 OH_API_BASE_URL（默认 http://127.0.0.1:8000/api/v1）回调后端；评测实例若跑在
        别的端口而没设这个变量，MCP 会悄悄查到另一个知识库（比如本机安装版），两路结果就完全对不上。
        """
        args = self.args
        assert self.api is not None and self.mcp is not None
        api_probe = await asyncio.to_thread(
            self.api.search, query, mode=args.mode, top_k=args.top_k
        )
        mcp_probe = await self.mcp.search(query, top_k=args.top_k, mode=args.mode, detail="brief")
        api_ids = {
            str(item.get("document_id"))
            for item in ((api_probe.data or {}).get("items") or [] if api_probe.ok else [])
        }
        mcp_ids = {
            str(item.get("document_id"))
            for item in ((mcp_probe.data or {}).get("results") or [] if mcp_probe.ok else [])
        }
        overlap = bool(api_ids & mcp_ids) if api_ids and mcp_ids else None
        if overlap is False:
            _say(
                "[警告] 同一个问题，MCP 返回的文档和 HTTP 接口完全不同：MCP 可能连到了别的后端。"
                f"请确认服务端设置了 OH_API_BASE_URL={self.api.api_base}"
            )
        return {
            "query": query,
            "api_documents": len(api_ids),
            "mcp_documents": len(mcp_ids),
            "overlap": overlap,
        }

    def close(self) -> None:
        if self.api is not None:
            self.api.close()

    # -- 单次检索 ---------------------------------------------------------
    async def ask(self, interface: str, query: str) -> CallRecord:
        args = self.args
        if interface == "api":
            assert self.api is not None
            return await asyncio.to_thread(self.api.search, query, mode=args.mode, top_k=args.top_k)
        assert self.mcp is not None
        return await self.mcp.search(query, top_k=args.top_k, mode=args.mode, detail=args.detail)

    async def score(self, item: dict, golden: GoldenItem, results: list, query: str) -> None:
        if self.args.no_ragas or golden.is_negative:
            item["ragas"] = None
            item["ragas_with_parent"] = None
            return
        inputs = build_inputs(results, golden, self.doc_names_by_id)
        item["ragas"] = await score_inputs(inputs)
        if any(getattr(result, "parent_text", None) for result in results):
            with_parent = build_inputs(results, golden, self.doc_names_by_id, include_parent=True)
            item["ragas_with_parent"] = await score_inputs(with_parent)
        else:
            item["ragas_with_parent"] = dict(item["ragas"])
        item["ragas_inputs"] = {
            "precision_contexts": inputs.precision_contexts,
            "retrieved_ids": inputs.retrieved_ids,
            "reference_ids": inputs.reference_ids,
        }
        if self.llm is not None and results:
            contexts = [result.display_text()[:4000] for result in results]
            item["ragas"].update(await self.llm.score(golden, query, contexts))


class PreflightError(RuntimeError):
    pass


@dataclass
class Prepared:
    """开跑前在同步代码里准备好的东西（读题库、读基线、建输出目录、打开输出文件）。"""

    started_at: str
    golden_paths: list[str]
    selected: list[GoldenItem]
    out_dir: Path
    baseline: dict | None
    raw_records: dict[str, dict] | None
    raw_handle: TextIO | None = None
    items_handle: TextIO | None = None
    selfcheck: list[dict] | None = None
    invalid: dict[str, dict] | None = None

    def write_raw(self, record: dict) -> None:
        if self.raw_handle is not None:
            self.raw_handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self.raw_handle.flush()

    def write_item(self, item: dict) -> None:
        if self.items_handle is not None:
            self.items_handle.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
            self.items_handle.flush()

    def close(self) -> None:
        for handle in (self.raw_handle, self.items_handle):
            if handle is not None and not handle.closed:
                handle.close()


def prepare(args: argparse.Namespace) -> Prepared | int:
    started_at = _now()
    golden_paths = list(args.golden)
    try:
        golden = load_many(golden_paths, corpus_dir=args.corpus)
    except GoldenValidationError as exc:
        _say(str(exc))
        return EXIT_CONFIG
    selected = select_items(golden, _parse_ids(args.ids), args.limit)
    if not selected:
        _say("没有要测的题。")
        return EXIT_CONFIG
    if not 1 <= args.top_k <= 5:
        _say("--top-k 只能是 1–5（服务端上限 5）")
        return EXIT_CONFIG
    interfaces = [name.strip() for name in args.interfaces.split(",") if name.strip()]
    if not interfaces or any(name not in INTERFACES for name in interfaces):
        _say(f"--interfaces 只能是 api、mcp 或 api,mcp，收到：{args.interfaces}")
        return EXIT_CONFIG
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "scorecard.json").exists() and not args.overwrite:
        _say(f"{out_dir} 里已经有成绩单；换一个 --out 目录，或加 --overwrite")
        return EXIT_CONFIG
    baseline = None
    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    raw_records = load_raw(args.from_raw) if args.from_raw else None
    if (
        raw_records is not None
        and Path(args.from_raw).resolve() == (out_dir / "raw.jsonl").resolve()
    ):
        _say("--from-raw 不能指向本次输出目录里的 raw.jsonl")
        return EXIT_CONFIG
    prepared = Prepared(started_at, golden_paths, selected, out_dir, baseline, raw_records)
    if not args.no_selfcheck:
        entries = check_items(selected)
        prepared.selfcheck = entries
        prepared.invalid = invalid_map(entries)
        (out_dir / "selfcheck.json").write_text(
            json.dumps(
                {"summary": summarize(entries), "items": entries},
                ensure_ascii=False,
                indent=1,
                default=str,
            ),
            encoding="utf-8",
        )
        total = summarize(entries)["total"]
        _say(
            f"完美检索自检：通过 {total.get('pass', 0)} 题，判不中 {total.get('fail', 0)} 题，"
            f"永远判对 {total.get('insensitive', 0)} 题（后两类标为“题目无效（不计分）”），"
            f"反例 {total.get('skip', 0)} 题。详见 {out_dir / 'selfcheck.json'}"
        )
    if raw_records is None:
        prepared.raw_handle = (out_dir / "raw.jsonl").open("w", encoding="utf-8")
    prepared.items_handle = (out_dir / "items.jsonl").open("w", encoding="utf-8")
    return prepared


def _offline_call(raw_records: dict[str, dict], key: str, interface: str) -> tuple[dict, Any]:
    raw = raw_records.get(key)
    if raw is None:
        missing = CallRecord(
            interface, "search", error="missing_in_raw", message="raw.jsonl 里没有这个问法"
        )
        return missing.to_dict(include_data=False), None
    return raw.get("call") or {}, raw.get("response")


def _mark(item: dict) -> str:
    if not item["ok"]:
        return "出错"
    if not item["found_applicable"]:
        return "—"
    mark = f"第{item['found_rank']}条" if item["found_rank"] else "×"
    return f"{mark}（题目无效）" if item.get("invalid") else mark


async def run_async(
    args: argparse.Namespace, prepared: Prepared, evaluator: Evaluator
) -> tuple[list[dict], dict] | int:
    raw_records = prepared.raw_records
    preflight: dict = {"offline_from_raw": args.from_raw} if raw_records is not None else {}
    if raw_records is None:
        try:
            probe = next((item.query for item in prepared.selected if not item.is_negative), None)
            preflight = await evaluator.preflight(probe)
        except PreflightError as exc:
            _say(f"预检失败：{exc}")
            return EXIT_PREFLIGHT
    selected = prepared.selected
    total_variants = sum(1 if args.no_alt else 1 + len(item.alt_queries) for item in selected)
    _say(
        f"开始评测：{len(selected)} 道题，{total_variants} 个问法 × "
        f"{len(evaluator.interfaces)} 个接口；RAGAS：{'关闭' if args.no_ragas else '非 LLM 四项'}；"
        f"LLM 指标：{evaluator.llm_status[1]}"
    )
    items: list[dict] = []
    for index, golden_item in enumerate(selected, 1):
        expected_ids = {
            evaluator.doc_ids_by_name[name]
            for name in golden_item.expected_docs
            if name in evaluator.doc_ids_by_name
        }
        variants = golden_item.queries()[:1] if args.no_alt else golden_item.queries()
        summary = []
        for variant, query in variants:
            for interface in evaluator.interfaces:
                key = f"{golden_item.id}#{interface}#{variant}"
                if raw_records is not None:
                    call, response = _offline_call(raw_records, key, interface)
                else:
                    record = await evaluator.ask(interface, query)
                    call = record.to_dict(include_data=False)
                    response = record.data
                    prepared.write_raw(
                        {
                            "key": key,
                            "id": golden_item.id,
                            "interface": interface,
                            "variant": variant,
                            "query": query,
                            "request": {
                                "mode": args.mode,
                                "top_k": args.top_k,
                                "detail": args.detail if interface == "mcp" else None,
                            },
                            "call": call,
                            "response": response,
                            "ts": _now(),
                        }
                    )
                item, results = make_item(
                    golden_item,
                    interface,
                    variant,
                    query,
                    call,
                    response,
                    expected_ids,
                    (prepared.invalid or {}).get(golden_item.id),
                )
                await evaluator.score(item, golden_item, results, query)
                items.append(item)
                prepared.write_item(item)
                summary.append(f"{interface}/{variant}:{_mark(item)}")
        _say(f"[{index}/{len(selected)}] {golden_item.id} " + " ".join(summary))
    return items, preflight


def _warnings(preflight: dict) -> list[str]:
    warnings = []
    same = (preflight or {}).get("same_backend") or {}
    if same.get("overlap") is False:
        warnings.append(
            "预检：同一个问题 MCP 与 HTTP 返回的文档完全不同，MCP 可能连到了别的后端"
            "（检查服务端的 OH_API_BASE_URL），MCP 那一路的成绩不可信。"
        )
    health = (preflight or {}).get("health") or {}
    status = (
        (health.get("data") or {}).get("status") if isinstance(health.get("data"), dict) else None
    )
    if status and status != "ready":
        warnings.append(f"预检：服务健康状态为 {status}（不是 ready），检索可能降级。")
    return warnings


def finish(
    args: argparse.Namespace,
    prepared: Prepared,
    evaluator: Evaluator,
    items: list[dict],
    preflight: dict,
) -> int:
    run_meta = {
        "label": args.label,
        "started_at": prepared.started_at,
        "finished_at": _now(),
        "base_url": args.base_url,
        "interfaces": evaluator.interfaces,
        "top_k": args.top_k,
        "mode": args.mode,
        "detail": args.detail,
        "golden": [str(Path(path)) for path in prepared.golden_paths],
        "golden_sha256": _golden_sha256(prepared.golden_paths),
        "n_questions": len(prepared.selected),
        "filters": {"ids": _parse_ids(args.ids), "limit": args.limit, "no_alt": args.no_alt},
        "from_raw": args.from_raw,
        "doc_map": args.doc_map,
        "preflight": preflight,
        "warnings": _warnings(preflight),
        "ragas_version": None if args.no_ragas else ragas_version(),
        "selfcheck": (
            summarize(prepared.selfcheck)
            if prepared.selfcheck is not None
            else "未做（--no-selfcheck）"
        ),
        "llm_metrics": evaluator.llm_status[1],
        "eval_version": __version__,
        "eval_repo_commit": _repo_commit(),
        "python": sys.version.split()[0],
    }
    scorecard = build_scorecard(items, run_meta, prepared.baseline)
    out_dir = prepared.out_dir
    (out_dir / "scorecard.json").write_text(
        json.dumps(scorecard, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    markdown = render_markdown(scorecard, items, max_list=args.max_list)
    (out_dir / "scorecard.md").write_text(markdown, encoding="utf-8")
    _say("")
    for line in markdown.split("\n## 总体")[0].splitlines():
        if line.startswith("- "):
            _say(line)
    _say(f"\n成绩单：{(out_dir / 'scorecard.md').resolve()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    prepared = prepare(args)
    if isinstance(prepared, int):
        return prepared
    evaluator = Evaluator(args)
    try:
        if prepared.raw_records is None:
            evaluator.setup_clients()
        outcome = asyncio.run(run_async(args, prepared, evaluator))
    except KeyboardInterrupt:
        _say("已中断；已完成的部分在 raw.jsonl / items.jsonl 里。")
        return 130
    finally:
        prepared.close()
        evaluator.close()
    if isinstance(outcome, int):
        return outcome
    items, preflight = outcome
    return finish(args, prepared, evaluator, items, preflight)


if __name__ == "__main__":
    sys.exit(main())
