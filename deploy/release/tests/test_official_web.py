"""Exercise the web importer with synthetic HTML. No original pages or network."""

import hashlib
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import official_web as web


def test_sources_are_distinct_and_bound():
    assert set(web.WEB_SOURCES) == {162, 488, 542}
    seen = set()
    for number, (url, raw, md) in web.WEB_SOURCES.items():
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.hostname.endswith(".gov.cn")
        for digest in (raw, md):
            assert re.fullmatch("[a-f0-9]{64}", digest) and digest not in seen
            seen.add(digest)
        with pytest.raises(ValueError, match="原始指纹"):
            web.extract(number, b'<meta http-equiv="refresh" content="0;url=/login">')
    with pytest.raises(ValueError, match="未经核验"):
        web.extract(1, b"")


def pin(monkeypatch, number, html, result, paragraphs):
    attr, selector, *_ = web._PAGES[number]
    monkeypatch.setitem(web._PAGES, number, (attr, selector, "样例", paragraphs, 2))
    raw = html.encode()
    monkeypatch.setitem(
        web.WEB_SOURCES,
        number,
        (
            web.WEB_SOURCES[number][0],
            hashlib.sha256(raw).hexdigest(),
            hashlib.sha256(result.encode()).hexdigest(),
        ),
    )
    return raw


NOTICE = (
    '<p>导航</p><div id="contentDiv">'
    "<table><tr><td>页面元数据</td></tr></table>"
    "<p>通知</p><p>样例</p><p>第一条&nbsp;甲</p><p><strong>第二条</strong> 乙</p>"
    "</div><p>页脚</p>"
)
NOTICE_MD = "通知\n\n# 样例\n\n第一条 甲\n\n第二条 乙\n"


def test_extract_only_notice_and_reject_cross_page_or_changed_bytes(monkeypatch):
    raw = pin(monkeypatch, 162, NOTICE, NOTICE_MD, 4)
    assert web.extract(162, raw) == NOTICE_MD.encode()
    with pytest.raises(ValueError, match="原始指纹"):
        web.extract(542, raw)
    with pytest.raises(ValueError, match="原始指纹"):
        web.extract(162, raw + b" ")
    pin(monkeypatch, 162, NOTICE, NOTICE_MD + "意外变化", 4)
    with pytest.raises(ValueError, match="正文指纹"):
        web.extract(162, raw)


@pytest.mark.parametrize(
    "changed,reason",
    [
        (NOTICE * 2, "正文"),
        (NOTICE.replace("</div>", ""), "正文"),
        (NOTICE.replace("<p>通知</p>", ""), "正文"),
        (NOTICE.replace("第二条", "第一条"), "条号"),
        (NOTICE.replace("第二条", "第三条"), "条号"),
        (NOTICE.replace("<p>通知", "<script>go()</script><p>通知"), "网页元素"),
    ],
)
def test_structural_guards_remain_if_source_pin_changes(monkeypatch, changed, reason):
    raw = pin(monkeypatch, 162, changed, NOTICE_MD, 4)
    with pytest.raises(ValueError, match=reason):
        web.extract(162, raw)


def test_article_numbers_and_title_outside_container(monkeypatch):
    assert [web._article(n) for n in (9, 10, 11, 20, 25, 73, 88)] == [
        "第九条",
        "第十条",
        "第十一条",
        "第二十条",
        "第二十五条",
        "第七十三条",
        "第八十八条",
    ]
    html = '<div id="BodyLabel"><p>历次修订</p><p>第一条 甲</p><p>第二条 乙</p></div>'
    md = "# 样例\n\n历次修订\n\n第一条 甲\n\n第二条 乙\n"
    assert web.extract(542, pin(monkeypatch, 542, html, md, 3)) == md.encode()


def test_nested_div_table_with_spans_glyphs_and_footer(monkeypatch):
    monkeypatch.setattr(web, "_TABLES", ((5, 3, 2),))
    html = (
        '<div class="TRS_Editor"><p>样例</p><p>第一条 甲</p><p>表1 测试</p>'
        '<div><table><tr><th rowspan="2"><p>项○２</p></th>'
        '<th colspan="2">m<sup>3</sup></th></tr><tr><th>A</th><th>B</th></tr>'
        '<tr><td rowspan="2">X<sub>2</sub></td><td>0.032</td><td>1</td></tr>'
        '<tr><td>0.021</td><td>2</td></tr><tr><td colspan="3">附注</td></tr>'
        "</table></div><p>第二条 乙</p></div>"
    )
    md = (
        "# 样例\n\n第一条 甲\n\n表1 测试\n\n"
        "| 项○２ | m³ / A | m³ / B |\n| --- | --- | --- |\n"
        "| X₂ | 0.032 | 1 |\n| X₂ | 0.021 | 2 |\n\n附注\n\n第二条 乙\n"
    )
    assert web.extract(488, pin(monkeypatch, 488, html, md, 4)) == md.encode()
    for broken in (
        html.replace('rowspan="2"', 'rowspan="1"'),
        html.replace('rowspan="2"', 'rowspan="6"'),
        html.replace("<td>0.032</td>", "<td></td>"),
        html.replace("表1 ", "表2 "),
        html.replace("<table>", "<table><tr></tr>"),
    ):
        raw = pin(monkeypatch, 488, broken, md, 4)
        with pytest.raises(ValueError, match="法规表"):
            web.extract(488, raw)
