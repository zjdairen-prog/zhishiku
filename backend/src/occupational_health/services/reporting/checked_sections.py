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
REPORT_DOCUMENT = "0395a78ffcf62e8e55bbd1cd84ba006f9a13e1ad8c1f82a9412eebb975a25d56"
DIRECT_SECTIONS = {
    "report_conclusion": Section(
        "GBZ 331-2024",
        REPORT_DOCUMENT,
        16,
        "6.2.9.2.5",
        ("评价结论", "分项结论", "综合评价", "分级结论"),
        "仅用于现状评价。逐项核对现场证据和分级条件，不能由报告格式推出符合性。",
    ),
    "report_recommendations": Section(
        "GBZ 331-2024",
        REPORT_DOCUMENT,
        16,
        "6.2.9.2.6",
        ("补充措施和建议", "分项结论", "优先控制原则"),
        "现状评价应逐项对应问题和建议，另查具体工程与岗位标准。",
    ),
    "ppe": Section(
        "GB 39800.1-2020",
        "026f53b7fc8bcf26641e80cbcccc517d4fb8d993ca65d6269c985ed058a18067",
        5,
        "3.6",
        ("结合所在行业", "个体防护装备配备", "管理"),
        "先核行业分册、岗位风险和配备记录。此处不支持直接判断具体装备合格。",
    ),
    "spray_ventilation": Section(
        "WS/T 758-2016",
        "1c248d7f2fcc7002275a8e8dad07db10e7221643142e2d2cd7767f01bece7f26",
        7,
        "7.1",
        ("手动喷漆房", "通风设施", "净化装置", "排放"),
        "限符合该规程适用范围的家具制造业手动喷漆房。装置设置和实际控制效果须分开核实。",
    ),
}


def direct_section(item, stage):
    key = item["id"]
    if key in ("report_conclusion", "report_recommendations") and stage != "现状评价":
        return None
    spec = DIRECT_SECTIONS.get(key)
    if spec and any(
        n in (spec.number, spec.number.rsplit("-", 1)[0]) for n in item.get("standards", ())
    ):
        return spec
    return None


REUSE = Section(
    "GBZ/T 196-2025",
    "83052c41080a3b30cd5daf2ef138315c0d1fcb91c83ffb036b55b1682edb29b6",
    5,
    "6.1",
    ("评价范围", "可行性研究报告", "建设项目利旧", "职业卫生管理情况"),
    "先确认改扩建、技术改造或技术引进项目边界，再核对利旧项目与管理资料。",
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


# Alternative exact paragraph digests verified on the same PDF page after
# local extraction (NFKC punctuation, wrapped headings and OCR line breaks).
_LOCAL_PARAGRAPHS = {
    (
        "GBZ 331-2024",
        "6.2.9.2.5",
    ): "fa57058f99376c39b799ac4323dffc21d8ab4d9ae81066368af97f3616fad19f",
    (
        "GBZ 331-2024",
        "6.2.9.2.6",
    ): "5f6aae955d5f9d0ee9b2f79f82c988c9b1f7cc1c9536a3d0d25b5c4d4e5645d2",
    ("WS/T 758-2016", "7.1"): "5f1afd019dc85f1fe2cff609b1453affd90674a4a2dd085ffedb99b52119e53c",
    ("GB 39800.1-2020", "3.6"): "c937253ed11e1f98c84febcebd4d150aab30efd0ac5420b93ec254badd0120e6",
    ("GBZ/T 196-2025", "6.1"): "121951e6b935a2477b9b0d5a7ea4b5ea8fd672ce2bb3eb52f01d59a1e0cfad85",
    ("GBZ/T 229.1-2025", "1"): "aa4d6ace6d2ffc5d7ab90f03cbcb7316c7b082f442dbc60512f4b5c02eac4406",
    ("GBZ/T 195-2007", "1"): "146c1bf1ba7322476c8138a7832fb8a7c36e8706f9502b03ea340edeedf96155",
    ("GBZ 2.1-2019", "4.1"): "dc4d6904cfd1500101239502fe6b3387343364b159be3cab77d474463cb36761",
    ("GBZ 2.1-2019", "6.3.4"): "b1d8160c737511db2405a8abc36647bdb6f4aca6a86459d033d50dc3c6ecf363",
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


def read_published(digest, page, as_of, *, chunk_id=None, native_id=None):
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
            Chunk.block_type == ("table" if chunk_id or native_id else "text"),
        )
    )
    if native_id:
        from occupational_health.services.reporting.checked_limits import NATIVE_VERSION

        stmt = stmt.where(
            Chunk.chunker_version == NATIVE_VERSION,
            Chunk.table_id == native_id,
            Chunk.is_edited.is_(False),
            Chunk.page_start == page,
            Chunk.page_end == page,
        )
    with SessionLocal() as db:
        ids = list(db.scalars(stmt.order_by(Chunk.ordinal, Chunk.id)))
        if native_id:
            if len(ids) != 1:
                return
            child = db.scalar(
                select(Chunk.id)
                .join(Document, Document.id == Chunk.document_id)
                .where(
                    Chunk.parent_chunk_id == str(ids[0]),
                    Chunk.chunk_role == "child",
                    Chunk.table_id == native_id,
                    Chunk.chunker_version == NATIVE_VERSION,
                    Chunk.index_visible.is_(True),
                    Chunk.is_edited.is_(False),
                    Chunk.version_id == Document.current_version_id,
                    Chunk.pipeline_revision == Document.active_pipeline_revision,
                )
                .limit(1)
            )
            if not child:
                return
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
            ).hexdigest() in (
                _PARAGRAPHS.get((spec.number, spec.locator)),
                _LOCAL_PARAGRAPHS.get((spec.number, spec.locator)),
            ):
                return dict(hit, chunk_id=str(hit["id"]), kind="chunk", text=para)
    return None
