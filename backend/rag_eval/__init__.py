"""职业健康知识库检索正确性评测（rag_eval）。

把题库里的问题发给运行中的知识库（HTTP 检索接口 + MCP 工具），按“关键数值/公式是否正确、
出处是否找对”打分，并用 RAGAS 的非 LLM 指标给出检索指标，输出可与上一次对比的成绩单。

模块：
    schema          题库 JSONL 的加载与校验（python -m rag_eval.schema 题库.jsonl）
    numbers         技术文本数值规范化与切分
    matching        检索结果 → 证据单元（表格行/句子）→ 逐题判定
    references      题库参考原文（reference_contexts）→ 表格（带列名路径）/ 正文
    selfcheck       完美检索自检（python -m rag_eval.selfcheck 题库.jsonl）：判不中/永远判对的题
    ragas_metrics   RAGAS 0.4.4 非 LLM 指标包装（LLM 指标默认关闭；只作参考、不作验收）
    client          HTTP 检索接口与 MCP 客户端（有限重试、耗时与错误记录）
    ingest          语料入库、确认切分、doc_map.json；建 MCP 用的 API 密钥
    run             评测主程序（python -m rag_eval.run …）
    scorecard       成绩单汇总、中文 Markdown、与上次对比
"""

__version__ = "1.1.0"
