"""Types shared by the authenticated evaluation routes and MCP tool schemas."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AdditionalCheck(Record):
    """行业或项目特有的补充事项，保留系统识别的所有事项。"""

    id: str = Field(pattern=r"^extra_[a-z0-9_]{1,50}$")
    topic: str = Field(min_length=2, max_length=100)
    trigger: str = Field(min_length=2, max_length=200)
    query: str = Field(min_length=2, max_length=250)
    standards: list[str] = Field(default_factory=list, max_length=12)


class ProjectSegment(Record):
    """同一原始页、段、表行或有确切出处的连续摘录。"""

    locator: str = Field(min_length=1, max_length=150)
    text: str = Field(min_length=1, max_length=20000)


class ProjectMaterial(Record):
    """仅接收项目原文。文件名只用作出处，不会作为服务器路径打开。"""

    name: str = Field(min_length=1, max_length=255)
    kind: Literal["auto", "feasibility", "design", "measurement", "sds", "equipment", "survey"] = (
        "auto"
    )
    simulated: bool = False
    segments: list[ProjectSegment] = Field(min_length=1, max_length=2000)
    warnings: list[str] = Field(default_factory=list, max_length=100)


class Project(Record):
    project_facts: str = Field(default="", max_length=20000)
    materials: list[ProjectMaterial] = Field(default_factory=list, max_length=60)
    report_type: str = Field(default="", max_length=50)
    as_of: str = Field(default="", max_length=32)
    extra_checks: list[AdditionalCheck] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def distinct_checks(self):
        if not self.materials and len(self.project_facts) < 2:
            raise ValueError("须提供项目事实或带出处的项目资料")
        if len({m.name.casefold() for m in self.materials}) != len(self.materials):
            raise ValueError("资料名称不能重复，请明确版本或文件编号")
        if (
            sum(len(m.segments) for m in self.materials) > 4000
            or sum(len(s.text) for m in self.materials for s in m.segments) > 400000
        ):
            raise ValueError("项目资料上限为4000段、40万字，请按评价单元分开核查")
        for material in self.materials:
            if any(len(w) > 300 for w in material.warnings):
                raise ValueError("资料读取提示过长")
            if len({s.locator for s in material.segments}) != len(material.segments):
                raise ValueError("同一文件内的出处须唯一，请加段落或行号")
        if len({c.id for c in self.extra_checks}) != len(self.extra_checks):
            raise ValueError("补充事项的 id 不能重复")
        return self


class PrepareRequest(Project):
    offset: int = Field(default=0, ge=0)
    batch_size: int = Field(default=3, ge=0, le=5)


class Citation(Record):
    """页码用 PDF 页序或连续页范围，定位写数字条号或表号，摘录逐字复制。"""

    chunk_id: UUID
    standard_no: str = Field(min_length=1, max_length=120)
    pages: str = Field(pattern=r"^[1-9]\d{0,5}(?:-[1-9]\d{0,5})?$")
    locator: str = Field(min_length=1, max_length=80)
    quote: str = Field(min_length=6, max_length=1500)


class Finding(Record):
    """每项记录项目原话及出处、对照、结论和依据。缺证时标记 pending。"""

    item_id: str = Field(min_length=1, max_length=100)
    status: Literal["analyzed", "pending", "not_applicable"] = "analyzed"
    fact: str = Field(default="", max_length=1000)
    fact_source: str = Field(default="", max_length=450)
    record_ids: list[str] = Field(default_factory=list, max_length=40)
    job_id: str = Field(default="", max_length=40)
    comparison: str = Field(default="", max_length=2000)
    conclusion: str = Field(default="", max_length=1000)
    citations: list[Citation] = Field(default_factory=list, max_length=8)


class ReviewRequest(Project):
    findings: list[Finding] = Field(default_factory=list, max_length=160)

    @model_validator(mode="after")
    def distinct_findings(self):
        if len({(i.item_id, i.job_id) for i in self.findings}) != len(self.findings):
            raise ValueError("每个事项与岗位组合只能提交一次，请合并该岗位下的证据")
        if len({c.chunk_id for i in self.findings for c in i.citations}) > 100:
            raise ValueError("单次复核最多 100 个独立片段")
        return self
