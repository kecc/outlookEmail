# 普通邮箱文件夹能力增强实施与验证计划

2026-12-01。实现分支 `codex/mail-folder-discovery`，起点 `ade19b9bbfb5171e226b0fa3ad91f873379dc446`。功能源码固定于 `aeae8aa90231746a1bf101a16ea201f21516694d`。本文保留实施设计和验收矩阵，文末记录实际验证结果。

## 下游应得到什么

调用方用同一个只读 API Key，先列出账号可见的邮件目录，再选一个目录读取列表，从任一列表项取回对应正文。支持 Outlook Graph、Outlook OAuth IMAP、Gmail IMAP 和 163 IMAP。共享 IMAP 路径需回归 QQ、126、Yahoo、阿里及自定义服务器。保留三个标准目录别名。Gmail 标签重叠时，各目录分别展示该邮件，并尽可能提供同一个 gmail_msgid。

## 当前路径与缺口

| 实际生效位置（相对仓库根目录） | 现状和改动原因 |
|---|---|
| `web_outlook_app.py`、`outlook_web/segments/07_routes_oauth_settings_external.py`、`08_forwarding_scheduler_errors.py` | 按序加载后，Flask 将外部列表重新绑定到第 08 段的 `api_external_get_emails_v2`。这里完成 API Key、账号别名、分页默认值及页内过滤，是端到端测试的入口。 |
| `05_routes_refresh_mail.py` | `fetch_account_emails` 和 `fetch_account_folder_emails` 校验固定目录。前者给 inbox、junkemail 各传同一组 skip/top，合并后可返回超过 top 的邮件。Web 正文入口由登录会话保护。目录规范化会对整个参数转小写。 |
| `01_bootstrap.py`、`03_mail_helpers.py` | 前者提供候选名、LIST 名称提取和排名；后者先尝试候选，再列目录。通用 IMAP 与 Outlook OAuth IMAP 各有连接和详情实现。已具备 UID 身份处理和批量邮件头读取，可复用。 |
| `08_forwarding_scheduler_errors.py`、`10_routes_email_shares.py`、`12_routes_icloud.py` | 过滤、转发、分享、iCloud 地址隔离均有自己的约束；修改共用函数时逐项验证其授权范围。 |
| `docs/api.md`、`Dockerfile` | 现有文档明确将 top/skip 定义成每目录数量。交付时补充按目录遍历的示例并给出固定源码构建和回退说明。 |

项目说明引用的 `.trellis/` 在本检出缺失。本文是本次变更的评审入口。

## 已确认的范围调整

目录发现只枚举目录。新调用方遍历 readable=true 的条目，按 folder_id 独立分页和重试；网关不提供全账号聚合、全局总数或跨目录翻页。既有 folder=all（含兼容别名）继续只合并 inbox 和 junkemail，保留每目录 skip/top、合并排序及 partial 错误处理。

范围止于目录发现、远端读取及必要兼容。日期查询、回填、增量/Delta、批量正文优化、数据库替换、高可用及 UI 重写另行规划。实施与验证限本项目，不部署，不操作真实容器、卷和密钥。

## 对外 API 契约

### 使用同一只读凭据完成三步读取

三个入口均为 GET，接受现有外部 API Key 鉴权方式，沿用精确邮箱、别名、plus-address、Gmail 域名回退的账号解析顺序。响应沿用 requested_email、resolved_email 及适用的回退信息。目录和邮件引用绑定最终解析出的账号。以下响应仅摘录相关字段，示例中的 F1、F2、M1 代表服务实际返回的完整不透明字符串。

#### 从发现结果读取一个自定义目录

下例在启用本期功能的服务上运行，约定 BASE 是网关地址，EMAIL 是已配置账号，KEY 是外部 API Key。示例选择含邮件的合成目录“项目/发票”，使用 jq 从真实响应取值。客户端通过 HTTP 查询参数传值，服务器处理协议层的编码。

~~~bash
folders=$(curl -fsSG "$BASE/api/external/folders" -H "X-API-Key: $KEY" --data-urlencode "email=$EMAIL")
fid=$(jq -er '.folders[] | select(.path == "项目/发票" and .readable) | .folder_id' <<<"$folders")
page=$(curl -fsSG "$BASE/api/external/emails" -H "X-API-Key: $KEY" --data-urlencode "email=$EMAIL" --data-urlencode "folder=$fid" --data-urlencode "top=10")
ref=$(jq -er '.emails[0].message_ref' <<<"$page")
actual=$(jq -er '.emails[0].folder_id' <<<"$page")
curl -fsSG "$BASE/api/external/emails/detail" -H "X-API-Key: $KEY" --data-urlencode "email=$EMAIL" --data-urlencode "folder=$actual" --data-urlencode "message_ref=$ref"
~~~

发现、列表、详情依次返回如下字段。

~~~json
{"success":true,"resolved_email":"reader@example.com","folders":[{"folder_id":"F1","display_name":"项目","path":"项目","parent_id":null,"readable":false,"system_use":null,"delimiter":"/","attributes":["\\Noselect"]},{"folder_id":"F2","display_name":"发票","path":"项目/发票","parent_id":"F1","readable":true,"system_use":null,"delimiter":"/","attributes":[]}]}
~~~

~~~json
{"success":true,"resolved_email":"reader@example.com","has_more":false,"emails":[{"id":"imap:31:8","id_mode":"uid","folder":"F2","folder_id":"F2","message_ref":"M1","subject":"十一月发票","is_read":false}]}
~~~

~~~json
{"success":true,"resolved_email":"reader@example.com","folder_id":"F2","email":{"id":"imap:31:8","subject":"十一月发票","body_type":"text","body":"发票已附上。"}}
~~~

目录 path 仅用于展示；Graph 的父子关系由 ID 表达。readable 表示目录按发现信息可选，打开时可能因权限变化等失败。system_use 为可识别的标准用途（如 inbox、junkemail、deleteditems、sentitems、drafts、archive、all）或 null。IMAP 的反斜线属性保留原值，分隔符可以为 null。具有特殊用途 All 的一个目录通过它自己的 folder_id 读取；查询参数 folder=all 只合并 inbox 与 junkemail。

### 列表项足以唯一定位正文

folder 接受发现标识、inbox、junkemail、deleteditems，兼容既有 trash、both、combined 的规范化。详情必须定位一个实际目录，拒绝 all。标准目录的旧 folder 值、id、id_mode 等保留；新增 folder_id 总是实际目录。自定义目录的 folder 也使用可回传的标识。详情使用 message_ref 恢复通道、目录和协议身份，并核对请求目录。裸 UID 只可能出现于既有兼容路径。新引用需要完整 UIDVALIDITY 和 UID。

#### 旧引用失效

IMAP 目录重命名或移动后重新发现；同名重建或 UIDVALIDITY 改变后重新列信。Graph 文件夹和邮件 ID 都按服务端实际返回使用；移动、重建、切换通道后调用方应允许重新发现和定位。详情不跨目录猜测邮件。

### 按目录分页与 Gmail 标签

外部列表沿用 skip=0、top=1 的默认值，top 上限 50。每个目录单独维护偏移。现有页内过滤可能导致短页或空页，应依据 has_more 和所请求的页长推进。只有当前目录的成员或排序发生变化时才可能影响其偏移；翻页不提供快照。新接口不要求返回精确总数。

同一封 Gmail 邮件在各命中目录分别返回。可取得 X-GM-MSGID 时提供十进制字符串 gmail_msgid，Gmail 记录缺失可靠值时返回 null。下游可按实际账号与 gmail_msgid 合并邮件，另存各目录的 folder_id 和 message_ref；缺值时保留各个目录记录。详情始终使用该目录列表返回的引用。

#### 目录或上游失败

| 条件 | 拟定外部响应 | 下游处理 |
|---|---|---|
| 无效 Key 或缺 Key | 沿用现有 API Key 错误 | 修正凭据 |
| 引用格式错误、未知版本、与账号或目录不匹配 | 400，结构化 error.code | 使用列表原值 |
| 账号、目录、邮件确定不存在 | 404，区分对象 | 重新发现或刷新列表 |
| 目录不可选择、上游明确拒绝访问 | 403，区分不可选择和权限 | 选可读目录或检查账号权限 |
| UIDVALIDITY 改变、通道或目录定位需刷新 | 409，包含需刷新提示 | 重新列目录和邮件 |
| 无法取得可靠身份、只读选择被拒、上游无法确定原因 | 502，保留具体协议错误类别 | 检查服务器能力或重试 |
| 单目录取信超时 | 504，错误关联请求目录 | 在该目录的原偏移重试，其他目录可继续 |

目录发现分页中断时返回发现失败并指出已知的根或父节点。调用方重新发现目录，不能将未完成的目录树作为完整清单。

## 实现顺序与完成条件

### 1. 固定运行基线和兼容面

先在隔离环境执行现有身份、目录、列表、详情、分享和转发测试，记录已有失败。在 Flask test_client 上验证实际绑定的视图、鉴权、默认分页及账号解析。列出共用读取函数的调用者，特别检查共享链接允许的目录、最近 N 封限制、转发的显式目录、以别名隔离的 iCloud 地址及本地留存。对受限入口按其原有授权范围检查目录。以旧客户端使用 inbox、junkemail、deleteditems 获取的列表和详情作为兼容样本。

完成条件是开发分支、基线 SHA、环境、已有问题和兼容样本均可复核。

### 2. 建立目录描述和解析

- **Graph** 按现有账号授权类型和代理选择通道；递归枚举根 mailFolders 和 childFolders，分别消费 @odata.nextLink，包括可枚举的隐藏目录。沿用原分页链接的查询参数，使用已配置 Graph 服务的可信同源链接。按目录 ID 去重和防循环。通过 well-known 入口取得实际目录 ID，与枚举项匹配，避免按本地化显示名猜测。分页中断、未预期的循环和权限错误均保留错误上下文。
- **IMAP** 在既有密码登录或 OAuth 登录后执行 LIST，保留属性、层级分隔符和 mailbox 原始字节。解析 atom、quoted、转义及 literal，按会话编码处理 modified UTF-7 或已协商的 UTF-8。仅显示字段解码；选择目录时由协议层对原始邮箱名引用一次。按服务器分隔符建立层级，NIL 表示没有层级；缺少父节点时保留完整路径。保留 163/126 的 IMAP ID 握手和已有连接处理。
- **系统目录** INBOX 按协议处理，其余优先使用 Trash、Junk、Sent、Drafts、Archive、All 等特殊用途。排除 Noselect 和用途冲突项，再在没有用途命中时按供应商已有候选名精确匹配；避免按不确定的子串选中普通目录。有多个同等可信命中时，别名解析返回失败，诊断列出候选目录；调用方可使用发现返回的具体 folder_id。已选系统目录打开失败将错误原样关联到该目录。
- **目录标识** 加版本，绑定实际账号、协议通道及服务器身份；Graph 保存原始 ID，IMAP 保存原始路径字节。允许 URL 安全的不透明表示。解码后校验结构、版本、长度和账号绑定，只对已知别名做大小写归一化。服务器、端口、认证信息始终来自账号配置。通道回退只发生于首次决定通道；已签发引用的请求固定使用原通道。

完成条件是两个协议均可用发现结果逐个打开可选目录，展示名变化、大小写、空格、引号和非 ASCII 不破坏往返。

### 3. 接通列表和正文

让外部发现、列表、详情复用账号解析与目录解析，并在 API Key 装饰器及 Flask endpoint 保护检查中注册新读端点。Web 登录入口继续执行原会话检查。复用既有单目录邮件格式化和 MIME 正文解析，检查格式化、页内关键词正文读取、留存键及详情查找能携带同一实际目录。单目录列表的每条引用须能直接回读。

新 IMAP 引用必须包含目录、UIDVALIDITY、UID。取得详情时在选定目录再次读取 UIDVALIDITY，核对 UID FETCH 实际返回的 UID；缺失、已删除或不匹配要返回明确错误。保留既有必须用序号做批量枚举的兼容服务器路径，输出身份必须取自响应中的 UID，正文一律按 UID 定位。Graph 详情核对账号、实际目录上下文及邮件归属，覆盖列表后移动或删除的情况；搜索目录等虚拟成员关系应以该目录集合实际可读的邮件为准。

完成条件是从外部 HTTP 列表随机取任一项，原样回传即可得到对应合成正文；交换账号、目录或旧一代引用均无法读到另一封邮件。

### 4. 提供 Gmail 跨目录邮件标识

在 Gmail 的单目录列表 FETCH 中，依据登录后的 X-GM-EXT-1 能力附加 X-GM-MSGID，解析为无符号 64 位十进制字符串。沿列表格式化路径透传。扩展不支持时仍可按目录读取；网络中断按读取失败处理。其他 IMAP 供应商继续采用通用查询。

完成条件是同一封邮件在两个标签目录中返回相同的 gmail_msgid 和各自独立可读的 message_ref。两封同主题、同 MIME Message-ID 或同线程的邮件仍分别返回。

### 5. 只读评估与实现

现有列表 FETCH 已使用 BODY.PEEK[HEADER]。try_select_imap_folder 会在只读失败后尝试读写 SELECT；OAuth IMAP 和通用 IMAP 的正文路径仍取 RFC822。本期在只读调用路径强制 EXAMINE，正文改为 UID FETCH BODY.PEEK[]，同时检查 raw、附件共用 helper 的影响及退出时的 CLOSE/EXPUNGE 行为。用户主动标记、移动、删除的路径仍按原意申请写权限。保留 163 等供应商诊断；仅支持写选择的服务器会得到明确的只读失败错误。验收以两种登录路径完整请求的命令记录及 FLAGS 前后对比为依据。

### 6. 使用说明、构建及回退

在实现通过后更新 docs/api.md 中外部与 Web 列表、旧 all 示例和跨章节描述，发布三步请求、响应、错误恢复及已知限制。区分远端目录发现、远端 all 与本地已留存的数据。根据实际结果记录共用 IMAP 的回归范围及未覆盖版本。

从干净、已提交的功能源码构建自有镜像，交付时填写实际提交 SHA 和生成的镜像 ID。以下仅为构建步骤，实施阶段也无需启动任何容器。使用 Git 归档作为上下文，可避免本机 .env 和数据卷混入构建。示例中的 REV 需设为最终实现提交。

~~~bash
set -o pipefail
git rev-parse --verify "$REV^{commit}"
git archive --format=tar "$REV" | docker build --label "org.opencontainers.image.revision=$REV" -t "outlookemail:folders-$REV" -
docker image inspect --format '{{.Id}}' "outlookemail:folders-$REV"
~~~

固定源码 SHA 只固定项目源码；当前 Dockerfile 的 python:3.11-slim 和构建期下载的依赖仍可能变化。记录实际镜像 ID；如后续自行发布，再记录仓库 digest。回退前保留旧自有镜像标识。旧服务只认识旧目录参数，客户端需暂停发现和自定义目录读取，恢复按标准别名单目录读取。旧客户端仍可按原参数使用 all。客户端应丢弃新引用和分页位置。此次无计划数据库迁移；若实施中发现需要迁移再讨论，而不以切换真实容器作为验证手段。

## 验证矩阵

全部使用临时 SQLite、合成邮件、Flask test_client 和脚本化上游响应。错误场景在替身中注入。先验证协议命令，再验证外部 HTTP 契约。

| 编号 | 输入或故障注入 | 通过条件 |
|---|---|---|
| G1 | Graph 根目录两页，两个父目录，其中一个子目录两页并有孙目录、隐藏项及重复 ID | 逐页消费正确 nextLink，完整树和 parent_id 对齐，只枚举一次，第二页失败时发现不完整 |
| G2 | 非英语系统目录，普通目录与其同名；列表后邮件移动、删除 | 按 well-known ID 命中系统目录；旧引用不能读出错误目录正文，有具体错误码 |
| I1 | IMAP atom、quoted、literal，路径有空格、引号、反斜线、&、中文、混合大小写；分隔符 /、.、NIL | 显示路径及层级正确；从发现回传后发给服务器的 mailbox 字节与原值一致 |
| I2 | Noselect 父目录下有可读子目录；空目录；目录在发现后删除或 ACL 拒绝 | 父项展示但不执行读取，子项能读；只有成功打开的空目录可返回空成功 |
| I3 | 西语 [Gmail]/Papelera 带 Trash 属性，另有普通 Trash 和其他用途同名项；移除特殊属性改用已知名称；让已识别目录拒绝 EXAMINE | 列表、详情选择一致，确认失败后没有尝试普通同名目录；无属性用例仍能按既有可靠候选读取 |
| I4 | 两个目录均为 UIDVALIDITY=31、UID=8，正文分别为 A、B；随后改变一个目录 UIDVALIDITY、删除目标、重排序号 | 每个返回引用读回原正文；交叉组合、陈旧引用、错误 FETCH UID 均拒绝，操作记录中无序号正文回退 |
| A1 | 在读取目录 A 的两页之间，向目录 B 插入新邮件，再单独向 A 插入新邮件 | B 的变动不影响 A；A 的变动允许出现文档所述的偏移漂移 |
| A2 | 同一 Gmail 邮件在两个标签使用不同 UID，相同 X-GM-MSGID 超过 JavaScript 安全整数范围；另设缺值邮件 | 两目录都返回该邮件，字符串 ID 精确、引用分别可读；缺值返回 null |
| A3 | 一个目录超时，另一个目录正常；旧 all 中仅一个目录成功 | 单目录错误可独立重试；旧 all 保持部分成功、按目录 skip/top，排除自定义目录 |
| R1 | 合成服务器实现 EXAMINE、SELECT、FETCH、FLAGS 的状态变化，分别从 Outlook OAuth 和密码 IMAP 读取未读邮件；再令 EXAMINE 失败 | 读前读后未读标志相同，无隐式 STORE、EXPUNGE、写 SELECT 或正文 RFC822；失败路径同样没有写操作 |
| E1 | 仅有只读 Key、无 Web cookie，使用 alias/plus 地址经发现、单目录列表、详情；再传缺失 Key、错误账号和失效引用 | 三步成功且指向相同 resolved_email；错误可区分；返回内容中无密码或 token |
| C1 | 三个旧别名、Outlook 两种通道顺序、Gmail、163/126 握手、QQ/Yahoo/阿里/自定义无专有扩展 | 原有单目录调用、代理和错误诊断继续可用；对非 Gmail 服务不发送 Gmail 专有 FETCH |
| C2 | Web 列表与缓存详情、旧留存记录、关键词正文回查、分享授权和最近 N 封、显式目录转发、iCloud 隔离地址 | 保持原授权范围和目录身份；本地缓存不会覆盖另一个目录或代际的正文；写操作回归通过 |
| P1 | 在含大量自定义目录的替身上记录发现请求及随后一次单目录列表请求 | 发现不读取邮件，单目录列表只读取所选目录，常规列表不下载正文 |

## 验证执行与交付记录

1. 使用独立 Python 3.11 环境安装 requirements-dev.txt，所有测试使用临时数据目录和测试密钥，不读取真实账号配置。先在固定基线上跑下列已有套件，再对功能分支重复运行并比较。
2. 针对性命令示例：`python -m pytest -q tests/test_imap_folder_resolution.py tests/test_imap_message_identity.py tests/test_imap_batch_list.py tests/test_imap_share_sort_fallback.py tests/test_email_detail_errors.py tests/test_mail_fetch_timeout_settings.py`。新增协议替身和 HTTP 测试与其对应矩阵编号一起执行。
3. 集成回归包含 test_normal_mail_retention、test_email_share_links、test_source_forwarding、test_outlook_authorization_channel、test_not_junk_actions 及 163 相关现有断言。最后执行 `python -m pytest -q`。记录完整命令、通过/失败/跳过数、环境差异和复现方式。将旧 all 的既有断言作为兼容性验收。
4. 用合成 HTTP 测试复核本文的请求、响应和状态码，再更新使用文档。记录基线与最终 SHA、构建命令、镜像 ID（若实际构建）、未跑的检查和原因。未授权接入真实邮箱时，报告明确标注“替身验证”；部署与线上验证不属于本次验收。

**方案阶段已执行。** 已核对 Git 基线、工作区和实际路由绑定，阅读相关源码、仓库 API 说明及官方协议资料。已将两条相同 X-GM-MSGID、不同目录 UID 和 UIDVALIDITY 的合成 FETCH 响应送入基线的 parse_imap_list_fetch_data，输出分别是 imap:100:7 和 imap:200:19，两条输出均无 Gmail 标识。基线 fetch_imap_list_items 的查询也未请求此字段。实现阶段会把该用例写成可重复的协议替身测试，分别断言发出的 FETCH 和 两个目录各自的 HTTP 响应。

## 实际交付与验证结果（2026-12-01）

- 本地实施分支 `codex/mail-folder-discovery`。API 使用说明见 [docs/api.md](api.md#按目录读取普通邮箱)，固定源码构建及回退命令见 [docs/deployment.md](deployment.md#从固定源码构建邮件文件夹增强版)。
- Python 3.11.14、pytest 9.2.0。用基线 Git 归档和相同临时环境分别运行 `python -m pytest -q`。基线 1366 通过、6 失败；功能版本 1386 通过、6 失败，两轮各有 111 个子测试通过。逐项对照失败测试 ID，集合相同。
- 20 个新增用例全部通过，覆盖 Graph 根与子目录分页、名称编码、只读调用和四种通道的三步链路等。定向验证命令为 `python -m pytest -q tests/test_external_mail_folders.py tests/test_graph_mail_folders.py tests/test_mail_folder_references.py`。完整 pytest 同时运行旧 all、受限分享、转发及本地留存测试。
- 用 Bash/jq 执行使用文档的三步示例，将 curl 参数转交给隔离 Flask test_client 和协议替身，最终读回预期正文 INBOX7。JSON 示例已解析检查。
- 两种 IMAP 登录路径均验证列表和详情前后的未读标志一致，命令包含 EXAMINE 语义的只读选择及 BODY.PEEK；拒绝只读选择后无读写选择。Gmail 替身验证相同 64 位标识跨目录原样返回，缺值或扩展被拒时返回 null。未使用真实邮箱验证供应商在线行为。
- 固定提交归档的 Docker 构建已尝试两次，均在获取官方 python:3.11-slim 的匿名拉取令牌时超时。本机无该基础镜像缓存，未生成最终镜像 ID，未启动或替换服务。

两轮均失败的现有用例及实际症状如下。

| 文件 | 失败用例 | 观察结果 |
| --- | --- | --- |
| test_email_share_links.py | test_limited_share_does_not_record_mixed_mail_channels | 既有 Graph 替身不接收 account 参数 |
| test_icloud_routes.py | test_only_icloud_can_start_scheduler_when_other_features_are_disabled | 调度任务集合额外出现 forward_mail |
| test_imap_folder_resolution.py | test_refresh_logs_fall_back_to_log_email_when_account_missing、test_refresh_logs_prefer_current_account_email_over_log_email | 返回的刷新日志列表为空 |
| test_imap_server_helper_contract.py | test_get_emails_imap_with_server_has_one_real_definition、test_get_emails_imap_with_server_import_signature_matches_routes | 基线 helper 已含 account_record，原签名断言未包含此参数 |

协议依据：Google 说明 X-GM-EXT-1 的能力探测、标签目录及 X-GM-MSGID 的跨目录身份；Microsoft 说明 well-known 文件夹名与显示语言无关，以及根目录与子目录分别枚举。[Google Gmail IMAP 扩展](https://developers.google.com/workspace/gmail/imap/imap-extensions) · [Microsoft Graph mailFolder](https://learn.microsoft.com/en-us/graph/api/resources/mailfolder?view=graph-rest-1.0)

## 审查修复与复验（2026-12-04）

- 用 Python 3.9.6 在修复前版本复现目录模块导入异常，修复后从 web_outlook_app 加载完整 Flask 应用，未携带 API Key 的目录发现和详情请求均返回预期的 401。
- 限量及不限量公开分享均已验证会移除外部 API 签名引用。旧标准别名在缺少 UIDVALIDITY 时仍返回摘要，按 folder_id 的请求继续校验代际。Outlook 正文关键词查询使用列表返回的服务器和邮件引用。
- Graph 首次读取根目录收到 401 或 403 时可以转入 OAuth IMAP。分页、子目录和用途识别阶段的错误及根目录限流分别验证会返回给调用方。
- Python 3.11.14 全量回归共 1395 通过、6 失败，另有 113 个子测试通过。六个失败用例与上表基线相同。验证使用隔离数据库和协议替身。
