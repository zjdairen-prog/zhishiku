# 独立 Docker 部署和发行指南

使用 GitHub Releases 的用户请先阅读[公开基础版安装说明](PUBLIC.md)和[使用范围](PUBLIC-RIGHTS.md)。公开版通过 `build_public.py` 单独打包，只接受核定的部令包、带许可和模型卡的检索模型包、Windows 安装工具及必要源码。构建时从源码中移除校订正文、定位配方和演示数据，保留校验摘要。安装时在用户电脑上获取镜像和依赖，经逐项登记的官方附件可由持有相应权限的用户选择获取，其他资料和校订须自备。

`official_permissions.json` 记录原有 502 项的来源、传输指纹、技术状态与版权提示页。v1.2.0 通过 `origin_audit.json` 复核其余 67 项，增加 18 项官网获取和 3 项需人工下载的正式件。详见[官网建库和表格核验](../../docs/从官网重新建库与表格自动核验.md)。原件、发布链接或压缩包变化时逐项复核。构建时重新核验文件和许可记录的一致性，缺项或摘要变化则拒绝构建。安装包内的 `OFFICIAL-ACCESS.csv` 列明各文件限制，`coverage.json` 在私人实例保存已存、可检索、失败及待核清单。

## 内部离线介质与迁移

以下内容适用于内部离线验收和私有数据迁移。先看[分发许可审查](DISTRIBUTION.md)，不应把内部验收包直接公开上传。目标机器只需可用的 Docker Desktop、Linux x86-64 容器和完整介质。API 容器同时托管网页与 MCP，另有通用 worker、向量写入 worker、CPU 向量服务、PostgreSQL、Redis、Qdrant。工具容器只在维护时启动。仅发布回环地址的 Web 端口。接收方步骤见 [OFFLINE.md](OFFLINE.md)。

## 先选择操作

| 用途 | 工具和边界 |
| --- | --- |
| 新电脑给其他人用 | 下载启动包、模型和分卷，运行 Setup.exe，自行创建账号。默认附经审核的部令包。 |
| 在本人机器上接管原部署 | 先按[完整备份说明](../../docs/校订升级与备份恢复.md)保存一份独立备份，再执行 migrate_local.py。旧环境保留。 |
| 给使用者更新程序 | 从新发行包运行 upgrade。自动冷备份，然后在全新卷中迁移。核对已有数据后只加入缺失的随包资源。官网获取和手动补件由用户选择。 |
| 本人换电脑 | 从可信私有备份恢复到空目录。需要兼容的相同数据库、Redis、Qdrant 镜像和同一模型。 |
| 公开发布 | 仅发布经过审查的基础介质与有再分发权限的内容。私有备份、旧迁移包、审核清单、卷和原始数据库不得公开。 |

## 本版标准来源与边界

[目录](catalog.json)记录 570 个 SHA-256、来源依据、适用性标记和分发处理。标准及其衍生索引未见本项目具备公开发行许可的证据。核对[《标准出版管理办法》](https://www.samr.gov.cn/zw/zfxxgk/zc/xzgfxwj/art/2023/art_90ed8d36366f4183b32167dde8feef39.html)与[《标准网络出版发行管理规定》](https://www.samr.gov.cn/zw/zfxxgk/zc/xzgfxwj/art/2023/art_c44befe504da4147b380884f8f1372a2.html)后，按未核准随包处理。依据[《著作权法》第五条](https://www.ncac.gov.cn/xxfb/flfg/flfg_532/202103/t20210309_50530.html)，仅收录与[应急管理部第 17 号令](https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/gz11/202508/t20250804_553279.shtml)官方附件一致的规章正文及对应检索数据。第三方重新排版、注释、合订件和用户自建内容均未随包。这里记录的是当前证据和发行决策，无法替代权利人书面确认。

| 渠道 | 文件数 | 处理 |
| --- | ---: | --- |
| 随包 | 1 | 单独核定原件和检索 ZIP 双摘要，2,417 个向量点 |
| 官网同件 | 501 | 483 个独立 PDF 和一个压缩包中的 18 份文件，按需核对下载 |
| 官网另版 | 1 | #49 按单独核对的官方摘要入库，保留已有原件，不重复计数 |
| 须授权自备 | 1 | #487 关闭自动下载，使用路径见 [机构使用记录](OFFLINE.md) |
| 手动补件 | 48 | 官方附件不同、仅有公告或未成功获取。个人提供的同指纹原件才可补入 |
| 仅目录 | 17 | 11 份实验方法及 6 份限制文字提取的环境标准，仅保留查阅入口和元数据 |
| 内部文件 | 1 | 不公开内部标题或原件，仅按用户自行提供的指纹匹配 |

目录里的 eligible、review、excluded 用于区分适用性，不能据此判断公开授权。专业引用仍需结合项目类型、工艺、日期以及修改单。完整库对照量为 570 份、92,448 个有效索引点和 124 条已登记校订。新机器自行解析可能产生不同的分段与索引，不能用总文档数替代对照。

## 本轮版本和授权边界

编号 285 按 [应急管理部公开的原编号文件](https://www.mem.gov.cn/fw/flfgbz/bz/bzwb/201703/P020190327398853810194.pdf)及[转号通知](https://www.mem.gov.cn/gk/zfxxgkpt/fdzdgknr/202012/t20201207_374230.shtml)核验。编号 49、487 的政府公开文件与原库摘要不同，不能按文件名去重。仅 #49 允许在线取得，第 487 项须经机构使用范围核验。用于报告时只允许匹配本版的核验记录，GitHub 发布审查另见 DISTRIBUTION.md。

[GBZ 331 公开版](https://www.nhc.gov.cn/fzs/c100048/202407/aec21120b15e462180c1bdf51fc1cc3c/files/1743410694778_27012.pdf)的第 4、14 页保留争议，禁止自动采用相关引文。只有 8 个完全核对过的非争议页段可以按独立摘要重建校订。同一逻辑校订在总数里最多计一次。软件运行期仍会核对文件、页内文字和生成校订的校验值。

构建时从固定镜像、锁文件及构建环境采集组件，生成 `THIRD-PARTY.zip` 及 `DISTRIBUTION.md`。执行离线包构建需本地存在与 lock 文件匹配的 frontend/node_modules，以及 notices 下与 sources.json 匹配的七份上游声明。正式发布审查须检查实际生成的许可清单，不能把 public_release_cleared 字段自行改为批准。核实实际使用的 Python 版本与打包环境一致。许可文件和组件清单不构成公开发行批准。向导和控制程序的源码与程序一同放入介质，供核验和 Linux 环境试验。

## 构建离线基础包

从仓库根目录运行，发布机使用 Windows x64 和 Python 3.12。先确认 Docker 处于 Linux 容器模式。构建时需联网；接收者载入完整资源后不需在线安装 Python、Node 或下载模型。请使用独立、可信的构建环境。检查源码和基础镜像来源，尤其是工作目录中新增文件。Docker 构建使用同目录 Dockerfile.dockerignore 限制上下文，运行介质按文件白名单生成。不要把仓库根目录、var 或个人电脑镜像整个打包。

```powershell
docker pull postgres:16-alpine
docker pull redis@sha256:2f66de68111e64c3927859f158f8e666066dae2b97d9f82770a6f37a5aa1c335
docker pull qdrant/qdrant:v1.20.0
docker build --target vector -f deploy/release/Dockerfile -t ohkb-vector:20270101-r3 .
docker build --target app -f deploy/release/Dockerfile -t ohkb-app:20270101-r3 .
python -m venv .release-build
$py = (Resolve-Path .release-build/Scripts/python.exe).Path
& $py -m pip install pyinstaller==6.16.0
& $py -m PyInstaller --clean --onefile --console --name OHKB --distpath .release-build/bin --workpath .release-build/work --specpath .release-build deploy/release/kbctl.py
& $py -m PyInstaller --clean --onefile --windowed --name Setup --distpath .release-build/bin --workpath .release-build/work --specpath .release-build deploy/release/wizard.py
& $py deploy/release/build_media.py --models D:/models --version 2027.01.01-rc13 --exe .release-build/bin/OHKB.exe --setup .release-build/bin/Setup.exe --public D:/Approved-Seed --out var/exports/OHKB-new --assets var/exports/OHKB-assets
```

可用 `python deploy/release/tests/check_saved_images.py var/exports/OHKB-new` 对镜像分卷进行只读检查。它核对配置 ID 和所有归档层，检查被后续层遮挡的旧 PDF 组件和私人文件。

每步完成后检查退出状态。--public 只需指向存放与目录双摘要相符的已核准 ZIP 的文件夹，可以从已核验的解压介质复用。重新生成时必须复核后更新压缩包摘要。缺少已核准资料包时，去掉 --public、--setup 和 --assets 可构建不带标准的命令行版。使用源代码启动器时可不提供 --exe，接收方需要 Python。--models 选择含 Qwen3-Embedding-0.6B 目录的上级路径。仅接收预期权重摘要，并记录所有模型文件摘要。发行清单绑定本次镜像 ID。兼容升级要求沿用原来的数据库、Redis 和 Qdrant 镜像 ID。新装介质仅含 Redis 7.2.17。旧库用的是已登记的 7.4.11 时只复用本机原镜像，禁止降级挂卷。发布新版前将基础服务固定到前次审核过的镜像，避免因标签更新而引入不兼容的冷恢复。

发布前，用可信方式记录并分发 SHA-256。--assets 在新目录生成 OHKB-Setup.zip、model.zip、镜像分卷及外层 SHA256SUMS.txt。仅这个新目录用作待发布附件。先核对外层摘要，再解压启动 ZIP，放入模型和原样分卷后核对内层摘要。GitHub [单个附件必须小于 2 GiB](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)；镜像流按 1500 MiB 切分。用受控副本执行 `OHKB.exe load` 检查真实加载。镜像与运行时组件、OCR、模型和源文件的许可分别审核。仓库许可证不能代替第三方许可。校验摘要用于发现传输损坏，不能替代发布者签名与可信下载渠道。

## 旧部署私有迁移

在旧主机上先完成独立备份并停止上传、用户服务和任务进程，确认队列无未完成任务，正常停止原来的三个容器。保留容器及其数据卷，不要执行带 -v 的 down。此工具针对项目原有的 occupational-health 默认命名，要求原容器存在且已停止，三个基础镜像 ID 与发行包一致。复制前核对磁盘空间、端口、源目录和预计的**可检索**数量。

```powershell
python deploy/release/migrate_local.py --bundle D:/OHKB-Release --home D:/OHKB-Private --models D:/models --storage ./var/data --deploy-env ./deploy/.env --expected-documents 570 --offline
D:/OHKB-Release/OHKB.exe start --home D:/OHKB-Private --open
D:/OHKB-Release/OHKB.exe verify --home D:/OHKB-Private
```

使用只读挂载把旧数据复制到新空卷。保留 PostgreSQL 业务库和原账号、Redis、Qdrant、objects 中全部原件、校订文件和本机运行设置；临时目录、旧备份及宿主机隧道不随迁。--offline 仅启动新实例的基础数据服务作核验，结束后停止。不得将新私有实例或其备份交给第三方。原部署与副本此后相互独立，选定其中一套继续写入，避免分叉。迁移后如需继续使用旧版，请先停新副本并核对接入地址。

## 给其他人制作资料包

1. 在**可信的本机私有副本**上生成待审核清单，不要直接导出原始 SQL 或整库快照。清单含标题和原件摘要，单独保管。
2. 逐一核对合法来源、原件及其附件、隐藏信息、正文、表格、OCR 结果、图像、向量和再分发权限。未确认、含私人信息、敏感内容或不适合对外传播的资料不加入。只有明确允许分发的记录才设置 `approved` 与 `reviewed` 为 true，填写 `rights` 和 `public_title`。对于依赖原件身份验证的标准，公开标题需与已核定的标准题名相符。清单文件本身不发给接收者。
3. 把已核准资料导出到新的空目录。完整结束会生成 manifest.json。若中途失败，整个输出目录都不可分发。对最终原文和衍生内容再次人工复核，核对修改单与主件是否齐全。自动检测不能证明所有隐私和权利问题均已排除。
4. 资料包可另行提供，保留 manifest.json 及其对应的单份 ZIP。不要与个人备份相混。参与分发的文件数以最终验收为准，不能把私有库的总数直接标为发行包数量。

```powershell
.\OHKB.exe catalog --home D:/OHKB-Private --out D:/InternalReview
.\OHKB.exe export --home D:/OHKB-Private --approval D:/InternalReview/review.json --out D:/Approved-Seed
.\OHKB.exe install --home D:/OHKB-Test --seed D:/Approved-Seed --port 18091 --open
.\OHKB.exe verify --home D:/OHKB-Test
```

导出只选清单中的当前可检索版本、匹配摘要的原件、可用页、当前索引片段、能在页内复现的锚点与关联和对应的 1024 维稠密向量。导入时用本机新管理员作为所有者，按新库分类及标签生成检索载荷。现有发布规则会拦截检测到遮盖、人工编辑或不完整的记录，不会为了凑齐数量自动放宽条件。用户、密码、访问日志、历史任务、已删除资料、原始路径、模型服务密钥和私人备注不在导出字段清单中。接收端只能加载来源可信的介质与资料包。

校订另需逐份明确授权，导出默认关闭。公开 ZIP 不夹带私人校订。单独核对的部令正文校订和程序中的本地定位说明见下节。若制作供个人使用的私有种子，只有审核清单另设 `include_verified_reviews` 为 true 的项目，才会包含已登记且校验通过的校订。

## 校订的分发范围

124 条登记校订涉及 48 份原件。安装过程区分以下三类。

- 4 条来自第 17 号令随包正文，独立核对后列入程序。该例外不能扩展到其他标准。
- 68 条使用页内位置、列布局、排版规则和校注。在本机打开原始 PDF 后才提取单元格或段落，结果必须与登记的整条校订摘要完全一致。其中 7 条还需在本机识别扫描页，噪声表要同时核验正文条件和表内读数。识别失败会保持待核。共 13 条的原件仍需自行补入。定位信息不能代替原件。生成工具不收录无法定位的单元格内容。
- 52 条没有可保证准确复现的定位规则。未公开原表或扫描转写内容。仅接受权利人另行授权的文件或个人原备份。发布前应核实项目对校注本身的权利，检查交付目的、范围和使用条件。

对三份扫描页，程序另存经独立比对的第二种 OCR 布局。版面摘要必须匹配，位置映射不包含表格正文。维护者在核对另一套识别结果时可向 build_review_map.py 追加 --secondary-ocr 参数，并在替换前核实两种识别路径的结果均与登记摘要相符。

本机能生成的记录先核对原件、页码及校订摘要。只在由安装器维护且无人工编辑的版本中补建缺少的检索片段。已存在的用户记录不覆盖。只有对应父片段内容可验证且存在有效检索子片段，或已经存在能检索的独立片段，才计为已关联。旧版原表 HTML 与新解析器不一样时，须重新核对本地 PDF、原登记校订、页码及规范化表格全文，不按标题模糊匹配。

以下维护命令需使用后端 Python 环境，在仓库根目录执行。前两项产生内部检查材料。最后一项仅供持有具体授权的单位使用。

```powershell
backend/.venv/Scripts/python.exe deploy/release/build_review_map.py var/data D:/Private/local_review_map.new.json
backend/.venv/Scripts/python.exe deploy/release/licensed_reviews.py checklist --out D:/Private/approval.json
backend/.venv/Scripts/python.exe deploy/release/licensed_reviews.py export --storage var/data --approval D:/Private/approval.json --out D:/Private/reviewed_tables.json
```

校对新定位文件与程序内的 `local_review_map.json` 后，确认字段、来源和权限才可替换并重建镜像。定向交付清单默认均为拒绝。按真实证明填写接收者 recipient、批准状态 approved、对应行的 permission_reference 和 valid_until。程序只校验是否填写、有效期、指定原件和条目摘要，不能认定授权文件的真实性及法律效果。禁止把清单、许可证明或定向校订文件放进 Releases。个人自用应保留本人的受保护备份，无需为个人备份制作对外许可文件。

## 标准增量和兼容性

1. 保持已分配的条目序号和文件指纹不变。新版标准和修改单用新记录，核对发布日期、实施日、适用范围、相互关系及来源。保留历史文件以供回溯。更新目录版本与计数并复跑测试。
2. 同一程序、模型、镜像和 stack.yaml 下，用户可仅取得新版启动 ZIP，在独立目录解压，通过已有实例执行 sync。原机器缺少镜像时还需镜像分卷。不同程序镜像先执行 upgrade，禁止低版本目录直接覆盖。发布前应单独验证每个增量包。
3. 原件下载仅发出目标附件的 HTTPS 请求，校验来源、长度、传输摘要及档案成员摘要。原件与校订仅在本机处理。缺件先匹配自备目录，再按选项检查官网。相同指纹跳过，用户自有同号资料保留。修改单和主件均由本工具导入时，在第二份到达时补充关系。升级不会替用户确认失效或删除文件。
4. 账号、用户上传、已处理资料和个人校订留在私有卷。新库核验通过后才切换。投产前请自行验证异机恢复，完整备份须保存在与 Docker 不同的受保护介质上。

## 旧版文字层的定向修复

发行清单使用 `ocr_fixes.json` 按原件 SHA-256 和页码列出文字层乱码、横排扫描页、无正文页及需要保留独立小节编号的位置。修复以原始 PDF 为依据，不按近似文件名选择原件。重新识别前核对受管文件、版次、标题、原始上传任务、人工编辑及脱敏状态。历史任务记录已过保留期时，额外核对首次激活标记与安装时的官方来源地址。已有用户编辑的版本跳过。不在名单上的原件按普通导入流程处理。

为修复文字层而重新分段时会产生新片段 ID。程序保留原件和上一解析版本，只有新片段发布、页数及索引核对成功才切换。预期点数变化只允许扣减本次确实重新处理的旧片段。旧库仍通过完整快照保留。已有报告如引用旧片段 ID，请按原件、页码和条款复核。更新完成后需核对校订关联数和实际案例，不以索引点数增减作质量结论。

在 GBZ 2.1 的部分已核查限值行没有独立检索片段时，安装器可从对应原件页的九列表格恢复记录。必须先验证原件、复合表头、序号、物质、CAS 和限值栏，未通过或出现歧义时不生成。修改单优先，原件单行不计入 124 条人工校订。

## 数据安全与测试

- 升级会停写并核实未运行入库任务，然后停止基础服务并做冷备份。程序在新卷上校验迁移前后文档、账号、索引 ID、校订计数和原件摘要，服务就绪后才切换 current.json。常规异常尝试恢复原实例。主机掉电、磁盘损坏、引擎故障需要独立备份。保留旧卷会占用空间，工具不自动清理。
- 备份是未加密的本机私有档案，receipt.json 含凭据。将整个备份目录复制到访问受限的独立加密存储。禁止上传至 GitHub。只有升级版启动器管理的四个持久卷会进入冷备份，模型及启动介质另存。
- 安装时确认首页、登录、本机 MCP 授权、模拟资料上传、任务确认、检索和回读。验证用户增加资料后升级，执行 `recreate` 测试容器重建。新目录 restore 后再复核账号及新增文档。可在后端开发环境运行 `python -m pytest ../deploy/release/tests`。有同版标准库时另跑 12 组案例。
- 本版禁用外部 MinerU 解析和公网隧道，使用本地 PDFium、pdfplumber、RapidOCR 和 CPU 编码。图形向导按用户选择获取官方附件和同步标准。未提供无人值守更新、GPU 镜像或写作模型。
