# NAS Panel · 前后端工程

> Vite + React 18 + TypeScript 前端 + FastAPI 后端。前端由 3668 行单文件按模块拆分而来，版式/CSS/逻辑逐字保留；后端由已验证的 BFF 移植，数据契约不变。
>
> **目标架构**：本项目正演进为自动化服务集成平台，支持服务识别、适配器驱动 UI、统一身份认证和多用户隔离。设计基线见 [SERVICE-INTEGRATION-PLATFORM.md](SERVICE-INTEGRATION-PLATFORM.md)。第一阶段 OIDC 身份底座已实现；默认身份提供商为 Authelia，反向代理为 HAProxy。**当前复审结论、待修复问题、验收标准与逐项开发进度见 [STATUS.md](STATUS.md)。** 完整生产部署与真实多用户整链路仍待验收。

## 目录

```
web/          前端工程（Vite + React + TS）
  src/
    main.tsx       入口 + 图片兜底
    App.tsx        组合根
    config.ts      出厂配置（数据通道在当前文件顶部 live.mode）
    store.ts       mock/ws/poll 三通道 liveStore + useLive
    layout.tsx     布局 CRUD + compactGroups 自动补位
    meta.ts        WIDGET_META 元信息（spanMax/rowsMax）
    primitives.tsx Icon/Panel/Spark/Bar 等基础组件
    widgets.tsx    21 个卡片渲染器 + WIDGETS 注册表
    input.ts       键盘/手柄/遥控器多模态输入
    sort.tsx       拖拽排序 + 隐藏滚动条
    shell.tsx      侧栏/底栏/命令面板/编辑弹窗
    styles.css     全部样式（token/档位显隐/海报裁剪/dragbar）
server/       后端工程（FastAPI）
  app/
    config.py      环境变量
    main.py        路由 + WS/SSE + 静态托管
    snapshot.py    快照聚合 + 缓存 + 告警派生
    collectors/    系统、Docker、天气和紫微采集器
    integrations/  服务实例、适配器和访问权限
  data/
    content.json   历史示例文件，非生产数据兜底
    layout.json    布局持久化（运行时生成）
```

## 本地启动

```
# 后端（需 Python 3.11+）
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # 按需配置部署项；业务服务从面板服务中心关联
.venv/bin/python -m uvicorn app.main:app --port 8788

# 前端开发（可选，Vite 已把 /api 代理到 8788）
cd web
npm install
npm run dev               # http://localhost:5173
```

**前端构建产物 `web/dist` 由 FastAPI 同源托管**。本地可访问 `http://<host>:8788/` 检查启动状态；生产环境需要按 OIDC 配置使用 HTTPS 公开地址，经 HAProxy 访问。`npm run build` 会更新 dist。完整部署及验收仍见 `STATUS.md`。

## 数据通道

前端 `src/config.ts` 的 `CONFIG.live.mode` 三选一：

| 模式 | 说明 |
|---|---|
| `ws` | **默认**。WebSocket 连 `/api/ws`，首帧全量、后续只推变化的 key，实时刷新；断线自动降级 poll |
| `poll` | 定时 GET `/api/panel`，WS 不可用时的兜底 |
| `mock` | 内置演示数据 + 每秒抖动，离线可看效果 |

WS 地址留空时按页面协议自动推导同源地址（https→wss）；也可用 `CONFIG.live.ws` 显式指定。

## 后端 API

| 端点 | 说明 |
|---|---|
| `GET /api/panel` | 聚合快照（JSON，字段对齐前端卡片） |
| `WS /api/ws` | 实时增量推送：`{key, data, patch}` 逐帧 |
| `GET /api/stream` | SSE 推送（兼容旧前端） |
| `GET/PUT /api/layout` | 布局读写，换设备不丢 |
| `GET /api/health` | 健康检查 |
| `GET /api/ready` | 容器就绪检查；依赖认证数据库结构，未就绪返回 503（不需要登录） |

所有业务 API、SSE、WebSocket 和用户数据接口均要求同源 OIDC 会话 Cookie。浏览器不持有 Bearer Token。身份认证默认由 Authelia 通过 OIDC 提供，NAS Panel 后端负责授权码 + PKCE 回调、ID Token 验签和本地会话管理。静态 `PANEL_TOKEN` 已弃用，不再提供安全保护。

## Authelia OIDC 配置

NAS Panel 默认使用 Authelia 作为后台 OIDC Provider。普通用户只访问 NAS Panel；未登录时面板自动发起 OIDC 跳转，已有 Authelia 会话可直接 SSO 返回。Authelia 管理界面和应用目录不会作为 NAS Panel 的用户入口。没有已有身份会话时，密码/MFA 页面仍是 OIDC 必需的认证交互。

> **浮动版本策略：** Authelia 默认使用 `authelia/authelia:latest`，Compose 设置 `pull_policy: always`；可通过 `AUTHELIA_IMAGE_TAG` 临时覆盖版本。执行 `docker compose pull authelia && docker compose up -d authelia` 才会更新正在运行的容器，单纯使用 latest 标签不会自动替换现有容器。CI 每周拉取 latest 并校验模板。Authelia OIDC Provider 仍为 Open Beta，真实浏览器登录/MFA 流程须部署后验收。官方文档：[OIDC Provider](https://www.authelia.com/configuration/identity-providers/openid-connect/provider/)、[OIDC Clients](https://www.authelia.com/configuration/identity-providers/openid-connect/clients/)、[Secrets](https://www.authelia.com/configuration/methods/secrets/)。

**不需要启动 Authelia、HAProxy 或 NAS Panel，也可以先生成全部配置与密钥。** 在 NAS 上执行：

```bash
cd deploy/authelia
./init.sh auth.example.com panel.example.com
```

将示例域名换成最终使用的两个 HTTPS 主机名。脚本通过一次性 Authelia CLI 容器生成高熵 OIDC Client Secret 和 PBKDF2 摘要，不会启动 Authelia 服务。它会在本地生成忽略目录 `config/`、私密文件 `panel-oidc.env`，以及独立的 OIDC HMAC、RSA 签名、SQLite 加密和 Panel Session 密钥。脚本拒绝覆盖现有配置，避免误删用户/MFA 数据。

将 `panel-oidc.env` 的变量合并到 `server/.env`，不要覆盖其他服务采集配置，也不要把生成文件提交 Git。Authelia 侧保存 Client Secret 的 PBKDF2 摘要；Panel 侧保存同一组随机 Secret 的原值。

接着编辑 `deploy/authelia/config/users_database.yml` 添加家庭成员。用以下命令交互式生成 Argon2 密码摘要，密码不会直接写入 shell 命令行：

```bash
docker run --rm -it authelia/authelia:latest authelia crypto hash generate argon2
```

管理员必须属于 `nas-admins` 组；其他已认证用户默认映射为普通成员。组名大小写必须与 `OIDC_ADMIN_GROUPS` 精确一致。OIDC Client 使用 Authorization Code + PKCE S256、RS256 ID Token 签名和 two-factor 授权策略；用户组、用户名和邮箱通过 UserInfo 返回，后端会核对 UserInfo `sub` 与已验签 ID Token 的 `sub` 一致。

完整部署、HAProxy 路由、网络连接、配置校验、备份和通知方式见 [deploy/authelia/README.md](deploy/authelia/README.md)。Authelia 的独立 Compose 使用 `deploy/authelia/compose.yml`；NAS Panel 只需合并 `server/.env.example` 对应配置，不依赖其容器编排。Compose 将 Authelia 的宿主机端口绑定到 `127.0.0.1:9091`；Docker HAProxy 和 NAS Panel 应加入 `nas-panel-proxy` 网络。Dockge 多 Stack 场景使用 `external: true` 引用同一网络。不要在 Panel 域名前再叠加 HAProxy ForwardAuth，否则会造成双重认证并可能拦截 OIDC 回调。

Authelia 当前的 Discovery 文档没有发布 `end_session_endpoint`。NAS Panel 的退出会立即撤销本地 HttpOnly Session，但不会注销 Authelia 自己的 SSO 会话；用户主动重新进入时可能再次直接 SSO。本项目未实现 Authelia Back-Channel Logout。

生产环境必须使用 HTTPS。模板采用单实例 SQLite 和内存 Session，不需要额外 Redis/PostgreSQL；重启 Authelia 会清除浏览器登录会话，但会保留 SQLite 中的 OIDC consent、用户及 MFA 注册。当前没有 SMTP：文件通知只写入本地 `notification.txt`，不发送邮件；密码修改和自助重置已在模板中关闭。

## 服务接入

生产面板只显示已授权实例的采样或当前数据状态，不会在未配置、无权限或采集失败时用 `content.json` 替代真实数据。现有业务服务从「服务中心」登记，不需要再启动一套服务。凭据按实例及账号保存；先参考[动态服务中心](#动态服务中心)和下方对应接入说明。

- **下载**：登记 qBittorrent 或 Aria2。qBittorrent 使用当前登记的凭据读取同步数据；Aria2 使用明确共享的实例令牌。
- **影视**：登记 Jellyfin，按授权账号读取最近入库与续播；图片使用受登录及实例 ACL 保护的同源代理。
- **音乐**：登记 OpenSubsonic 或 webMusic，有能力的适配器读取当前播放或最近专辑。音乐服务密码及 Token 在服务中心填写，不放进全局 `.env`。
- **游戏**：配置 `ESDE_ROOT`（如 `/home/nas/ES-DE`），并登记 ES-DE 实例，选择根目录内的库。详见 [ES-DE 设置](docs/esde-settings.md)。
- **Docker**：默认关闭。项目和已发布端口可通过[宿主自动采集模板](deploy/docker-inventory/README.md)只读提供，无须给 Panel 挂 Docker Socket。旧部署仍可明确配置 `DOCKER_SOCK`；其标签发现只列出明确加 `nas-panel.enable=true` 与 `nas-panel.port` 标签的运行中容器，由管理员确认后再关联。容器运行数据仍按实例权限显示。
- **其他指标**：天气按 `WEATHER_LAT/LON/CITY` 配置，可用 `WEATHER_ENABLE=0` 关闭；系统更新只读现有本机索引，见[系统更新提示](#动态服务中心)。如已部署兼容紫微 API，可设 `ZIWEI_API`，各账号在首页紫微卡的「设置我的生辰」分别填写本人资料，不设置全局生辰。未接入时不要求填写，首次填写不预填示例；只有排盘时才将本账号资料发给已配置的紫微服务。

现行 FastAPI 不读取 `QBIT_*`、`JELLYFIN_*`、`MUSIC_*` 环境变量；已有安装可在服务中心登记相应实例，无需批量导入旧密码。该说明不适用于根目录保留的历史 BFF 和原型。

## 身份与数据隔离说明

- 登录身份使用 OIDC 的 `issuer + sub` 作为稳定用户标识；用户名或邮箱变化不会导致账号串号。
- 会话 Cookie 为 HttpOnly、SameSite=Lax；生产 HTTPS 下自动启用 Secure。会话 Token 只以 HMAC 摘要形式存入 SQLite；ID Token 使用 SESSION_SECRET 派生密钥加密保存，以供 OIDC 登出使用。恢复认证数据库时必须同时恢复相同的 SESSION_SECRET。
- 布局和紫微个人资料按用户分开存储；旧版全局 `profile.json` 不会自动分配给某个家庭成员，避免把原有个人资料泄露给其他账号。
- 旧版共享 LocalStorage 布局不会自动导入新用户空间；原键保留在浏览器中，可在确认归属后手工导出迁移。
- 图片代理、HTTP API、SSE 和 WebSocket 都要求登录；WebSocket 使用同源 Cookie，校验 Origin。
- 服务中心的集成凭据默认按 NAS Panel 用户独立保存，并以 SERVICE_ENCRYPTION_KEY 加密；集成 Manifest 允许时，管理员也可明确选择 NAS 共享账号。Docker 服务发现仅扫描明确设置 nas-panel.enable=true 与 nas-panel.port 标签的容器；Manifest Widget Renderer 根据适配器声明展示对应数据。Jellyfin、qBittorrent、Aria2、webMusic、OpenSubsonic、Docker 与 ES-DE 已接入实例级只读数据；ES-DE 图片由服务 ACL 保护的同源代理提供。现行面板不从旧版全局业务凭据取数据。

### 已有 Aria2 / webMusic 接入

从服务中心关联已运行服务，不需要新增容器或修改现有服务代码：

- **Aria2**：选择 Aria2，服务端地址填 RPC 服务的 HTTP(S) 基础地址（常见端口 6800，也接受以 /jsonrpc 结尾的地址）；浏览器打开地址填已有下载 WebUI，不能把 RPC 作为公开 WebUI。选择共享凭据，填已有 RPC Secret 原文（不含 `token:` 前缀）并验证。默认仅管理员可见；如果授权成员，成员可查看整个实例的下载任务，不存在真正的个人任务隔离。影视下载卡片显示活动任务，服务详情包含等待/暂停/已停止摘要。本集成不生成 RPC 反代、不允许控制或新增下载。启用了 Secret 时无凭据探测可能无法自动识别，手动选择即可。
- **webMusic**（[用户仓库](https://github.com/strange-dragon/webMusic)）：选择 webMusic，填现有服务基础地址（默认 7654）；已有 HTTPS 反代地址优先。每位用户在自己 webMusic 的「设置 → MCP Server」启用 MCP 并复制 Bearer Token，分别在 Panel 保存并验证。Token 验证可在浏览器离线时完成；播放摘要需要对应 webMusic 用户页面保持在线，离线显示不可用而不是空播放历史。音乐页面支持当前曲目、播放/暂停状态，服务详情支持队列数量；暂不执行播放控制、不共享账号、不假定 OIDC。
- 上游凭据默认只允许 HTTPS；确需受信内网 HTTP 时使用现有 `UPSTREAM_ALLOW_HTTP_CREDENTIALS` 与明确限定的 `UPSTREAM_ALLOWED_CIDRS` 配置，避免公开 RPC 端口。无需修改已确认的 HAProxy/Authelia 方案。

### 已有 Dockcg 管理入口

在服务中心选择 Dockcg，填写现有部署的 Web 基础地址（仓库默认端口 5001，若有反代则使用实际地址）；识别依据公开 PWA manifest，确认后注册。只允许管理员访问此入口；Panel 不保存 Dockcg 管理密码/Token，也不生成代理配置。管理操作继续在现有 Dockcg 页面完成并使用其本地登录。首页 Docker 卡片出现管理入口（多个 Dockcg 实例时进入服务中心选择）。Dockcg 状态只代表 Web 入口可达，不代表 Docker 守护进程或 Agent 健康。
已注册的本机 Docker Engine 服务详情按容器 Compose 项目标签显示堆栈摘要与运行数量，无须额外采集或访问 Dockcg 管理 API；这不是远端 Dockcg 堆栈清单，不包括未启动且没有容器记录的 Compose 项目。真实环境仍待验收。

## 动态服务中心

顶部/侧栏的「服务」入口从服务实例数据库加载项目。管理员可手动关联现有 Web 服务、运行只读指纹探测、测试健康状态、设置访问范围，并查看适配器提供的数据摘要。普通成员只能看到管理员开放的项目；成员/组共享项目必须配置浏览器可访问的 public_url，API 不会把内部上游地址泄露给普通用户。

### 通过 Docker 已发布端口关联 WebUI

管理员打开「服务 → Docker 项目与端口」，可查看本机运行中的 Compose 项目和 Docker 已记录的 TCP 端口映射。默认不采集。使用 Dockge 时，可一次配置[宿主采集定时器和只读目录](deploy/docker-inventory/README.md)，之后不用逐个项目导入；已有可信发布者也可输出[相同格式](docs/docker-snapshot.md)。Panel 不需要 Docker Socket，文件缺失、无效或过期也不会回退到 Socket。未启用时仍可手动关联 WebUI 或使用已配置的 Dockcg 入口。

端口映射不等于 WebUI 或可达状态，Panel 不扫描网络、不猜测协议或服务类型。确认该映射确实提供 WebUI 后，填写实际 NAS 主机名或 IP（IPv6 用方括号），选择 HTTP 或 HTTPS，再点击「用于关联」。如绑定特定地址，请先核对填写的地址；仅回环端口不会生成关联草稿，已有反代或未发布端口可通过手动地址关联。选择只会预填新增表单，不会探测、注册、改 Docker 或改代理配置；后续仍须管理员主动检测或保存。

账号隔离按每个适配器 Manifest 决定：
- per-user（默认）：每名家庭成员各自保存上游账号、Token 或 Cookie；凭据按 service_id + user_id 加密隔离。
- shared：只有管理员显式启用时，授权成员才共用 NAS 统一服务账号；只有管理员可维护共享凭据。
- Docker Engine 数据来自 NAS 本地配置的 Unix Socket，只支持 shared 模式。Panel 目前只发查询，但直接授予 Docker 守护进程 Socket（包括 `:ro` 挂载）不等于只读 API 权限，可能授予宿主机控制能力；不需要容器指标时请保持关闭。Dockcg 的管理员 Web 入口不依赖该 Socket。

已接入只读摘要：Jellyfin 当前用户/片库，qBittorrent 速度/任务，OpenSubsonic 专辑/播放状态，Docker 容器状态。ES-DE 已读取 ESDE_ROOT 下的 gamelists/*/gamelist.xml，服务实例可通过 settings.library_subdir 选择 ESDE_ROOT 内的相对目录；游戏封面不暴露宿主机路径，必须通过登录会话和服务 ACL 访问。面板不提供任意服务代理，不把密码、Token、Cookie 或任务哈希发送到浏览器。

**服务识别与健康**：探测只根据对应协议指纹推荐 Adapter；未知类型保留手动选择，401/403、重定向、404 均不会报告为已认证健康。确认服务时只检测所选 HTTP Adapter 路径；Docker 使用本地 _ping，ES-DE 检查已配置的库（空库不算故障）。Manifest `schema_version`、`credential_fields`、`data_fields`、`planned_widgets` 区分当前可用与待开发能力。账号表单依 Manifest 渲染，仅具体适配器允许的字段可保存；通用服务无采集账号 UI，既有通用凭据 API 暂保留兼容。Panel 的每用户凭据隔离并不等于上游账号权限隔离。已识别服务也需管理员确认才采用类型。

主要 API：GET /api/integrations、POST /api/services/discover、GET /api/services/discover/docker、服务 CRUD、POST /api/services/{id}/test、GET /api/services/{id}/data、PUT/DELETE /api/services/{id}/credentials、POST /api/services/{id}/provision/preview。配置预览只输出 HAProxy global/frontend/backend 片段、Authelia access_control 和 OIDC Client 片段，不会直接修改外部服务；Client Secret Hash 与应用回调地址必须由管理员按应用文档补齐。全都受 OIDC 会话保护，管理操作由后端检查角色和服务授权。

**配置并发与账号保护**：GET 服务返回 `revision`。修改服务时建议传入当前 revision；改变上游地址、Adapter 或账号模式必须显式传入 `confirm_credentials_reset: true`，会事务性清除该实例全部共享及独立用户凭据，普通重命名不清除。PUT credentials 需在 JSON 中同时提供 `revision` 与 `credentials`；DELETE credentials 需提供 `?revision=...`。409 表示配置已变化或需要确认，刷新后重新填写，不自动重试旧凭据。旧缓存数据按配置版本失效。PUT layout 需附 `X-NAS-User-ID`，与当前会话账号不匹配则拒绝写入。

**上游安全配置**：发现、健康检查和实例采集共享受限 HTTP transport，连接固定到已校验 IP 并保留 HTTP Host/TLS SNI，禁止环境代理及跟随重定向；单个请求有 12 秒总时限（DNS 单独 5 秒），发现响应上限 256 KiB、实例采集 2 MiB，仅接受 identity 内容编码。生产部署请填 `UPSTREAM_ALLOWED_CIDRS`（具体 NAS/Docker 网段待确认）；未填写不是完整网络隔离。默认不发送 HTTP 明文账号凭据，确需 HTTP-only 内网服务时必须明确设置可信 CIDR 和 `UPSTREAM_ALLOW_HTTP_CREDENTIALS=1`，否则需 HTTPS。双栈保持 IPv4 优先；只有初次明确在发请求前 TCP 拨号失败，才尝试同次校验已通过的一个 IPv6 地址，两次共享总时限，且都受现有并发和启动限速。首次 TCP 连接建立后同一客户端固定该地址；TLS、响应、发送后错误或不能确认阶段时不改连。真实双栈/Docker 连接仍待环境验收。ES-DE 实例图片限定自身库目录、Linux 文件描述符复核、类型与字节上限；旧全局图片路由继续禁用。

**多开面板与 N150 负载（单个 ASGI worker）**：无人打开页面时不轮询。WebSocket 与 HTTP 轮询共享主机快指标（3 秒）、磁盘（60 秒）、本地 Docker 统计（15 秒）、系统更新（30 分钟）；天气采样成功后 10 分钟内共享。普通成员不会触发管理员主机采样。没有整页共享缓存，业务摘要仍按实例、当前用户及配置版本隔离；手动刷新至少间隔 1 秒才会重取同一份摘要。

- 首页对各源并行等待，默认每源最多 1.5 秒（`PANEL_COLLECTION_BUDGET`，0.1–15）；慢源返回缺测，不拿过期数值冒充实时指标；其他卡片照常更新。没有已知主机状态时不显示在线。服务详情接口最长等待 15 秒；阻塞式 Docker/ES-DE 本地工作在实际结束前仍占用名额，避免超时触发重复扫描。
- 所有面板与详情合计最多 3 个活动适配器、24 个候位任务；只保留最近 256 份用户级摘要。通过受限 transport 的服务 HTTP 请求最多 6 个在途（`UPSTREAM_CONCURRENCY`，1–32）、每秒补充 12 个启动令牌（`UPSTREAM_STARTS_PER_SECOND`，1–100，允许首批突发）。以上不是针对整个 NAS 所有流量的限速；Docker Socket、外部天气等有独立采样策略。多 worker 不共享计数或内存缓存。
- 在 `server/` 可运行 `python -m unittest discover -s tests -p test_sampling.py`，本地复验 1/2/5 个 WebSocket 连接和 HTTP 轮询。测试使用模拟采集源，不预测 N150 功耗或保证机械盘休眠。实机、休眠和功耗对照见 [N150 验收说明](docs/n150-performance-acceptance.md)。

**采样状态**：`/api/panel`、WebSocket 和 SSE 给出 `sourceStatus`。主机快指标、存储、天气、更新样本分别有效 3 秒、60 秒、10 分钟和 30 分钟；过期数值不再下发，只有短期的上次成功时间作为提示（过期后 30 秒、5 分钟、30 分钟、30 分钟）。成员只会得到管理员来源的受限状态，不含上次采样时间；停用的来源不触发采样。

**网速统计**：`NET_INTERFACES` 可填写一个或多个精确网卡名（逗号分隔，例如 `wlan0`）；留空仍汇总全部非回环网卡。只填实际入口可避免把 Docker 网桥流量重复纳入。选中网卡缺失、接口变动或计数复位时暂不显示速度，下一次有效差分后恢复。

**存储容量范围**：`STORAGE_MOUNTS` 可填写精确的现有本地挂载点（逗号分隔，例如 `/`）；仅测所选挂载，指定路径不可用时不改测其他盘。留空兼容既有自动发现。已验证同一文件系统的重复挂载只算一次；统计使用现有共享缓存，不扫描目录、不执行 SMART。这不是对真实硬盘休眠的保证。

**CPU 温度**：只有填写 `SOC_TEMP_FILE` 才读取该路径，不自动探测传感器。读取 Linux thermal/hwmon 的毫摄氏整数时，推荐 `SOC_TEMP_UNIT=millicelsius`（例如 `42000` 显示 42 °C；核对[内核文档](https://docs.kernel.org/hwmon/sysfs-interface.html#temperatures)和对应驱动）。整摄氏度文件用 `celsius`；`auto` 或留空沿用旧规则，大于 200 当作毫摄氏，否则当作摄氏。不可读、格式无效、单位不明或超出 −50 至 150 °C 时显示缺测，不换读别的设备。容器只需让现有进程以只读方式访问所选文件。

**系统更新提示**：Debian/Ubuntu 查询现有 APT 索引（不确认索引年龄）；CachyOS/Arch 仅查询标准本地 Pacman DB。缺失索引或命令失败不会显示「无更新」；Pacman 本地索引超过 7 天或时间异常时提示过期，不猜测安全更新数量。不刷新索引、不升级。容器里只反映容器运行环境，不是宿主的包状态。

**服务登记 API**：`POST /api/services` 和 `PATCH /api/services/{id}` 限 64 KiB，`POST /api/services/discover` 限 4 KiB，收藏写入限 1 KiB。错误请求格式返回 400，超限返回 413，旧配置 revision 或需确认凭据清除时仍返回 409。权限仍由服务目录统一判断；普通成员不会收到内部访问地址和服务配置。

**凭据与配置预览**：账号保存与验证请求体限 128 KiB，仍要求当前实例 `revision` 和凭据对象；删除仍使用 `?revision=...`，旧窗口应带 `X-NAS-User-ID`，账号不匹配返回 409。预览限 4 KiB，仅空正文默认 forward_auth，畸形 JSON 返回 400，合法结果仅供核对，不应用配置。

**运行期服务 API**：服务健康/摘要结果若不符合基本契约，返回 502；正常不可达仍按原 `health_state`/`state` 返回。详情页关闭或切换实例时取消旧摘要和预览请求。实例图片仍由当前服务 ACL 保护且不缓存，旧全局媒体路由继续返回 404。

**音乐封面**：已关联 OpenSubsonic 时，最近专辑使用 [按实例与账号授权的同源封面](docs/opensubsonic-covers.md)。无法读取时保留本地图标，不请求第三方图片。

**管理审计**：管理员可使用 [只读分页审计 API](docs/service-audit.md) 查看脱敏的服务变更摘要。不会返回账号凭据、上游地址或原始审计详情。

**运行维护**：已有 Compose/Dockge 与宿主机部署可参照[运行日志限额与审计保留](docs/local-log-retention.md)。容器日志轮转不影响 SQLite 审计记录。

**布局同步版本**：`GET /api/layout` 回传 ETag；`PUT` 用 `If-Match` 传同一账号读取的版本，并带 `X-NAS-User-ID`。无版本返回 428，版本冲突返回 412。空卡片列表可以保存；冲突时页面保留草稿，不静默覆盖服务器布局。

**账户数据 API**：`PUT /api/layout` 限 256 KiB，`groups` / `services` 分别最多 256 / 512 个对象；允许空数组，保留原有布局扩展字段。`GET /api/profile/birth` 返回当前账号的 `X-NAS-User-ID` 响应头，`PUT` 必须带回该账号标识（换账号的旧表单应重新打开），并限制 4 KiB；`hour` 必须是 0–12 的 JSON 整数。两者格式错误返回 400，体积超限返回 413，账号不匹配返回 409。

本地实时通道回归：在 `web/` 完成 `npm ci` 后执行 `node --test tests/live-store.test.mjs`（使用已有 Vite 与 Node 测试模块，不增加依赖）。

## NAS Panel 备份与校验

在仓库根目录运行（Python 3.11+，不需要安装 Python 依赖）。三个输入必须指向**实际部署**的 Panel SQLite、数据目录与生效的环境文件；例子采用源码部署默认路径。如果使用自定义 `AUTH_DB_PATH`、Dockge 挂载或从其他位置注入密钥，请使用实际路径，并另外保留运行时注入的配置与密钥。

```bash
# 目录请换成现有的私有、最好已加密的备份盘；每次使用新的目标名称。
backup="/path/to/private-backups/nas-panel-$(date +%Y%m%d-%H%M%S)"
python3 server/tools/panel_backup.py create \
  --db server/data/auth.sqlite3 --data-dir server/data \
  --env-file server/.env --output "$backup"
python3 server/tools/panel_backup.py verify "$backup"
```

- SQLite 使用在线快照，包含 WAL 中已提交的数据；不直接复制正在写入的数据库。用户布局、个人资料、内容文件和环境文件分别读取，**不是跨文件的同一时间点**。一致性要求高时，先暂停 Panel 与相关配置写入再备份。不会包含媒体、下载、代理配置、Authelia 数据、旧版全局布局/个人资料或尚未提交的临时文件。
- 备份目录权限为 `0700`、文件为 `0600`。显式传入的环境文件会原样写入 `panel.env`，可能包含两个解密密钥、OIDC Client Secret 或其他上游密码。备份**不加密**，不要提交 Git、对外分享或放进 Web 根目录；用受限的加密存储保管。建议将备份放在独立设备，不要仅保留与生产数据同盘的一份。
- 校验检查文件清单、SHA-256 和 SQLite 完整性，不验证备份的来源或密钥是否正确。恢复演练先验包，再将副本放到隔离环境，在相同应用版本下按原部署对应的 SQLite/数据路径落位，并还原同一 `SESSION_SECRET`、`SERVICE_ENCRYPTION_KEY` 等运行配置。检查登入与两名用户各自的服务、布局和资料，再考虑生产恢复；已过期会话需重新登录。服务凭据解密失败时先核对原密钥，**不要重新生成密钥或覆盖凭据**。脚本没有生产恢复或覆盖功能。
- Authelia 的配置、密钥与已有 MFA 数据要按 [Authelia 备份说明](deploy/authelia/README.md#6-备份与维护)单独保存；目录串用会影响登录。实际 NAS 与 OIDC 端到端恢复仍需一次隔离演练。

## 后端测试

在 `server/` 目录执行：

```bash
python -m unittest discover -s tests -v
```

## Dockge 隔离 Compose：今天可启动的版本

仓库现在可以用 Compose 启动一个**隔离测试版**（Panel + Authelia + HAProxy），适合今天在 NAS/Dockge 验收登录、权限和面板基础功能。它不挂 Docker Socket、不接入生产域名，也不会自动修改已有服务。由于真实 HAProxy/Lua、证书、OIDC/MFA 和 NAS 网络尚未在你的机器上验收，请不要把它当成生产一键部署。

> **不要只复制 compose.yml。** 构建上下文需要完整仓库；Dockge 的 Stack 目录必须保留为 `<仓库>/deploy/isolated`。

### 1. 准备 Stack 目录和 Authelia 配置

```bash
git clone https://github.com/strange-dragon/nas-panel.git /opt/stacks/nas-panel
cd /opt/stacks/nas-panel/deploy/isolated
mkdir -p local/authelia local/tls
cp ../authelia/{init.sh,configuration.example.yml,users_database.example.yml} local/authelia/
bash local/authelia/init.sh auth.r09.test panel.r09.test
```

初始化脚本只生成隔离配置和密钥，不启动服务，也不会覆盖已有的 `local/authelia/config` 或 `panel-oidc.env`。编辑 `local/authelia/config/users_database.yml`，至少添加一个属于 `nas-admins` 的管理员和一个普通成员；密码摘要生成方法见 [Authelia 部署说明](deploy/authelia/README.md)。

### 2. 准备测试证书和本机解析

把同时覆盖 `auth.r09.test`、`panel.r09.test` 的证书链与私钥合成 PEM，放到 `local/tls/hosts.pem`；把测试 CA 证书放到 `local/tls/ca.pem`，并让运行浏览器的系统信任该 CA。然后在测试主机的 hosts 文件添加：

```text
127.0.0.1 auth.r09.test panel.r09.test
```

不要关闭 TLS 校验，也不要把测试域名解析到公网。证书/密钥只放在被 Git 忽略的 `local/` 目录。

### 3. 在 Dockge 中启动

在 Dockge 中新建或打开 Stack，目录选择 `/opt/stacks/nas-panel/deploy/isolated`，使用其中的 `compose.yml`。也可以先在该目录执行同样的静态检查：

```bash
docker compose -p nas-panel-r09 config --quiet
docker compose -p nas-panel-r09 up -d --build
```

然后访问 `https://panel.r09.test/`，使用测试账号登录并确认普通成员看不到管理功能。停止时只操作这个隔离项目：

```bash
docker compose -p nas-panel-r09 down
```

更完整的原生 HAProxy/Authelia 校验、浏览器烟测和清理边界见 [隔离 Compose 说明](deploy/isolated/README.md)。该版本的真实 NAS、真实域名、生产证书、MFA 和 Docker/Dockge 集成仍需单独验收。

## GitHub Container Registry 镜像

当 `main` 的镜像输入（`server/`、`web/` 或隔离 Dockerfile）发生变化时，GitHub Actions 会自动构建并发布；也可以在 Actions 中手动触发：

```text
ghcr.io/strange-dragon/nas-panel:latest
ghcr.io/strange-dragon/nas-panel:sha-<commit>
```

隔离 Compose 默认优先使用 GHCR 镜像；需要从本地源码重建时，保留 Compose 中的 `build` 配置并执行 `docker compose up -d --build`。更新已经运行的镜像时，在 Stack 目录执行：

```bash
docker compose pull panel
docker compose up -d --no-deps panel
docker compose ps panel
```

如果拉取 GHCR 返回 `denied` 或 `unauthorized`，说明该包对当前账号不可见；先用具有 `read:packages` 权限的 GitHub PAT 登录（不要把 PAT 写进 Compose 或提交到仓库）：

```bash
echo "$CR_PAT" | docker login ghcr.io -u <github-user> --password-stdin
```

更新后用 `docker compose ps panel` 确认 `healthy`；`/api/ready` 只表示应用与认证数据库已就绪，不代表 OIDC、HAProxy 或上游服务已验证。

精确回滚使用同一次构建产生的 `sha-<short-commit>` 标签，避免 `latest` 在回滚期间再次漂移：

```bash
PANEL_IMAGE=ghcr.io/strange-dragon/nas-panel:sha-<short-commit> \
PANEL_PULL_POLICY=missing docker compose up -d --no-deps panel

docker compose ps panel
```

本地构建且完全不访问 GHCR 时显式指定 `PANEL_PULL_POLICY=build`：

```bash
PANEL_PULL_POLICY=build docker compose up -d --build panel
```

GHCR 镜像只包含 NAS Panel 和前端静态文件，不包含 Authelia、HAProxy、Docker Socket 或任何用户数据。首次部署仍须先完成上面的隔离配置、测试证书和 hosts 步骤；镜像发布不等于真实 NAS/生产认证已验收。
## 部署提示

要在独立项目验证完整的启动配置，见 [Dockge 隔离 Compose](deploy/isolated/README.md)。该模板仅绑定测试主机的回环入口，不适用于直接覆盖生产。

- 2 核 2G 环境跑 FastAPI + 这些采集器内存占用很低，无需额外调优。
- 若前端域名与 API 不同源，需配反向代理把 `/api` 和 `/api/ws` 转发到后端，WS 需代理支持 upgrade（由 HAProxy 承担）。
- 前端版式规范见 `CARD-SPEC.md`，项目进度见 `STATUS.md`。

### 服务中心与系统设置

- 服务中心可按名称、集成类型和分类搜索；收藏仅属于当前账号，保存在现有数据库中。服务撤权后不再显示，删除服务时清理收藏。
- 管理员添加服务使用三步向导：关联与识别、权限与账号、确认注册。探测可选，未知类型可手动选择，不会自动修改 HAProxy / Authelia。注册后可使用卡片操作检测连接、配置凭据和查看认证路由预览。
- 系统设置显示真实登录身份、用户组和数据通道；支持导出/重置当前账号布局、跳转服务中心及退出。全局认证配置仍由部署端管理。

### 业务页自动关联

在服务中心注册当前已有的 Jellyfin、ES-DE、OpenSubsonic 兼容实例后，已有默认影视、游戏、音乐卡片自动显示对应数据；同类多实例通过页面顶部选择，原有账号布局不重置。首页快捷入口按收藏优先。Jellyfin、OpenSubsonic 的个人内容需要为当前服务账号设置有效凭据；ES-DE 读取管理员指定的共享本地库。

- 影视：最近入库、继续观看和受认证保护的海报，不直接把上游 Token 发给浏览器。
- 游戏：共享游戏库、最近游玩、按日稳定推荐；不提供远程启动。
- 音乐：当前账号的最近专辑、可确认身份的播放摘要；尚不提供音乐封面代理和控制，API Key 模式不查询全局播放状态。
- 不自动安装任何服务；Aria2 和 webMusic 只读摘要已实现，真实部署环境和控制能力仍待验收。

### 注册后的服务配置向导

保存新服务后，会进入连接检测、账号验证、认证路由预览。服务已经注册，所有步骤都可以稍后进行，并从服务卡片的「配置向导」重新进入。验证并保存仅使用当前输入的凭据；失败时不会覆盖原账号，验证成功才加密保存。普通成员可在获授权服务的账号对话框进行个人凭据验证，共享账号仅管理员可修改；需要离线准备时可显式选择仅保存（不验证）。

连接正常不等于凭据有效，也不表示 SSO 已配置。代理预览仍须管理员检查后人工合并，当前不自动写入或重载 HAProxy / Authelia。


### 已有 metaX 后端监测

在服务中心选择 metaX，填写已部署的后端基础地址（Docker 默认端口 18080，以实际部署为准）；只读取 `GET /` 的产品身份与版本。配置仅管理员可见，不提供浏览器入口、账号配置、数据查询或 HAProxy/Authelia 路由生成。此状态仅表明 API 入口可达，不证明上游数据源或 Jellyfin 插件正常；metaX-jellyfin 仍按原方式在 Jellyfin 中配置。metaX 后端没有应用级认证，部署中应限制其网络访问。真实环境待验收。


### Docker WebUI 地址模板

如需减少首次关联时的重复输入，可在 Panel 的环境文件中设置：

```dotenv
DOCKER_WEBUI_HOST=nas.local
DOCKER_WEBUI_SCHEME=https
```

这只是管理员 Docker 清单中“用于关联”表单的预填模板，不会扫描端口、打开服务或自动注册；管理员仍需确认端口、检查地址并点击“继续关联”。留空即可逐个填写，IPv6 主机请使用 `[地址]` 形式。模板不包含路径或端口，非法值会被忽略。
