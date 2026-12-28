# 职业健康知识库 MCP 连接说明

本包不包含明文 Token。请先从 `key.txt` 读取一次性密钥，并在本机环境变量中配置：

- Windows PowerShell：`$env:OH_KB_TOKEN = "粘贴 key.txt 内容"`
- Windows 永久设置：`setx OH_KB_TOKEN "粘贴 key.txt 内容"`
- macOS / Linux：`export OH_KB_TOKEN="粘贴 key.txt 内容"`

## 连接信息

- 服务地址：`https://kb.guanmingkun.ltd/mcp/`
- 鉴权方式：`Authorization: Bearer $OH_KB_TOKEN`

## 可用工具

- `prepare_evaluation` 在起草前按脱敏项目事实、报告类型和基准日列出核查事项。默认每批查 3 项，按 `next_offset` 续查。
- `list_standard_requirements` 通过 `keyword`、`as_of` 查行业需求、分册和原件缺口。先核实 `conditional_standards` 中的项目条件，再按 `standard_checks` 逐项核查。未取得适用正文时须保留缺口。
- `search_knowledge` 用于逐项补查，每次最多返回 5 条。可用 `scenario` 选场景，用 `detail=full` 展开预览，用 `as_of` 指定评价基准日。
- 多因素问题逐项核对 `topic_results`。未展示的候选用 `get_chunk` 回读，未命中或未执行的项目单独补查。核对 `version_check.scope` 和 `changes` 的实施日、物质、表号及指标后再引用。
- `get_chunk` 用于展开片段，长文和长表需按 `next_offset` 续读。
- `list_documents` 按标题或标准号查目录，`list_taxonomy` 查看场景和标签。
- `review_evaluation` 在交稿前按原始项目输入和分项记录回查引用，列出缺项和待核事项。

请把“判断前逐项查证，缺证时暂缓结论，交稿前复核引用”加入写作 Agent 的任务指令。工具不会自动接管写作。标准适用性、表格数值和最终结论须由专业人员复核。

## 客户端配置

- WorkBuddy：使用 `mcp.json`，类型为 `streamableHttp`
- Claude Desktop Windows：使用 `claude_desktop_config_windows.json`
- Claude Desktop macOS：使用 `claude_desktop_config_macos.json`
- Claude Code：使用 `claude_code.json`，类型为 `http`

不要把 `key.txt` 或环境变量值转发到群聊。密钥丢失时可联系管理员吊销并重新发放。
