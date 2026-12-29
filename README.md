# 职业健康知识库

一个面向职业病防治与职业卫生管理的本地知识库系统。系统把 PDF、Word、Markdown 等资料解析为可检索的知识块，通过 FastAPI 与 MCP 对外提供检索服务，并为外部 Agent 返回文档名、页码、标准号、版本状态和关联文件。

## 功能

- [项目原件分析与岗位核查](docs/项目资料分析与岗位核查.md)，按岗位对照可研、设计、检测、SDS、设备及现场资料，并与标准原文关联

- PDF / Word / Markdown / 文本上传与异步解析
- MinerU 4.x 结构化解析，OCR 回退
- 语义父子块：子块命中、父块返回
- 表格、公式、页码、脱敏处理
- 职业病场景分类：通用、粉尘危害、化学毒物、物理因素、职业健康监护、检测评价、防护与应急
- 文档生命周期状态：现行、已替代、废止、被取代、待确认
- 修改单、补充卷、勘误、替代版本关系
- 混合检索：语义 + 关键词 + RRF 融合
- Web 检索、切分确认、标签浏览、文档管理
- MCP Streamable HTTP 服务，支持 Claude、WorkBuddy、Cursor、Claude Code
- 首页一键导出文档清单 CSV
- Cloudflare Tunnel 公网暴露，仅开放 `/mcp`

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.11+、FastAPI、Pydantic、SQLAlchemy、Alembic |
| 数据与队列 | PostgreSQL、Redis、Celery |
| 检索 | Qdrant、RRF、父子块召回 |
| 解析 | MinerU 4.x、RapidOCR、PDFium、pdfplumber |
| Embedding | Qwen3-Embedding-0.6B，本地 8001 服务 |
| 前端 | React 19、TypeScript、Vite、TanStack Query |
| 外部接入 | FastMCP、Streamable HTTP、Bearer API Key |
| 部署 | Windows 脚本、PowerShell 看门狗、Cloudflare Tunnel |

## 仓库边界

本仓库只包含源码、配置模板、脚本、测试和文档。

**不会包含：**

- 标准 PDF 原文
- 真实数据库
- Qdrant 数据
- 本地模型权重
- API Key / Bearer Token
- cookies、会话文件
- Cloudflare 真实隧道 UUID 与凭证路径

相关目录和文件已由 `.gitignore` 排除。请不要手动把这些内容加入 Git。

## 快速开始

### Windows Docker 安装与标准更新

从 [GitHub Releases](https://github.com/zjdairen-prog/zhishiku/releases) 下载同版的 `OHKB-Setup.zip`、`model.zip` 和 `SHA256SUMS.txt`。校验后解压启动包，将未解压的模型包放到 `Setup.exe` 旁。首次安装需联网从上游获取依赖并在本机构建 Docker 镜像，详见[安装与维护](deploy/release/PUBLIC.md)。

公开基础版含标准目录、检索模型和《煤矿安全规程》（应急管理部令第 17 号）。v1.2.0 登记了 520 项可从官网获取的资料，默认关闭自动获取。用户须先核对自动获取、保存和检索的权限，勾选确认后才能批量获取。官网访问失败时可只重试失败项，也可按摘要补入自备原件。支持[从原件自动核验表格](docs/从官网重新建库与表格自动核验.md)，私人校订仍由用户自行提供。用户资料与升级备份保存在私人实例中，禁止公开上传。专业使用 GB 39800.1 前请核实[机构使用范围](deploy/release/PUBLIC-RIGHTS.md)。

本轮更新说明见[版本记录](CHANGELOG.md)。已有本地知识库请先查阅[校订升级与数据备份恢复](docs/校订升级与备份恢复.md)。源码只包含校验摘要和校注增量，原始文件、校订正文、模型与数据库需要单独配置或从私有备份恢复。

### 1. 后端

以下命令从仓库根目录的 PowerShell 执行，使用 Python 3.11 至 3.13。请先在 `deploy/.env` 配置 PostgreSQL、Redis 和 Qdrant 凭据，具体变量见[部署与恢复说明](docs/校订升级与备份恢复.md)。如数据库和索引已由外部服务提供，可略过 Docker 启动命令。

```powershell
docker compose --env-file deploy/.env -f deploy/compose.yaml up -d
Set-Location backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

按 `.env` 中的说明配置：

```text
OH_DATABASE_URL
OH_REDIS_URL
OH_QDRANT_URL
OH_QDRANT_API_KEY
OH_STORAGE_ROOT
OH_SESSION_SECRET
OH_MODEL_ROOT
```

执行迁移并启动：

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m occupational_health.services.retrieval.table_upgrade check
.\.venv\Scripts\python.exe ..\deploy\scripts\bootstrap_admin.py
.\.venv\Scripts\python.exe -m uvicorn occupational_health.api.main:app --host 127.0.0.1 --port 8000
```

管理员初始化仅在新安装时执行，密码由终端提示输入。单独安装基础依赖不包含本机 OCR 和向量模型工具。需要本地解析、向量化和后台任务时在 backend 内安装 `.[pipeline]` 并配置模型。运行开发测试使用 `.[dev]`，其中包括检索评测依赖。

### 2. 前端

在仓库根目录新开终端，使用 Node.js 24 或更新版本。

```powershell
Set-Location frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173
```

开发验证可运行 `npm run lint`、`npm run typecheck`、`npm test`、`npm run build` 和 `npm run test:e2e`。浏览器测试使用 Playwright Chromium，可运行 `npx playwright install chromium` 安装。在 Windows 上也可使用已安装的 Chrome。

### 3. Worker 与向量服务

项目提供 Windows 脚本：

```text
启动项目.bat
启动公网访问.bat
停止项目.bat
```

也可以在 backend 目录的独立终端分别启动。启动向量服务前请确认已准备本地模型文件。

```powershell
.\.venv\Scripts\python.exe -m uvicorn occupational_health.services.embedding.server:app --host 127.0.0.1 --port 8001
.\.venv\Scripts\python.exe -m celery -A occupational_health.workers.celery_app worker --pool=solo --concurrency=1
.\.venv\Scripts\python.exe -m celery -A occupational_health.workers.celery_app worker --pool=solo --concurrency=1 -Q embedding
```

## MCP 接入

MCP 服务地址

```text
https://<your-domain>/mcp/
```

写评价报告时，让外部 Agent 先用 `prepare_evaluation` 按项目事实列出应查事项，检查缺少的原件、待核的版次和行业适用条件。用 `list_standard_requirements` 补查行业、分册和未收录标准。交稿前用 `review_evaluation` 回查分项引用。详见[评价报告写作与核查](docs/评价报告写作与核查.md)。

可用工具

```text
prepare_evaluation
list_standard_requirements
review_evaluation
search_knowledge
get_chunk
list_documents
list_taxonomy
```

`search_knowledge` 常用参数

```text
query        查询内容
top_k        返回条数，默认且最多 5
scenario     职业病场景，可选
detail       auto | brief | full
block_types  text | table
as_of        评价基准日 YYYY-MM-DD，提供后返回版本核查信息
document_ids 限定文档 ID 列表，需另查关联修改单
```

单项检索示例

```json
{
  "query": "苯的 PC-TWA 是多少",
  "scenario": "化学毒物",
  "detail": "brief",
  "top_k": 5
}
```

生成个人接入配置：

```powershell
.\.venv\Scripts\python.exe ..\deploy\mcp\create_client.py --name "客户A" --domain your-domain.com
```

配置文件使用 `OH_KB_TOKEN` 环境变量，不在 README 或 JSON 中写明文 Token。

## 目录结构

```text
backend/     FastAPI 后端、模型、服务、迁移与测试
frontend/    React 管理前端
deploy/      MCP 工具、Cloudflare Tunnel、PowerShell 脚本
docs/api/    OpenAPI 文档
```

## 测试

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q
```

```powershell
cd frontend
npm test
npm run build
```

## 许可

MIT License。详见 `LICENSE`。
