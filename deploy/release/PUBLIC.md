# 职业健康知识库 · 公开基础版

**首次安装须联网。** 安装器在本机下载软件依赖并构建 Docker 镜像。初始可查资料为《煤矿安全规程》（应急管理部令第 17 号）。请自行取得所需标准，并在获准使用的范围内补入。安装器不自动下载标准或私人校订。详见[随包内容与使用范围](PUBLIC-RIGHTS.md)。

## 首次安装

1. 使用 Windows x64，启动 Docker Desktop，切换至 Linux 容器，确认环境支持 `linux/amd64` 和 Docker Compose。建议预留至少 25 GB，分别检查安装盘、实例盘和 Docker 存储空间。
2. 从[项目发行页](https://github.com/zjdairen-prog/zhishiku/releases)下载**同一版本**的 `OHKB-Setup.zip`、`model.zip` 和 `SHA256SUMS.txt`。在下载目录打开 PowerShell，分别核对两个 ZIP 的 SHA-256 与清单。若不同，请勿运行。

   ```powershell
   Get-FileHash -Algorithm SHA256 -LiteralPath .\OHKB-Setup.zip, .\model.zip
   Get-Content -LiteralPath .\SHA256SUMS.txt
   ```

3. 将 `OHKB-Setup.zip` 完整解压到独立文件夹，把 `model.zip` 放在 `Setup.exe` 旁。**模型包和安装器目录中的其他 ZIP 保持原样。** 无需下载镜像分卷。GitHub 自动生成的源码压缩包不含 Windows 安装程序。
4. 双击 `Setup.exe`，在“安装与启动”选择独立、长期保留的实例目录，默认是 `%LOCALAPPDATA%\OHKB`。实例目录和安装包目录不能互相包含。设置至少 12 个字符的管理员密码，点击“检查环境”，通过后点击“开始安装”。首次构建需要等待网络下载与本机编译，请保持 Docker 和网络可用。
5. 用 `admin` 和刚设置的密码登录[本机知识库](http://127.0.0.1:18080/)。若自定义了端口，请使用向导显示的地址。检索“煤矿安全规程”，打开结果核对来源和页码。下次运行向导时选原实例目录，点击“启动并打开”。

默认 MCP 地址为 `http://127.0.0.1:18080/mcp/`。在接入管理页为写作 Agent 创建独立凭据。随包模型用于检索，撰写评价报告还需单独接入写作 Agent。

## 补入标准和校订

1. 在“标准与缺件”中点击“核对实例”，按标准号查找资料。选中条目后，可通过“查看官方依据”查阅来源。目录登记数、已入库数和实际可检索数可能不同。
2. 将有权在本机存储、提取和检索的原件放进专用文件夹。在“安装与启动”选择“自备原件（可选）”。安装器递归查找 `.pdf` 和 `.md` 文件，用文件大小、扩展名和 SHA-256 核对原件。建议先小批量试用。
3. 有合法的私人校订文件时，在“升级与备份”选择 `reviewed_tables.json`。使用 GB 39800.1 时还须按[机构使用记录说明](PUBLIC-RIGHTS.md)选择授权记录。只补原件可将校订文件留空。点击“按安装页设置补件与校订”。
4. 完成后再次“核对实例”，检查可检索原件和已关联校订。对同号异版、指纹不符或未关联的条目，请核实排印件、页码和审核记录。更改文件名无法解决版本差异。仅供查阅的目录条目不会自动入库。

## 备份、升级和恢复

**用户数据位于实例目录和 Docker 持久卷。** 保留两者以及匹配版本的安装介质。不要删除原卷、清空 Docker 数据、恢复出厂设置或执行 `docker compose down -v`。清理下载目录前请另存维护所需的安装程序和模型。

- **备份**　暂停上传，等待处理队列完成。在“升级与备份”选择“备份本机数据”。备份会暂时停止服务。将实例目录 `backups` 下新生成的整个日期目录另存到加密介质。必须同时保留 `receipt.json` 和 `private.tar`。备份含账号、凭据和私有资料，未自动加密，不可公开上传。
- **升级**　先备份，确保有足够空间存放备份和新副本。用新版向导选择原实例目录，点击“升级应用”。增量补件和升级在新副本上核对后切换。切换成功后复查账号、自建资料、索引和校订。旧卷与备份不会自动清除。此前用源码版 Docker Compose 部署的用户应先查阅[迁移说明](https://github.com/zjdairen-prog/zhishiku/blob/main/deploy/release/README.md)，不要把原 Compose 目录直接当作实例目录。
- **恢复**　在另一空目录恢复，勿先安装空库。选择未占用的端口，在“升级与备份”选取可信备份目录。恢复需要兼容的数据库镜像和相同检索模型。旧库若使用 Redis 7.4.11，须保留并在目标机准备原来获准使用的同一镜像，不能用 Redis 7.2 直接打开其持久卷。

安装或升级失败时保留原实例与备份，查看“运行记录”。先检查 Docker 可用空间、内存及上游下载连接。停止无关的测试实例后再试。不要把含凭据的日志或私有文件贴到公开问题区。

## 可选命令行

在 `OHKB.exe` 所在目录运行，按实际路径替换示例。所有操作都应使用同一实例目录。下面的补件示例选择 GBZ 2.1 正文及两个修改单的目录序号。

```powershell
.\OHKB.exe start --home D:\MyOHKB --open
.\OHKB.exe sync --home D:\MyOHKB --folder D:\LicensedFiles --ids 390 534 79
.\OHKB.exe sync --home D:\MyOHKB --reviews D:\Private\reviewed_tables.json
.\OHKB.exe verify --home D:\MyOHKB
.\OHKB.exe backup --home D:\MyOHKB
```
