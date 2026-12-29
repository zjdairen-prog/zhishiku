# 发行材料和使用范围

**本构建供内部验收。公开发行许可尚未确认，不能将此目录直接设为公开下载。** 本清单描述本次分发决策，不对使用者的具体业务、地区和授权范围出具法律结论。

## 资料包

- [应急管理部令第17号](https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/gz11/202508/t20250804_553279.shtml)正文及对应检索资料单独核对，适用性依据为[《著作权法》第五条](https://www.ncac.gov.cn/xxfb/flfg/flfg_532/202103/t20210309_50530.html)。个人账号、私有项目、受保护的备份和授权清单不得进入发行目录。
- 核对[《标准出版管理办法》](https://www.samr.gov.cn/zw/zfxxgk/zc/xzgfxwj/art/2023/art_90ed8d36366f4183b32167dde8feef39.html)和[《标准网络出版发行管理规定》](https://www.samr.gov.cn/zw/zfxxgk/zc/xzgfxwj/art/2023/art_c44befe504da4147b380884f8f1372a2.html)后，未将公开网页或文件链接当作本项目可以复制发行标准全文的书面许可。仅在用户具备相应使用权时按需从官方取得文件。原件、全文、OCR 结果、批量向量及定向校订不得从私人库整体复制给第三方。
- [GB 39800.1—2020](https://std.samr.gov.cn/gb/search/gbDetailedCNF?id=B7A9FA1FFC346818E05397BE0A0AB4AC) 是现行强制性标准。公开附件带有个人研究使用提示，当前未取得机构全文存储、索引检索和专业报告使用范围的可核验材料。参见[市场监管总局等关于标准版权保护的意见](https://www.samr.gov.cn/zw/zfxxgk/zc/xzgfxwj/art/2023/art_0f7397e86f194e65ad04fe3b2abb14c2.html)。本项目保留编号及适用性提示，停用个人版下载和未核实的专业证据。是否可依法作适当引用需结合目的、份量和出处判断。软件采取的保守控制不等同于对所有引用一概要求许可。机构使用和向不特定公众发行应分别核查。详见 OFFLINE.md。
- HJ 2001—2018、HJ 2028—2013、HJ 562—2010、HJ 179—2018、HJ 563—2010、HJ 2020—2012 的已核文件限制文字提取。仅保留目录和官网查阅入口，不自动下载、识别或提取这些副本。
- 本地校订重建使用页内位置和校验记录。原文和表格单元格由本机的匹配原件提供。发布方还需复核所含校注、数据提取规则、少量条文校验用语及试验资料的权利归属。来源不明的内容不随包提供。

## 软件和模型

| 组成 | 依据 | 当前处理及待核事项 |
|---|---|---|
| 项目代码 | 仓库 MIT 文本 | 保留项目许可。该许可不覆盖全部依赖和数据。 |
| PDF 解析与渲染 | [pypdfium2](https://pypdfium2.readthedocs.io/en/stable/readme.html)、[pdfplumber](https://github.com/jsvine/pdfplumber) | 应用和向量服务使用 pypdfium2 5.15.2、pdfplumber 0.11.11。清洁镜像移除 PyMuPDF 及 MuPDF，构建阶段核对运行时模块和二进制依赖的许可文本。项目继续保留 MIT 许可。 |
| Redis 7.2.17 | [逐版本许可](https://redis.io/legal/licenses/)、[对应版权声明](https://github.com/redis/redis/blob/7.2.17/COPYING) | 介质固定 BSD-3-Clause 版本及镜像摘要，随附许可。升级仅沿用本机原有 7.4.11，未经核实的旧镜像不得放入介质或私有备份的公开副本。 |
| PostgreSQL / Qdrant | [PostgreSQL 许可](https://www.postgresql.org/about/licence/)、[Qdrant 许可](https://github.com/qdrant/qdrant/blob/master/LICENSE) | 核对对应二进制和基础镜像，保留版权和 NOTICE，核实间接依赖。 |
| 向量模型 | [Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) | 已提供 Apache 2.0 文本及模型说明文件。核查模型卡的适用版本、NOTICE 和权重指纹。 |
| Python、图形启动器和构建工具 | [PyInstaller 许可和例外](https://pyinstaller.org/en/stable/license.html) | 保留 Python 许可，另核 Tcl/Tk 和程序包组件。打包器例外不免除依赖本身的义务。 |
| Python 依赖、OCR 权重、前端和操作系统包 | 见组件清单和提取的许可文件 | 特别复核 psycopg、psycopg-binary、RapidOCR 所带的模型和字典、ONNX Runtime 原生库、Linux 基础镜像及系统库。归档的声明不能替代适用的对应源码、修改说明和重新链接条件。 |
| Docker Desktop | [Docker Desktop 使用条件](https://docs.docker.com/subscription-billing/desktop-license/) | 未打包 Docker Desktop。使用单位需自行确定订阅资格。测试虚拟机及 QEMU 不随包发行。 |

## 已补充的上游声明

额外收集了 PostgreSQL 16.16、Qdrant 1.20.0、Redis 7.2.17、PDFium 及其依赖、Tcl 8.6.12、RapidOCR 1.4.4 和 Tokenizers 0.22.2 的对应版本许可文本。来源见清单中各条目的 `license_source`。逐版本保留许可文本不等于已经满足所有源码、署名及分发要求。

两套镜像内三份 OCR 权重的 SHA-256 均逐一对应 [RapidOCR 上游清单](https://github.com/RapidAI/RapidOCR/blob/7273a2a8f96ec140036b21888f7256e4d035078f/python/rapidocr/default_models.yaml)。按同一提交的[模型许可与归属声明](https://github.com/RapidAI/RapidOCR/blob/7273a2a8f96ec140036b21888f7256e4d035078f/python/MODEL_LICENSES.md)，这些登记权重适用 Apache-2.0。权重源于 PaddleOCR，由 RapidOCR 转换为 ONNX 并打包。本项目保留原有权重字节，附上归属和许可文本。随包文件名与上游登记名的对应关系见 components.json。

Qdrant 镜像自带的 SPDX 清单中有 7 项标为 NOASSERTION。已逐项定位到 [Qdrant 1.20.0 工作区](https://github.com/qdrant/qdrant/blob/v1.20.0/Cargo.toml)中的 bm25、三项 edge 工具和三个 io_bridge 组件。组件清单列出各自的 Cargo.toml 入口并保留原 SPDX 结论。根目录许可与子包未声明需分别核对，未据此推断 7 项已完成许可审查。Windows 安装介质仍需按目标受众复核项目源码和第三方组件的履约方式。

## 如何复核

`components.json` 记录镜像 ID、模型摘要和按组件分组的软件条目。相同许可文本按内容摘要去重，原文在 `notices/` 内。清单来自运行镜像元数据、Python 发行信息、前端锁文件和构建环境。操作系统的部分声明仍位于原镜像内。缺少声明、包内嵌二进制或许可证冲突，均须继续核实。扫描器没有代替授权审核的能力，`public_release_cleared` 保持为 false。

请将真实授权凭证、内部法务审查记录和带有身份信息的接收清单留在受保护的工作目录。GitHub 的预发布标签不免除公开分发时应遵守的条件。
