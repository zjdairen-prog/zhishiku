"""Acquire only approved files by digest. No extraction of remote filenames or account data."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORDER = "f1f0151530922fe8e57d22a270a9fd41642d84cd40a83144f918f218540125c2"
APPROVED = frozenset({ORDER})
LIMIT = 128 * 1024 * 1024
FETCH_HOSTS = {
    "niohp.chinacdc.cn",
    "www.chinacdc.cn",
    "www.niohp.net.cn",
    "www.mem.gov.cn",
    "www.nhc.gov.cn",
    "wsbz.nhc.gov.cn",
    "www.mee.gov.cn",
    "www.chinamine-safety.gov.cn",
    "wlt.fujian.gov.cn",
    "gxj.fushun.gov.cn",
    "xcoss.henan.gov.cn",
    "oss.henan.gov.cn",
}
LABELS = {
    "bundle": "随包提供",
    "online": "官网同件",
    "manual": "人工补件",
    "catalog": "仅目录",
    "private": "内部文件",
    "licensed": "须授权自备",
}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def is_sha(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value)


def safe_url(url, *, download=False):
    if not url or any(ord(c) <= 32 or c == "\\" for c in url):
        return False
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.netloc != host
        or not re.fullmatch("[a-z0-9.-]+", host)
    ):
        return False
    if download:
        return host in FETCH_HOSTS and parts.path.lower().endswith((".pdf", ".zip"))
    return (
        host in FETCH_HOSTS
        or host.endswith((".gov.cn", ".chinacdc.cn", ".npc.gov.cn"))
        or host == "hbba.sacinfo.org.cn"
    )


ACQUISITION = "official-v1"
CLIENT_ID = "OHKB"
AGENT = "OHKB/1.1 (user-initiated standards verification)"
STOP_HTTP = {401, 403, 405, 407, 412, 429, 445, 451}


class SitePaused(ValueError):
    """Explicit access restriction, challenge or unavailable access policy."""


def eligibility(row):
    """Bind an entry to the exact reviewed edition, attachment and host."""
    fields = ("id", "number", "sha256", "size", "url", "transport", "bytes", "referrer")
    raw = json.dumps(
        [row.get(field) for field in fields], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode("utf8")).hexdigest()


def reviewed(row):
    rights = row.get("permission") or {}
    return (
        row["mode"] == "online"
        and rights.get("condition") == "confirm_existing_rights"
        and rights.get("binding") == eligibility(row)
        and rights.get("extractable") is True
        and rights.get("redistribution") is False
        and rights.get("professional_use") == "not_granted"
        and rights.get("source_terms") in row["basis"]
        and row["id"] != 487
    )


def host_rules(url):
    """Fetch the publisher's own robots policy once per invocation, with no redirects."""
    from urllib.robotparser import RobotFileParser

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args):
            raise SitePaused("网站规则跳转，请手动核查")

    name = urlsplit(url).hostname
    target = "https://" + name + "/robots.txt"
    robot = RobotFileParser(target)
    try:
        with build_opener(NoRedirect()).open(
            Request(target, headers={"User-Agent": AGENT}), timeout=14
        ) as resp:
            payload = resp.read(512001)
            if (
                resp.status != 200
                or len(payload) > 512000
                or "html" in resp.headers.get("Content-Type", "").lower()
            ):
                raise SitePaused("网站规则无法核实")
            robot.parse(payload.decode("utf-8-sig", "replace").splitlines())
    except HTTPError as e:
        if e.code in (404, 410):
            robot.parse([])
        else:
            raise SitePaused(f"网站规则暂不可用 HTTP {e.code}") from e
    except (OSError, http.client.HTTPException) as e:
        raise SitePaused("网站规则暂不可用") from e
    return robot


class DownloadSession:
    def __init__(self):
        self.rules = {}
        self.paused = {}
        self.last = {}
        self.errors = {}

    def check(self, row):
        url = row["url"]
        check(safe_url(url, download=True), "来源不合规")
        site = urlsplit(url).hostname
        if site in self.paused:
            raise SitePaused(self.paused[site])
        if site not in self.rules:
            self.rules[site] = host_rules(url)
        rules = self.rules[site]
        check(rules.can_fetch(CLIENT_ID, url), "网站规则未允许获取此路径")
        rate = rules.request_rate(CLIENT_ID)
        delay = max(
            1,
            rules.crawl_delay(CLIENT_ID) or 0,
            rate.seconds / max(1, rate.requests) if rate else 0,
        )
        if delay > 60:
            raise SitePaused("站点要求较长间隔，请手动核查")
        wait = self.last.get(site, 0) + delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last[site] = time.monotonic()

    def error(self, row, exc):
        site = urlsplit(row["url"]).hostname
        self.errors[site] = self.errors.get(site, 0) + 1
        if isinstance(exc, SitePaused):
            self.paused[site] = str(exc)
        elif self.errors[site] >= 3:
            self.paused[site] = "该站连续失败，本轮暂停"
        if isinstance(exc, HTTPError):
            return f"HTTP {exc.code}"
        if isinstance(exc, ValueError):
            return str(exc)[:100]
        return type(exc).__name__


class OfficialRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check(safe_url(newurl, download=True), "拒绝非官方地址跳转")
        if getattr(self, "strict", False):
            raise SitePaused("原件地址已跳转，请人工复核来源")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Public download endpoints and reference copies are distinct, immutable identities.
# Additions require a reviewed pair in code, not just a matching number or filename.
EDITION_PAIRS = {
    "0395a78ffcf62e8e55bbd1cd84ba006f9a13e1ad8c1f82a9412eebb975a25d56": (
        "f4b6a87365090ce6377ad3fbe153b1e7046e331304bb681c5e65c13f9d6d153b",
        49,
        "GBZ 331-2024",
    ),
    "026f53b7fc8bcf26641e80cbcccc517d4fb8d993ca65d6269c985ed058a18067": (
        "a46359c1344141ba5e1719cc41a6fd54844e5ed2154620a7e064846a87438ad6",
        487,
        "GB 39800.1-2020",
    ),
}
PRIVATE_GB = frozenset(
    h
    for current, (previous, i, _) in EDITION_PAIRS.items()
    if i == 487
    for h in (current, previous)
)
AQ_INDEX = "https://www.mem.gov.cn/fw/flfgbz/bz/bzwb/index_11.shtml"
AQ_DOCUMENT = (
    "https://www.mem.gov.cn/fw/flfgbz/bz/bzwb/201703/P020190327398853810194.pdf"
)


def choices(rows):
    """Enumerate independent file records without increasing the logical catalog count."""
    for r in rows:
        yield r
        if r.get("legacy"):
            old = {
                k: v
                for k, v in r.items()
                if k not in {"url", "referrer", "transport", "bytes", "legacy"}
            }
            yield {**old, **r["legacy"], "mode": "manual"}


def fingerprints(row):
    return {r["sha256"] for r in choices([row])}


def validate(data):
    check(data["format"] == "ohkb-catalog-1" and data["documents"], "不支持的标准目录")
    ids = set()
    hashes = set()
    aliases = set()
    for row in data["documents"]:
        h = row["sha256"]
        i = row["id"]
        mode = row["mode"]
        check(
            is_sha(h) and h not in hashes and type(i) is int and i > 0 and i not in ids,
            "目录有无效或重复的指纹或编号",
        )
        check(
            mode in LABELS
            and 0 < row["size"] <= LIMIT
            and row["suffix"] in (".pdf", ".md"),
            "文件类型或大小异常",
        )
        check(all(safe_url(url) for url in row["references"]), "来源链接异常")
        if row.get("referrer"):
            check(
                row["referrer"] == AQ_INDEX
                and row.get("url") == AQ_DOCUMENT
                and AQ_INDEX in row["references"],
                "官网发布页与附件不符",
            )
        if row.get("legacy"):
            old = row["legacy"]
            check(
                set(old) == {"sha256", "size", "title", "issued", "effective", "status"}
                and (
                    mode == "online"
                    or (mode == "manual" and i == 49)
                    or (mode == "licensed" and i == 487)
                )
                and row["suffix"] == ".pdf"
                and 0 < old["size"] <= LIMIT
                and old["sha256"] not in aliases
                and EDITION_PAIRS.get(h) == (old["sha256"], i, row["number"]),
                "未核准的同版文件",
            )
            aliases.add(old["sha256"])
        if h in PRIVATE_GB or i == 487:
            check(
                mode in ("manual", "licensed") and i == 487 and h in PRIVATE_GB,
                "第 487 项仅允许授权导入或只读核对",
            )
        if mode == "licensed":
            check(
                i == 487 and h in EDITION_PAIRS and not row.get("url"),
                "受限标准不可在线获取",
            )
        if mode == "bundle":
            check(
                h in APPROVED and is_sha(row["zip_sha256"]) and row["points"] > 0,
                "未核准的公开文件",
            )
        if mode == "online":
            check(
                row["suffix"] == ".pdf"
                and safe_url(row["url"], download=True)
                and row["url"] in row["references"]
                and row["status"] != "excluded"
                and (row["url"].lower().endswith(".zip") or row["transport"] == h)
                and is_sha(row["transport"])
                and 0 < row["bytes"] <= LIMIT,
                "下载来源不合规",
            )
        elif row.get("url"):
            raise ValueError("禁止自动获取此文件")
        ids.add(i)
        hashes.add(h)
    check(hashes.isdisjoint(aliases), "原件与对照件重复")
    check(len(hashes) == data["total"], "目录记录数不完整")
    for a, b, kind in data["relations"]:
        check(
            a in hashes
            and b in hashes
            and a != b
            and kind in ("amends", "replaces", "corrects", "supplements"),
            "关系引用不完整",
        )
    return data


def inventory_probe(data, legacy=False):
    """Read-only old-schema identity list. Never used for download or import."""
    records = []
    for entry in data["documents"]:
        r = dict(entry)
        old = r.pop("legacy", None)
        if old and legacy:
            r.update(old)
        if r["mode"] in ("online", "licensed"):
            r["mode"] = "manual"
            for field in ("url", "referrer", "transport", "bytes"):
                r.pop(field, None)
        records.append(r)
    return validate(dict(data, documents=records))


def catalog(bundle, info):
    path = bundle / "catalog.json"
    check(
        is_sha(info.get("catalog")) and sha(path) == info["catalog"],
        "目录与发行清单不匹配",
    )
    return validate(json.loads(path.read_bytes()))


def public_path(bundle, row):
    check(row["mode"] == "bundle" and row["sha256"] in APPROVED, "缺少公开分发依据")
    path = bundle / (row["sha256"] + ".zip")
    check(
        not path.is_symlink() and sha(path) == row["zip_sha256"], "随包原件或索引已损坏"
    )
    return path


def obtain(cache, row, opener, session=None):
    check(
        row.get("id") != 487
        and row.get("mode") != "licensed"
        and row.get("transport") not in PRIVATE_GB
        and "bcea969acec24642a63dbacac55fcde2" not in row.get("url", "").lower(),
        "不提供 GB 39800.1 个人版自动下载",
    )
    url = row["url"]
    check(safe_url(url, download=True), "不是许可的官方入口")
    digest = row["transport"]
    size = row["bytes"]
    check(is_sha(digest) and 0 < size <= LIMIT, "远程文件大小异常")
    target = cache / digest
    check(
        not target.is_symlink() and target.resolve().parent == cache.resolve(),
        "缓存文件不能为链接",
    )
    if target.is_file() and target.stat().st_size == size and sha(target) == digest:
        return target
    tmp = cache / (digest + ".part")
    check(not tmp.is_symlink() and not target.is_symlink(), "缓存目录包含链接")
    for trial in range(3):
        offset = tmp.stat().st_size if tmp.exists() else 0
        if offset >= size:
            if offset == size and sha(tmp) == digest:
                break
            tmp.unlink()
            offset = 0
        req = Request(
            url,
            headers={"User-Agent": AGENT, "Accept-Encoding": "identity"},
        )
        if row.get("referrer"):
            check(url == AQ_DOCUMENT and row["referrer"] == AQ_INDEX, "发布页不匹配")
            req.add_unredirected_header("Referer", AQ_INDEX)
        if offset:
            req.add_header("Range", f"bytes={offset}-")
        try:
            if session:
                session.check(row)
            with opener.open(req, timeout=35) as response:
                if "html" in response.headers.get("Content-Type", "").lower():
                    raise SitePaused("官网要求人工访问，请查看官方入口")
                check(safe_url(response.geturl(), download=True), "非官方链接")
                if response.status == 206:
                    check(
                        response.headers.get("Content-Range")
                        == f"bytes {offset}-{size - 1}/{size}",
                        "断点续传位置有误",
                    )
                else:
                    check(response.status == 200, "官网暂不可用")
                    offset = 0
                with tmp.open("ab" if offset else "wb") as f:
                    while chunk := response.read(128 * 1024):
                        check(f.tell() + len(chunk) <= size, "官网文件大小已变化")
                        f.write(chunk)
            if tmp.stat().st_size == size:
                break
        except HTTPError as exc:
            if exc.code in STOP_HTTP or exc.headers.get("Retry-After"):
                raise SitePaused(
                    f"官网限制访问 HTTP {exc.code}，请按站点要求核查"
                ) from exc
            if exc.code not in {408, 500, 502, 503, 504} or trial == 2:
                raise
        except (OSError, http.client.HTTPException):
            if trial == 2:
                raise
        time.sleep(1 + trial)
    check(tmp.is_file() and tmp.stat().st_size == size, "下载未完成，可重试续传")
    if sha(tmp) != digest:
        tmp.unlink()
        raise ValueError("官网附件已变化，请核实版本")
    os.replace(tmp, target)
    return target


def resolve_pdf(cache, row, opener, session=None):
    h = row["sha256"]
    check(is_sha(h), "原件指纹异常")
    target = cache / h
    check(
        not target.is_symlink() and target.resolve().parent == cache.resolve(),
        "缓存原件不能为链接",
    )
    if (
        row["transport"] != h
        and target.is_file()
        and target.stat().st_size == row["size"]
        and sha(target) == h
    ):
        return target
    path = obtain(cache, row, opener, session)
    if row["transport"] == h:
        return path
    # ZIP attachments may contain multiple standards. Select by size and hash only.
    with zipfile.ZipFile(path) as z:
        members = z.infolist()
        check(
            len(members) <= 1024 and sum(x.file_size for x in members) <= 4 * LIMIT,
            "附件展开过大",
        )
        for info in members:
            if info.file_size != row["size"] or not info.filename.lower().endswith(
                ".pdf"
            ):
                continue
            with z.open(info) as f:
                data = f.read(row["size"] + 1)
            if data.startswith(b"%PDF") and hashlib.sha256(data).hexdigest() == h:
                with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
                    f.write(data)
                os.replace(f.name, cache / h)
                return cache / h
    raise ValueError("官方压缩包缺少对应原件")


def local_files(folder, rows):
    found = {}
    if not folder:
        return found
    folder = folder.resolve(strict=True)
    check(folder.is_dir(), "请选择本人有权使用的原件目录")
    by_hash = {r["sha256"]: r for r in rows if r["mode"] not in ("catalog", "bundle")}
    sizes = {r["size"] for r in by_hash.values()}
    for base, dirs, files in os.walk(folder, followlinks=False):
        for name in files:
            p = Path(base) / name
            if p.suffix.lower() not in (".pdf", ".md") or p.is_symlink():
                continue
            if folder not in p.resolve().parents or p.stat().st_size not in sizes:
                continue
            h = sha(p)
            if h in by_hash and p.suffix.lower() == by_hash[h]["suffix"]:
                found[h] = p
    return found


def stage(
    bundle,
    home,
    data,
    folder,
    existing,
    *,
    online=False,
    ids=None,
    limit=None,
    log=print,
    license_sha=None,
    confirmed=False,
):
    rows = data["documents"]
    gated = data.get("acquisition") == ACQUISITION
    if gated and online:
        check(confirmed is True, "必须先确认官网自动获取、本地保存及索引权限")
        check(
            all(reviewed(r) for r in rows if r["mode"] == "online"),
            "许可登记与原件不符，禁止联网",
        )
    if ids:
        check(ids.issubset({r["id"] for r in rows}), "目录中没有所选序号")
    selected = [
        r
        for r in rows
        if (not ids or r["id"] in ids) and not fingerprints(r).intersection(existing)
    ]
    found = local_files(folder, list(choices(selected)))
    cache = home / "official-cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    check(cache.resolve().parent == home and not cache.is_symlink(), "下载目录异常")
    redirects = OfficialRedirects()
    redirects.strict = gated
    opener = build_opener(redirects)
    session = DownloadSession() if gated and online else None
    prepared = {}
    failed = {}
    downloads = 0
    unavailable = {}
    archives = set()
    for r in sorted(selected, key=lambda x: x["mode"] != "bundle"):
        h = r["sha256"]
        if r["mode"] == "bundle":
            prepared[h] = public_path(bundle, r)
            continue
        if r["mode"] == "catalog":
            continue
        if r["id"] == 487 or r["mode"] == "licensed":
            if license_sha in fingerprints(r) and license_sha in found:
                prepared[license_sha] = found[license_sha]
            else:
                log(
                    "第 487 项仅保留目录和一般防护义务提示。需有效机构许可及匹配原件，禁止下载个人版作专业用途。"
                )
            continue
        if h in found:
            prepared[h] = found[h]
            continue
        previous = r.get("legacy", {}).get("sha256")
        if previous in found:
            prepared[previous] = found[previous]
            continue
        if r["mode"] != "online" or not online or (limit and downloads >= limit):
            continue
        downloads += 1
        if r["transport"] in unavailable:
            failed[h] = unavailable[r["transport"]]
            continue
        log(f"核对官网附件 {downloads} · #{r['id']} {r['number']}")
        try:
            if session and h != r["transport"]:
                archives.add(r["transport"])
            prepared[h] = (
                resolve_pdf(cache, r, opener, session)
                if session
                else resolve_pdf(cache, r, opener)
            )
            if session:
                session.errors[urlsplit(r["url"]).hostname] = 0
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            zipfile.BadZipFile,
            RuntimeError,
        ) as exc:
            detail = session.error(r, exc) if session else type(exc).__name__
            unavailable[r["transport"]] = detail
            failed[h] = detail
            log(f"#{r['id']} {detail}，未写入。请核查官网或重试。")
    for digest in archives:
        file = cache / digest
        if (
            is_sha(digest)
            and not file.is_symlink()
            and file.is_file()
            and sha(file) == digest
        ):
            file.unlink()
    return prepared, failed


def license_record(path):
    check(
        path
        and path.is_file()
        and not path.is_symlink()
        and path.stat().st_size <= 16384,
        "请选择核验记录 JSON",
    )
    record = json.loads(path.read_bytes())
    check(
        isinstance(record, dict) and record.get("standard") == "GB 39800.1-2020",
        "机构授权记录格式不正确",
    )
    proof = path.parent / "evidence.pdf"
    check(
        proof.is_file()
        and not proof.is_symlink()
        and 0 < proof.stat().st_size <= 32 * 1024**2
        and sha(proof) == record.get("evidence_sha256"),
        "缺少同目录的 evidence.pdf 或证明文件摘要不匹配",
    )
    check(
        record.get("approved") is True and is_sha(record.get("sha256")),
        "未核实授权或原件指纹无效",
    )
    return record


def materialize(folder, data, prepared, reviews=None, permission=None):
    # Never mount the user's source folder or backups into the container.
    for row in data["documents"]:
        check(
            len(fingerprints(row).intersection(prepared)) <= 1,
            "不能同时写入同一目录的两份文件",
        )
    for r in choices(data["documents"]):
        h = r["sha256"]
        if h not in prepared:
            continue
        if h in PRIVATE_GB:
            check(
                permission and license_record(permission)["sha256"] == h,
                "授权记录与准备导入的副本不对应",
            )
        packed = r["mode"] == "bundle"
        check(
            r["mode"] != "catalog" and (not packed or h in APPROVED), "非授权随包内容"
        )
        dest = folder / (h + (".zip" if packed else r["suffix"]))
        shutil.copyfile(prepared[h], dest)
        check(sha(dest) == (r["zip_sha256"] if packed else h), "文件已变化，拒绝入库")
    if permission:
        license_record(permission)
        shutil.copyfile(permission, folder / "gb39800.1.json")
        shutil.copyfile(permission.parent / "evidence.pdf", folder / "evidence.pdf")
    if reviews:
        check(
            reviews.is_file() and reviews.stat().st_size <= 64 * 1024**2,
            "校订文件过大或不存在",
        )
        shutil.copyfile(reviews, folder / "reviewed_tables.json")
    (folder / "plan.json").write_text(
        json.dumps({"catalog": data, "apply": list(prepared)}, ensure_ascii=False),
        "utf8",
    )


def report(data, state, failures=None):
    failures = failures or {}
    statuses = {}
    exact = 0
    variants = []
    stored = 0
    for r in data["documents"]:
        h = r["sha256"]
        legacy = r.get("legacy", {}).get("sha256")
        if (legacy or h) in state["searchable"]:
            exact += 1
        elif legacy and h in state["searchable"]:
            variants.append(r["id"])
        stored += bool(fingerprints(r).intersection(state["stored"]))
        statuses[str(r["id"])] = (
            "已检索"
            if fingerprints(r).intersection(state["searchable"])
            else "机构使用授权待核"
            if r.get("id") == 487 or r.get("mode") == "licensed"
            else "原件已存，需复核"
            if fingerprints(r).intersection(state["stored"])
            else "获取失败，可重试"
            if h in failures
            else "同号异件，保留原库"
            if r["number"] and r["number"] in state["numbers"]
            else "未入库"
        )
    n = sum(s == "已检索" for s in statuses.values())
    return dict(
        catalog=data["version"],
        total=data["total"],
        searchable=n,
        stored=stored,
        exact=exact,
        variants=variants,
        points=state["points"],
        reviews=state["reviews"],
        bound_reviews=state.get("bound_reviews", 0),
        expected_points=data["points"],
        expected_reviews=data["reviews"],
        status=statuses,
        failed_ids=[
            r["id"]
            for r in data["documents"]
            if statuses[str(r["id"])] == "获取失败，可重试"
        ],
        failure_details={
            str(r["id"]): failures[r["sha256"]]
            for r in data["documents"]
            if statuses[str(r["id"])] == "获取失败，可重试"
        },
        official_total=sum(r["mode"] == "online" for r in data["documents"]),
        official_searchable=sum(
            r["mode"] == "online" and statuses[str(r["id"])] == "已检索"
            for r in data["documents"]
        ),
        missing_ids=[
            r["id"]
            for r in data["documents"]
            if not fingerprints(r).intersection(state["stored"])
        ],
        review_ids=[
            r["id"]
            for r in data["documents"]
            if fingerprints(r).intersection(state["stored"])
            and statuses[str(r["id"])] != "已检索"
        ],
    )
