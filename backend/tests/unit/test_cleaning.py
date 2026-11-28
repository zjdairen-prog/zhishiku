from occupational_health.services.extraction.cleaning import clean_text, correct_ocr_text


def test_clean_text_keeps_paragraph_breaks() -> None:
    raw = "第一段内容。\n续写同一段。\n\n第二段内容。"
    cleaned, _ = clean_text(raw)
    assert "\n\n" in cleaned
    paragraphs = cleaned.split("\n\n")
    assert len(paragraphs) == 2
    assert paragraphs[0].startswith("第一段")
    assert paragraphs[1].startswith("第二段")


def test_clean_text_drops_page_numbers_without_losing_paragraphs() -> None:
    raw = "上一段。\n\n12\n\n下一段。"
    cleaned, _ = clean_text(raw)
    assert "上一段" in cleaned
    assert "下一段" in cleaned
    assert "\n\n" in cleaned
    assert all(line.strip() != "12" for line in cleaned.splitlines())


def test_many_blank_lines_are_not_treated_as_repeated_headers() -> None:
    raw = "第一段。\n\n第二段。\n\n第三段。\n\n第四段。"
    cleaned, _ = clean_text(raw)
    # 空行出现 >= 3 次时曾被当成重复页眉页脚删掉，导致按结构切分失效。
    assert cleaned.count("\n\n") == 3
    assert "第一段" in cleaned and "第四段" in cleaned


def test_clean_text_strips_nul_bytes() -> None:
    raw = "第一段含\x00控制字符。\n\n第二段\x00内容。"
    cleaned, _ = clean_text(raw)
    assert "\x00" not in cleaned
    assert "第一段含控制字符" in cleaned
    assert cleaned.count("\n\n") == 1


def test_clean_text_keeps_table_rows() -> None:
    raw = "| 物质 | 限值 |\n| --- | --- |\n| 苯 | 6 |"
    cleaned, _ = clean_text(raw)
    assert "| 苯 | 6 |" in cleaned


def test_known_ocr_errors_are_corrected() -> None:
    # GBZ 159-2004 第 4 页（带水印扫描件）被 MinerU 读错，5℃ 整段丢失。
    raw = "在采样点漏度假和高于35℃、大气压低 98.8kPa 和高于103.4kPa时"
    cleaned, _ = clean_text(raw)
    assert "在采样点温度低于 5℃和高于35℃" in cleaned
    assert "漏度假" not in cleaned
    assert "大气压低于 98.8kPa" in cleaned


def test_old_ocr_phrases_are_rewritten_in_queries() -> None:
    # 旧检索词沿用 OCR 误读写法，查询侧按同一张校正表还原。
    assert correct_ocr_text("采样点漏度") == "采样点温度"
    assert correct_ocr_text("采样点漏度假") == "采样点温度低于 5℃"
