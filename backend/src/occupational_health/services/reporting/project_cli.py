"""Read local project documents. Only --check contacts the authenticated local service."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx
from pydantic import ValidationError

from occupational_health.api.schemas.evaluation import PrepareRequest
from occupational_health.core.errors import ApiError
from occupational_health.services.reporting.project_files import read_project_file
from occupational_health.services.reporting.workflow import prepare


def collect_pages(payload, post):
    """Do not merge a changed plan or silently keep an incomplete page."""
    result = None
    offset = 0
    keys = None
    while True:
        page = post(dict(payload, batch_size=5, offset=offset))
        current = [(r["id"], r.get("job_ids", [])) for r in page["items"]]
        if result is None:
            result = page
            keys = current
        elif current != keys or page["project_analysis"] != result["project_analysis"]:
            raise ValueError("项目事实或核查事项已变化，请从头重新查证")
        end = min(offset + 5, len(keys))
        selected = page["items"][offset:end]
        if page["searched_ids"] != [it["id"] for it in selected] or any(
            "assessment" not in it for it in selected
        ):
            raise ValueError("分项查证不完整，请重试")
        result["items"][offset:end] = selected
        if end == len(keys) and page["next_offset"] is None:
            break
        if page["next_offset"] != end or end <= offset:
            raise ValueError("核查页序不连续，请重新查证")
        offset = end
    result.update(
        next_offset=None,
        searched_ids=[i[0] for i in keys],
        notice="已遍历本次计划。须复核未匹配项、原件、表注与项目工况。",
    )
    return result


def local_checks(payload, port):
    token = os.getenv("OH_API_TOKEN")
    if not token:
        raise ValueError("本机查库需要已有 OH_API_TOKEN，未设置时可先离线提取")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}/api/v1/",
        headers={"Authorization": f"Bearer {token}"},
        timeout=120,
        trust_env=False,
        follow_redirects=False,
    ) as client:

        def post(request):
            response = client.post("search/evaluation", json=request)
            response.raise_for_status()
            return response.json()["data"]

        return collect_pages(payload, post)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="逐份读取本地项目原件，提取岗位关系并建立标准核查计划。"
    )
    parser.add_argument("files", nargs="+", type=Path, help="同一项目的本地原件，可传多份")
    parser.add_argument("--as-of", required=True, help="评价基准日 YYYY-MM-DD")
    parser.add_argument(
        "--report-type", choices=["预评价", "现状评价", "控制效果评价"], required=True
    )
    parser.add_argument("--simulated", action="store_true", help="将整组资料标为模拟")
    parser.add_argument("--no-ocr", action="store_true", help="跳过无文字层的扫描页识别")
    parser.add_argument("--check", action="store_true", help="通过本机已认证 API 查完全部标准事项")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--out", type=Path, required=True, help="新的 JSON 文件，含原始项目资料")
    args = parser.parse_args(argv)
    if len(args.files) > 60 or args.out.suffix.lower() != ".json" or args.out.exists():
        parser.error("最多选择60份原件，输出须为新的 JSON 文件")
    try:
        materials = []
        length = 0
        for file in args.files:
            material = read_project_file(file, simulated=args.simulated, ocr=not args.no_ocr)
            length += sum(len(s["text"]) for s in material["segments"])
            if length > 400000:
                raise ValueError("超过40万字，请按评价单元分批")
            materials.append(material)
        request = PrepareRequest(
            materials=materials, as_of=args.as_of, report_type=args.report_type, batch_size=0
        )
        payload = request.model_dump(exclude={"offset", "batch_size"})
        analysis = local_checks(payload, args.port) if args.check else prepare(request, None, None)
        body = json.dumps({"input": payload, "analysis": analysis}, ensure_ascii=False, indent=2)
        with args.out.open("x", encoding="utf8") as stream:
            stream.write(body)
        graph = analysis["project_analysis"]
        print(
            f"{len(materials)} 份资料，{len(graph['jobs'])} 个岗位，"
            f"{len(graph['issues'])} 个关联疑点，"
            f"{analysis['total']} 个核查事项，已查 {len(analysis['searched_ids'])} 项。"
        )
    except ValidationError as exc:
        parser.error("项目输入无效，请检查资料名称、段落、长度和出处。" + exc.errors()[0]["msg"])
    except (ValueError, OSError, ApiError, httpx.HTTPError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
