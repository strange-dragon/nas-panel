# NAS Panel · 项目台账

> 唯一进度台账。每项完成立即更新；收尾追加当日日志。
> **主交付（新）**：`web/`（Vite+React+TS 前端）+ `server/`（FastAPI 后端），数据通道默认 WS 实时。
> 历史交付：`nas-panel-framework.html`（单文件 SPA，file:// 可跑，版式基线已迁入 web/）
> 规范：`CARD-SPEC.md`　启动/接入说明：`README.md`

## 2026-12-18 全项目复审与后续实施台账（当前，以本节为准）

**审查基线：** `main@f19a95882401e0588880941ba6844f1ebd74a1c3`。以整个 Git 文件树为范围，核对现行 Python/TS 源码、测试、配置、Compose、部署脚本、CI、架构/历史文档；旧 HTML 和 BFF 原型仅作迁移/遗留检查，不再作为运行入口。初次复审只做文档与已获批准的旧代理残留清理；后续实施进度见各 ID 及日志，未改变任何服务选型。

### 1. 方案结论及边界

- **保留已经确认的技术栈**：HAProxy（统一 HTTPS/反向代理）、Authelia（OIDC/ForwardAuth）、FastAPI、React + TypeScript、SQLite。单机 Intel N150 优先轻量、少常驻进程、低磁盘/CPU 唤醒，不为了拆分而微服务化；无需把家用 NAS 设计成分布式平台。
- **一个数据/权限入口**：Service Registry 是已关联服务的唯一真源，Collector/Adapter 从实例配置、授权与凭据服务读取；首页、各业务页、搜索、服务中心、图片和 WS/SSE 不可各自绕行。系统指标与个人指标分开采集、缓存和授权。
- **统一认证不等于万能 SSO**：应用真正支持 OIDC 或可信身份头时才能免二次登录；ForwardAuth 仅保护入口。Panel 的每用户凭据隔离也不能替上游创造多账号、片库隔离或独立播放状态。对能力不足的服务保留原生登录或显式共享，由用户确认，禁止宣称已经实现免登录。
- **部署分步**：先解决权限、密钥、真实数据和端到端验证，再做自动代理写入。HAProxy 与 Authelia 保留静态人工部署作为可用降级。代理或认证故障宁可拒绝，也不自动放行。
- **选型确认门槛**：已有技术栈内的修复可依台账逐项做；新增独立服务、第三方组件/镜像/关键库选型或更换技术栈，先提交候选方案、资源开销/性能、运维与安全代价，等用户明确同意后才实施。不默认加数据库/缓存/队列/其他代理/额外监控服务；未经确认的方案只能列“待确认”。现有服务的适配器不意味着部署新服务。
- **交付状态**：当前属于可运行的工程基础 + 部分只读 Adapter + 配置预览原型。尚未证明真实 Authelia/HAProxy 多用户整链路，也未提供完整 NAS Panel + HAProxy 可部署镜像/Compose。不得把静态配置预览、原型 UI 或单元测试通过标为生产可用。

### 2. 复审验证基线

| 项目 | 本次结果 |
|---|---|
| Git 文件树/源码核对 | 71 个受版本控制文件；读取全部文本，重点审查 68 个源码、配置、测试、文档文件，另核对锁文件及 2 个历史 HTML 是否有旧代理内容 |
| Python 编译 + unittest | 本地源码副本 `python -m compileall -q app tests`、`python -m unittest discover -s tests -v`：45/45 通过；使用环境预装依赖，非 requirements 锁定版本（如 FastAPI 0.141.1 与锁定 0.115.6 不同、PyJWT 2.13.0 与锁定 2.15.1 不同），不能替代干净安装验证 |
| 补充复现 | 临时 SQLite、TestClient、模拟上游；确认 R01、R02、R03、R04、R12 的具体问题。没有访问真实 NAS 或真实服务账号，没有改动生产数据 |
| Shell | 两个 Authelia 初始化/Client 脚本 `bash -n` 通过（仅语法） |
| 前端 | npm 离线缓存缺失（yallist 等），未能本地重建或执行 tsc；现有 CI 的历史 Vite build 成功不等同于本轮重新验证 |
| 入口/部署 | 本地无 Docker/HAProxy 二进制，未执行 Compose、haproxy -c、Lua 加载、真实 OIDC/MFA/ForwardAuth；需在具备条件的本地/测试 NAS 上验证，避免消耗 Action 反复试错 |
| 官方资料 | [Authelia HAProxy 集成](https://www.authelia.com/integration/proxies/haproxy/)、[访问控制](https://www.authelia.com/configuration/security/access-control/)、[Session Cookie domain](https://www.authelia.com/configuration/session/introduction/)、[Docker daemon 安全](https://docs.docker.com/engine/security/) |

### 3. 优先级及实施清单（逐个功能验收）

状态约定：`[ ] 待实施` / `[ ] 进行中` / `[ ] 待确认` / `[ ] 待环境验收` / `[x] 已完成`。每项保留固定 ID。**P0 上线阻断，P1 核心可用性/性能，P2 功能补全与维护。** “已复现”表示隔离环境实际观察到；“代码确认”表示源码直接显示缺陷；“风险待验证”不表示已证实真实环境被利用。所有未完成事项均未修复。

#### P0 · 安全、认证、数据隔离（先解决，不开放公网）

- [ ] **R01｜统一首页、服务中心和媒体权限（进行中；已复现）**  
  证据：`server/app/snapshot.py:64-119` 直接使用全局 Docker/Jellyfin/qBittorrent/音乐/游戏采集器，不经过 Service ACL；`main.py:134-192,502-545` 仅检查登录，不校验具体实例权限，旧封面代理使用管理员环境变量 Key。模拟 member 对 admin 服务 API 获 404，但 /api/panel 仍返回模拟私有媒体与 Docker 信息。前端 `layout.tsx:124-151`、`widgets.tsx:592` 仍用静态服务入口。  
  改动：全部实例数据与封面从当前用户可见服务派生，去掉旧全局凭据回退；系统/主机状态单独定义管理员及公开字段；静态入口禁止绕过。迁移时不得静默把旧账号共享给成员。  
  验收：匿名、管理员、普通成员、不同用户组在 HTTP/WS/SSE/图片/搜索/首页均符合相同 ACL；未授权实例的数据、内部 URL、标识和封面不可见；A/B 两用户片库/播放记录用不同账号。
  - [x] R01.a：切换首页快照、实时通道及服务快捷入口/搜索至用户 ACL registry；禁用旧全局媒体路径；补充下载、Docker、游戏实例基础摘要；局部回归通过。主机详细指标暂限管理员（待明确成员可见字段）；原有全局媒体/音乐卡片暂为空，须由 R19 恢复实例级内容。
  - [ ] R01.b：实例权限图片代理、媒体音乐数据补齐、真实 A/B 账号、SSE/浏览器端到端验收及并发凭据变更回归。

- [ ] **R02｜实时会话、撤销、组权限与 OIDC 完整性（进行中；已复现）**  
  证据：`main.py:140-192` WS/SSE 只在连接建立时认证，持续循环使用旧 user；测试中撤销数据库 token 后 WS 仍发送第二条消息。`auth.py:146-209` 会话保存登录时 role/groups，身份组变更至会话过期前不会更新；`auth.py:225-232` state 消费 SELECT/DELETE 未做原子取用；`373-380` 合并 UserInfo 覆盖了注释声称要保护的标准声明。  
  改动：长连接定期校验会话及权限版本并立即断开失效连接；定义并实现角色撤销传播上限，原子消费 state，仅合并允许的用户资料声明；限制登录流量、无效 session 清理、回调失败保留合理的原会话行为。会话过期与 Authelia 退出的区别必须明确。  
  验收：过期/注销/禁用用户/改组后在设定上限内停止推送、阻止管理请求；state 重放/并发回调、nonce、issuer、aud、azp、JWKS 轮换、UserInfo 组字段及真实登录/MFA 回归。
  - [x] R02.a：HTTP 快照/服务数据及 WS/SSE 采集前后重查会话；WS 已验证撤销后 4401。
  - [x] R02.b1：SQLite 原子消费 OIDC state，8 路并发只成功一次；UserInfo 仅合并资料/组白名单，受保护的已签名声明不可覆盖。
  - [x] R02.b2a：用真实路由和隔离 ASGI/SQLite 补回归，验证既有 SSE 在本地会话到期或退出后结束；不改传输逻辑。
  - [ ] R02.b2b：实际代理下 SSE 结束、实时 IdP 角色/组撤销、限流与实际 MFA 验收，仍是上线阻断。
    - [x] R02.b2b1（隔离 smoke 覆盖代码）：在同一次 HAProxy + Panel 浏览器验收内，合成普通成员先收到完整 SSE 更新，再正常退出；已打开连接须 EOF，新连接须 401。离线边界回归，真实容器运行仍待本批 CI；不覆盖真实 IdP 组撤销、限流或真实 NAS。
    - [x] R02.b2b2（脱敏诊断代码）：`25f92aa` 的 Actions #50469540382 前后端通过，隔离 TLS / OIDC 发现与 302 通过；浏览器报本地启动或导航失败，旧日志无法判定是否到达 SSE。加入固定阶段、最近成功阶段与错误类别，离线回归通过，实际 SSE 仍待 CI。
    - [x] R02.b2b3（隔离实跑）：`1876b8e` 的 Actions #50470882050 在同一回环 HAProxy/Authelia/Panel 栈确认合成成员获完整 SSE 帧、正常退出后既有连接由服务器结束且重连 401；两角色认证和清理均通过。未复现前次启动/导航错误、根因仍不明；没有验证真实账号、组撤销或实际 NAS。

- [ ] **R03｜凭据绑定上游与服务缓存失效（代码已验证，待环境验收；已复现）**  
  证据：`integrations/store.py:230-272` 更改 base_url 或 adapter_id 仍保留凭据；`main.py:372-401` PATCH/DELETE 不调用清缓存；`runtime.py:18-40,213-240` 仅 service_id + user_id 缓存。隔离测试确认改目标后旧凭据还可读取，已有数据缓存仍返回旧结果。  
  改动：上游来源/适配器变更需确认且清除/重新绑定旧凭据；权限、settings、账号模式、删除和凭据变化同步失效缓存，避免并发旧采集回写；模式变更破坏性明确提示。  
  验收：服务改址/换 Adapter 后不得把旧 token 发送给新目标；单独改名不误删；修改 ACL、删除和换账号后在途数据不复活，审计不记明文。
  - [x] R03.a：服务 PATCH/DELETE 清理 runtime 缓存，快照及服务数据在采集后复查服务记录。
  - [x] R03.b：配置 revision 迁移、事务化凭据重置/写入、上游和适配器/模式变化明确确认、旧 revision 读写拒绝、缓存版本隔离、在途采集/旧健康检查回写拒绝。测试覆盖 per-user/shared、改名保留、跨目标重置及 stale form。API 变更见 README。
  - [ ] R03.c：真实上游凭据变更及并发端到端验收；上游 HTTP 安全/在途请求已发出无法撤回的问题仍依 R05。以本地代码验收通过、整项待环境验收计，不宣称真实服务已通过。

- [ ] **R04｜代理 ACL 默认拒绝及会话域（模板代码已修，待环境验收）**  
  证据：`deploy/authelia/configuration.example.yml:22-37` 默认 two_factor，未命中组规则时仍要求 MFA 而非拒绝；Cookie domain 指向 auth.example.com，无法覆盖同级业务域的 ForwardAuth。`provisioning.py:77-98` admin 组硬编码 nas-admins，测试使用 custom-admin 时生成仍为 nas-admins；members 无映射只警告仍生成路由；Panel admin 一律可访问，与代理组未必一致。  
  改动：默认拒绝；对每个路由明确允许组及未匹配拒绝，按配置映射管理员、成员、指定组；不认识/不支持的 auth mode 禁止应用；保留独立的原生 OIDC 与 ForwardAuth 规则，原生 OIDC 的组授权由应用落实。确认真实域名后配置可保护必要子域的 Session 范围，不扩大到不可信站点。  
  验收：真实 Authelia 策略检查和双用户访问矩阵通过，未授权、未知域、认证服务异常均拒绝；不能绕过 HAProxy 直连敏感后端。
  - [x] R04.a：默认 deny、每域显式拒绝及组映射（管理员沿用 OIDC_ADMIN_GROUPS）、缺少映射/不支持的 Adapter 认证模式拒绝预览；Cookie 域必须明确匹配，初始化可选第三个父域参数（默认仅认证域），不扩展未知信任范围。HAProxy 片段清理身份头、失败兜底拒绝、显式端口/TLS 主机验证和 Cookie 响应头追加；README 更新。配置字符串测试通过。
  - [x] R04.a1：Actions #98 后端、前端通过；Authelia latest 校验失败（default deny 且无 rules）。基础模板补认证域显式 deny 规则，不降低默认策略，新增静态回归；Actions #99 已通过 Authelia latest 配置及 Compose 校验。
  - [ ] R04.b：实际域名/组映射、HAProxy/Lua 二进制配置检查、Authelia 配置校验、双用户登录及失败闭环；完整入口默认拒绝依 R09，未实际应用任何配置。

- [ ] **R05｜统一上游 HTTP 安全边界（进行中）**  
  证据：`detector.py:24-86,107-138` 仅探测前做 DNS 检查，实际请求重新解析；`store.py:111-116` 持久化只做字符串/字面 IP 校验；`runtime.py:43-210` 运行时直接使用 base_url，未统一 DNS/IP 检查；多数 API 请求无总字节/总时长上限。管理员注册可信服务的约束不能替代网络防护。  
  改动：同一验证过的连接策略覆盖发现、健康、采集、图片；限制可访问的 NAS 网段/目标（需配置，兼容 LAN IPv4/IPv6、Docker DNS）、解析与实际连接一致、关闭不可信重定向和环境代理、限定请求频率/并发/响应长度；凭据跨不可信网络禁止明文或明确受信环境。  
  验收：模拟 DNS 变化、IPv4 映射 IPv6、元数据/回环/链路本地、超大/慢响应、重定向，均受限；允许的 LAN/Docker 服务正常。
  - [x] R05.a：现有 HTTPX 实现共用单源 pinned transport；DNS 校验与连接使用同一 IP，TLS 仍验证原域名、原 Host 保留；禁止跨源、重定向/环境代理，字节上限、单请求总时限，拒绝压缩响应/特殊地址（含 IPv4-mapped IPv6）。补入可配置 CIDR；HTTP 明文账号默认禁用，明确开启且配置受信 CIDR 才允许。真实本地 TLS（正确/错误域名）及模拟慢/超限响应测试通过。
  - [ ] R05.b：真实 NAS 网段、Docker DNS、IPv6/多地址失败回退、全局并发/频率限制、整体采集时限及实际图片代理链路；CIDR 为空只执行基础特殊地址拦截，不代表生产网段隔离。兼容性：HTTP-only 服务需按 README 显式选择受信网段及 HTTP 开关。
    - [x] 单 worker 的服务 transport 并发/启动限速和排队上限、异步网络适配器含排队的 15 秒预算、首页分源限时：已本地回归。
    - [x] R05.b1：同次校验所得双栈地址，明确初次 TCP 拨号失败且未发送请求才尝试另一地址族一次；同一预算和全局限速，首次成功连接固定目标。已合成回归。
    - [ ] R05.b2：同地址族多地址、真实 DNS/Docker/双栈、图片链路和 NAS 网络验收。

- [ ] **R06｜静态托管与图片代理边界（进行中）**  
  证据：`main.py:554-564` 通配 SPA 路由拼接路径后直接 FileResponse，未显式验证 resolve 后位于 dist；`502-545` 旧上游图片无流式大小限制、仅 image/* MIME 判断。框架路径归一化不应作为唯一保证。  
  改动：只提供 dist 内允许文件，拒绝路径/符号链接逸出；替换旧媒体代理为 R01 的 ACL 代理，白名单安全格式、限长/限时、错误处理。  
  验收：临时目录边界测试；不返回 dist 之外文件、敏感配置、非图片或超大响应；未知 API 返回正确 JSON 404 而非 SPA。
  - [x] R06.a：SPA 仅提供 index 与白名单 dist/assets 类型，路径 resolve 检查、拒绝隐藏文件/符号链接逸出，未知 API JSON 404。ES-DE 本地图片限制为实例库内部，Linux fd 实际路径/常规文件检查、格式签名/12 MiB 读取上限、读前后会话及 ACL 校验；完成隔离文件测试。
  - [x] R06.b1：Jellyfin 实例图片代理，校验上游账号及条目访问权、响应签名/大小、当前会话及版本；旧全局路径仍禁用。
  - [x] R06.b2a：OpenSubsonic 当前账号最近专辑的受控同源封面；短期授权按实例、账号、配置隔离，失败本地图标。通过模拟 API 和 Chromium/Firefox。
  - [x] R06.b2a2：正在播放的 OpenSubsonic 曲目与当前用户可见的最近专辑按唯一 albumId 匹配时，可复用该专辑的同源封面；无法匹配显示音乐图标。
  - [x] R06.b2a3：OpenSubsonic 已关联实例仅为当前凭据对应的首个正在播放曲目授权一个额外封面；服务、账号、版本与格式沿用既有代理限制，无法确定则复用唯一匹配专辑封面或占位，不查详情/外部地址。未接入 WebMusic 或验证真实 NAS。
  - [ ] R06.b2b：超出当前 OpenSubsonic 首曲目范围的独立封面、WebMusic 图片能力、真实音乐服务性能与实际 NAS；dist 目录只读部署。

- [ ] **R07｜同一浏览器切换账号，取消旧异步任务（进行中）**  
  证据：`web/src/store.ts:118-178` stop 清 interval/Map 但未取消在途 fetch，旧轮询可能在新账号启动后 push；`layout.tsx:163-193` 未清理 600ms 保存定时器/在途请求，注销或切账号时可能用新会话上传 A 的布局；`services.tsx:29-36` 不统一派发 401 过期事件。  
  改动：以 user/session generation 绑定 store 与所有异步任务，AbortController 取消旧请求，注销先停止/清理；布局保存只允许相同会话并处理冲突；所有 API 统一 401/403 与错误状态。  
  验收：延迟响应下 A 退出 B 登录、页面卸载、双 Tab 布局修改，新账号不收到旧账号数据/写入，失效会话不继续显示旧数据。
  - [x] R07.a：LiveStore 代次校验、AbortController 和单飞轮询；WS 绑定当前连接对象；停止时注销旧回调并清空状态；布局卸载取消读写/延迟保存，后端校验写入用户与会话一致。Node 模拟延迟响应和旧 WS 回调、后端账号切换写入测试通过。
  - [x] R07.b1：登录状态读取有取消和代次保护，退出单飞，过期后显示明确退出状态；旧回包不覆盖当前会话。本地 Chromium/Firefox 模拟验证。
  - [ ] R07.b2：真实 IdP、多标签切号及其余独立请求状态端到端验收。
    - [x] R07.b2a：同源标签只广播重新确认信号，身份以本标签服务端回复为准。重查时保留但隐藏旧工作区，暂停自动保存/轮询，确认同账号恢复原草稿，换号、登出或异常不显示旧工作区。

- [ ] **R08｜Docker 权限隔离（可选采集模板已实现，待环境验收）**
  原复审证据：`config.py` 曾默认使用原生 Docker socket；`collectors/docker.py:12-19` 直接访问 daemon。当前代码只 GET 不等于进程只读权限，socket 即便 bind mount :ro 也不限制 Docker API 动作。
  下一步：在实际 systemd/Dockge 环境验证只读清单目录的组权限、重启后的定时更新及失效提示。不把 Docker/HAProxy 管理 socket 暴露给 Web 或任意请求。
  验收：不授予 Panel 任意 Docker 控制能力、只暴露必需指标；权限被拒时面板明确提示而非伪造空列表；未授权成员看不到容器清单。
  - [x] R08.a：本机 Docker 数据采集、连接探测和标签发现默认关闭；仍可显式配置路径。授权实例显示未启用而不是零，Dockcg 管理员入口保持独立。旧直连模式仍需明确授权。
  - [x] R08.b：可选宿主 systemd 定时采集最小清单，Panel 通过专用组只读挂目录，自动显示项目和已发布 TCP 端口；无效、过期或缺失不回退 Socket。模板不自动安装。
  - [ ] R08.c：真实宿主权限、重启、定时刷新与 Dockge 服务中心验收。

#### P1 · 核心部署、性能、数据真实性和工程可靠性

- [ ] **R09｜HAProxy + Authelia + Panel 可部署最小闭环**  
  原复审证据：当时文件树仅有 `deploy/authelia/compose.yml`，无 Panel Dockerfile、HAProxy 构建/Compose；`provisioning.py:60-64,124-141` 为片段，未生成完整 frontend/defaults/TLS/超时；无端口时上游 server 行缺省明确端口；缺完整 ForwardAuth Set-Cookie 处理与身份头安全验证；后端地址来自 Docker IP 时重建会变。
  改动：基于已确认 HAProxy/Authelia/Panel 提供适合 Dockge 的完整 Compose、持久化路径、健康/readiness、最小权限与启动顺序，按官方集成落实 HAProxy Lua 与依赖、TLS 校验/SNI、默认拒绝、转发头和 Cookie；只让实际支持的应用使用相应认证模式。具体 HAProxy 镜像、Lua 依赖来源及版本、证书签发/更新方式、网络/域名方案先确认，不能自行引入新服务。  
  验收：干净环境可构建运行，`docker compose config`、`haproxy -c`、Authelia config validate、实际浏览器登录/MFA、WebSocket、内外 IPv4/IPv6、证书错误与容器重启均测试；不要求真实业务凭据才能启动基础环境。不把示例配置默认暴露公网。
  - [ ] R09.a：待环境验收。已提供回环限定的三服务 Compose、隔离 HAProxy 与非 root Panel 镜像定义，采用原生 OIDC；未加载 Lua、未提供 ForwardAuth、未挂 Docker socket。Compose v2.39.4 静态检查和实际渲染结构断言通过；镜像构建、HAProxy/Authelia 原生配置及浏览器联调未跑。
    - [x] R09.a1（烟测接线）：仅 main 推送实际改动隔离部署输入时，既有 Authelia 任务才启动回环 HTTPS 合成栈，核对就绪、发现文档与登录跳转，随后清理。完成接线不等于容器、浏览器登录、MFA 或真实 NAS 已验收。
    - [x] R09.a2a：提交 `ac90574` 的既有 GitHub Actions #50465702035 在隔离三服务栈完成 Chromium 临时 CA、合成非管理员密码 + TOTP、OIDC 回调及普通成员会话，随后清理。真实账号、退出及 NAS 不在该次验收范围。
    - [x] R09.a2b：提交 `0044f94` 的既有 GitHub Actions #50467180871 在同一隔离栈用独立浏览器分别验证合成普通成员和管理员的可信 TLS、密码 + TOTP、OIDC、审计访问 403/200、Panel 本地退出、临时数据库会话撤销和清理。未涵盖 IdP 全局退出、TOTP 自助录入或真实 NAS。

- [ ] **R10｜共享低频采样 + 用户数据独立缓存（N150 性能关键）**  
  证据：`main.py:146,175` 每个 SSE/WS 客户端每轮 force=True；`snapshot.py:64-79,122-133` 串行采集全部服务并绕过缓存，多个浏览器放大 Docker stats、磁盘和 API 请求；`system.py:21-83,146-165` 全局历史/前次计数无同步，多个线程的采样节奏相互破坏。  
  改动：单进程共享主机采样器（不新增服务），快指标按 3s 基线，磁盘/容器/天气/紫微等按成本分别 TTL、有并发上限和 single-flight；用户媒体/下载按 instance+user+权限版本隔离；闲置时降频，使用 bounded cache，超时/失败只影响单数据源。  
  验收：1、2、5 客户端不会让共享源请求量线性增长；图表时间点一致、慢服务不阻塞主机指标；N150 实测空闲/播放/游戏期间 CPU、内存、线程、请求量和 HDD standby 影响，定量门槛依据基线与用户确认，不虚报性能数字。
  - [x] R10.a：HTTP/WS 共用主机和本地 Docker 的按需采样、按用户和版本合并适配器、限制并发和缓存、慢源部分返回；首次无主机采样时不误报在线。已本地回归。
  - [ ] R10.b：在真实 N150 上比较无人/1/2/5 个标签页、空闲/播放/游戏时的资源占用和 HDD standby；阈值按基线确定。
    - [x] R10.b1（实机验收说明）：`docs/n150-performance-acceptance.md` 区分健康探针、页面负载、块层计数、盘休眠证据和插座功耗，给出只读且须授权的对照。合成回归通过；未访问真实盘或部署、未测真实 CPU/功耗。

- [ ] **R11｜生产数据与演示数据严格分离**  
  证据：`snapshot.py:79-117` 未配置/故障/空列表时回退 `content.json` 示例（媒体、天气、游戏、音乐、紫微、告警/活动/服务）；`web/src/config.ts` 静态服务及 mock，生产可能被误认为真实。  
  改动：demo 仅显式开发模式；生产区分未配置、未授权、真实空、不可达、陈旧，返回 source/last_success/diagnostic；不展示假在播/假影片/假告警，不泄漏内部 URL。历史数据可按时限展示且明确过期。  
  验收：断开服务、无记录、401/403、未配置均正确显示；无假数据和无故唤醒 HDD 的兜底图片请求。
  - [x] R11.a：CPU/网速暖机与采集失败不再填零；内存和系统运行时间失败标缺测；apt 查询失败不显示 0 可更新。通过本地回归。
  - [x] R11.b1：主机/存储/天气/更新样本严格按新鲜窗口返回，过期仅保留有限的状态时间，不带旧数值；指标/存储/天气区分缺测、过期、未启用、受限。已本地回归。
  - [x] R11.b2a：Jellyfin 最近入库和继续观看独立显示成功、真实空、异常或权限拒绝；保留对方成功结果和账号隔离。已模拟回归。
  - [x] R11.b2b：OpenSubsonic 最近专辑真实空与失败分离，播放状态独立；webMusic 明确此集成没有最近专辑能力。保持账号和原同源封面授权，已本地回归。
  - [x] R11.b2c1：下载卡和管理员任务汇总区分真实空、暂无授权实例、全部缺测和部分缺测，使用实例合计而非最近列表。已通过本地回归。
  - [ ] R11.b2c2：其它业务源的陈旧提示和真实 NAS/浏览器验收。
    - [x] R11.b2c2a：ES-DE 已发现的列表无法读取时不再显示为真实空库；部分列表成功时保留可读条目和不完整提示，不显示全库计数。孤立测试使用合成列表，实际 NAS/浏览器待验。
    - [x] R11.b2c2b（服务卡片历史）：手动检测状态单独标为上次检查，保留实际检查时间与最近成功时间；无记录不显示在线/离线。合成前端及构建通过，真实 NAS 与浏览器观察仍待验收。

- [ ] **R12｜修复现有 Collector 的确定性缺陷与系统适配（部分已复现）**  
  证据：`collectors/music.py:23-31` 使用未定义的 config.MUSIC_AUTH（本地调用抛 AttributeError），`main.py:533` 封面同样受影响；旧 API key 模式带 username 与新 runtime 模式不同；`collectors/transfers.py:10-57` 全局 SID；`collectors/updates.py:29-38` 仅 apt，不适合 CachyOS/Arch；`collectors/system.py:60-132` 叠加所有非 lo 网卡，按挂载点计容量，Docker bridge/Btrfs 子卷有重复统计风险，容器视角也未必是宿主机。  
  改动：R01 后保留单一实例采集实现，修正 OpenSubsonic 参数与错误处理；支持已用 OS 的只读更新检测（不自动更新软件包）；可配置主网卡、数据盘与温度传感器；以设备/文件系统去重并区分 GiB/GB、TB 的口径。  
  验收：CachyOS + KDE、Debian 环境（适用时）分别检验；N150、NVMe + HDD、容器桥接网络的真实指标对照系统工具；不自动刷新包索引、不执行升级、不默认扫描休眠数据盘。
  - [x] R12.a：系统包更新按发行版选择只读 apt/pacman；确认 Pacman 无升级的退码与错误不同判定，缓存过期/缺失不冒充最新。已本地模拟回归。
  - [x] R12.b1：可选 `NET_INTERFACES` 只采指定网卡，默认行为兼容；网卡缺失/变化、计数复位、异常时间不渲染伪零或负速度。已本地回归。
  - [x] R12.b2a：可手动选择已挂载的容量统计目标，Linux mountinfo 同一文件系统只算一次，小容量与缺测区分，保持旧默认范围。已合成回归。
  - [x] R12.b2b1：仅指定温度文件可读，可显式使用摄氏或毫摄氏，默认兼容旧单位判断，缺失/异常标缺测。已本地回归。
  - [x] R12.b2b2：移除无生产入口的旧下载、Jellyfin、音乐与游戏采集器，以及只供旧模块读取的全局配置。现行入口始终使用授权实例，历史原型和有效 `ESDE_ROOT` 保留。
  - [ ] R12.b2b3：真实 CachyOS/Debian/N150 指标与硬盘休眠仍待环境验收。

- [ ] **R13｜发现/健康检查按 Adapter 契约而不是猜测（进行中）**  
  证据：`detector.py:114-169` 任意 /api/v2/app/version 200/401/403 被认定为 qBittorrent（普通认证网关可误判）；任何低于 500 的响应含 404 被记 reachable；adapter_hint 只警告；`main.py:404-422` ES-DE 也走 HTTP 探测而非本地库；Docker 空容器列表被当 unknown；`collectors/docker.py:85-115` 以临时 IPv4 容器 IP 为主。  
  改动：按 Manifest 的检测证据/预期状态定义 reachable 与 authenticated/healthy；可信且高置信才自动推荐，否则人工选；专用 ES-DE filesystem、Docker ping 健康检测；发现优先同网络稳定 DNS/别名并保留手工 IP 和 IPv6，不进行全网扫描。  
  验收：通用 401/403/404、反向代理登录页、错误服务、空库、Docker 空列表/重建和真实各 Adapter fixtures。
  - [x] R13.a：协议指纹匹配、健康与连通性/认证状态分离；选定 HTTP Adapter 单独健康检测；ES-DE 空库和 Docker _ping/空容器列表专用检测；前端只推荐已识别类型，用户点击采用，未匹配不覆盖用户选项。模拟已知/未知、登录网关、HTTP 404/redirect、空库等回归通过。
  - [ ] R13.b：真实服务版本、Docker 稳定 DNS/IPv6-only 容器发现与重建验证；实际身份能力识别及可信多地址回退（R05）。
  - [ ] R13.c（待真实环境验收）：新增管理员专用的本机 Docker 项目/已发布 TCP 端口清单，默认随 `DOCKER_SOCK` 关闭。只读取 Docker 元数据，不扫描端口；管理员显式选择地址、协议和映射后仅预填注册，原探测、保存仍需单独点击。
    - [ ] R13.c1（待环境验收）：管理员按项目、容器、服务或端口筛选 Docker 清单；明确填写地址和协议后仅预填注册。不自动探测或保存，Docker 仍默认关闭。
    - [x] R13.c2 / R27（草稿快捷入口）：管理员明确选择的 Docker 映射地址，只在同一草稿的服务端地址仍一致且 WebUI 空白时，经显式点击填入。不猜、不覆盖手填地址/反代、不变更 ACL、不探测、不打开、不保存。实际端口和 WebUI 可达性仍待环境验收。

- [ ] **R14｜账号模型与 Adapter/Manifest 契约收敛（进行中）**  
  证据：`registry.py` 声明 Jellyfin media-grid/continue-watching，`runtime.py:43-97` 只返回基本信息/片库数量；`main.py:438-449` ready Adapter overview 仍标 health-only；前端 `services.tsx:53-112,458-462` 部分组件硬编码、统一列出所有 auth mode；qBit 每用户 SID != 上游多用户隔离。  
  改动：Manifest 版本化、声明 settings/凭据字段/可用认证/支持的数据与 Widget schema；服务端校验、前端只展示有效能力；配置账号表单使用密码/Token 专用字段，不让普通用户填写任意 JSON；明确 per-user 保存、shared 账号和真实上游权限能力的差别。  
  验收：每个声明的 capability 都有实现及契约测试或标未实现；无效组合前后端拒绝；空数据与无能力不混淆。
  - [x] R14.a：Manifest 增加 schema_version、credential_fields、data_fields、planned_widgets；Jellyfin 尚未提供真实媒体网格/继续观看不再标可用；overview 修正 runtime-available；前端认证方式按 Manifest 过滤、专用密码/Token 字段及具体 Adapter 字段白名单、无采集账号不展示凭据按钮。已保存通用凭据 API 暂保留兼容。 
  - [x] R14.b1：ES-DE 清单声明现有库目录字段 schema，新增/改设/切换时在写入前校验，可读已有记录，不扫实际目录。已本地回归。
  - [x] R14.b2a：Jellyfin/qBittorrent/Aria2/webMusic/OpenSubsonic 使用清单声明完整账号组合，连接预检与保存统一校验，保留显式清空。已本地回归。
  - [x] R14.b2b：服务中心和设置向导按清单声明选择一种凭据类型并只提交其字段；切换类型、服务或面板账号时不带走旧输入。
  - [ ] R14.b2c：其余设置和 Widget 契约、真实应用账号权限验收（R19）。

- [ ] **R15｜SQLite、密钥、用户文件和备份恢复**  
  证据：`store.py:14-18,20-65` 每次连接同步且无显式关闭 context manager、未启用 FK、迁移分散；`auth.py:111-143`/store 使用同一 SQLite；`main.py:204-213`/profile.py 固定 tmp 文件并发写可能冲突；`profile.py:8-14` 数据目录独立硬编码；无密钥轮换/版本化迁移/备份恢复测试。  
  改动：沿用 SQLite，统一连接、事务、并发策略、schema 版本与迁移、数据根目录；安全备份 DB、用户布局/资料、配置、密钥；独立 session/credential key，轮换与恢复流程，凭据不可静默丢失；用户数据及过期 sessions/audit 有容量治理。  
  验收：旧版升级保留用户隔离；并发保存、外键/回滚测试；备份恢复后登录和服务凭据正常；错误密钥可诊断并禁止自动覆写。
  - [x] R15.a：本地只读快照与验证工具，在线 SQLite Backup API、明确配置与用户文件范围、私密权限和文件清单；只备份和验证，不自动恢复。通过隔离回归。
  - [x] R15.b1：可将已验证的备份复制到全新私有目录作离线恢复演练，默认不复制环境文件，不修改生产目录。
  - [ ] R15.b2：迁移、并发用户文件、密钥轮换、真实应用接管及可恢复演练仍待。
    - [x] R15.b2a：个人资料并发保存使用独立临时文件并原子替换，失败保留旧数据且清理临时文件；合成并行写入和替换失败回归通过。
    - [x] R15.b2b：服务存储使用独立 schema 版本标记，与表迁移在同一 SQLite 写事务内提交；未知版本拒绝启动。旧库回滚、认证数据保留与启动就绪已用合成库验证；未修改认证、密钥或轮换策略，真实数据升级待验。
    - [x] R15.b2c（离线恢复暂存）：暂存前校验服务数据库 schema 标记；兼容旧版/当前版，不兼容或有歧义时拒绝暂存且不遗留部分输出。备份清单的完整性验证与能否恢复区分；不复制运行环境、不接管线上。
    - [x] R15.b2d（隔离应用恢复）：合成同版本 ASGI 实例读取暂存数据，确认两账号会话、布局、个人资料及服务凭据仍各自隔离；服务凭据无法解密时，普通保存、验证后保存和清除不改变原记录、版本或审计。未替换活动数据库、轮换密钥或验证真实回切。

- [ ] **R16｜前端实时连接与布局可靠性**  
  证据：`web/src/store.ts:93-147` WS 断开仅切 poll，无自动重连；retry 的间隔在 setInterval 建立时固定，慢请求可重叠，后台 tab WS 继续采集；`layout.tsx:163-193` 远程布局错误静默，空 groups 不加载，保存无版本控制。  
  改动：有上限的退避及自动恢复 WS，轮询单飞，后台降频，明确连接/更新时间；统一布局 schema/版本、完整空布局、保存状态及多终端冲突策略；保留现有九规格/编辑/键盘/遥控的卡片约束。  
  验收：断网重连/代理重启/后台恢复/慢响应/空布局/两端修改，面板不重复请求、不回弹、不丢配置。
  - [x] R16.a：限退避 WS 重连，首条有效数据后停止备用轮询，轮询单飞；后台/离线暂停，恢复后重连，状态和最后成功时间可见。模拟本地回归和 Firefox/Chromium 断线恢复通过。
  - [x] R16.b：布局按账号保存带 ETag 版本，保留空布局、多标签冲突拒绝覆盖，显示失败及草稿可靠性并支持先导出。真实本地 FastAPI / Chromium / Firefox 两标签验收通过。
  - [ ] R16.c：真实 NAS/HAProxy 的重启、断网及多端端到端验收。

- [ ] **R17｜类型、模块拆分、错误与接口规范**  
  证据：`main.py` 约 560 行手工 request.json/散落权限判断，Settings 校验较宽；`web/src/services.tsx` 约 46KB、`widgets.tsx` 约 55KB，any/error 分支多；`tsconfig.json` strict=false、noImplicitAny=false；`web/package.json` build 只 vite build。  
  改动：维持 FastAPI/React，不整体重写；按 auth/services/provisioning/media/collector router 与领域模块拆分，使用已有 Pydantic 定义请求、响应和长度/枚举/嵌套上限，统一 4xx/5xx、超时与日志脱敏；逐步严格 TS、可维护组件与 API client。  
  验收：异常 JSON、非预期上游 payload、超限、并发、状态码与 types 回归；新增接口契约和 typecheck，现有视觉不退化。

  - [x] R17.a：清理当前 70 条 TypeScript 诊断，补齐配置、DOM、组件 props、输入/拖拽回调与订阅清理类型，修复卡片编辑栏缺失布局函数导入；构建强制 typecheck，新增前端回归。
  - [ ] R17.b：逐步 strict/noImplicitAny、API 契约与后端领域模块拆分；真实浏览器视觉与输入交互验收。
    - [x] R17.b1：布局和个人生辰拆入账户数据路由；限制 JSON 字节/嵌套，Pydantic 校验对象与严格字段类型，生辰表单绑定加载时账号；生辰 API 客户端独立启用 strict/noImplicitAny，已本地回归。
    - [x] R17.b2（服务目录首批）：独立服务列表/详情、配置增改删、收藏与发现路由；限长并校验配置 JSON；前端接入严格类型的注册/发现客户端。已本地回归。
    - [x] R17.b3a（凭据与配置预览）：保存、验证、清除凭据和只读预览路由及严格前端契约；限制请求体，拒绝畸形预览，清除时验证表单账号与版本。已本地回归。
    - [x] R17.b3b（运行期服务接口）：健康、采集、概览与实例图片迁移并保留 ACL，拒绝结构无效的上游结果；服务详情使用严格客户端并在关闭/换实例时取消旧请求。已本地回归。
    - [x] R17.b4a：天气卡只渲染有限且有效的数值，保留真正的零值和负温，缺项/无效摘要明确显示空态；天气边界纳入严格类型。
    - [ ] R17.b4b：其余页面完整 strict/noImplicitAny、进一步细化各 Adapter 的可选字段类型；Firefox 布局、输入/保存、切号验收。
      - [x] 布局同步边界（R29，本地回归）：保存回包丢失后，重试仅在当前账号服务器完整布局与草稿一致时确认同步，不重复写入；数组顺序或字段不同仍保留草稿并提示冲突。布局同步控制器纳入 strict/noImplicitAny；真实浏览器/NAS 仍待验收。

- [ ] **R18｜本地优先测试 + CI 成本治理**  
  证据：已有 45 单测主要为 store/helper/配置字符串，无真实代理配置校验、API 权限矩阵、WS/SSE 撤销或前端端到端测试；`.github/workflows/phase1-auth.yml:3-13,19-68` 仍含已删除功能分支触发约束，每次 push 和周计划跑多个 job；旧分支删除 workflow 已无当前用途。  
  改动：先建立本地统一验收命令（编译、单测、前端 typecheck/build、配置校验和关键 API/WS 测试），锁定依赖版本按实际安装验证；必要集成测试可配置运行，文档提交避免非必要 job，保留 latest 上游兼容检查与真实版本记录；是否修改 CI 调度按用户额度偏好在实施时确认。  
  验收：每次功能先本地通过，集中提交；单测、前端、HAProxy Lua/config、Authelia 配置分别有明确验证；测试不依赖真实服务密钥，记录未运行项，不用 Action 试错。浏览器回归重视 Firefox、390px/1440px/2560px 与键盘交互。

#### P2 · 业务功能与后续自动化（依赖 P0/P1）

- [ ] **R19｜首页与影视/下载/游戏/音乐卡片全部使用真实实例**（依赖 R01、R11、R14）  
  完成 Jellyfin 的继续观看、最近入库、当前用户片库/图片；qBittorrent 的授权范围内传输列表；ES-DE 最近玩/游戏库/每日推荐（明确规则，稳定游戏 ID，XML 建索引，图片不要每次遍历整个库）；音乐现有实例的会话/专辑，沿用既有卡片框架。  
  验收：多实例选择、空/错/无授权状态完善，媒体/游戏 ID 不冲突、切账号不串数据。
  - [x] R19.a：Jellyfin 当前上游账号的最近入库/继续观看、图片代理（每次校验 NAS ACL、上游用户与条目权限、类型/大小、会话与版本）；ES-DE 稳定 ROM ID、共享库最近游玩/日期固定推荐、短期 XML 索引；OpenSubsonic 最近专辑与明确属于账号的播放摘要。
  - [x] R19.b：业务页多实例选择、隔离和权限变化回退，现有 qBittorrent/Docker 卡片区分空/失败/未授权；本地 mock 及回归通过。
  - [ ] R19.c：真实 Jellyfin/OpenSubsonic/ES-DE 环境验收、音乐封面代理/实际播放控制、真实用户的 webMusic 与 Aria2 接入（R20）；真实 Firefox 和九尺寸布局验收。

- [ ] **R20｜实际自有 NAS 服务适配**（只读接入已实现，待真实环境验收）  
  Aria2、webMusic、Dockcg、metaX 已依据文档/源码实现受限的只读集成（见下列子项）；不假定它们具有 OIDC 或互相兼容的协议。真实运行版本、授权能力和双向控制需求仍待确认，暂不安装新服务或默认引入其他音乐服务器。  
  验收：针对用户真实版本的 mock/本地验证，以及登录/播放/下载数据权限；需真正部署/新增依赖前另行确认。

  - [x] R20.a：Aria2 1.37 JSON-RPC 只读任务、全局速度/计数、受限任务清单；共享实例默认管理员可见，明确授权才共享，凭据加密验证，禁用 RPC 代理生成。
  - [x] R20.b：根据 strange-dragon/webMusic main 源码实现产品识别、按用户 MCP Bearer Token 验证、当前曲目/播放或暂停状态、队列数量摘要；浏览器离线独立于 Token 验证，关闭 MCP 会话，不调用控制工具。
  - [ ] R20.c：真实部署版本、账号与浏览器桥接验收；队列详情、持久播放会话及双向控制待确认需求后开发，不声称已有 SSO。后续自有服务（如 Dockcg、metaX）先读用户仓库，保持已有服务，不擅自引入替代服务。

  - [x] R20.d：Dockcg 管理入口（管理员专属）、PWA Manifest 产品指纹与 Web 可达性，既有 Docker 卡片提供管理链接；本机 Docker 详情从已有容器清单统计 Compose 项目/运行数/无项目容器，不等同于 Dockcg 远端堆栈。
  - [ ] R20.e：真实 Dockcg Web/多实例和 Docker Engine 验收；远端资源摘要需 Dockcg 专用只读授权接口或经确认的受限集成，暂不保存全权限管理会话、执行写入或改变 Dockcg 仓库。

  - [x] R20.f：metaX 后端身份识别、版本及只读连通性；管理员专属，无浏览器打开地址、凭据、抓取请求或代理配置；metaX-jellyfin 保持 Jellyfin 插件使用，不注册虚假独立服务。
  - [ ] R20.g：真实 metaX 后端版本和 Jellyfin 插件连通性验收；数据源/插件运行监控无独立可靠授权接口时不声称已完成。

- [ ] **R21｜代理配置事务化应用**（待确认管理通道，依赖 R04/R05/R08/R09）  
  现有 preview 明确 applied=false。先完善确定性多实例配置渲染、域名冲突检查、OIDC callback 与 secret/hash 生命周期（已有 create-oidc-client.sh 只做人工准备），再设计管理员确认 diff、临时文件、合并校验、原子替换、受控 reload、健康自检和自动回滚。禁止让公开 Panel 任意执行命令/写宿主机配置；如需新增独立 helper/管理服务先确认。  
  验收：无效配置、域名冲突、并发变更、reload 失败、重启均保留最后已知可用配置，密钥不出日志/UI。
  - [x] R21.a：预览检测已登记公开域名冲突，不返回其他服务配置，不执行应用或重载；未比对真实 HAProxy 路由。
  - [x] R21.b1：管理员批量预览要求为每个选择明确确认认证模式与配置版本，最多 20 项；后端同一 SQLite 读取快照、稳定排序，任一失效或域名冲突不返回部分结果。只输出独立片段，不应用、重载或比较真实代理。
    - [x] R21.b2a：只读批量预览可下载文本核对清单，仅含服务 ID、当时配置版本、认证模式及提示数量；不导出地址、凭据、配置或文本提示，不应用、不重载。
    - [x] R21.b2b（固定模板契约）：在内存合成两条原生 OIDC 路由，检查 R09 模板既有 Host 放行、后端映射与默认拒绝，覆盖重复 Host 和缺后端。未执行 HAProxy 原生语法或登录，不读真实配置，不实现自动合并/应用。

- [ ] **R22｜审计、诊断、轻量运行维护**  
  证据：`store.py:123-126` 已记录基础 CRUD 审计但未有查询 API/清理；健康记录只有手动 test 更新；`main.py:548-551` health 永远 ok，不表示 readiness。  
  改动：管理员可查看脱敏审计、每服务最后成功和故障原因，健康/就绪分开，磁盘日志限额、备份/恢复文档；先用现有应用能力，无需额外监控堆栈。  
  验收：服务下线/认证错误/数据库不可用可辨识，日志无秘密，不增加持续高频探测。
  - [x] R22.a：保留进程存活，新增仅本地的身份配置/初始化/SQLite 就绪探测；请求触发、短缓存、单次在途与有界等待，脱敏原因。模拟 ASGI 回归通过。
  - [x] R22.b1：管理员可通过只读接口分页查看固定字段审计，拒绝非管理员、过期/撤销会话，响应不包含详情、凭据或网络地址。已本地回归。
  - [x] R22.b2：管理员设置可展开只读分页审计，账号绑定、取消、空态和失败反馈；仅显示脱敏、截短摘要，保持成员不可见。已本地双浏览器模拟回归。
    - [x] R22.b2a（只读审计首尾）：仅管理员在第一页显式请求时，读同一 SQLite 快照中按写入顺序的首尾时间；主键定位，无总数/全表扫描，分页兼容、不轮询、不清理。合成权限、事务与前端回归通过，真实部署仍待验收。
  - [x] R22.b3a：记录同一配置版本的最近手动检查与最近通过，失败不覆盖上次通过；配置或凭据更新后重置。不是上游监控或可用率。
  - [ ] R22.b3b：审计保留期与清理、其他服务诊断和真实代理验收。
    - [x] R22.b3b1：说明现有容器/进程日志限额与脱敏，明确 SQLite 审计不随日志轮转；没有修改实际配置或启用清理。
    - [x] R22.b3b2：服务详情按现有归一化状态、角色和采集账号范围提供操作提示；不回显上游错误或将后端连通性当作浏览器可达。不改变日志或审计保留。

- [ ] **R23｜交互、布局与文档整理**  
  保留原视觉和 9 规格；服务中心改成清晰的实例/认证/可见性/数据能力界面，修复后台任务、移动/Firefox 操作、输入校验/确认；清理历史 BFF/HTML 与旧架构文档的入口或移入 archive（先确认需保留的设计历史），解决原台账已知的触屏自动滚动/重命名/list 框架任务。  
  验收：桌面/移动/手柄关键流程回归；README 仅引导现行部署，历史原型不可作为生产启动路径。
  - [x] R23.a：卡片重命名换为内联页面对话框，支持触摸、键盘、输入法组合和关闭后焦点恢复；继续沿用布局版本冲突保护。已本地双浏览器回归。
  - [x] R23.b1：移动端触控拖卡保持按压目标，边缘滚动仍能放置，取消不落盘，普通模式仍可滑动；保留原键盘搬运。已模拟双浏览器。
  - [x] R23.b2a：添加卡片对话框支持键盘 Tab/Escape、焦点回收与短屏滚动；全宽卡片使原按钮消失时回到安全焦点。已本地 Chromium/Firefox 回归。
  - [x] R23.b2b：键盘/手柄移动卡片先在本地预览，确认才保存一次，取消保持原位。原有触摸拖放不变。
  - [ ] R23.b2c：实体手柄与触屏、剩余桌面编辑及生产入口验收。

#### UI 与自动集成补充（R24–R29，独立验收，不以静态原型代替完成）

补录来源：2026-12-18 早期会话的历史检索记录（完整分享正文暂无法读取，以下为已检索到的 UI/自动关联需求，待用户补充原文差异）。目标不是额外部署服务，而是从界面关联已有服务，Panel 自动呈现相关能力。保留原九规格、卡片式桌面/移动端统一风格；Firefox 优先，兼容现有键鼠/触屏。

- [ ] **R24｜导航和整体布局**：侧栏完善「服务中心」「系统设置」；桌面与移动端统一页面层级、响应式卡片、清晰的选中态和快捷入口。保留首页、影视、游戏、音乐等既有业务页及布局编辑。验收：窄屏、宽屏、Firefox、键鼠/触屏导航和 9 规格布局。
  - [x] R24.a：六页路由、桌面设置入口与移动端账号入口；服务/设置页不显示布局编辑。宽窄屏视觉、Firefox 及九尺寸验收待完成。
  - [x] R24.b1：手机导航占独立底部空间，不覆盖最后一张卡片操作或拖放区；保留断点后桌面侧栏。已用本地 Chromium/Firefox 验收。
  - [x] R24.b2a：九种卡片规格和尺寸阈值实跑离线 Firefox/Chromium；统一按卡片外框尺寸判断显示密度，保留现有网格和导航。
  - [ ] R24.b2b：真实设备的视觉和输入验收。
- [ ] **R25｜真实登录用户与无感认证**（依赖 R02/R04）：用户区展示真实账号、头像（缺失时使用姓名缩写）、角色与退出；普通成员只见已授权服务，管理员才见管理功能。登录流程不暴露不必要的认证服务操作，真正免二次登录取决于应用认证能力；不伪造 SSO。验收：管理员/成员身份展示、会话过期/注销及角色变更、应用原生登录降级。
  - [x] R25.a：真实账号、角色、用户组及姓名首字显示，移动端设置页退出登录；真实 SSO 验收仍待环境。
- [ ] **R26｜服务中心与服务卡片**（依赖 R01/R14）：搜索、分类、用户独立收藏；列表/卡片显示实际认证方式、访问/健康状态、权限和可用能力；管理侧支持编辑认证、权限、健康检查及连接测试。普通成员只见授权条目及自身凭据设置；无权管理其他实例。验收：授权矩阵、分类搜索收藏持久化、状态/权限变动反映正确。
  - [x] R26.a：按名称/Adapter/分类搜索、分类与收藏组合筛选；SQLite 账号级收藏与 ACL 检查、会话防串写、服务删除清理。卡片显示支持的认证方式（不宣称已启用）。
  - [x] R26.b1：服务卡分开显示已有的个人/共享采集账号配置状态、浏览器入口状态和适配器能力；不从采集凭据、健康状态或配置预览推断实际网页登录方式。
  - [ ] R26.b2（待环境验收）：服务卡外层保留常用入口，移动端管理员操作集中在可展开菜单；普通成员权限不变。
- [ ] **R27｜关联已有服务的配置向导**（进行中；依赖 R03/R05/R13/R14）：输入地址，识别服务类型/版本/API/认证能力，连接测试，推荐匹配 Adapter；确认后生成默认卡片、详情、首页摘要、快捷入口以及认证/路由/ACL 建议。未知类型降级为图标、健康状态、链接的通用服务。自动匹配不能确认时要求用户选择；路由应用仍依 R21 确认及安全校验。验收：已知/未知/误判/失败/多实例及权限预览；无需编辑前端源码。
  - [x] R27.a：HTTP 探测显示可信识别结果，由用户点击采用；未知服务保留手工选项，凭据表单随 Adapter 变化。
  - [x] R27.b1：关联与识别 → 权限与账号 → 确认注册，支持返回编辑、基本 URL/组验证、明确未检测状态；不自动应用代理。
  - [x] R27.b2：注册后连接检测 → 账号验证并加密保存 → 认证路由预览，支持稍后配置与从服务卡片重新打开；R28.a 已关联默认业务卡片。验证失败不写入、不覆盖原凭据，不宣称实际 SSO/应用代理配置。
  - [x] R27.c1：注册后的设置向导用原生模态框，限制焦点、支持 Escape 和关闭后焦点回收。已本机双浏览器验证。
  - [ ] R27.c2：真实账号、移动设备及实际代理配置人工合并验收；自动应用与回滚另见 R21。
  - [x] R27.c3：保存前预览浏览器入口与后端地址的区别；登录配置缺失、状态读取失败和已退出等首次使用状态分开；本地前端回归通过。
  - [ ] R27.c4（待环境验收）：管理员首次使用入口可直接打开注册；添加与编辑用原生模态框，关闭回收焦点。取消、再开、切换账号和保存后丢弃旧发现回包，不自动探测或保存。
- [ ] **R28｜数据驱动首页和业务卡片**（依赖 R11/R14/R19）：Manifest 定义 Widget 能力、默认布局及详情，关联后自动呈现；用户改过的布局保留，不覆盖。首页真实 NAS 基础信息、天气、日期、紫微、Docker 状态、异常与任务；影视继续观看/新增影片/下载列表；游戏继续游玩/每日推荐/库；音乐现有服务。未配置/无权/空数据/失败有明确区别，不造假。验收：注册/删除/改权限即时一致、真实数据与默认布局、无额外常驻服务。
  - [x] R28.a：Manifest 声明 dashboard_view 与实际 Widget；关联后现有默认业务卡片自动获取授权实例，不改写用户布局，首页入口收藏优先；列表/状态与删除撤权同步。
  - [x] R28.b1：最近入库海报卡可明确绑定当前账号有权且具备影视网格能力的实例；失去权限时不显示旧名称、不回退到另一实例，旧布局继续自动跟随。
  - [ ] R28.b2：任意自定义 Manifest 的可配置卡片布局、天气/紫微/活动及真实环境完整验收；原有业务默认卡片由数据自动填充，不强制恢复用户主动移除的卡片。
    - [x] R28.b2a：继续观看卡可单独绑定当前账号有权且支持该能力的服务；失权或空观看历史时不切到其他服务。
    - [x] R28.b2b：添加服务卡时提供可选已授权实例，按卡片能力过滤；无当前权限时保持旧布局但不使用过期服务数据。
    - [x] R28.b2c：专辑墙和游戏库可选绑定当前账号获准、具备对应能力的 OpenSubsonic 或 ES-DE 实例；撤权或来源消失不自动改绑，旧布局默认继续跟随。前端合成回归通过，实际 NAS 和浏览器待验。
    - [x] R28.b2d：下载卡可显式固定当前账号已授权且具备下载能力的 qBittorrent 或 Aria2 实例。默认仍汇总；撤权后不改绑，不把失败或未知样本当作零。浏览器和真实服务待验。
    - [x] R28.b2e（首页活动）：无数据源时说明未接入，不展示虚构记录或无作用的“全部”；示例仅在演示模式出现。本项不新增活动数据源。
- [ ] **R29｜系统设置页**：按账号、权限、认证、服务、个性化组织设置；个人只管理自己的资料/布局/收藏/允许的服务凭据，管理员才管理全局认证、权限和服务；不支持的操作不可假装已生效。验收：所有操作有后端权限检查、保存/错误状态、账号隔离和移动端可用。
  - [x] R29.a：个人资料/权限/登录状态展示、服务管理入口、当前账号布局导出与确认重置；全局认证只说明部署端配置，不提供虚假编辑。布局按账号同步，保护版本与账号切换；保存失败明确提示、保留草稿并可重试，已通过本机定向回归。

- [x] **R00｜已获批准的旧反向代理残留清理**（本轮唯一代码/文件清理）  
  文件树发现遗留部署示例及 `server/app/main.py:454` 过时 docstring；本次删除旧模板并校正注释，运行架构仍为 HAProxy。此项不代表完成 R09。
  - [x] R18.a：`tools/check_local.py` 以隔离临时副本统一编译、单测、类型/生产构建、Bash 检查；可选 Compose 静态校验，明确区分通过、失败、跳过。没有改 CI 触发策略。
  - [x] R18.b：本地验收工具可选已安装 Firefox/Chromium，在隔离 loopback 假账号场景验证构建产物。无浏览器时明确跳过；不安装依赖、不连生产服务。
  - [ ] R18.c：真实代理、OIDC、NAS、设备验收及 CI 成本策略仍待。

### 4. 执行顺序和更新规则

1. 正在实施 **R01**：先建立授权一致性回归并完成旧数据路径切换；随后 R02/R03/R07。R04/R05/R06/R08 并入上线前安全门槛，未完成前禁止宣称可公网生产使用。
2. P0 后推进 R09、R10、R11、R12、R13/R14，保障“能部署、低开销、显示真实数据”；R24–R29 UI 可在相关安全/契约依赖就绪后分项开发，不延至所有后端完成；R19/R28 同步恢复实例级业务数据。
3. R18 的测试从第一项起同步补齐，不等到所有功能做完。R21 代理自动化置于真实静态部署安全验收之后。
4. **每实现一个功能必须同时更新 STATUS.md 本节对应 ID**（不另建分支）；开始标进行中，完成时填写修改文件、验收命令/实际结果、未测项、日期、必要的依赖/选型确认、关联提交或回归编号。实现但未真实环境验证，标“待环境验收”，不得提前勾选。新增发现分配新 ID，不覆盖旧证据；复审原任务后必要时拆成 Rxx.a 等子项。
5. 使用同一提交纳入功能代码、测试与本台账；多个独立且已本地验证的小任务可集中提交，减少 CI 消耗；不得通过多次试错 push 代替本地验证。只在 main 开发，不擅自创建分支。
6. **完成条件**：代码实现 + 安全/功能回归 + 文档 + 验收实际证据。需用户选型、真实服务地址、账号或环境才能继续时，列阻塞项并向用户确认，不扩大范围。
7. 下方原有阶段 checklist 和日期日志是历史记录；与本复审不一致时以本节为准（例如“OIDC/采集/代理示例已完成”仅代表原阶段代码存在，并非整体安全或生产部署已验收）。

### 5. 实施日志（每个功能完成后追加）

| 日期 | ID | 变更、测试及状态 |
|---|---|---|
| 2026-12-19 | R08.b / R06.b2a2 | 合成 Docker 响应经发布程序原子落盘，服务中心管理员接口读到对应项目与端口；校验普通成员拒绝、过期/空结果、无 socket 回退；播放卡按当前账号专辑匹配。Python 3.12、Node 24 完整门禁通过：256 后端、4 采集器、8 工具、59 前端，类型检查、生产构建、shell 语法及 systemd 257 unit 静态校验通过。未连接真实 NAS、Docker 或音乐服务，未安装或启动 systemd 单元。 |
| 2026-12-19 | R09.a1 | 分离诊断证实 Panel 经 HAProxy HTTPS 返回 200、Authelia 退出；源码进一步确认文件用户提供器在启动时拒绝烟测沿用的空用户库。烟测仅添加不含组权限的禁用合成用户；手动模板仍为空。修正后的容器运行、真实登录、MFA 和 NAS 尚未验收。 |
| 2026-12-19 | R09.a1 | 第二次既有 CI 构建并启动三个容器，动态回环端口分配成功，组合 HTTPS 探测超时且 Authelia 临时目录清理因权限失败。现增加分离的本机和 HTTPS 状态，并让一次性 Authelia 保持 runner 身份；已知超时原因及真实运行验收仍待确认。 |
| 2026-12-19 | R09.a1 | 首次既有 CI 已进入烟测，runner 无权预绑定宿主机 443，在创建容器前失败。烟测改为动态回环高位端口，保留容器及实际 OIDC URL 的 HTTPS 443；真实运行待验证。 |
| 2026-12-19 | R09.a1 / R15.b2c / R28.b2e | Python 3.12、Node 24：248 项后端、58 项前端、8 项工具测试及严格类型、生产构建、Bash 语法通过；Compose v2.39.4 单独验证隔离栈端口和挂载结构。未在本地启动容器、验证真实账号/MFA 或 NAS。 |
| 2026-12-19 | R21.b1 / R22.b3b2 / R28.b2d | 批量只读代理预览、服务状态指引、下载卡来源绑定。Python 3.12 按项目固定直接依赖及 Node 24 现有锁文件本地门禁：247 项后端、55 项前端、8 项工具测试，类型检查、生产构建及 shell 语法通过。未运行真实浏览器、Docker、OIDC 或 NAS；不实施代理应用或回滚。 |
| 2026-12-19 | R15.b2b / R28.b2c | 服务 SQLite 增加独立版本及事务回滚保护，专辑墙和游戏库支持显式绑定。合成库验证旧版迁移、失败回滚、未来版本拒启及旧认证数据保留。Python 3.12、Node 24，245 项后端、53 项前端、8 项工具测试通过；类型检查、构建与既有 Authelia 脚本语法通过。未运行 Docker、浏览器或真实服务。 |
| 2026-12-19 | R09.a / R15.b2a / R21.a / R27.c3 / R28.b2b | 隔离 Compose 与 Panel 镜像定义、资料保存、代理预览、首次使用提示和服务卡选择合批。本地 Python 3.12 与 Node 24：242 项后端、48 项前端、8 项工具测试通过，类型、构建、Authelia 脚本语法及 Compose v2.39.4 隔离结构检查通过。真实镜像构建、代理与认证运行、真实浏览器/NAS 待验收。 |
| 2026-12-19 | R13.c1 / R26.b2 / R27.c4 | 服务关联和移动操作合批。准确基线和候选使用环境预装 FastAPI 0.141.1 / Starlette 1.6.0 均出现同一未修改的 SSE 回归超时；其余 241 项后端、52 项前端、8 项工具测试，类型、构建和既有脚本语法检查通过。真实浏览器/NAS 待验收。 |
| 2026-12-18 | REVIEW / R00 | 全量文件树复审，45 项后端单测、Python 编译和 shell 语法通过；隔离补充复现 R01/R02/R03/R04/R12；删除已确认不使用的旧代理示例并更新注释；前端缺离线依赖、真实 HAProxy/Authelia 与 NAS 未验收。其余事项待后续逐个实施。 |
| 2026-12-18 | R24–R29 | 历史会话中检索到的 UI、设置、自动集成需求拆为六项，未标实现；完整分享正文暂不可读取。 |
| 2026-12-18 | R01.a / R02.a / R03.a | `server/app/snapshot.py`、`main.py`、`integrations/runtime.py` 改为当前用户授权实例采集、旧全局媒体路由返回 404、会话复核、PATCH/DELETE 缓存清理；`web/src/{App,layout,shell,widgets}.tsx` 使用授权动态快捷入口及搜索，禁止旧静态服务回退。新增 `server/tests/test_dashboard_acl.py` 五项回归（含两实例采集中 ACL 改变）。后端在新 venv 安装 requirements 后 50/50 测试通过，compileall 通过；前端 npm ci + npm run build 通过；tsc --noEmit 仍有 146 条诊断（原基线 147，无新增诊断，R17 待修）。真实 NAS/代理/IdP、浏览器切账号、媒体图片与凭据变更未验收；母项继续进行中。未新增服务或关键依赖。 |
| 2026-12-18 | R03.b | `integrations/store.py`、`runtime.py`、`main.py`、`services.tsx`、README API 说明：实例 revision + SQLite 事务；更换上游/Adapter/模式前确认并清除旧凭据，拒绝过期凭据表单；缓存与采集绑定 revision、旧探测不回写。新增独立/共享账号重置、旧采集和 API 冲突回归。本地通过，实际 NAS 仍未验收。 |
| 2026-12-18 | R02.b1 | `auth.py`、`test_auth.py`：原子 state 消费、UserInfo 白名单与 email 验证保护；并发和覆盖测试通过，真实 IdP 撤销/MFA 待验。 |
| 2026-12-18 | R07.a | `store.ts`、`layout.tsx`、`main.py`、`web/tests/live-store.test.mjs`：停止时取消旧请求、WS/轮询代次、布局用户写入防护。后端锁定依赖 57/57，Python 编译通过；Vite 构建通过；Node 实时通道回归 1/1，tsc 仍为原有 146 条（无新增）。真实浏览器、IdP、NAS 未验收；未引入新服务/依赖。 |
| 2026-12-18 | R04.a | `provisioning.py`、`config.py`、`deploy/authelia/{configuration.example.yml,init.sh,README.md}`、`test_provisioning.py`：默认 deny / 显式组映射及 Cookie 域、失败拒绝、身份头清理、后端端口及 TLS 主机验证；参考 [Authelia 官方访问规则](https://www.authelia.com/configuration/security/access-control/)、[HAProxy 集成](https://www.authelia.com/integration/proxies/haproxy/)、[Cookie 域](https://www.authelia.com/configuration/session/introduction/)。配置字符串/shell 语法测试通过，HAProxy/Docker 二进制缺失，实际代理未验收。 |
| 2026-12-18 | R05.a | `integrations/upstream.py`、`detector.py`、`runtime.py`、`config.py`、`.env.example`、`test_upstream.py`、README：HTTPX 固定已校验 IP 并保留 SNI/Host；限时限量、CIDR 及 HTTP 明文凭据安全开关。真实本地 TLS 证书主机名正反例、模拟大小/慢响应/跨源、特殊地址测试通过；真实网段及多地址回退/并发限制待验/实现。 |
| 2026-12-18 | R06.a | `main.py`、`integrations/esde.py`、`test_dashboard_acl.py`、`test_esde.py`：静态白名单、未知 API 404、图片实例目录/格式/长度和会话 ACL 复核；本轮后端锁定依赖 66/66、Python 编译通过、Vite 构建及 Node 实时通信 1/1 通过；Jellyfin/音乐图片和真实环境验收未完成。 |
| 2026-12-18 | R04.a1 | Actions [#98](https://github.com/strange-dragon/nas-panel/actions/runs/50257092408)：backend、frontend 成功，Authelia config validate 失败：default deny 不允许 rules 为空；Compose 校验被跳过。基础模板增加认证域 deny 规则，README 说明并加入回归。不改变 OIDC/ForwardAuth 边界；本地无 Authelia/Docker CLI；后续 Actions #99 配置和 Compose 校验均通过。 |
| 2026-12-18 | R13.a / R27.a | `detector.py`、`main.py`、`runtime.py`、`store.py`、`collectors/docker.py`、`services.tsx`、`test_detection.py`、`test_dashboard_acl.py`：产品签名、健康/认证状态、选定 Adapter 专用检测、Docker 空列表/ES-DE 空库、采用识别结果需用户操作。真实版本/稳定 DNS、完整配置向导待实施。 |
| 2026-12-18 | R14.a | `registry.py`、`store.py`、`main.py`、`services.tsx`、README 及回归：Manifest 元数据、计划 Widget 区分、认证模式及凭据字段表单、具体 Adapter 字段校验。后端 requirements 安装后 77/77、compileall、Vite build、Node 实时通信 1/1 通过；TS 146 条历史错误，无新增计数；未做真实服务/浏览器验收，无新增依赖或服务。 |
| 2026-12-18 | CI #99 | [Actions #99](https://github.com/strange-dragon/nas-panel/actions/runs/50259421908)（代码提交 `851c19d12d1473940c5ed95b0fb2c441e97fc63b`）：backend、frontend、authelia-config 全部成功；Authelia latest 配置和 Compose 校验通过。真实 HAProxy/Lua 与 NAS 多用户集成仍未验收。仅更新台账并跳过重复 CI。 |
| 2026-12-19 | R13.c | `collectors/docker.py`、`service_routes.py`、`docker-inventory.tsx`、服务中心及回归：限量读取运行容器的 Compose 标签与已发布 TCP 映射；管理员角色、当前账号和会话复核，禁止缓存。显式地址、协议和端口仅预填注册，不扫描、不自动探测或保存。整批 `server/.venv/bin/python tools/check_local.py` 通过 239 项后端、8 项工具、46 项前端、类型检查和构建；本地浏览器二进制不可用，未验证真实 Docker、Dockge 或 NAS。未改动 R08 默认关闭、部署配置或依赖。 |


---

## 自动化服务集成平台 — 第一批基础层已实现（2026-12-18）
- [x] 明确目标：页面关联已有服务后自动识别、测试、匹配 Adapter、生成默认 UI 和认证配置
- [x] 明确认证边界：OIDC/SAML/LDAP、可信代理、Forward Auth、应用原生登录分别标记；不承诺所有服务都能免二次登录
- [x] 明确基础设施：Authelia 作为 OIDC 身份提供商，HAProxy 负责 HTTPS/反向代理，Panel 负责服务编排与用户授权
- [x] 明确服务集成 Manifest、通用 Widget Renderer、SQLite 用户/服务数据模型、安全与验收要求
- [x] Manifest 注册表：generic-http、Jellyfin、qBittorrent、OpenSubsonic、Docker、ES-DE；标明运行时/模板阶段与账号模式
- [x] 管理员主动触发 HTTP 指纹探测、SQLite 服务实例 CRUD、服务级授权和审计；默认管理员可见
- [x] 实例凭据加密与 per-user/shared 混合模式；普通成员 API 不返回内部上游 URL 或私有 settings
- [x] 动态服务中心 UI、服务探测/测试/编辑/删除、凭据管理和服务数据摘要
- [x] Jellyfin、qBittorrent、OpenSubsonic、Docker 第一批实例级只读 Collector
- [x] ES-DE 本地文件采集与 ACL 图片代理；Docker 标签式服务发现 API 和服务表单导入；Manifest 驱动的服务数据 Widget Renderer（指标、列表、媒体/游戏墙）。
- [x] HAProxy frontend/backend 与 Authelia access_control / OIDC Client 预览生成及管理界面；静态配置由管理员检查合并。
- [ ] 后续实施：HAProxy 配置自动校验/应用与失败回滚、OIDC Client Secret Hash 自动生成/持久化、完整多用户回归
- 设计文档：`SERVICE-INTEGRATION-PLATFORM.md`
- 合并目标：`main`；本阶段完成后删除功能分支，仓库只保留 `main`

## Phase 1 · OIDC 身份底座（代码与静态部署配置完成，待真实实例验收；2026-12-18）
- [x] 添加 Authelia OIDC 授权码 + PKCE（S256）登录、state/nonce 校验、JWKS ID Token 验签及 UserInfo 用户组读取
- [x] 建立 SQLite 服务端会话；浏览器只持有 HttpOnly Cookie，会话摘要使用 SESSION_SECRET 做 HMAC
- [x] 增加 /api/auth/me、login、callback、logout；加入当前用户资料及登录/未配置界面
- [x] HTTP API、SSE、WebSocket、布局、个人资料和媒体图片代理统一要求同源会话
- [x] 布局和紫微个人资料按 OIDC issuer + subject 隔离；快照缓存和紫微采集改为用户作用域
- [x] Jellyfin / OpenSubsonic 封面 URL 不再暴露 API Key，改为服务端受保护图片代理
- [x] 固定 PyJWT 版本并加入身份/会话/个人资料隔离单元测试
- [x] GitHub Actions 整合验证：Python 编译、后端单元测试、前端构建、Authelia latest Secret 模板渲染和配置校验（每周检查上游配置变化）、Compose 校验全部通过（run 50240547319）
- [ ] 使用实际 Authelia Provider 验证授权码登录与组映射；Authelia 当前未发布 end_session_endpoint，RP-Initiated Logout 不适用
- [x] 通用 OIDC RP-Initiated Logout：Provider 发布 end_session_endpoint 时才启用；Authelia 当前不支持该端点
- [x] Authelia latest 独立配置模板、Compose、HAProxy 反向代理示例、Secret 初始化脚本和文件用户模板
- [x] CI 自动生成隔离测试密钥并校验 Authelia 配置与 Compose（无需启动服务）
- [ ] 实际部署后验证 HTTPS OIDC 登录、TOTP/MFA、groups UserInfo 与多用户隔离
- 注意：Authelia OIDC Provider 官方仍标记为 Open Beta；本项目需以真实 Authelia 实例验证。Authelia 未发布 end_session_endpoint 时只撤销 NAS Panel 本地会话，不会结束 Authelia SSO 会话；未实现 Back-Channel Logout。
- 注意：若身份提供商未公开 end_session_endpoint，则退出会安全降级为仅撤销 NAS Panel 本地会话。新服务中心凭据已按实例与用户隔离；旧首页采集器仍保留其原有环境变量凭据配置。
- 本阶段部署前需要配置 `OIDC_*`、`PANEL_PUBLIC_ORIGIN` 与 `SESSION_SECRET`；未配置时面板保持登录页，不允许匿名访问。

## 真数据接入 — 已完成（2026-11-18 11:50）
- [x] **紫微接真盘**：转调用户本机已做好的只读 API（`2026-11-03-18-49-04/work/server.js`，本机 3011 端口）。`/api/divine` → 面板卡字段映射（命宫主星/五行局/农历日/格局/落陷星/四维解读），1 小时缓存，失败回退静态示例。API 强制的 limitations 全带出，窄档露一行、宽档露摘要、title 看全文（不可剔除）。标签语义化：真盘=格局/留意，静态=宜/忌。
- [x] **天气接真数据**：Open-Meteo 免 key（深圳 22.54/114.06），当前温度/天气码转中文/湿度/AQI/7 天预报；字段对齐前端，10 分钟缓存。
- [x] **系统升级检测**：`updates.py` apt 查可升级包+安全更新（非 Linux 跳过），派生「N 个包可升级（M 安全更新）→ 升级」告警，30 分钟缓存。本机 macOS 降级为空属预期。
- [x] **Jellyfin/游戏/音乐按真实接口写代码**：Jellyfin 采集器已按官方 OpenAPI（前面核对）；新增 `games.py`（ES-DE gamelist.xml）、`music.py`（OpenSubsonic/Navidrome），均留配置位、无配置回退 content.json。
- [x] `.env`/`.env.example` 加 ZIWEI_*/WEATHER_*/UPDATES_ENABLE/MUSIC_*/ESDE_ROOT 配置项；新增 `updates` 数据键（现 15 键）。
- [x] 验证：真请求出真盘（天同巨门/水二局）、天气深圳 27°C 小毛毛雨、WS 渲染零 JS 异常、limitations 可见；500 移动端 + 2560 2K 双端截图版式无溢出/裁切。
- [ ] 真机部署时填 `.env`：Jellyfin URL/Key、qBittorrent、ESDE_ROOT、MUSIC_*；紫微服务需在目标机同起（`PORT=3011 node server.js`）。

## 前后端工程化 — 已完成（2026-11-17 20:00）
- [x] 前端单文件拆 11 个 TS 模块，版式/CSS/逻辑逐字保留，零回退（36 模块构建通过）
- [x] 后端 FastAPI 移植 BFF：14 个数据键、同源静态托管、layout 持久化、缓存/告警派生
- [x] 服务 API 按官方文档核对：Docker v1.52 / qBittorrent WebUI 5.0 / Jellyfin OpenAPI，调用方式全对
- [x] WS 实时主通道 `/api/ws`：首帧全量 + 后续 diff 增量，断线自动降级 poll
- [x] 三档双端验证：390 移动端单列无溢出、2560 2K 曲线保真、WS 数值实时跳动、零 JS 异常
- [ ] 待接真实设备：Jellyfin/qBittorrent/Docker 需在有这些服务的 NAS 上填 `.env`（本机未装，卡片显示空状态属预期）

## 当前状态（2026-11-17）

### 卡片规格与版式 — 已完成
- [x] 9 种规格（行×列）真正落地：`rows` 进默认配置，实测 300 / 620 / 1260 与公式吻合
- [x] 尺寸选择器只给 9 种合法规格，禁用 2×3 / 4×3 等规范外组合
- [x] 规格服从内容：曲线/指标/告警/表格类 `rowsMax=1`，多行只给图块墙/Hero/播放器/队列
- [x] 高卡内容按容量补齐（海报/游戏/专辑 24 条、队列 20 条）
- [x] 内容间距规范化：四级 gap token + 统一分隔线，天气等卡按档位分级显示
- [x] 曲线变形修复：`Spark` viewBox 同步实际像素尺寸，横竖 1:1，不再随容器宽度拉伸
- [x] 全量体检三档（390/1440/2560）× 四视图：规格/溢出/曲线比例/path 有效性/图片加载/文字裁切 全绿
- [x] 视觉复核：2K 曲线波峰自然、1440 卡片齐整、390 单列无裁切、底部导航完整

### 自动补位 — 已完成（2026-11-17 18:xx）
- [x] GitHub 调研三方案：CSS dense（破坏拖拽，排除）/ 显式坐标（允许空洞，排除）/ JS compaction（采用）
- [x] `compactGroups()` first-fit 装箱：小卡回填大卡留下的轨位空洞，同一 view+zone 内补位
- [x] DOM 序 = 视觉序，拖拽落点自洽；幂等验证通过，拖后不回弹
- [x] 三档（390/1440/2560）× 四视图零溢出；构造 3+4+1+2+1 空洞场景实测回填正确

### 推送 GitHub（私有）— 已完成（2026-12-18 11:xx）
- [x] 新增 `.gitignore`：排除 `web/node_modules`、`server/.venv`、`web/dist`、`server/.env`、`__pycache__`、`work/.cache`、`.workbuddy`
- [x] `git init` + 首提交 `7b2b590`（46 文件）；敏感配置只留 `.env.example` 模板
- [x] `gh repo create nas-panel --private --source=. --push` → https://github.com/strange-dragon/nas-panel
- [x] 核验：visibility=PRIVATE、local/remote HEAD 一致 `7b2b590`、远程 52 文件无真实 `.env`/依赖/`dist`/`.workbuddy`
- 备注：clone 后按 README 跑 `npm install && npm run build` 生成 `web/dist`，后端 `pip install -r requirements.txt` 后 `uvicorn` 启动

### 紫微今日宜忌口语化映射 — 已完成（2026-11-18 15:xx）
- [x] 定位问题：`daily()` 宜忌只有古文 `text`（判据库 `song:null`），前端第 363 行直接贴原文
- [x] 新增固定查表 `work/criteria/_sihua_modern.json`：四化本义→现代口语 `brief`+`modern`，原文 `text` 留作依据；属查表释义，非新断语、非预测
- [x] `divination.js` daily()：宜忌每条加 `brief`/`modern`，meta 加 `modern_layer` 口径；原文仍随响应返回
- [x] `ziwei.py` collector：透传 `brief`/`modern`，宜/忌标签改用白话 brief（如「天同禄·进财得机会」）
- [x] 前端 `widgets.tsx`：主显示 `{y.modern || y.text}`，古文收进 title「原文依据（grade·source）」
- [x] 重建 dist + 重启 3011/8788；HTTP 全链路验证 modern 贯通（紫微 API→panel→卡片）
- [x] 双端截图复核（2560×1440 + 500px）：宜忌为白话、无古文；移动端导航四项完整、无遮挡/溢出/裁切

### 已知待办（非版式问题）
- [ ] 紫微斗数仍是自绘三栏，未收回 `split` 框架
- [ ] `list` 框架条目数写死在组件里，应收进框架按档位自动给
- [ ] 影视/游戏/音乐内容采集仅覆盖 Jellyfin
- [ ] 触屏拖到边缘无自动滚动；重命名仍用 `prompt()`

## 关键约束（回归必读）
1. **规格服从内容，不是反过来。** 9 种规格是可选集合，不要求每张卡都摊一种。
   强行拉高会让 `height:100%` 类内容纵向变形。
2. **图形 1:1 绘制。** `preserveAspectRatio="none"` 的 SVG 必须让 viewBox = 实际渲染像素；
   CSS 尺寸（如 `100%`）要用 ResizeObserver 读实际值，不可直接当坐标。
3. **每条事实只定义一次**，总览由明细 reduce 派生，禁止 JSX 手写计数/百分比。
4. 移动端 `auto` 高度、通栏状态条按内容走——不受行高公式约束，体检时须排除。
5. 任何新卡交付前必须 390px 与 2560×1440 双端截图验证。

## 服务集成平台第一批基础层（2026-12-18）
- 新增服务 Manifest 目录、只读探测、服务实例数据库、加密凭据和服务级可见性控制。
- 新增集成/服务管理 API；所有 API 受 OIDC 会话保护，服务创建、修改、删除、探测仅管理员可执行。
- generic-http 提供健康检查/打开入口；Jellyfin、qBittorrent、OpenSubsonic、Docker 已有实例级只读摘要；ES-DE 已接入本地游戏库与 ACL 图片代理。
- URL 校验阻止 localhost、云元数据地址及链路本地/保留 IP；探测关闭重定向并限制响应体。管理员仍只应添加可信服务地址，DNS 解析后实际连接可能受容器网络和 DNS 变更影响。

## 服务账号隔离模型（2026-12-18）
- [x] 服务级 `credential_mode`：默认 `per-user`，支持明确选择 `shared`；Manifest 声明每种集成允许的模式及默认值。
- [x] 每用户凭据单独保存到 `service_user_credentials`，加密密钥按 service_id + user_id 派生；共享凭据独立存于服务记录。
- [x] 凭据 API：获授权用户可保存/删除自己的每用户凭据；共享模式仅管理员可维护；任何 API 都不回传凭据明文。
- [x] 普通成员读取服务资料时，服务端隐藏内部 base_url、settings 与创建者信息；保留浏览器入口 URL。
- [ ] 将 Jellyfin、OpenSubsonic、qBittorrent 采集器逐个接到 instance_id + user_id 凭据加载器；完成多账号 Cookie/播放状态验证。

## 实例级运行时采集（2026-12-18）
- [x] Jellyfin：按当前用户凭据读取服务器及账户/片库摘要。
- [x] qBittorrent：每次请求使用短生命周期独立 HTTP 会话，不在进程全局缓存 SID/Cookie；按用户隔离任务视图。
- [x] OpenSubsonic：支持每用户 API Key，或密码 salted-token 认证；只返回播放/专辑摘要。
- [x] Docker：复用现有只读 Docker Socket 采集器，Manifest 限制为 shared 模式。
- [x] `/api/services/{id}/data` 按 service ACL 与 user_id 加载数据，短 TTL 缓存按 service + user 双键隔离。
- [x] ES-DE 实例级本地文件采集；图片通过服务 ACL 保护的媒体代理读取，限制文件根目录、扩展名和大小；其他业务操作保持只读，不提供远程管理命令。
- [x] Docker 服务发现：仅处理显式 opt-in 标签、运行中容器和明确容器端口；管理员确认后导入表单，不自动创建服务。
- [x] Manifest Widget Renderer：按适配器 default_widgets 渲染指标、列表、媒体墙和游戏墙。

## 文档及边界核对（2026-12-18）
- [x] README 与部署文档统一 Authelia latest 浮动标签策略。
- [x] 成员/组共享服务强制设置 public_url；普通成员 API 不回传内部 URL/组名。
- [x] 修复 Docker Socket Collector 的 HTTP Client 生命周期，保证容器详情查询仍在客户端开启期间执行。
- [x] HAProxy 配置片段、Authelia access_control 与 OIDC Client 配置预览 API/UI；明确静态配置人工合并，不依赖 Provider 管理 API。
- [ ] HAProxy 配置自动校验/应用与失败回滚、Authelia Client Secret Hash 自动生成/持久化、真实环境验收仍未完成。

## UI 阶段批次一（2026-12-18）

- R24.a / R25.a / R26.a / R27.b1 / R29.a：保留原卡片样式、现有 React/Tailwind 与 SQLite；未引入新框架、依赖或常驻服务。
- 本地验收：Python 78 个测试通过；Node 2 个测试通过；Vite 生产构建通过；Icon props 类型修复后 TypeScript 历史错误从 146 降至 70，尚未全量通过。浏览器实际交互未完成：当前 Chromium 可执行文件缺失，Firefox 也未安装。
- GitHub Actions：[运行 50260611436](https://github.com/strange-dragon/nas-panel/actions/runs/50260611436)（提交 5861b70）：backend、frontend、authelia-config 三个任务全部通过。
- 下一批：R28/R19 实例级默认业务卡片与首页摘要，以及 R27.b2 注册后连接/凭据验证、路由预览；不覆盖用户自定义布局。

## UI / 业务数据阶段批次二（2026-12-18）

- R19.a/b、R28.a、R06.b1：业务页面按已授权实例选择；现有卡片自动填充，不改动用户保存的布局。首页服务入口收藏优先，Manifest 分类明确映射对应页面。
- Jellyfin 查询仅使用当前服务账号的用户路径；图片不接受任意上游 URL，代理 PNG/JPEG/WebP，限制 4 MiB、重新校验用户条目访问、会话与服务版本，禁止共享浏览器缓存。OpenSubsonic API Key 模式无法可靠识别账号名，不请求全局播放会话；密码模式仅展示用户名精确匹配的会话。音乐封面、播放控制、队列等未支持能力不模拟。
- ES-DE 共享本地库记录不声称 NAS 用户个人记录；ROM 路径仅参与哈希，不返回浏览器。每日推荐按服务端日期与游戏 ID 确定；索引 10 秒、最多 4 个库。每次快照最多 3 个 Adapter 并行，每实例 15 秒超时，保留原 8 秒缓存；不增加常驻服务。慢上游及大规模多用户并发尚待实机测量。
- 本地 Python 85 项测试通过（FastAPI 0.141.1 / httpx 0.28.1 / PyJWT 2.13.0 / psutil 7.2.2，非全部锁定版本），Node v24.24.0 前端 3 项测试通过，Vite 生产构建通过；TypeScript 尚有历史 70 项错误，本批未增加。当前环境缺少可运行 Chromium / Firefox，视觉和真实 NAS 仍待验收。
- GitHub Actions：[运行 50263281201](https://github.com/strange-dragon/nas-panel/actions/runs/50263281201)（提交 7f58ef4）：backend、frontend、authelia-config 三项全部通过。
- 下一步：R27.b2 注册后连接测试、凭据验证和认证路由预览流程串联；R20 需针对实际已部署的 webMusic/YesPlayMusic、Aria2 接口确认，不能默认替换用户的服务。

## 服务配置向导批次三（2026-12-18）

- R27.b2：新建服务成功后进入连接检测、账号验证、认证路由预览三步；每步可跳过，服务卡片可重新进入。复用现有 Manifest / 业务卡片与配置预览，不改用户布局，不自动变更 HAProxy / Authelia。
- 凭据校验：Jellyfin Token/API Key 二选一、qBittorrent 用户名/密码、OpenSubsonic Token/API Key 或用户名/密码；上游验证使用本次草稿，不回退旧凭据、不写缓存。仅验证通过才在原 SQLite 加密存储；验证后重复检查会话、服务 ACL 和 revision，失败不覆盖已有凭据。已有普通用户凭据对话框提供同一验证保存选项，明确保留离线不验证保存/清除操作。
- 新验证 API 必须绑定当前 NAS 用户；测试/代理预览请求携带服务 revision 和用户 ID，拒绝过期前端操作。既有无绑定头的 API 保留兼容，后续统一收紧需评估 API 客户端；不声称完成 R21 自动应用。
- 本地：Python 90 项测试通过（FastAPI 0.141.1 / httpx 0.28.1 / PyJWT 2.13.0 / psutil 7.2.2），Node v24.24.0 的 4 项前端测试通过，Vite 生产构建通过；TypeScript 历史 70 项错误未全量清理，未新增依赖或常驻服务。实际 NAS 账号、Firefox/移动端交互仍待验证。
- GitHub Actions：[运行 50264843404](https://github.com/strange-dragon/nas-panel/actions/runs/50264843404)（提交 a7f7517）：backend、frontend、authelia-config 三项全部通过。
- 下一阶段 R20：核对用户运行的 Aria2 / webMusic（YesPlayMusic）具体版本及账号/API 能力；优先只读摘要，不引入替代服务，禁止假设 SSO 与播放控制。

## 类型修复批次（2026-12-18）

- R17.a / R18：TypeScript 当前配置下 70 条诊断清零，不放宽 tsconfig，不添加类型忽略；沿用既有 React/TypeScript 及运行时依赖。补齐卡片编辑栏四个布局函数导入，修正焦点 DOM 元素、配置、可选组件属性、交互回调及订阅清理类型；保留卡片的链接、按钮与编辑态不跳转行为。
- 新增 `npm run typecheck`，`npm run build` 必须先通过类型检查；既有 frontend CI job 运行全部前端测试（不修改触发条件或增加 job）。
- 本地 Node v24.24.0：typecheck、Vite 6.4.6 生产构建、5/5 前端测试通过（新增编辑栏渲染与 Tile 交互语义回归）。Python 3.12：compileall、90/90 后端 unittest 通过（FastAPI 0.141.1 / httpx 0.28.1 / PyJWT 2.13.0 / psutil 7.2.2，非全部锁定版本；测试中有 TLS 连接重置日志但无失败）。
- 既有 strict=false/noImplicitAny=false 保持不变，本次并非全项目严格模式迁移。真实 Firefox、移动端、遥控器/手柄及 NAS/代理环境仍待验收。GitHub Actions：[运行 50298353446](https://github.com/strange-dragon/nas-panel/actions/runs/50298353446)（提交 56424c1）：backend、frontend（含 5 项前端测试和强制 typecheck）、authelia-config 三项全部通过。
- 下一阶段：R20 实际服务接口核对，或后续 R17.b 严格类型与 API 契约；新增/替换服务或关键依赖须先确认。

## R20 自有服务接入批次（2026-12-18）

- 依据：[Aria2 官方 1.37 RPC 手册](https://aria2.github.io/manual/en/html/aria2c.html#rpc-interface)；[webMusic MCP 文档](https://github.com/strange-dragon/webMusic/blob/4e19095524084005396ce37e55f87bebb36086c9/docs/mcp.zh-CN.md)、同提交的 `server/lib/src/{system_routes,mcp_routes,playback_routes}.dart`、`lib/mcp/{resources,tools_core}.dart`。仓库源码参考版本为 webMusic 3.1.1-web，MCP 握手标识 yesplaymusic 3.0.0-web；并非已确认用户当前运行镜像。用户说明服务在 GitHub，后续优先直接检查其仓库（已确认 dockcg、metaX、metaX-jellyfin 等），不要求重复提供已公开的接口。
- Aria2 只发 getVersion/getGlobalStat/tellActive/tellWaiting/tellStopped，最大每种返回 8 项；只输出任务名、状态、进度、速度和大小等字段，不返回下载 URL、完整路径、RPC secret。影视下载卡片复用现有布局和数据契约，显示实际活动数量/全局速度。RPC secret 属于整个实例，不提供上游用户级隔离；仅允许 shared 模式，默认 admin；不生成 RPC 反代配置。已启用 secret 的服务未授权探测可能无法确认类型，手动选 Aria2 再验证。
- webMusic 仅 per-user 模式。按其 MCP 实现执行 initialize → initialized → resources/read (ypm://now-playing) → DELETE，会话标识不进入前端；验证 Token 只需握手，浏览器无需在线；实时曲目读取最多 5 秒，失败明确 unavailable，缓存 30 秒避免反复唤醒离线桥接。禁止共享 Token、播放控制、收藏修改，不返回原始 MCP 数据。复用服务 ACL、加密存储、DNS pinning、响应体上限、实例版本检查；未调整现有 HAProxy/Authelia。
- 本地：Python 3.12 compileall + 97/97 unittest 通过（FastAPI 0.141.1 / httpx 0.28.1 / PyJWT 2.13.0 / psutil 7.2.2，非全部锁定版本；既有 TLS 测试连接重置日志无失败）；Node v24.24.0 typecheck、Vite 6.4.6 build、5/5 前端测试通过。新增 7 项后端回归覆盖 RPC 白名单、secret 失败、MCP 握手/关闭、离线、身份与 ACL、多用户真实凭据存储隔离及识别；扩展前端凭据校验。GitHub Actions：[运行 50299664460](https://github.com/strange-dragon/nas-panel/actions/runs/50299664460)（提交 0702c4d）：backend、frontend、authelia-config 全部通过。未新增服务或依赖。
- R20.c 待真实环境验收；下一步可以按源码继续 Dockcg 管理端只读接入及其他既有服务的接口研究，或优先清理其余 P0/P1 项。任何控制能力/新服务选型另行确认。

## R20 Dockcg 管理入口与本机 Compose 摘要（2026-12-18）

- 来源：[strange-dragon/dockcg commit 275c3b1](https://github.com/strange-dragon/dockcg/tree/275c3b1a1f29083a01ffc2872e1f1e6a32e839d2)，package.json 1.5.14；`frontend/public/manifest.json`、`backend/routers/main-router.ts`、`backend/dockcg-server.ts` 与 `backend/agent-socket-handlers/docker-resource-socket-handler.ts`。此版本资源读取与写操作同属 Socket.IO 管理会话，登录触发堆栈/Agent 列表及其他实例连接，未发现独立只读 Token。因此本轮既不模拟 Socket.IO 登录，也不保存 Dockcg 管理凭据，不假设 SSO。
- R20.d：增加 dockcg Manifest、明确 PWA 指纹（name、short_name、start_url、display、两图标），匹配需用户确认；只 GET /manifest.json，使用原 SSRF/DNS pinning/上游响应大小限制，不访问 Socket.IO、不检测 Docker daemon；状态标 Web-only，60 秒缓存、主动刷新按既有逻辑。仅管理员可注册/读取/收藏/打开；后端拒绝成员开放和写入非空凭据；不生成 Dockcg 代理配置。首页 Docker 卡片复用既有空间，单已授权 Dockcg 显示打开入口，多实例进入服务中心，编辑时不跳转。
- 原 Docker Engine 采集复用 /containers/json 清单，读取标准 com.docker.compose.project 标签，统计全清单容器总数、运行中数、Compose 项目数、无项目标签数，最多展示 24 个项目和原有 24 个容器详情。无新增 Docker 请求、无全路径/环境/原始标签输出；仅从有容器记录的本机 Docker 项目统计，不包含未部署堆栈、远端 Agent 及 Dockcg 全局资源。Docker 本机数据继续使用原实例 ACL；不会因 Dockcg 未授权/离线而冒用或复制其数据。
- 本地：Python 3.12 compileall、100/100 unittest 通过（FastAPI 0.141.1 / httpx 0.28.1 / PyJWT 2.13.0 / psutil 7.2.2，非全部锁定版本，TLS fixture 有连接重置日志但无失败）；Node v24.24.0 typecheck、Vite 6.4.6 build、5/5 前端测试通过。新增三项后端回归验证真实 PWA 指纹/错误产品、本机完整列表计数无额外请求、管理员 ACL 和无凭据；前端扩展管理链接及路由禁用测试。GitHub Actions：[运行 50302379265](https://github.com/strange-dragon/nas-panel/actions/runs/50302379265)（提交 89c0820）：backend、frontend、authelia-config 全部通过。
- 未修改 Dockcg 仓库、未新增依赖或服务，不改变 HAProxy/Authelia。真实环境、九尺寸和 Firefox/遥控器交互待验收。远端 Dockcg 资源只读接口若需新增，先确认接口授权策略；下一批继续审查 metaX / metaX-jellyfin 的已公开接口。


## R20 metaX 后端可达性接入（2026-12-18）

- 仓库依据：[metaX README @ 4b362d5](https://github.com/strange-dragon/metaX/blob/4b362d547bc123a60e57978b43d4c27091ac1688/README.md)、同提交 `cmd/metax-server/main.go`；[metaX-jellyfin README @ 1b7d6c4](https://github.com/strange-dragon/metaX-jellyfin/blob/1b7d6c4b3f506b3a37941020e20d76c7f1436c8f/README.md)。后端 API 无认证，默认 Docker 端口 18080；插件并非独立 Web 服务。README 明确根路径身份结构及 /v1/metax/status 用途，服务路由源码路径未取得，因此仅依据已记录契约测试根身份，不查询 /v1/metax/status、数据源或插件状态。
- R20.f：metaX Manifest 只定义 status，GET / 的 JSON data.app 必须等于 metaX，版本为限制长度的版本字符串或文档中的 unknown；不向客户端透传原始响应。通用探测复用根响应，不增加成功根请求次数。后台状态复用 SSRF/DNS pinning、读取限制、实例 ACL/revision，60 秒 TTL；只保存连通性与版本，不触发抓取、不复制 Jellyfin 已有业务数据、不修改两个 metaX 仓库。
- 管理员专属：禁止 members/groups、public_url 与非空凭据，返回空浏览器入口，禁用反代生成；服务中心隐藏无关配置，显示后端可达及版本/诊断范围。无 SSO 承诺。服务的实际网络暴露仍由部署环境决定，Panel ACL 不保护外部直接连接。
- 本地 Python 3.12 compileall、102/102 unittest 通过（FastAPI 0.141.1 / httpx 0.28.1 / PyJWT 2.13.0 / psutil 7.2.2，非全部锁定版本，既有 TLS fixture 连接重置日志无测试失败）；Node v24.24.0 typecheck、Vite 6.4.6 build、5/5 前端测试通过。新增身份/错误产品/响应白名单/根请求复用与管理员 ACL、禁止公开地址及账号、缓存复用回归。本批未新增依赖或服务；真实 NAS、插件、Firefox/多尺寸界面待验收。
- GitHub Actions：[运行 50317756503](https://github.com/strange-dragon/nas-panel/actions/runs/50317756503)（提交 1330582）：backend、frontend、authelia-config 全部通过。
- 下一阶段：自有服务基础只读接入已覆盖本轮明确的仓库，R20 仍待真实验收；优先 R05.b/R10 全局并发、限频、共享采集与缓存治理（适合 N150），随后 R17.b API 契约、类型和安全回归。无需新增代理/服务。

### R05.b / R10.a：多客户端共享采样与负载控制（2026-12-18）

- HTTP 轮询与 WebSocket 共用同一采样器，不缓存整页。主机/磁盘/天气/更新按成本设窗口；本地 Docker 的固定 Socket 只采一次，再走各实例 ACL 和输出投影。管理员主机样本不传给成员，紫微按用户区分；业务任务按实例 ID、用户 ID、配置 revision 合并，完成后再次验证权限和版本，配置变更不覆盖新缓存。
- 适配器 3 个执行名额 + 24 个候位；受限服务 HTTP transport 限在途数、等待队列和启动频率。慢源不拖住整页；异步网络适配器有含排队的总时限，已启动且不可中止的本地线程保留名额直到返回。不增加常驻服务或依赖。
- 本地 Python 3.12.16：编译检查通过，后端 114 项通过（新增 12 项）；Node 24.24.0：前端 6 项通过、TypeScript 检查和 Vite 生产构建通过。真实 ASGI 路由 + 模拟源冷启动：HTTP 和 WS 分别按 1/2/5 个同账号客户端测试，CPU/磁盘/天气/更新/业务适配器每批各 1 次，CPU 历史一致。另验慢采集部分返回、跨账号隔离、运行中改配置、取消、超时重试、限流和固定 Socket 两个授权管理员只调用一次。未启动 GitHub Actions。
- 验收范围：未连接真实 NAS、HDD、IdP 或业务服务；上述次数不是功耗结果。R10.b、R05.b 网络/图片实机验收与多地址回退保持未完成；随后按台账推进 R17.b。

### R17.b1：布局与生辰 API 契约（2026-12-18）

- 路由从 main 抽至 `user_routes.py`，保留原有 URL、登录及 Origin 检查；写入前复查会话。布局支持空数组和现有扩展字段，拒绝错误条目/过大请求。生辰校验实际日期、整型时辰与枚举，不强转布尔值、字符串或小数。
- 生辰 GET 返回当前账号标识，PUT 要求带回原标识；切换账号后旧表单得到 409，不写入另一账号。客户端对响应做类型校验、规范化原有 M/D 日期，并通过独立严格 TypeScript 检查；不改变卡片布局。
- Python 3.12 后端 120 项通过、compileall 通过；前端 7 项通过，启用生辰模块严格类型检查后通过生产构建。覆盖正常保存/空布局、两账号、切号后的身份绑定、非法 JSON、超长（含流式）、日期及枚举；未运行 Actions。未连接真实 NAS/IdP 或在实际浏览器完成视觉、输入焦点验收，其余 R17.b 仍未完成。

### R17.b2：服务目录、配置与发现 API（2026-12-18）

- 服务目录读写、收藏、HTTP / Docker 发现从 `main.py` 拆到独立路由。沿用原有 URL、成员可见性及内部字段脱敏、账号校验、配置 revision / 409 和凭据清除确认；凭据、采集、媒体、代理不在本批范围。
- 注册/编辑（64 KiB）、HTTP 发现（4 KiB）、收藏（1 KiB）分别限制 JSON 体积及嵌套，Pydantic 校验已知字段；不将校验失败的原输入回显。服务名、地址、权限、revision 和布尔值不再隐式强转。
- 现有 UI 接到严格类型的列表、注册保存与 HTTP/Docker 发现客户端；响应不符时显示错误，不将缺失字段误当作空服务。后端 126 项、前端 8 项，本地 Python 编译、TypeScript 严格模块检查与生产构建通过。Admin/成员/不同组、配置版本冲突、Docker 静态路由、畸形和过长请求、真实 ASGI 路由、前端响应契约均有回归。未在真实 NAS/浏览器验收，也未增加依赖或服务。

### R17.b3a：凭据与代理配置预览的契约（2026-12-19）

- 独立服务操作路由，保留账号权限、实例 revision 和验证失败不覆盖旧凭据。凭据请求 128 KiB 限额（落盘前总量、字段白名单和组合的原限制保持），不回显验证失败的草稿。清除仍带 revision；已带账号标识的旧表单切换账号后返回 409，写入前再次确认会话。
- 代理预览始终只读：限 4 KiB、严格认证枚举，仅空请求体默认 forward_auth，坏 JSON 不生成片段。严格前端响应检查不把错服务/配置、畸形验证结果或声称已应用的预览当成功。
- 本地 Python 编译与 130 项后端测试通过，前端 9 项、TypeScript（含独立 strict/noImplicitAny）及生产构建通过。实际 NAS、浏览器交互和代理应用未验收；本批没有连接真实服务或自动应用预览配置。

### R17.b3b：服务健康、数据摘要与实例图片（2026-12-19）

- 服务健康、摘要、概览、实例图片有独立路由，保留鉴权及配置版本复核。健康和摘要结果结构不正确时用 502 明确报错，不把失败当正常状态；图片只返回允许类型、沿用 no-store 和 nosniff。旧全局图片接口保持 404。
- 服务中心健康和摘要改为严格类型的客户端；详情关闭、切换实例或离开账号时取消旧请求，前一次摘要和预览不会写入新详情。正常的空摘要保持空，不填充示例。
- 本地 Python 编译、134 项后端测试、前端 10 项、TypeScript 严格模块及生产构建通过；分别覆盖 ACL、错误结果、媒体响应头、前端记录校验和取消信号。未连接真实 NAS，未完成实际 Firefox 验收，也未新增依赖或服务。

### R11.a / R15.a：诚实显示缺测，提供可验证备份（2026-12-19）

- 真实采样为零仍是零；没有样本的 CPU/网速、采集异常的内存/启动时间不再用零、历史值或进程运行时冒充实时值。apt 不可用、失败或超时不发出「0 个可更新」结论，自动查询依旧不刷新索引、不升级。
- 新增 `server/tools/panel_backup.py` 的备份与 verify：用 SQLite Online Backup API 保留一致的数据库，按显式路径收集 Panel 配置和用户数据，哈希校验，拒绝覆盖和异常路径。备份含凭据密文及所需密钥，需把整个目录当敏感文件，默认不运行生产恢复。
- 模拟环境验收覆盖真实零/首次采样/失效、apt 查询失败与真实空结果、并发 WAL、篡改、无覆盖和私密权限。真实 N150、生产备份恢复及按源过期 UI 仍未验收。

### R16.a：实时连接恢复（2026-12-19）

- WebSocket 掉线时单飞轮询，限时退避重试；新 WS 收到第一条有效数据才停止轮询。后台、离线、退出或切号会取消旧接收，页面重新激活时及时恢复。面板显示当前模式与最后成功时间。
- 分支隔离模拟的 Chromium 159 / Firefox 153 断线恢复通过。合并 R11.a、R15.a 后重新执行 Python 编译/142 项后端、15 项前端、严格 TypeScript 和生产构建均通过。实际 HAProxy/NAS 及布局写入冲突不在本批验收。

### R12.a：按发行版只读查询已有软件包索引（2026-12-19）

- CachyOS/Arch 读取标准本机 Pacman 索引和 `pacman -Qu`，Debian/Ubuntu 仍使用 `apt list --upgradable`。对照 [Arch 官方 Pacman 7.1.0 源码](https://gitlab.archlinux.org/pacman/pacman/-/archive/v7.1.0/pacman-v7.1.0.tar.gz) 的 `pacman_query`：完整索引且 stdout/stderr 均空才允许把退出 1 当成无升级；查询错误不等于零。
- 不读取自定义 Pacman DBPath，也不跟随包索引链接；缺失时不报可升级数量，最旧的仓库文件超过 7 天或时间明显异常时标过期；Arch 不推断安全更新分类。只代表 Panel 运行环境的本地索引，不刷新、不安装、不升级，不借容器访问宿主包索引。
- Python 编译与 149 项后端测试（新增 7 项）、15 项前端、TypeScript/生产构建通过。使用模拟索引和命令输出，未在真实 NAS 启动 Pacman 或 APT 查询；没有实际磁盘休眠结论。

### R18.a：隔离的本地验收入口（2026-12-19）

- 新增 [本地验收指南](docs/local-acceptance.md) 和统一命令：只复制当前必需源码到临时目录，用已有依赖检查 Python 编译、后端、工具自测、前端、严格 TypeScript/生产构建和 Authelia 引导脚本 Bash 语法。没有读取本机环境密钥、部署、安装依赖或触发 Actions。
- 本轮集成从该入口实际通过 149 项后端、5 项工具自测、15 项前端及构建/脚本检查。Compose 默认可选且本地未执行，真实服务、恢复和代理验证不在此范围。

### R16.b：有版本的跨端布局（2026-12-19）

- 保存以同账号 GET 返回的 ETag 作 `If-Match` 前置条件；空布局可同步。无版本返回 428，版本冲突返回 412，保留最新服务器布局，不自动重放旧标签写入。浏览器显示保存/失败/冲突，保留并允许导出本标签草稿，再由用户决定何时读取服务器版本。
- 实际本地 FastAPI 与 Chromium/Firefox 分别验证双标签删除到空、另一标签改名 412、保留草稿、手动读取与刷新仍为空；不是实际 NAS、OIDC 或 HAProxy。连同 R12.a/R18.a 在同批集成通过 151 后端、5 工具自测、20 前端、编译/严格类型/生产构建和 Bash 检查。

### R22.a：区分存活与本地就绪（2026-12-19）

- `GET /api/health` 保持仅表示进程存活；`GET /api/ready` 检查本地身份配置、启动初始化和 SQLite schema。失败返回 503 与固定原因，不返回路径、凭据、账号或内部异常；不联系 Authelia、DNS 或业务服务。每进程 2 秒缓存、共享一次在途工作、调用最多等约 250 ms，不增加后台轮询。
- 同批 R12.a/R16.b/R18.a/R22.a 通过隔离 runner：Python 编译及后端 157 项、工具自测 5 项、前端 20 项、严格 TypeScript/生产构建和 Bash。就绪不代表真实 OIDC、反向代理或上游可达。

### R11.b1：共享采样的新鲜期限和缺测状态（2026-12-19）

- 主机、存储、天气、更新分别按 3 秒、60 秒、10 分钟和 30 分钟的新鲜期限返回。超时/失败不使用过期数值，不据旧磁盘容量继续发告警；过期后仅暂留状态和最近成功时间，普通成员不见管理员采样时间。失败重试有间隔、共享在途任务，无后台轮询。
- 状态、资源、存储和天气卡区分正常、缺测、过期，天气未启用及存储受限显示各自状态；资源图没有样本时不显示虚假 0。API 真正为 0 的 CPU、网络和可更新数量正常保留。
- 隔离验收通过 Python 编译、161 后端、5 工具自测、21 前端、TypeScript/Vite/Bash，覆盖实 ASGI、慢源/恢复、空历史、0 与缺测、未授权和健康探测不触发采样。未在真实 NAS/浏览器验收，未改业务源的缓存和部署。

### R22.b1：管理员只读查看脱敏审计（2026-12-19）

- `GET /api/admin/audit` 使用现有管理员会话及正向游标分页。仅返回事件 ID、固定动作、内部账号/服务 ID 和时间；不读原始详情、不延续会话、不改业务或审计记录。不新增依赖和服务。
- 隔离模拟证实越权拒绝、翻页稳定、撤销不出数据及 WAL 写入期间读取；与 R11.b1 合并后通过隔离 runner（169 后端、5 工具自测、21 前端、Python 编译、严格 TS/生产构建及 Bash）。实际 NAS、UI 和自动清理仍未验收。

### R23.a：卡片重命名交互（2026-12-19）

- 用页面对话框替代浏览器原生 prompt；自动聚焦编辑，输入法组合时 Enter 不误提交，空标题不可保存，取消后恢复触发按钮焦点。仍使用现有布局草稿和 ETag 存储，不改变卡片默认样式或九种尺寸。
- 本地 FastAPI + Firefox/Chromium 的合成场景验证键盘、中文输入法事件、取消焦点和 390px 模拟触摸，以及旧标签返回 412。R11.b1/R22.b1/R23.a 同批 runner 通过 169 后端、5 工具自测、22 前端、编译/严格类型/生产构建和 Bash；真实用户设备、NAS/OIDC/代理未验收。

### R12.b1：明确选择网卡与处理采样重置（2026-12-19）

- 空配置继续汇总非回环网卡。管理员可设置 `NET_INTERFACES`，例如只填 `wlan0` 时不会纳入 Docker bridge 或其他网卡；不擅自假设真实网卡名。
- 使用单调时间和每网卡原始计数做差；选中网卡缺失、接口集合变动、独立计数回退或时间无效时返回缺测，不补伪零。真实零仍保留；新基线后自动恢复。
- 本轮通过隔离编译、175 项后端、5 项工具自测、22 项前端、严格类型/生产构建与 Bash，模拟独立网卡、桥接、真实零、掉线、恢复与复位。未读取真实网卡、未在 NAS 部署，也未测试 N150 功耗或磁盘休眠。

### R07.b1 / R22.b2：明确会话失效，管理员只读审计界面（2026-12-19）

- 登录状态读取有代次与取消保护，退出只发送一次，旧返回不会在过期/退出后恢复旧界面；退出后不强制停留在加载页。本地构建使用模拟 API 在 Chromium/Firefox 验证延迟回包、401/403、明确退出及请求超时；未连接真实 IdP。
- 「系统设置 → 服务审计」仅管理员可见，展开才读取，界面每页 20 条及截短标识，空/失败/分页有明确状态，离开或换账号取消；会话不匹配拒绝响应。没有审计写入、详情披露或自动清理。在模拟 API 中验证 Chromium 390px 和 Firefox 1440px 的分页、账号绑定和取消，未用真实审计数据。
- 与 R12.b1 合批的隔离验收：176 后端、5 工具自测、31 前端，以及 Python 编译、严格 TypeScript/生产构建和 Bash 均通过。没有部署到 NAS 或验证真实代理。

### R12.b2a：指定容量采样范围并避免同文件系统重复计算（2026-12-19）

- `STORAGE_MOUNTS` 可明确选择现有挂载点；只有配置选中的本地文件系统才调用容量统计，失效不回退其他盘。留空保持现有自动发现/小分区阈值及根盘回退；单轮复用根盘读数。
- 依据 [Linux 内核 mountinfo 的文件系统标识](https://docs.kernel.org/filesystems/proc.html#proc-pid-mountinfo-information-about-mounts) 和文件系统类型对重复挂载或同文件系统子卷去重，不凭设备名、容量或标签相同就合并独立文件系统。小容量不冒充 0 TB。使用现有 60 秒快照窗口，无新增后台轮询。
- 隔离验收：Python 编译/183 后端、5 工具、31 前端、严格 TypeScript/生产构建和 Bash 均通过；新增挂载测试用替身替代挂载信息、分区枚举和容量调用，未读取真实磁盘/硬件。选项可减少对未选盘的查询，但真实 N150 HDD 休眠/唤醒没有实测。

### R23.b1：移动端触摸拖卡与边缘滚动（2026-12-19）

- 保持原触点生命周期，同时更新长按拖动、边缘滚动及释放前最后一次落点；一次手势跟随原 pointer，取消不落盘。没有禁用普通非编辑页面的滚动，键盘搬运沿用原规则。
- 编译产物搭配本地 FastAPI：Chromium 原生模拟触控、Firefox 合成移动指针通过；包含长按拖动/边缘滚动、取消、普通滑动及键盘和保存后的放置。未用真实触控设备，也未部署 NAS。

### R06.b2a：OpenSubsonic 最近专辑同源封面（2026-12-19）

- 仅给已授权实例的当前 NAS 账号最近专辑签发短期封面路径，与服务、账号、配置版本绑定。图片查询复用实例现有的受限连接，尺寸、时限、MIME、文件头和总量有界，不向浏览器暴露凭据、原始封面 ID 或上游地址。无封面、许可过期或失败时用本地图标，不请求外链。不是 webMusic 或歌曲封面，也不增加播放控制。
- 同源 ACL、撤销/变更、过期、不允许的图片格式及失败占位通过本地回归；Chromium 390px 和 Firefox 1440px 用合成合法 PNG 验证显示、过期 404、无封面/错误来源和无外链。与 R12.b2a、R23.b1 合批通过隔离 runner：190 后端、5 工具、32 前端、编译/严格类型/生产构建/Bash。未连接真实音乐服务或物理设备。

### R11.b2a：Jellyfin 两个列表独立区分空与失败（2026-12-19）

- 最近入库和继续观看各自标记结果。一个请求的网络/权限/数据格式问题不再让另一个正常的列表丢失或被标成失败；缺失的记录总数不填 0。两者仍使用同一个当前上游账号和既有传输，保持 NAS 实例 ACL、原来的两次按需请求，不增加后台轮询。
- 本地隔离 runner 通过 193 后端、5 工具、32 前端，以及 Python 编译/严格 TypeScript/生产构建/Bash。模拟 Jellyfin 请求和真实 ASGI 路由覆盖空列表、单项超时、错误/权限响应、未授权用户不可见；未在真实 Jellyfin 或 NAS 验收。

### R24.b1：移动底部导航不遮挡卡片编辑（2026-12-19）

- 底部导航保留单独空间，滚动区域不被浮动栏覆盖；窄屏末张卡片的操作和布局拖放区可用。桌面侧栏、选中态、全部业务页和卡片样式不做扩展改版。
- 本地实际构建的 Chromium/Firefox 模拟移动环境验证导航、断点和拖动后布局保存。未用真实手机，也未连接生产 NAS。

### R18.b：可选离线浏览器验收（2026-12-19）

- `tools/check_local.py --browser` 可使用已有浏览器和 Playwright，不安装或联网。只用隔离的本机 mock、锁定本地请求；验证真实构建产物的设置页、成员不显示审计、管理员键盘展开/收起审计、无意外请求或横向溢出。若显式选择但缺少本地工具，标明跳过和退出码 2。
- 与 R11.b2a、R24.b1 合批，在同一源码候选实跑 Firefox 153.0 及 Chromium 159.0.8154.112，390/1440/2560px 的模拟设置页均过；每次完整执行 193 后端、8 工具自测、33 前端及编译/严格类型/生产构建/Bash。R24.b1 另有本地导航/拖放持久化场景回归，真实 Jellyfin、设备与 OIDC/NAS 仍未验收。

### R11.b2b / R14.b1：音乐区状态和 ES-DE 配置契约（2026-12-19）

- 依据 [OpenSubsonic 专辑列表契约](https://opensubsonic.github.io/docs/responses/albumlist2/) 区分有效空列表与失效/格式错误；最近专辑和播放状态独立，仍只读当前账号。webMusic 最近专辑尚无适配能力，显示说明而不是空专辑；不增加请求、外链或后台任务。
- ES-DE 公布 `library_subdir` 已有配置字段的 schema 并在写入前校验：可省略以沿用管理员根目录，显式值须符合文档。无效值不会回写；本地不探测目录，已有候选和真实授权边界保持不变。详见 [ES-DE 设置契约](docs/esde-settings.md)。

### R23.b2a：可用键盘完成添加卡片（2026-12-19）

- 添加卡片选择框隔离焦点与外部快捷键，短屏可滚动，支持取消、保存和焦点回到打开按钮。若布局新增全宽卡使原按钮消失，则回到可用的编辑按钮；不修改原卡片规格或布局存储契约。
- 真实构建的本地 Chromium/Firefox 模拟场景覆盖键盘、短屏、桌面、取消/保存、焦点及快捷键。与 R11.b2b/R14.b1 合批的隔离 runner 验证 199 后端、8 工具自测、34 前端、编译/严格类型/生产构建/Bash；未部署 NAS 或实测用户设备。


### R11.b2c1：下载业务源状态与任务汇总（2026-12-19）

- 下载卡仅汇总已授权且已返回采样的 qBittorrent/Aria2 实例；全量成功且无活动时才显示真实空。部分失联仍保留可用进度，首页只显示已知任务下界，不把全部缺测显示成零。
- qBittorrent 使用[已有的完整同步响应](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29#get-main-data)汇总可见任务而非前 8 条；拒绝把增量或无效响应当空列表。不使用全服务传输速率填充账号的面板。Aria2 保留已有实例级统计及共享标记。未新增请求、后台采集或缓存过期值。
- 本地回归包括 201 后端、8 工具自测、35 前端及编译/严格类型/生产构建/Bash；本地模拟 Firefox 153.0 / Chromium 159.0.8154.112 的成品覆盖六种状态。未连接实际 qBittorrent、Aria2 或 NAS。


### R14.b2a：验证和保存使用同一凭据组合（2026-12-19）

- 五种既有账号适配器明确声明完整组合；草稿验证与保存都拒绝混用或残缺字段，原有授权、服务版本检查和账号隔离不变。无效请求不写入、不更新审计及版本，也不发送上游请求。依旧支持清空，未迁移已有凭据或改动没有组合声明的集成。
- 通过测试库上的清单、验证与保存回归，没有执行真实登录、读取线上保留凭据或改变现有认证方案。


### R24.b2a：九种卡片规格与密度分档（2026-12-19）

- 固定用卡片外框判断密度，消除初次渲染和缩放采用不同尺寸的跳档。未改九种卡片规格、页面网格布局、导航或现有编辑行为。
- 在真实构建的隔离模拟 Firefox 153.0 与 Chromium 159.0.8154.112 检查 390/768/1023/1024/1440/2560px 的九规格无重叠、布局稳定，360/510/740px 分档边界首次加载和改变宽度正确。R11.b2c1、R14.b2a、R24.b2a 合批的两个 runner 均通过 205 后端、8 工具自测、35 前端、严格类型、生产构建、Bash 和本机模拟浏览器。未联真实硬件、生产 HAProxy/Authelia 或 NAS。


### R12.b2b1：显式温度单位与有界读取（2026-12-19）

- `SOC_TEMP_FILE` 未配置即不采；为包含整数温度的指定文件可选 `SOC_TEMP_UNIT=millicelsius` 或 `celsius`，`auto` 沿用原有大于 200 时视为毫摄氏的规则。仅以只读方式读取指定普通文件，保留 sysfs 符号链接，限制输入长度、格式和合理范围。不可读/无效时返回缺测，不扫描或回退到其他设备，不改变采集频率。
- 本地合成文件覆盖两种单位、0 °C、无效格式/范围、符号链接和非普通文件；本机模拟的实际 `/api/panel` 验证管理员可见真实 0、成员不触发采样且不见温度。未读取实际 NAS 传感器或验证 N150/HDD。


### R15.b1：离线恢复演练暂存（2026-12-19）

- 新增本地 `stage`：核对可信备份的清单、哈希、大小与 SQLite 完整性，输出全新私有 staging 目录。拒绝源/目标/生产路径重叠或符号链接。目录权限 0700、文件 0600，未额外加密。默认不复制 `panel.env`；仅明确选择才复制，工具不加载它或覆盖生产数据。详见[演练文档](docs/backup-recovery-rehearsal.md)。
- 通过合成备份的篡改、路径、权限及隔离数据库回归。没有执行生产恢复、密钥轮换、Authelia 登录或真实 NAS 验收。


### R23.b2b：按键搬运确认后才保存（2026-12-19）

- 键盘和手柄搬运的方向移动只更新本地预览，取消不发保存请求，确认提交一次；冲突和权限继续走已有账号/布局保护，原有触摸拖放路径不变。
- 本机合成手柄/键盘经生产构建、Chromium/Firefox 和本地 FastAPI 验证取消零次、确认一次保存；Chromium 模拟触摸拖放也通过。未使用实体手柄、真实触屏或线上环境。
- 与 R12.b2b1、R15.b1 一次合批，Firefox/Chromium 两次完整隔离 runner 均通过 214 后端、8 工具自测、36 前端、严格类型/生产构建、Bash 与设置/审计、九规格的本机浏览器验收；未部署或改动线上数据。


### R12.b2b2：清理无调用的旧业务采集器（2026-12-19）

- 核对现行 FastAPI 无导入或入口使用旧的 games/Jellyfin/music/transfers 四个采集模块，且没有依赖它们的动态加载。移除旧模块及仅供它们读取的全局业务环境字段；现行实例适配器、账号权限、`ESDE_ROOT` 和原型历史 BFF 未改动。将生产 README 与样例配置对齐为服务中心登记，不再建议填已经不用的全局业务密码或等待假数据兜底。
- 本机隔离测试经真实 FastAPI `/api/panel` 验证：即使注入旧全局业务设置，无实例凭据时仍不联系上游，不显示旧内容或泄漏密码，未授权账号拿不到实例。没有更改实际安装的 `.env` 或凭据，也没有在真实 NAS 上验证。


### R22.b3a：最近手动检查与最近通过（2026-12-19）

- 服务中心单独显示最近手动检测时间和同一配置版本最后一次通过的时间。失败只更新前者；配置或凭据变更使旧检测失效。未迁移绑定不明的旧健康结果。保持管理员发起、原有服务 ACL 读取与固定脱敏输出；已验证过期检查不会回写新版本。
- 这是原有手动检查，不是后台监控、可用率、真实账号接通或 SSO 验收；未新增探测和周期任务。参见[手动健康检查说明](docs/manual-service-health.md)。


### R27.c1：服务设置向导的键盘焦点（2026-12-19）

- 原生对话框限制键盘焦点，标识当前步骤并在切换时移动焦点。无请求时可用 Escape 关闭，回到服务卡片按钮；刚注册而没有原按钮时，回到添加服务。已有请求期间不假装取消。关闭不删除已注册服务、不修改账号或代理。
- 本机 Chromium/Firefox 合成服务中心覆盖向导切换、Tab、Escape、忙态与注册后回收焦点；未连接真实账号、移动设备或认证代理。
- 与 R12.b2b2 和 R22.b3a 一次合批，完整隔离 Firefox/Chromium runner 各通过 218 后端、8 工具自测、37 前端、严格类型/生产构建、Bash 及本机设置与九规格浏览器验收。合并产物也另测向导，未部署或更改生产配置。


### R05.b1：双栈仅在初次 TCP 拨号失败后回退（2026-12-19）

- 仍先验证同一次解析的全部地址并优先 IPv4。仅确认未发送且 TCP 拨号失败时尝试一个已通过相同检查的 IPv6 地址；不重新解析，不改变 Host/SNI、TLS 验证、同源策略、上游信任配置、依赖或已有时限。两次共用原请求的截止时间，每次计入现有并发/启动限速，首个成功连接固定到本客户端。TLS 错误、请求写入后失败、任何 HTTP 响应、未知迹线、取消或预算超时均不回退。
- 本机合成用例验证另一地址族限次、POST 请求体只消耗一次、边界保留、并发共享选定连接、同一整体预算和固定 Host/SNI；原有正反名称的本机 TLS 测试保持通过。未连实际 NAS、未验证真实 IPv6/DNS，未增加网络服务或信任范围。


### R02.b2a：本地 SSE 会话到期和面板退出回归（2026-12-19）

- 通过真实 FastAPI SSE 与退出路由、隔离 SQLite 和模拟时钟，验证现有行为：本地会话到期或退出后结束旧流，重新登录可以使用新会话重新连。未修改接口、传输或会话逻辑。见 [SSE 本地验收](docs/sse-session-checks.md)。
- 与 R05.b1 一起通过隔离 runner（226 后端、8 工具自测、37 前端、严格类型、生产构建、Bash）。未连接真实 IdP/NAS，未验证代理缓冲、MFA、线上角色或组撤销。


### R17.b4a：天气卡的数据类型边界（2026-12-19）

- 在现有天气卡入口把当前读数与七天预报解析为严格类型，只显示已知、有限且有效的数据。真实 0 和负温正常显示，不将空字符串、错误类型或越界湿度猜成读数。保留既有来源状态和卡片尺寸，不改采集器、天气服务、轮询、CSS 或其它卡片。
- 前端渲染回归覆盖正常数据、真实零/负温、部分、无效及未启用；未请求天气上游或连接实际 NAS。


### R14.b2b：按清单选择凭据类型（2026-12-19）

- 服务中心详情及设置向导只显示所选凭据类型需要的字段。切换时清空不再适用的输入及旧验证结果；验证、保存、明确清除仍走原接口与服务/账号校验。没有改变共享/逐用户模式、后端规则或已保存的真实凭据。
- 本机 Chromium/Firefox 的合成表单与 API 验证现有适配器选择、提交内容、换账号及明确清除；未连接真实账号、认证服务或 NAS。
- 与 R17.b4a 合批的两个隔离 runner 均通过 226 后端、8 工具自测、41 前端、严格类型/生产构建、Bash 和本机 Chromium/Firefox 的设置与九规格回归；并用合并构建另跑两浏览器表单用例。

### R09 / R21：部署文档区分只读预检与实际启动（2026-12-19）

- Authelia/Dockge 说明补充隔离样例的静默 Compose 检查、代理片段的合并前检查和原生校验边界。预览依旧不应用；启动、重载和真实登录、MFA、WS/SSE 验收仍需另行授权与环境。无运行时或部署配置变化。


### R28.b1：最近入库海报卡可固定服务实例（2026-12-19）

- 海报卡编辑时可从当前账号已授权的、支持影视海报网格的实例中固定一个来源，或恢复自动跟随。布局只记实例 ID，继续走已有同账号版本保护。实例不可用或失权时明确提示，不显示旧名称或其他实例内容；不改数据库、默认布局或权限策略。
- 合成 Firefox 场景验证原生键盘下拉、同账号保存与刷新、撤权/恢复、第二账号隔离及清除绑定。未连接真实 Jellyfin、认证服务或 NAS。
- 本轮与 R09/R21 预检文档及沿用的 R29.a 文档说明一并验证：226 后端、8 工具自测、42 前端、严格类型/生产构建与 Bash 语法通过；R29 单独本机回归 6 项通过。未使用真实浏览器账号或部署环境。


### R22.b3b1：明确运行日志与 SQLite 服务审计的边界（2026-12-19）

- 文档提供现有容器或进程的日志轮转与脱敏说明；容器配置示例不应用于运行环境。SQLite 审计与备份按原机制保留，期限、清理、归档决策仍开放。没有改配置、默认选项或启动服务。

### R28.b2a：继续观看卡可独立固定来源（2026-12-19）

- 继续观看与最近入库可分别固定一个当前账号获准且声明对应能力的实例；未绑定仍保持原来的自动选择。撤权时明确显示不可访问，恢复权限后使用原绑定；成功采集但无记录不切换到其他服务。仅在已有个人布局中记录 ID，不改后端认证与授权。
- 本机 Firefox 模拟了两张卡的独立选项、键盘、带 ETag 保存及刷新、撤权/恢复、空记录、窄屏第二账号与解除绑定。未连接真实 Jellyfin、认证服务或 NAS。
- 与 R22.b3b1 并入同一批；隔离 runner 的 226 后端、8 工具自测、43 前端、严格类型/生产构建和 Bash 均通过，Firefox 用例在合并产物上复跑通过。未应用容器日志设置。


### R26.b1：区分采集账号与入口登录（2026-12-19）

- 服务卡使用原有按账号过滤的字段显示个人/共享采集账号是否已配置、暂无采集账号或状态未知。浏览器入口明确标为未确认或无入口；OIDC 等仅列为适配器能力，不宣称已接通、更改真实权限或启用 SSO。
- 没有新的 API 字段、凭据请求或权限变化。普通成员仍只看授权条目及自己或已授权的共享采集账号配置状态，不会取得其他账号的凭据或内部服务地址。真实的浏览器登录与代理仍待环境验收。
- 本地 226 后端、8 工具自测、45 前端、严格类型/生产构建及 Bash 语法通过。现有权限用例覆盖当前账号的凭据布尔状态和成员脱敏；新单测覆盖两种采集账号状态、未确认入口及未知能力。


### R11.b2c2a：ES-DE 索引结果区分真实空库与读取失败（2026-12-19）

- `server/app/integrations/esde.py` 沿用原有目录范围、XML/条目上限和缓存有效期。缓存索引同时记住扫描是否完整；全失败不返回伪零，部分有效内容仍供现有卡片使用，但不返回总量。游戏卡片标注内容不完整，不暴露本地路径。
- 回归覆盖真实空列表、解析失败、部分格式异常、达到条目上限、故障索引缓存复用及已授权账号的 `/api/panel` 状态。未访问生产目录、设备、登录服务或真实浏览器。
