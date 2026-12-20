# NAS Panel · 自动化服务集成平台设计

> 本文定义 NAS Panel 的目标产品形态与后续实施约束。核心目标：管理员只需在页面关联已有服务，系统自动识别、接入、生成界面与默认认证策略；新增服务不应要求修改前端源码。

## 1. 产品目标

NAS Panel 从「静态卡片 + 手工配置入口」升级为「服务集成平台」。

期望的管理员体验：

1. 从 Docker 容器发现、手动输入服务地址，或导入已有反向代理路由中选择一个服务。
2. 系统识别应用类型、版本、可用接口、健康检查方式和认证能力。
3. 系统匹配已安装的 Integration Adapter，并自动填充可安全推断的配置。
4. 系统测试连接；若需要 API Token 或其他凭据，只提示管理员补充，不猜测、不读取明文密码。
5. 系统根据适配器声明生成默认服务详情页、首页卡片、状态指标和快捷操作。
6. 系统为服务分配默认域名、反向代理路由、Authelia OIDC Client 配置和访问策略。
7. 管理员确认后一次保存；配置生效失败时回滚，不留下半完成状态。

普通用户登录一次 NAS Panel 后，通过统一身份会话访问具备 SSO 能力的服务。服务本身的业务权限仍由该服务负责。

## 2. 自动化边界

「自动配置」必须分成三类，不能把不可实现的能力伪装成已完成：

- **可完全自动**：NAS Panel 已有适配器，能通过 API、配置文件或受支持的管理接口完成接入。
- **可自动生成、需管理员确认**：系统能识别应用和配置要求，但外部应用必须由管理员确认启用 OIDC、可信反向代理或回调地址。
- **只能提供通用入口**：未知应用没有适配器或可用 API 时，只生成通用服务卡片、健康状态和打开入口，不虚构应用数据。

登录能力也必须明确标记：

| auth_mode | 含义 | 能否保证应用内免二次登录 |
|---|---|---|
| oidc | 应用原生 OIDC / OAuth2 登录 | 能，完成应用侧配置后 |
| saml | 应用原生 SAML | 能，完成应用侧配置后 |
| ldap | 应用使用统一 LDAP 身份源 | 取决于应用及用户同步配置 |
| trusted_proxy | 应用明确支持可信代理身份头 | 能，必须正确配置可信代理和用户映射 |
| forward_auth | 反向代理先向 Authelia 检查访问权限 | **不保证**；应用自身仍可能要求登录 |
| local | 应用只支持自身账号 | 不能保证；保留应用原生登录 |
| none | 不需要应用登录 | 仍需按访问策略决定是否由代理保护 |

不允许使用共享 Cookie、浏览器自动填密码、把应用密码下发前端等不安全方式伪造 SSO。

## 3. 一次性引导配置

首次部署进入 Setup Wizard，完成一次基础设施配置：

- NAS Panel 管理员与初始化安全设置。
- Authelia 地址、OIDC Provider 核心配置、OIDC Client 配置文件管理方式；Authelia 使用静态配置文件管理 Client，本项目不假设存在 Provider 管理 API。首版部署配置默认跟随 Authelia Docker Hub 的 latest 标签（允许通过 AUTHELIA_IMAGE_TAG 临时覆盖），使用文件用户后端、SQLite 和本地 Secret 文件；CI 每周校验 latest 配置，部署更新仍需拉取并重建容器。
- 基础域名、服务域名规则，例如 `{slug}.apps.example.net`。
- 内网 DNS / 公网 DNS 与 HTTPS 证书验证方式。
- HAProxy 配置目录与受限管理通道；Panel 只能在完成配置校验后执行原子替换和受控 reload，不允许直接暴露管理 Socket 给浏览器。
- Docker 只读发现能力（可选）；不得把完整 Docker Socket 暴露给浏览器或普通面板用户。
- 默认角色及服务访问策略。

初始化完成后，新增服务应自动复用这套配置。每个服务不再要求重新填写 Authelia、TLS、代理和域名基础参数。

Wildcard DNS、DNS API 凭据或公网证书验证可能需要管理员一次性配置。若 DNS 服务不提供 API 或当前环境无法自动验证，向导必须明确提示，不得宣称已自动完成。

## 4. 服务发现与添加流程

添加服务的来源：

1. **Docker 自动发现**：从只读 Docker API 获取容器名、镜像、网络、端口和标签；只展示有可识别 Web 服务端点的候选项。
2. **手动关联**：输入已有服务的内部 URL，适用于非 Docker 服务。
3. **导入现有路由**：从受支持的反向代理配置/管理 API 读取已有域名和上游，避免重复创建路由。

服务检测只访问管理员明确授权的目标或 Docker 暴露的网络端点，不做任意网段端口扫描。

检测顺序：

- 规范化 URL、主机名和端口。
- 根据 Docker 镜像/标签、常见 API 指纹、HTTP 响应头、页面元信息和已知版本端点匹配候选应用。
- 对候选应用执行低权限、只读的连接测试。
- 展示识别置信度、版本、可发现能力、缺失凭据和认证兼容性。
- 由管理员确认识别结果后创建服务记录。

若检测不出具体应用，使用 Generic Web App，不阻断服务注册。

## 5. Integration Adapter 插件架构

适配器是自动化的核心。前端不再通过 `CONFIG.services` 和手写 JSX 定义每个服务；后端维护集成注册表，每个适配器描述自身的检测方式、认证能力、数据能力和默认 UI。

建议目录：

```
server/app/integrations/
  registry.py
  detector.py
  base.py
  manifests/
    docker.yaml
    qbittorrent.yaml
    jellyfin.yaml
    opensubsonic.yaml
    immich.yaml
    nextcloud.yaml
    homeassistant.yaml
  adapters/
    docker.py
    qbittorrent.py
    jellyfin.py
    opensubsonic.py
    generic_http.py

web/src/integrations/
  registry.ts
  renderer.tsx
  widgets/
    status.tsx
    metric.tsx
    chart.tsx
    list.tsx
    media-grid.tsx
    player.tsx
    progress.tsx
    action.tsx
```

适配器 Manifest 至少描述：

- `id / name / version`：稳定标识及适配器版本。
- `detect`：镜像、HTTP 指纹、API 探测规则。
- `config_schema`：内部 URL、API Token 等必要配置。
- `health_check`：健康检查方法、路径、期望状态和超时。
- `capabilities`：只读指标、列表、媒体、播放状态和允许的操作。
- `auth`：支持的认证方式、回调地址模板、可信代理要求和自动配置能力。
- `default_widgets`：默认服务详情页和首页卡片。
- `default_access_policy`：新服务的默认访问角色。
- `actions`：操作名称、权限、参数校验、审计要求。

适配器输出统一数据模型。前端通过受控的通用 Widget Renderer 展示指标、趋势图、列表、媒体墙、播放器、进度和操作按钮。不能从网络下载或执行任意 React/JS 代码。

同一服务可以有多个实例，例如两个 Jellyfin 或多个 qBittorrent；实例凭据、状态和权限必须分别管理。

## 6. 默认 UI 生成规则

添加一个已识别的服务后，自动生成：

- 服务中心中的服务详情页。
- 首页推荐卡片（管理员可关闭或调整）。
- 按能力生成指标、趋势、任务列表、媒体列表或播放器。
- 健康状态、最近成功采集时间、错误原因和连接测试入口。
- 「打开完整 WebUI」入口，始终保留原应用的完整操作能力。
- 根据权限决定显示/隐藏；无权限用户不能通过直接调用 API 读取服务数据。

初始适配器应优先复用现有 Collector：

| 集成 | 当前仓库基础 | 默认展示目标 |
|---|---|---|
| Docker | 已有容器采集 | 容器状态、CPU、内存、运行状态 |
| qBittorrent | 已有任务采集 | 下载/上传速率、任务、进度 |
| Jellyfin | 已有媒体采集 | 最近添加、继续观看、推荐内容 |
| OpenSubsonic | 已有专辑/播放状态采集 | 最近专辑、当前播放、队列 |
| ES-DE | 已有 gamelist 解析 | 游戏库、最近游玩、游戏详情 |

Immich、Nextcloud、Home Assistant、Compose 管理界面、Portainer 等作为后续适配器候选，逐个核验 API、权限模型和可自动配置程度后再标记为正式支持。没有验证过的功能不能只靠 UI 宣称支持。

用户自定义布局覆盖层与适配器默认布局分离：适配器升级可以新增默认卡片，但不得覆盖用户手工排序、隐藏和尺寸调整。

## 7. 统一认证与反向代理

> **Authelia 实施边界：** OIDC Provider 当前仍为 Open Beta，且 Client 通过静态配置文件管理。本项目第一阶段只消费 OIDC 协议，不依赖 Authelia 内部 API；后续自动化先生成 Client 配置片段，经管理员授权后再应用。Authelia 当前未发布 RP-Initiated Logout Discovery 端点，注销默认只撤销 NAS Panel 本地会话。

推荐组件：

- **Authelia**：轻量 OIDC 身份提供商，负责用户认证、用户组和 MFA；用户可由 YAML 文件或 LDAP 后端提供。当前不将它描述为 SAML/LDAP 身份提供商。
- **HAProxy（默认）**：TLS 终止、L7/L4 反向代理、健康检查、ACL 路由与 Authelia ForwardAuth；HAProxy 构建必须启用 Lua，并包含 Authelia 官方要求的 haproxy-lua-http 与 haproxy-auth-request。
- **NAS Panel**：登录客户端、Authelia 用户映射、本地角色/授权、集成配置编排。
- **各服务**：继续负责自己的业务数据和细粒度权限。

新增服务时，根据 Adapter Manifest 选择：

1. 应用原生支持 OIDC：生成 Authelia OIDC Client 配置片段；由于 Authelia 通过配置文件管理 Client，应用前必须经管理员授权并校验/重新加载配置。Authelia 当前只实现 OIDC Provider，要求 SAML/LDAP Provider 的应用不能标为原生 SSO 支持。
2. 应用支持可信代理身份：生成独立 HAProxy 服务 ForwardAuth ACL/Backend 路由，并配置可信用户头；应用必须明确配置只信任来自代理的身份。
3. 应用不支持上述方式：由 Forward Auth 保护入口，但在服务卡片明确标记「应用内部仍可能需要登录」。
4. 应用无认证：仍按服务访问策略决定是否需要统一认证保护。

由于不同服务可能需要不同用户组策略，默认使用每个服务独立的 Authelia OIDC Client / authorization policy；不同服务的授权范围彼此隔离。不要把无法区分应用授权的域级 Forward Auth 当作所有服务的默认权限模型。

HAProxy 配置由 NAS Panel 根据服务注册表生成，先运行 haproxy -c 校验，再原子替换并受控 reload；失败时保留并恢复上一次有效配置。管理 Socket/Runtime API 只允许后端受信任网络访问。

## 8. 用户、权限与数据隔离

Authelia 是 OIDC 身份来源；本地用 `issuer + subject` 关联用户，不能只依赖邮箱或可变用户名。

初始角色：

- `admin`：用户、服务、认证、代理和系统设置管理。
- `member`：访问获授权的家庭服务，管理个人设置。
- `guest`：仅访问明确授权的服务。

默认授权按适配器风险等级设置：

- Docker、Compose 管理界面、Portainer、下载器管理入口等高权限服务：默认仅管理员。
- 普通家庭媒体/照片服务：默认家庭成员组，管理员也可访问。
- 未知或无法识别风险的服务：默认管理员可见，管理员确认授权后再开放给其他角色。
- 不存在隐式公开访问；访客权限需要显式启用。

至少隔离以下数据：

- 用户布局、主题、偏好、最近访问和收藏。
- 用户个人资料（包括现有紫微生辰配置）。
- 服务授权、用户可见性和个人首页。
- 需要用户上下文的媒体数据、播放历史和队列。

服务级 API Token 与连接凭据是服务实例级 Secret，不能放在前端配置、浏览器存储、日志或返回给客户端的图片 URL 中。数据库中的 Secret 使用服务器端密钥加密；密钥通过部署环境/Secret 管理，备份时必须一并考虑安全恢复。

## 9. 数据库与后端结构

初期使用 SQLite，减少 NAS 上额外常驻服务；使用数据库迁移机制，为未来迁移 PostgreSQL 留接口。

核心实体：

- `users`：Authelia issuer/subject、用户名缓存、角色映射。
- `groups`：本地授权组映射。
- `services`：服务名、内部 URL、公开域名、适配器 ID/版本、分类、状态。
- `service_secrets`：加密后的 API 凭据。
- `service_access`：用户/组与服务的授权关系。
- `service_capabilities`：适配器检测出的能力和版本。
- `user_layouts`：按 user_id 保存布局。
- `user_preferences`：按 user_id 保存主题、个性化配置。
- `auth_provisioning`：OIDC Client 配置片段与服务实例的关联、配置版本及同步状态。
- `proxy_routes`：期望路由、已应用配置版本和错误状态。
- `audit_events`：登录、服务配置、权限变更及危险操作记录。

当前 `layout.json`、`profile.json` 和前端 LocalStorage 需要迁移为用户维度数据。保留可导出/导入能力，避免升级丢失现有布局。

## 10. API 与实时通信原则

建议新增：

- `GET /api/auth/me`：当前登录用户、角色和会话状态。
- `POST /api/auth/logout`：本地会话退出，并按协议执行 IdP 登出。
- `GET /api/integrations`：可用适配器及能力。
- `POST /api/services/discover`：检测服务，不直接持久化。
- `GET/POST/PUT/DELETE /api/services`：服务实例管理。
- `POST /api/services/{id}/test`：连接与凭据验证。
- `GET /api/services/{id}/overview`：适配器统一数据。
- `GET /api/services/{id}/widgets`：当前服务可用 Widget 定义。
- `POST /api/services/{id}/provision`：执行认证和代理配置编排。
- `GET /api/admin/provisioning`：查看自动配置步骤、待管理员处理项和失败原因。

HTTP API 使用 HttpOnly、Secure、SameSite Cookie 会话；WebSocket 通过同源 Cookie 会话验证并核验 Origin，不要求浏览器在 WebSocket URL 中传递 Token。每个请求都必须检查用户身份和 service_id 权限。

## 11. 安全约束

- Docker 发现使用只读 Socket Proxy 白名单；前端绝不访问 Docker Socket。
- Service URL 检测必须防 SSRF：阻止云元数据地址、非授权网段和危险协议；只访问已由管理员添加或明确允许的目标。
- HAProxy 管理 Socket/Runtime API 和身份服务管理界面与配置文件不暴露给普通用户；Authelia 没有本项目可依赖的 Provider 管理 API。
- 用户请求中不接受任意上游 URL 来做代理，防止开放代理。
- 所有 API、WebSocket、图片代理、操作接口都要做身份及权限校验。
- API Token 不出后端；错误日志必须脱敏。
- 危险操作（容器启停、下载器删除、系统操作）需要单独权限、确认和审计。
- 代理配置、Authelia OIDC Client 配置片段和数据库记录之间要有可重试的 provisioning 状态机；配置文件应用前需验证，失败可回滚，不得留下权限不一致的半配置状态。

## 12. 实施阶段与验收标准

### Phase 0：设计与部署基线
- [x] 明确自动识别、适配器、动态 UI、SSO 和权限的边界。
- [ ] 确认最终域名/DNS/TLS 前置配置及目标 NAS 上 HAProxy、Authelia、Panel 的实际容器网络关系（静态示例已提供，仍需按真实域名落实）。

### Phase 1：安全与身份底座
- [x] 去除单一 PANEL_TOKEN 作为用户认证方案。
- [x] 建立 Authelia OIDC 登录、回调、HttpOnly 会话、当前用户和本地登出。
- [x] 修复图片 URL/API Token 泄漏，增加服务端图片代理。
- [x] HTTP、WebSocket、SSE、布局和个人资料接口统一鉴权。
- [x] Authelia latest 浮动标签 静态配置、Secret 生成脚本、文件用户模板、Compose/HAProxy 网络样例和 CI 配置校验。
- [ ] 实际部署后完成 HTTPS 登录、TOTP/MFA、UserInfo groups Claim 与多用户访问验收。

### Phase 2：服务注册与适配器框架
- [x] SQLite 服务实例及用户凭据数据模型、兼容迁移和审计记录。
- [x] Manifest 注册表、HTTP 指纹探测、健康检查和 Generic Web App 兜底。
- [x] Jellyfin、qBittorrent、OpenSubsonic、Docker 的第一批实例级只读 Collector。
- [x] ES-DE 本地文件采集与受 ACL 保护的封面代理；Docker Compose 标签式 Web 服务发现（管理员确认后导入）。
- [ ] 更多适配器扩展与导入现有反向代理路由。

### Phase 3：自动认证与反向代理
- [x] Authelia latest 浮动标签 OIDC Client 静态配置、Secret 初始化、Compose/HAProxy 部署模板和 CI 配置校验。
- [x] 生成 Authelia OIDC Client 与 access_control 配置预览；静态配置由管理员检查合并，不假设存在 Provider 管理 API。
- [x] 离线 CLI 生成 OIDC Client Secret Hash 与独立 0600 Secret 文件；管理员人工合并静态配置。
- [ ] Panel API 自动化写入、HAProxy 配置校验/应用与失败回滚。
- [x] 生成 HAProxy frontend/backend 服务路由片段与 Authelia ForwardAuth / trusted proxy 模板。
- [ ] HAProxy 配置自动校验、应用及失败回滚。
- [ ] 每服务独立访问策略和认证兼容性状态。
- [ ] 为不能自动完成应用内部 SSO 的服务展示准确提示。

### Phase 4：动态服务中心与默认 UI
- [x] 服务中心从数据库动态加载服务列表，不再依赖静态 CONFIG.services。
- [x] Manifest 驱动的服务数据 Widget Renderer，覆盖指标、列表、容器、媒体墙与游戏墙。
- [ ] 首页小组件自动布局与用户覆盖层。
- [x] 管理员手动关联、HTTP 探测、测试、保存和权限设置；Docker 标签式自动发现已实现。
- [ ] 导入已有反向代理路由。
- [ ] 保留现有拖拽布局和键鼠/手柄导航，并支持按用户保存。

### Phase 5：多用户隔离与回归
- [x] 用户布局和个人资料按 OIDC issuer + subject 隔离。
- [x] 服务级 admin/member/group 基础 ACL、per-user/shared 凭据存储及成员内部 URL 脱敏。
- [ ] 收藏/播放历史等上游服务账号端到端隔离、访客权限与全量安全回归。
- [ ] 直接访问上游端口、越权 API、WebSocket、图片代理和 SSRF 测试。
- [ ] 390px、1440px、2560px UI 检查及 Docker/Compose 管理界面 部署验证。

### 最终验收

1. 添加一个已支持应用，只填写内部地址和必要凭据，即可识别、测试、生成默认界面。
2. 添加未知应用时不会失败，会生成安全的通用服务入口。
3. 同一个服务可有多个实例，凭据和权限互不混淆。
4. 用户只登录一次；OIDC/可信代理兼容应用不再要求重复登录。
5. 不兼容 SSO 的应用会被准确标记，不宣传虚假的免登录能力。
6. 新服务能自动获得域名、代理和默认策略；配置失败可查看原因并重试。
7. 家庭成员只能访问授权服务，个人布局与资料互不干扰。
8. 所有密钥不出现在浏览器、前端状态、公开 API 和日志中。


## 账号与凭据隔离（已实现基础存储与 API）
每个集成可以在 Manifest 中声明 `credential_modes` 与 `default_credential_mode`。默认 `per-user`：每个 NAS Panel 用户的服务账号、Cookie、Token 分开保存，并使用 service_id + user_id 派生加密密钥；`shared` 仅在服务/部署明确需要 NAS 统一账号时启用，只有管理员可维护。任何 API 都不回传已保存的凭据明文。后续适配器必须调用 `load_credentials(service_id, user_id)`，不得再回退到跨用户全局账号。旧原型数据库中已有的全局凭据会迁移为显式 `shared`，不会复制到每个用户。


## 第一批运行时采集器
已接通 Jellyfin（公共服务器信息 + 当前用户 Token 的账户/片库摘要）、qBittorrent（独立登录会话和任务/速度摘要）、OpenSubsonic（用户级 API Key 或 salted token、专辑/正在播放摘要）与 Docker（复用现有只读 Docker Socket 采集器）。这些采集仅返回白名单字段，不返回服务密码、Cookie、Token、哈希或原始响应。ES-DE 继续保持 manifest-only，等待本地文件路径与 ROM 库权限模型设计。


## 服务中心和运行时采集状态
已具备服务实例列表/编辑、可见范围设置、服务账号隔离模式、加密凭据管理、健康测试与数据摘要 UI。成员/组开放服务必须指定可由浏览器访问的 public_url，禁止向普通用户泄漏 internal base_url。Jellyfin、qBittorrent、OpenSubsonic、Docker 提供第一批只读数据采集。HAProxy 路由与 Authelia OIDC Client 已具备预览片段生成；自动写入/应用与失败回滚仍待实施。ES-DE 文件采集、Docker 标签发现和基础 Manifest Widget Renderer 已完成。
