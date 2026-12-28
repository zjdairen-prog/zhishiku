"""Locate a checked paragraph in the current published document, independent of ranking."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from occupational_health.core.config import get_settings
from occupational_health.core.errors import ApiError
from occupational_health.db.models.content import Chunk
from occupational_health.db.models.documents import Document, DocumentVersion
from occupational_health.db.session import SessionLocal
from occupational_health.services.reporting.locators import HEADING
from occupational_health.services.reporting.verified import FOCUSED_ON, MAIN, SOURCES


@dataclass(frozen=True)
class Section:
    number: str
    digest: str
    page: int
    locator: str
    phrases: tuple[str, ...]
    note: str


def _digest(number: str) -> str:
    return next(k for k, v in SOURCES.items() if v["no"] == number)


WOOD = "核实天然木材或木质人造板是否为主要材料，不以家具厂、打磨或喷漆推定材质。"
ETHANOL_NOTE = (
    "乙醇（Ethanol，CAS 64-17-5）在所核 GBZ 2.1—2019 表1及基准日已生效的修改单中未列独立空气限值。"
    "不得套用乙醇胺、甲醇、境外参考值，也不能据此判定无危害或达标。"
)
VENT = Section(
    "WS 704-2010",
    _digest("WS 704-2010"),
    8,
    "7.13",
    (
        "喷漆或喷涂作业",
        "独立的密闭喷漆间",
        "上送下排",
        "操作人员工作位置处的风速不小于0.8m/s",
        "水帘",
    ),
    "按人员工作位置核查，另查水帘、流水排毒、冲洗及水质。"
    "手动喷漆房须另核 WS/T 758 的适用范围和控制面测定方法。",
)
ETHANOL = Section(
    "GBZ 2.1-2019",
    MAIN,
    40,
    "6.3.4",
    ("尚未制定OELs", "国内外权威机构", "本用人单位", "控制劳动者的接触"),
    "本条是控制原则，不能据此给乙醇填写国内法定数值。",
)
CHEMICAL_TABLE = Section(
    "GBZ 2.1-2019",
    MAIN,
    6,
    "4.1",
    ("化学有害因素", "职业接触限值见表1"),
    "仅用于核实主件和表号。苯的现行行值应从已生效的第1号修改单读取。",
)
SCOPES = {
    f"WS/T {part}-2015": Section(
        f"WS/T {part}-2015",
        _digest(f"WS/T {part}-2015"),
        3,
        "1",
        ("适用于", "木制家具制造业", stage),
        WOOD + note,
    )
    for part, stage, note in (
        (747, "预评价", "核对建设性质、利旧与共用设施，不能由方案推定实际运行效果。"),
        (748, "现状评价", "核实投产情况、正常生产工况与代表性。"),
        (749, "控制效果评价", "核实实际实施范围和正常试运行工况，核对原有工程的相互影响。"),
    )
}
SCOPES.update(
    {
        "GBZ/T 229.1-2025": Section(
            "GBZ/T 229.1-2025",
            "e70289128a47e1c98b0605baa5e53f6a938311ea46336906e399280e2ded543e",
            3,
            "1",
            ("适用于", "生产性粉尘作业", "分级及管理"),
            "先核实接尘事实、粉尘类别与例外，再按第4章核查游离二氧化硅含量、接触限值比值和体力劳动强度。打磨工序本身不能支持分级。",
        ),
        "GBZ/T 195-2007": Section(
            "GBZ/T 195-2007",
            "63501a5f874304e5181dc7bdbf7a8f857f4e67ca05b2768061671ea0e6eab6ca",
            4,
            "1",
            ("仅存在有机溶剂作业场所", "不适用于", "有害气体和粉尘"),
            "核全单位作业场所、其他有害气体及粉尘等。混合物另核第3.2条的用途和质量占比条件。"
            "单个岗位使用稀释剂或清洗剂不足以确认适用。",
        ),
        "WS 717-2015": Section(
            "WS 717-2015",
            _digest("WS 717-2015"),
            4,
            "1",
            ("适用于棉纺织业", "不适用于石棉等矿棉", "防尘防毒"),
            "核实纺织原料和产尘、接毒工序，排除石棉等矿棉。查第5.2.3条的布机及细纱机间吸尘措施，噪声另查专门依据。",
        ),
    }
)


# Exact masked paragraphs, independent of database-generated IDs. A changed OCR
# negation, operand or threshold needs a new comparison with the page image.
_PARAGRAPHS = {
    ("WS/T 747-2015", "1"): "cb52a9cd76bdbed30d18626a158d6ddf6803b9f08da0f1d672c065c1da70717a",
    ("WS/T 748-2015", "1"): "cd1a3da7b0501efe7c5dac7d4fb70e096d33aa7eccc9fdbf633aaa0f5ef1f95d",
    ("WS/T 749-2015", "1"): "c1032d51430a9ff13451c8f24fb1e92c11479322a11cfb3be05fee4c43c67ced",
    ("GBZ/T 229.1-2025", "1"): "4ac8705153904a3e106e1d47e7a156b58c5c52ab6ca1f003697de4ff0f608be3",
    ("GBZ/T 195-2007", "1"): "c76a4ae888d3fe693f5fc07bb5772e66ce4f0d0d0451ea88256e931471cd648e",
    ("WS 717-2015", "1"): "59e7b999a651c91186d7e365fdd51304559d8e41d5a7dd76bbe90a6c1b897c1e",
    ("WS 704-2010", "7.13"): "507ae959c17107843af32a35acf343055c60561ac08491fd82b6f17f9e80db8b",
    ("GBZ 2.1-2019", "6.3.4"): "6b53393a35b61945e54234ecb950620c1ef26de5874727ec0e94ff8830e273ab",
    ("GBZ 2.1-2019", "4.1"): "da877875c5b7e17a7d11c168e856a87dbdcee75c2a47a19c62e38fca02117049",
}


def checked_file(digest):
    try:
        root = get_settings().storage_root.resolve()
        path = (root / "objects" / digest[:2] / (digest + ".pdf")).resolve()
        if root not in path.parents:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest
    except (OSError, RuntimeError):
        return False


def read_published(digest, page, as_of, *, chunk_id=None):
    """Require current visible parent, exact PDF bytes, version, and masked body."""
    from occupational_health.services.documents.chunk_review import ChunkReviewService

    if not as_of or as_of > FOCUSED_ON or not checked_file(digest):
        return
    stmt = (
        select(Chunk.id)
        .join(DocumentVersion, DocumentVersion.id == Chunk.version_id)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            DocumentVersion.content_sha256 == digest,
            Document.current_version_id == Chunk.version_id,
            Document.deleted_at.is_(None),
            Document.active_pipeline_revision == Chunk.pipeline_revision,
            Chunk.index_visible.is_(True),
            Chunk.page_start <= page,
            Chunk.page_end >= page,
            Chunk.chunk_role != "child",
            Chunk.block_type == ("table" if chunk_id else "text"),
        )
    )
    with SessionLocal() as db:
        ids = list(db.scalars(stmt.order_by(Chunk.ordinal, Chunk.id)))
        if chunk_id:
            child = db.get(Chunk, UUID(str(chunk_id)))
            if not child or child.is_edited or not child.index_visible:
                return
            parent = child.parent_chunk_id if child.chunk_role == "child" else child.id
            if str(parent) not in {str(k) for k in ids}:
                return
            # Reopen through the requested ID so visibility checks cover both levels.
            ids = [child.id]
    for key in ids:
        try:
            hit = ChunkReviewService().get_chunk(key, as_of)
        except ApiError as exc:
            if exc.status_code not in {404, 429, 503}:
                raise
            continue
        if (
            (hit.get("version_check") or {}).get("status") == "eligible"
            and not hit.get("needs_review")
            and not hit.get("review_reasons")
            and hit.get("lifecycle_status") == "current"
            and not hit.get("is_edited")
        ):
            yield hit


def section_hit(spec, as_of, reader):
    for hit in reader(spec.digest, spec.page, as_of):
        if hit["standard_no"] != spec.number or hit.get("document_role") != "main":
            continue
        text = hit["text"]
        heads = list(HEADING.finditer(text))
        for idx, m in enumerate(heads):
            if m["loc"] != spec.locator:
                continue
            stop = heads[idx + 1].start() if idx + 1 < len(heads) else len(text)
            para = text[m.start() : stop].strip()
            compact = re.sub(r"\s+", "", para)
            if all(s in compact for s in spec.phrases) and hashlib.sha256(
                compact.encode()
            ).hexdigest() == _PARAGRAPHS.get((spec.number, spec.locator)):
                return dict(hit, chunk_id=str(hit["id"]), kind="chunk", text=para)
    return None
