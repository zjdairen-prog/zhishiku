# rag_eval：职业健康知识库检索正确性评测

一句话：拿一套“带标准答案的问题”（题库）去问正在运行的知识库，看它给出的**关键数值、公式、出处**对不对，
出一份中文成绩单；以后每次改代码都跑一遍，和上一次对比，列出哪些题变好了、哪些变坏了。

同时测两条路：

- **HTTP 检索接口**（`POST /api/v1/search`，网页用的就是它）；
- **MCP**（`/mcp/` 上的 `search_knowledge` 工具，Claude 拿到的就是它的返回）。

评测程序只读知识库的返回，不改知识库里的任何东西（`ingest` 子命令除外：它负责把评测语料传进去）。

## 一、测什么、怎么算

每道题的主问法和每个改写问法（`alt_queries`）都分别问一遍，两条路各问一遍，每一次叫一个“样本”。

| 指标 | 含义 |
|---|---|
| found@1 / found@5（关键数值命中率） | 第 1 条 / 前 K 条结果里，有没有一个**来自 `expected_docs` 原件**的表格行或一句话**同时**包含锚点 `key`（物质名、CAS 号、条款号……）和全部 `expect` 值。表格能解析出列名时，值必须落在列名包含 `field` 的那一列（如 PC-TWA 列）；分档物质（`PC-TWA/铅尘`）的子项名要在同一行或同一子行。网页和 MCP 都计入默认展示的 `clause_context`，相同正文只计一次。表格分别按 `table.rows` 和 `table_markdown` 判。`expected_docs` 为空的题不参与。 |
| 含上下文 found@5 | 同上，但把 HTTP 的 `parent_text` 也算上（网页默认不显示，要点开才有）。只在 `parent_text` 里才有的，诊断记为 `parent_only`。 |
| 不限出处 found@5 | 同 found@5，但不看文档是不是指定原件（`found_any_doc_rank`）。 |
| 出处 doc@5 | 前 K 条结果里有没有 `expected_docs` 里的任何一份原件（文件名宽松匹配；给了 `--doc-map` 时按 document_id 匹配）。 |
| 误导值率 | 设了 `forbidden` 的样本里，有多少次把误导值（被修改单改掉的旧值、解析粘连出来的值）和 `key` 绑在同一行（对应列）/同一句给出，且**该行/该句附近**没有写明修改单（“修改单/已修订/已修改/修订为/修改为/已替代/已废止”，或接口将来提供的 `row_amendments` 含该行）。只有文档级提示（`amendment_notice`、`related_documents`、`lifecycle_status`、文档名里有“修改单”）的**照样算误导**，另记 `forbidden_hit_doc_notice`（“其中仅文档级提示”）。表头丢失的行不判误导值。 |
| 公式完整率 | 公式题里，同一条来自原件的结果中：式号**原样带括号**出现、`must_tokens` 全出现、`definitions` 至少一半出现；只在 HTTP 的 `parent_text` 里才齐全的另记“含上下文”。 |
| RAGAS 四项（参考指标） | RAGAS 0.4.4 的非 LLM 指标：NonLLMContextRecall、NonLLMContextPrecisionWithReference（字符串相似度，阈值 0.5）、IDBasedContextRecall、IDBasedContextPrecision（文档名当 ID）。**只作参考、不作验收**，成绩单里单列在“参考指标”小节。见下文“RAGAS 怎么接的”。 |
| 判分细节 | `no_header`（表格丢表头、题目有 2 个及以上列，无法定位列）、`parent_only`、列名缺失/对不上、误导值只有文档级提示、上标丢失（`6×107` 这类，仍判对但单独计数）。 |
| 题目无效（不计分） | 开跑前的“完美检索自检”没通过的题（见第三节），不计入任何比例，成绩单单列。 |
| 标准号齐全 | 返回结果里带 `standard_no` 的比例（`lifecycle_status`、`amendment_notice` 的比例在 scorecard.json 里）。 |
| 稳定性 | 每次调用的耗时（p50/p95/最长）、HTTP 状态、错误类别、重试次数、降级返回（`degraded`）次数。 |

接口出错（重试后仍失败）的样本按“没找到”计入命中率。反例题（`negative`）不算对错，只统计
有没有返回结果、最高分、结果里是否出现了问句里的标准号。

没找对时，`items.jsonl` 和成绩单会给出诊断：

- 出处文件没进前几条；
- 出处文件找到了，但返回片段里没有目标行/句（例如 MCP 简洁模式的表格窗口没包含那一行）；
- 目标行在，但列名缺失或对不上（例如多层表头只剩第一层，分不清哪个是 PC-TWA）；
- 目标行/句在，但数值不对或缺失（例如分档数值粘连成 `0.050.03`）；
- 接口出错。

### 数值怎么比（rag_eval/numbers.py）

- 全角转半角；`— ― － –` 等横线统一；`～ 〜` 统一成 `~`；`µ` 统一成 `μ`；`° C` 并成 `°C`。
- **比较符是数值的一部分**：`≤ ≥ < > ≦ ≧ ＜ ＞` 切进数值（`≤70`、`≥ 85 dB`、`＞25 dBHL`）。
  期望值带比较符，比较符必须一致；期望值**不带**比较符时，只匹配不带比较符的数
  （原文“≥85 dB”，期望写“85”判不中——题目要写“≥85”）。
- **范围**：`1.1m～1.3m`、`1.05～1.20`、`80～85 dB`、`90%～110%`、`75～＜80`、`1×10⁴～1×10¹³` 切成一个范围，
  只和范围相等（端点不当单独的数：原文“1.05～1.20”，期望写“1.05”判不中——题目要写“1.05～1.20”）。
  `10-20`（横线两侧无空格）是范围/连写；算式里的减号（`34 − 30`、`106.4−104.1`）不当范围。
- “2 150”（千位空格）和“2150”是同一个数；“2~150”“2-150”是范围/连写，**绝不**和 2150 相等。
  表格拍平成文字时（“— 50 100 皮”：数字/横线之间只隔一个空格），不按千位合并。
  逗号不当千分位（中文标准里“50,100”多半是两个数）。
- 科学计数：`1×10⁻³`、`1×10^-3`、`1E-3`、`10⁻³`、`0.001` 相等；上标丢失的 `1×10-3`、`6×107`
  仍算相等，但记为“上标丢失”单独统计。
- 日期：`2025年5月1日`、`2025 年 5 月 1 日`、`2025-05-01`、`2025.05.01` 相等。
- 标准号：按（代号、编号、年份）比较。当 `key` 用时 `GB 23466` 能匹配 `GB 23466—2025`、`GB23466`、
  `GB/T 23466`（两边都写了年份时年份要相同）；当期望值时 GB 与 GB/T 要一致。
- CAS 号（71-43-2）、条款号（5.2.1、A.4）、“表1/图2/第3号”里的编号都不当限值。
- 多个小数点粘在一起（`0.050.03`、`10.70.5`）和 `--2015` 单独成类：只和完全相同的写法相等。
- 罗马数字：`Ⅲ` 与 `III` 相等；识别错的 `ⅡI`、`N`、`V` 都不等于 `Ⅲ`/`Ⅳ`。
- “—”（未制定）只在表格单元格里比；正文里不要求。
- **单位规范化后整体相等**：`mg/m3 ≡ mg/m³ ≡ mg·m⁻³`，`μg ≡ µg ≡ ug`，`dB（A）≡ dBA`，`℃ ≡ °C ≡ ° C`，
  `根/cm³ ≡ f/mL`，`平方米 ≡ m²`、表题“单位为米” ≡ m。不按前缀：`3 m` ≠ `3mm`，`90 d` ≠ `90 dB`，
  `dB` ≠ `dB(A)`，`g/m³` 不算出现在 `mg/m³` 里。数值后面紧跟的单位必须一致；后面紧跟的是别的单位
  （含“个工作日”“个月”这类中文量词）就不算；后面没有单位时，单位出现在句中（表格：单元格、列名、
  表题、表头）也算。

### 证据单元怎么拆（rag_eval/matching.py）

- HTTP 表格：用接口返回的 `table.rows`（未展开、带 rowspan/colspan）自己展开；
  第一行的最大 rowspan 决定表头有几层，多层表头拼成列名路径，如 `OELs mg/m³/PC-TWA`。
  一格里用换行写多个子项（铅尘/铅烟）时，拆成子行（单行格共享，多行格底对齐）。
- 表格**没有表头**（续表丢了表头，第一行就是数据）时：题目只有 1 个 `field` 的按整行判；
  2 个及以上 `field` 判“无法定位列”=没找到（`reason=no_header`），因为分不清哪个值属于哪一列。
- MCP 表格：解析 `table_markdown`（第一列是“表头/行号”标签，`\|` 和 `<br>` 还原）；
  紧跟“表头”行、与上一层同列有相同也有不同的那一行，当作下一层表头（最多三层）。
  表头带里由罗马数字、百分数、档位组成的行（`Ⅰ Ⅱ Ⅲ Ⅳ`、`10%～50%`、`Ⅰ级`）也算表头；
  普通数值行不算。上一层是跨列合并的格、下一层其余位置是空格（接口丢了 rowspan）时也认。
  简洁模式（brief）的窗口里如果没有第二层表头，列名就只有第一层——这正是要测出来的问题。
- 子项名（`field` 里列名之后的部分）**按边界匹配**：两侧不能紧贴别的汉字/字母数字，也不能紧跟在
  “不含/非/除”后面（“氟化氢”不命中“氟及其化合物（不含氟化氢）”，“高原”不命中“非高原”）。
  子项名可以有几段（`辐照度/远红外线/>10`），每段在这一行的某一格里即可。
  分档子项挤在同一格（“铅尘 铅烟”配“0.05 0.03”）时，子项名顺序必须和数值顺序一一对应。
- 正文：按“。！？；”、换行、列项编号（`a)` `b)` `1)` `（1）` `（一）`，只在行首或标点、空白之后）切句；
  夹在正文里的 Markdown 表格按表格处理。两端默认显示的条款上下文和正文一起切，HTTP 的 `parent_text` 单独记。
- `key` 的匹配：表格里三个汉字以内的 key 两侧不能紧贴别的汉字（“苯”不匹配“苯胺”“甲苯”）；
  句子里三个汉字以内的 key 两侧不能紧贴化学名词素（“苯”不匹配“二甲苯”，但“稳态噪声”里能找到“噪声”）。
  key 可以写多个备选，用 `|` 分隔，如 `"苯|71-43-2"`。标准号作 key 时按标准号规则比较（见上）。
- 分档物质被拆成多行（铅尘一行、铅烟一行）时，带子项的期望可以分别落在同一条结果的不同行里，
  但每一行都要有 key（或子项名本身包含 key，如 key=铅、子项=铅尘）；不带子项的期望仍须在同一行/同一句。

### RAGAS 怎么接的（rag_eval/ragas_metrics.py）

RAGAS 只作参考、不作验收。它的非 LLM 相似度是整串编辑距离：一张 300 行的表即使包含答案那一行，
和一行参考原文的相似度也接近 0（单元测试里有实测）。所以先把每条结果拆成证据单元，取与参考原文最像的
那一段再交给 RAGAS：精确率每条结果取一段（保持名次），召回率每条参考原文在每条结果里各取一段。
参考原文也先投影成知识库返回的形状（`rag_eval/references.py`：去掉“MAC ”“列名路径/”这类标注，
表头行、表题不单独当参考原文）。默认只用网页/MCP 默认显示的内容；把 HTTP 的 `parent_text` 也算上的
另记一份（`ragas_with_parent`）。整段原样的分数也算了（`raw_context_recall/precision`，只在 json 里）。

注意 RAGAS 的 ID 召回是“期望文档有几成被找到”：题目列了正文和修改单两份、只找到一份时记 0.5；
“找到任一份就算”的口径看 doc@5。

RAGAS 默认会往外网上报用量，并在用户目录（C 盘）写一个 uuid 文件；本程序导入 RAGAS 后
关掉了上报，并让它拿不到用户目录（退回内存里的匿名 ID），所以不联网、不写 C 盘。

LLM 类指标（LLMContextRecall、LLMContextPrecisionWithReference，以题库 `answer` 为参考）默认关闭，
只有同时满足：环境变量 `RAGAS_LLM=anthropic`、设置了 `ANTHROPIC_API_KEY`、装有 `anthropic` 包，才启用。
模型默认 `claude-opus-5-5`，可用 `RAGAS_LLM_MODEL` 改。开启后会把检索到的原文发给 Anthropic API 并产生费用。
（本机 .venv 目前没装 `anthropic` 包，所以这一项现在不会启用。）

## 二、怎么跑

以下命令都在 `D:\E盘\zhishiku\backend` 下执行；Python 一律用 `.venv\Scripts\python.exe -X utf8`
（系统默认编码是 GBK，不加 `-X utf8` 中文会乱）。

### 1. 需要先起来的服务

评测针对的是**仓库代码起的那一套服务**（不是 D:\OccupationalHealthKB 里的安装版）：

| 服务 | 作用 | 仓库里的启动方式 |
|---|---|---|
| PostgreSQL、Redis、Qdrant | 数据库、队列/限流、向量库 | `docker compose -f deploy\compose.yaml up -d` |
| 向量服务（端口 8001） | Qwen3-Embedding 向量化 | `python -m uvicorn occupational_health.services.embedding.server:app --port 8001` |
| API（含 `/mcp/`） | 检索接口与 MCP | `python -m uvicorn occupational_health.api.main:app --port <端口>` |
| Celery worker ×2 | 解析/切分；向量化（`-Q embedding`） | 见 `deploy\scripts\supervise.ps1` |

仓库自带的 `启动项目.bat` 会把这些都起来（API 在 8000 端口）。**如果 API 不在 8000 端口**
（比如为了和安装版错开改成 58000），启动 API 前必须设置
`OH_API_BASE_URL=http://127.0.0.1:58000/api/v1`，否则 MCP 会回调 8000 端口、查到另一个知识库。
`run` 的预检会用同一个问题分别问 HTTP 和 MCP，返回的文档完全对不上时会在屏幕和成绩单里报警。

API 的会话 cookie 默认带 Secure 标记；评测程序自己处理，http:// 也能登录，不用改配置。

### 2. 准备密码文件和题库

- 管理员密码写进一个文本文件（只有一行），用 `--password-file` 指过去；**不要**把密码写在命令行里。
  连续输错 5 次密码账号会被锁 15 分钟。
- 检查题库格式（会核对 expected_docs 的文件名是否真在原件目录里）：

```
.venv\Scripts\python.exe -X utf8 -m rag_eval.schema 题库.jsonl --corpus D:\职业健康知识库原件
```

### 3. 给 MCP 建 API 密钥（只需一次）

MCP 只认 API 密钥。下面的命令用管理员账号建一个只读接入方（`search:read`，每分钟 600 次），
密钥只写进 `--key-file`，屏幕上不显示：

```
.venv\Scripts\python.exe -X utf8 -m rag_eval.ingest create-key --base-url http://127.0.0.1:58000 ^
    --login admin --password-file D:\Dev\tmp\kb-eval\admin_pw.txt --key-file D:\Dev\tmp\kb-eval\mcp_key.txt
```

同名接入方已存在时会提示；加 `--rotate` 可换新密钥（旧密钥立即作废）。

### 4. 把评测语料传进知识库（只需一次，很慢）

```
.venv\Scripts\python.exe -X utf8 -m rag_eval.ingest upload --base-url http://127.0.0.1:58000 ^
    --login admin --password-file D:\Dev\tmp\kb-eval\admin_pw.txt ^
    --corpus D:\职业健康知识库原件 --doc-map D:\Dev\tmp\kb-eval\doc_map.json
```

- 逐个上传 .pdf/.md/.docx（说明 txt 不传），同时最多 2 个在处理（`--parallel`）；
- 服务端要求“切分确认”（`require_chunk_confirmation`，默认开）时自动调用确认接口；不想自动确认加 `--no-confirm`；
- 同一文件（sha256 相同）已入库就跳过；`doc_map.json` 每一步都落盘，中断后重跑同一命令会接着做；
- `doc_map.json` 记录：文件名 → document_id、任务号、状态、页数、片段数、耗时、错误；
- 刷新状态：`python -m rag_eval.ingest status --doc-map ... --login ... --password-file ...`。

### 5. 跑评测

```
.venv\Scripts\python.exe -X utf8 -m rag_eval.run --golden 题库.jsonl ^
    --base-url http://127.0.0.1:58000 --login admin --password-file D:\Dev\tmp\kb-eval\admin_pw.txt ^
    --api-key-file D:\Dev\tmp\kb-eval\mcp_key.txt --doc-map D:\Dev\tmp\kb-eval\doc_map.json ^
    --out D:\Dev\tmp\kb-eval\runs\2026-12-21 --label "修复多层表头之前"
```

常用参数：

- `--interfaces api,mcp`（默认两路都测；只测一路写 `api` 或 `mcp`）；
- `--top-k 5`（服务端上限 5）、`--mode hybrid`、`--detail auto`（MCP 的 detail 参数）；
- `--baseline 上次目录\scorecard.json`：和上一次对比，列出退步/进步的题；
- `--limit N`、`--ids g1-benzene g2-lead`、`--no-alt`：只测一部分（调试用）；
- `--timeout 60`、`--retries 2`：单次超时与最多重试次数；`--rpm`：每分钟最多请求数
  （默认：用账号登录的 HTTP 接口 55 次/分，因为服务端会话限额 60；用密钥不限）；
- `--no-ragas`：不算 RAGAS（快一些）；`--overwrite`：允许覆盖已有成绩单（默认不让覆盖，免得冲掉基线）；
- `--no-selfcheck`：不做开跑前的完美检索自检（默认会做，见第三节；自检不过的题不计分）。

不联网复算：改了题库的标准答案或判分规则后，用上一次的原始返回重新打分：

```
.venv\Scripts\python.exe -X utf8 -m rag_eval.run --golden 题库.jsonl ^
    --from-raw D:\Dev\tmp\kb-eval\runs\2026-12-21\raw.jsonl --out D:\Dev\tmp\kb-eval\runs\2026-12-21-复算
```

### 6. 输出

| 文件 | 内容 |
|---|---|
| `raw.jsonl` | 每次检索的原始返回（不含密钥、密码），每行一个样本 |
| `items.jsonl` | 每个样本的判定：found_rank、found_any_doc_rank、found_with_parent_rank、loose_rank（不看列名时）、reason（`found/parent_only/no_header/column_mismatch/wrong_doc/value_mismatch/row_missing/doc_missing/no_results`）、superscript_lost、doc_rank、forbidden_hits（含 annotation、doc_notice）、forbidden_hit_doc_notice、formula_rank / formula_with_parent_rank、诊断、RAGAS（ragas / ragas_with_parent）、source_doc、invalid（题目无效）、耗时、错误…… |
| `selfcheck.json` | 开跑前的完美检索自检：每题 pass/fail/insensitive、原因、扰动明细 |
| `scorecard.json` | 汇总指标（总体/按接口/按题型/按文档/按文档类型/按难点标签/按问法）、判分细节、稳定性、题目无效清单、每个样本的对错（供 `--baseline`，题目无效的不比） |
| `scorecard.md` | 中文成绩单：先写三五句结论，再给表格、判分细节、参考指标（RAGAS）、题目无效（不计分）、没找对的清单、误导值明细、与上次的对比 |

## 三、完美检索自检（rag_eval/selfcheck.py）

改题、加题之后先跑：

```
.venv\Scripts\python.exe -X utf8 -m rag_eval.selfcheck 题库1.jsonl 题库2.jsonl [--json 输出.json] [--ids 题号…] [--verbose]
```

对每道正题，用它**自己的** `reference_contexts` 和 `expected_docs[0]`，各造一份 HTTP 形状
（表格是带 rowspan/colspan 多层表头的 `table.rows`）和 MCP 形状（表格是和服务端一样的 `table_markdown`，
正文是 `text`）的“完美检索结果”，然后：

1. 跑判分：必须“找到”；有公式的，公式必须完整；误导值定义不能命中正确证据本身
   （参考原文里本来就带的旧值行只提醒、不算错）。
2. 扰动：把每个期望值换成一个原文里没有的值、或者从原文里删掉这个值，必须判“没找到”；
   公式题把式号、每个 `must_token` 从原文里删掉，公式必须判“不完整”。
   证据是表格行时，还把期望值换成同一行别的格里的数：仍判对说明 field 对上了多列
   （如只写 `PC-TWA` 而表里有总尘、呼尘两列），只提醒、不改结果。

| 结果 | 含义 |
|---|---|
| pass | 完美结果判对，扰动后判错 |
| fail（判不中） | 拿原文本身去判也判不对。会逐个期望值说明卡在哪：比较符不一致、原文是范围、单位不一致、值不在含 key 的同一句/同一行、句子题子项名不在句中、列名在表头里找不到、子项名不在同一行、表格没写列名…… |
| insensitive（不敏感） | 期望值改错了/删掉了也判对——这道题永远判对，不能区分对错 |
| skip | 反例题 |

退出码：0 全部通过；1 有 fail 或 insensitive；2 题库格式错误。`run` 会自动先对选中的题跑一遍，
fail/insensitive 的题在成绩单里单列为“题目无效（不计分）”，不计入任何比例（原始返回照样保存，题改好后可用
`--from-raw` 复算）。

## 四、怎么加题

题库是 JSONL：每行一道题，UTF-8，字段固定（见任务说明中的格式）。要点：

- `id` 小写字母/数字/连字符，以组号开头（`g1-benzene`）；`group` 是组号（`g1`）。
- `query` 写评价报告的人实际会怎么问；`alt_queries` 0–3 个改写（关键词式、CAS 式、口语式）。
- `expected_docs` 写原件目录里的**完整文件名**；`reference_contexts` 逐字抄原件里回答本题的原文。
  表格行要让自检还原得出表头，写法任选其一（见 `rag_eval/references.py`）：
  - “列名路径/单元格”：`粉尘种类/矽尘 | 游离SiO₂含量W/%/10≤W≤50 | 时间加权平均容许浓度/(mg·m⁻³)/总尘/1`；
  - 先写一行表头“表N 表题 | 列名1 | 列名2 …”，后面的数据行写“列名/单元格”或原样写单元格；
  - GBZ 2.1 风格“标签 值”：`表1 序号224 | 铅及其无机化合物（按Pb计） | CAS号 7439-92-1（Pb） | 子项 铅尘 | MAC ― | PC-TWA 0.05 | PC-STEL ―`。
  只有单元格、没有列名的表格行，自检会判 fail（还原不出表头）。紧挨表格行前面的短句“表A.2 …… 单位为米”当表题。
- `key`：必须与数值同行/同句出现的锚点。表格题建议写单元格里的物质名原文（`苯`、`铅及其无机化合物`）
  或 CAS 号；需要时写多个备选 `苯|71-43-2`。没有锚点写 `null`。
- `expect[].value` **一定写成字符串**并照原件印刷写法（`"0.050"` 不要写成数字 0.05）；`unit` 原样。
  原文带比较符的，期望值也带（`"≥85"`、`"≤70"`、`"＞25"`）；原文是范围的，期望值写范围（`"1.05～1.20"`、
  `"2 080～2 440"`），不要拆成上下限两个期望。
- `expect[].field`：表格题写列名（`PC-TWA`、`MAC`）；多层表头可以写路径（`PC-TWA/总尘`）；
  分档物质写 `列名/子项名`（`PC-TWA/铅尘`），既有多层表头又分档写 `PC-TWA/总尘/10%≤游离SiO2含量≤50%`
  ——程序会先把能和列名对上的前缀当列名，剩下的当子项名。句子题的 field 只作说明，不参与判定
  （路径里第二段以后的子项名仍要求**原样**出现在同一句；只作说明的文字不要用“/”分段，括号里的“/”不算分段）。
- 一道题的几个不带子项的期望值必须出现在**同一句**（含 key）；原文分在几句（“；”、列项 a) b) 也会切开）的，
  要么拆成几道题，要么给 field 写上句中原样出现的子项名。表格题 2 个及以上 field 时，表格必须有表头。
- 出处类题目可以用元数据字段：`field` 写 `标准号` / `状态` / `修改单提示` / `文档角色`
  （或 `standard_no` / `lifecycle_status` / `amendment_notice` / `document_role`），
  按结果自带的元数据判定。
- `forbidden` 只放真的会误导的值（被修改单改掉的旧值、已知粘连值 `0.051`、`10.5`、`--2015`、`10.70.5`）。
- 公式题填 `formula`：`number`（式号，写成 `(A.4)`、`(1)`，判分时要原样带括号出现）、`must_tokens`
  （必须出现的符号，如 `≤1`；单个字母的变量按记号边界找，`W` 不算出现在 `kW` 里）、`variables`、
  `definitions`（“式中”说明）。`reference_contexts` 要包含公式本身和“式中”说明，否则自检判不完整。
- 反例题：`category` 写 `negative`，`expected_docs=[]`、`expect=[]`，`answer` 写“库中无此内容”。
- `source.pdf_page` 是 PDF 文件的第几页（打开后第一页算 1），不是印刷页码；`evidence` 写清在哪一页、怎么核的。
- 核对方法：文字版用 pymupdf 抽该页文字（`page.get_text()`，表格可用 `get_text("words")` 按坐标看行列）；
  扫描件或拿不准时把该页渲染成图片目看。拿不准的题不要出。
- 写完先跑 `python -m rag_eval.schema 题库.jsonl --corpus D:\职业健康知识库原件` 检查格式，
  再跑 `python -m rag_eval.selfcheck 题库.jsonl` 做完美检索自检。

示例见 `rag_eval/examples/golden_sample.jsonl`（5 道，数值都回 GBZ 2.1 原件核过；其中 `ex-formula-a4`
的参考原文没抄公式本身，自检会判 fail，留作“题目无效（不计分）”的例子）。

## 五、单元测试

```
.venv\Scripts\python.exe -X utf8 -m pytest tests/unit -q -p no:cacheprovider
```

`tests/unit/test_rag_eval_*.py` 不连真实服务：HTTP 客户端打的是仓库里真实的 FastAPI 应用（检索服务换成固定数据），
MCP 客户端打的是仓库里真实的 MCP 服务（只把它回调后端的函数换成固定数据），表格的 MCP 渲染也用服务端真实函数生成。
测试的临时文件放在 `backend/var/tmp/rag_eval_tests/`（已被 .gitignore 忽略），用完即删。
原有的几个测试用 pytest 的 `tmp_path`，默认写在 C 盘的系统临时目录；不想写 C 盘可以加
`--basetemp D:\Dev\tmp\kb-eval\pytest`。

## 六、已知局限

- 判定是规则式的：key 的边界、句子切分、子项对齐都是启发式，个别写法可能误判；
  诊断里的 `loose_rank`（不看列名时的名次）可以帮助区分“列名问题”和“没找到”。
- 句子里不检查 field（“PC-TWA 为 3”与“PC-STEL 为 3”在同一句里分不清）；“—”只在表格里比。
- 千位分隔只认空格；拍平的表格行只在“数字/横线之间隔一个空格”时才不合并，“甲苯 50 100 皮”这种
  前后都没有别的数的写法仍会读成 50100。
- 按换行切句：如果知识库返回的正文保留了 PDF 的硬换行，跨行的一句话会被切开。
- 只评检索返回，不评大模型据此写出的答案（LLM 指标默认关闭）。
