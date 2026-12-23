# NAS Panel 会话桥接方案（R04/R20/R21；设计与本地 PoC，未部署）

目标：原有软件不需要修改源代码；用户在统一入口登录一次，在第一次主动绑定其已有上游账号后正常进入应用。不是重写市面上的 WebUI，也不是以代理鉴权冒充应用登录。保留 HAProxy + Authelia、FastAPI + SQLite，不新增常驻服务/关键依赖。原生认证仍优先；桥接默认关闭，不能将其作为强制的全局认证模式。

## 1. 兼容层次

| 模式 | 上游是否需要改代码 | 行为 |
|---|---|---|
| Native OIDC/SAML 或可信代理身份头 | 已经支持时仅配置 | 直接使用 Authelia/标准协议及上游自身用户权限；不保存用户密码。 |
| 无原生 SSO、提供官方登录 API 或 HTTP Basic/Auth Cookie 会话 | 不需要 | 经管理员允许、用户自行绑定独立应用凭据，用该应用的原生登录接口交换会话，网关仅向该应用转发该会话。 |
| 无账号体系 | 不需要 | HAProxy + Authelia 访问控制；全局资源仍为共享，不宣称具备多租户隔离。 |
| JS token、挑战登录、MFA、验证码、私有表单或未验证应用 | 不改 | 只有经过单独审查的适配器和验证才可自动登录；否则保留受保护的原生登录入口，不劫持页面、不猜测登录表单、不关闭认证。 |

现有生态对这一问题也采用分层而非万能 OIDC：Authelia [可信头](https://www.authelia.com/integration/trusted-header-sso/introduction/) 需要应用理解该头；Authentik [Basic 认证转发](https://docs.goauthentik.io/add-secure-apps/providers/proxy/header_authentication/) 仅适用于特定协议；LemonLDAP::NG [form replay](https://lemonldap-ng.org/documentation/latest/formreplay.html) 表明表单回放的历史实现及风险。本项目不引入它们的额外基础设施，也拒绝扫描并回放任意表单或复用 Authelia 主密码。

## 2. 推荐流量及信任边界

浏览器 -> HAProxy TLS（独立应用子域） -> Authelia 鉴权 + Panel 内部会话检查 -> 原生应用。
仅登录、注销、校验和首次绑定经过已有 FastAPI。文件、媒体、Range、SSE、WebSocket 的数据通道继续由 HAProxy 直连后端；不上 Python 全流量反代，不复制原 UI，不扫描局域网。

- 每个桥接实例绑定唯一公开 HTTPS origin 和固定已注册的 upstream origin/path；代理配置只可选择明确登记的服务 ID，禁止将用户输入当作目标 URL。校验配置及 TLS 后再应用；未被网关管理的直连端口不提供桥接，生产服务必须避免从公网或不可信 LAN 绕过代理。
- 浏览器不能获得、发送或覆盖内部鉴权头。HAProxy 清理所有身份/桥接/转发头和外部应用 Cookie/Authorization，仅按受信内部鉴权响应重建目标应用的已验证会话 Cookie（以及适配器允许的必要非认证 cookie）。Authelia/Panel 的登录 cookie 只能发往各自认证层，永不能发往业务应用。业务端尝试设置认证 cookie/宽域 cookie 应阻止；其余 cookie 按明确适配器合同处理。
- 代理内部接口限定专用私网监听和双向身份验证（已有部署可用的 mTLS 或高熵部署密钥保护）；外部主站/API 路由不得到达内部接口。真实 HAProxy Lua 的二次调用及响应头处理需要独立 fixture 验证，不将示意配置或头名字宣称已落地。参考 [Authelia HAProxy 官方集成](https://www.authelia.com/integration/proxies/haproxy/)。
- 登录期间不要依赖比对展示名或 email 找账号。Panel 用户的原始身份来自已校验 issuer + subject 的哈希 ID。ForwardAuth 返回的用户名是独立的已校验认证证据，不能作为全局主键；需要真实 IdP 验证的明确绑定（只接受明确的 preferred_username 声明，缺失时拒绝），不能采用当前 UI 用户名的 fallback。仅用户名相同不等于身份主体相同：首次/重绑定应从同一受信 OIDC 入口获取当前 issuer/subject 并比对，禁止用转发用户名查找历史凭据；若实际网关无法证实当前主体与登录票据对应，拒绝桥接而非放行。首次绑定/重绑定必须确认当前 Panel 会话、用户头、CSRF Origin、服务版本及上游账号验证。
- 应用在其自身域设置一个不含任何上游 token 的 host-only Secure HttpOnly SameSite=Lax `__Host-nasp_bridge` 不透明随机 Cookie，通过短时一次性 launch ticket 交换。ticket 由同源 POST 生成，目标固定，POST body 而非 URL，单次原子消费，绑定当前 Panel 会话、身份、服务 ID、公开 origin、配置 revision、浏览器凭据 revision、有效期。跨域启动 POST 必须精确校验 Panel Origin 与受信 HAProxy/Authelia 身份，不接受任意 return URL；首次 Authelia 认证若导致 POST 丢失，应回 Panel 重新开始，不自动重放旧 ticket。
- 每次应用请求经 Authelia ACL + 网关验证 bridge cookie 与当前 Panel 登录/授权/绑定/配置版本。用户禁用、账号切换、应用解绑、凭据更换、路由修改或凭据撤销即拒绝后续新请求。实际 app 登录 Cookie 留在服务器和专用 HAProxy 内部转发，不暴露给前端 JS、日志、URL、数据库明文或第三方服务。控制台桥接检测/诊断只返回安全状态。
- 上游 Cookie 仍是真实上游会话，不能延长、仿造或跳过。按应用的原生 logout API 尝试撤销；本地无条件撤销访问，远端撤销失败明确提示且不降级允许。不能撤回已发出的 HTTP 请求；连接持久化尤其重要：WebSocket/SSE 已建立之后的撤权必须真实代理栈测试。未能限制已建立升级连接的撤权窗口时，首批不承诺该模式支持持续连接或立即中止媒体传输，不以减少安全挑战来获得播放兼容。

## 3. 账号与资源

- 独立 browser credential 存储，不能自动复用现有采集/MCP/API token 或 Authelia 密码。用现有加密密钥派生新的用途隔离密钥；仅当前授权成员能创建、更换或解绑自己的账号。共享账号只能由管理员显式选择授权，提示所有共享账户能力/权限；不使用管理员密码替成员自动登录。
- 浏览器后端会话只存有界内存，短 TTL、有限登录尝试、per (用户、服务) single-flight；重启后强制重新验证。会话应绑定当前 Panel session/服务版本/浏览器凭据版本；身份和版本变化拒绝在途结果。只按需建会话，失败退避，绝不每个 API/静态请求重复登录。SQLite 负责加密绑定、版本、审计（只有结果，无密码/Cookie/内部 URL）；不向真实设备安装额外代理，不提高 Docker 权限。
- 禁止通用脚本执行、任意 JSON POST 或任意 URL 模板。adapter 对官方协议固定 login/check/logout 路径、编码、Cookie 名及会话验证；未知产品仅 Gate 模式。自定义 Open API 插件可以扩展经过测试的 adapter 契约，不允许运行 manifest 提供的代码；未知版本拒绝并说明。

### 从旧版升级：服务审批与个人凭据版本

升级前请先备份 Panel 数据库。服务库 v2 保留 v1 的服务版本原值，不重建或猜测历史审批：升级前仍匹配的审批继续生效；已经不匹配的服务需要管理员核对配置后重新审核一次。此后仅更换或删除自己的采集凭据时，不影响其他成员的自动登录，也不会注销另行绑定的原生登录账号。服务目标、访问配置或共享凭据变更仍使旧审批失效。回退旧程序需要还原升级前备份，不能将 v2 数据库交给旧程序。

服务库 v3 新增共享下载实例的无人登录采集授权与完成记录，支持从 v1/v2 升级。已有总开关不会自动授权任何实例。管理员须在「服务中心 → 查看数据」对已配置共享凭据的 qBittorrent/Aria2 单独开启。成员只会看到当前有权访问的实例的通用完成提示；配置或共享凭据变更、撤销授权或关闭总开关会清除对应授权和共享记录。备份/恢复需包含 v3 的两张新表；回滚到旧程序须使用升级前备份。

## 4. 首批应用合同

- webMusic：实际后端 `POST /api/login` JSON name/password；返回 `ypm_session` HttpOnly Cookie。`GET /api/me` 对同 Cookie 返回身份，必须和登录响应及所绑定账号对应，持久绑定应记录验证的稳定 user.id；`POST /api/logout` 销毁该原生会话。支持账号独立，不需要添加 OIDC 到 webMusic。不把 MCP Token 当作 WebUI 登录凭据。
- qBittorrent：官方 [5.0 API](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29) 说明 `/api/v2/auth/login` 表单与 `/api/v2/auth/logout`；旧版 200 Ok./新版 204；提取实际合法 SID 或 QBT_SID_<port> Cookie，拒绝缺失/多值/重定向；再读固定版本接口验证会话。仅证明该 WebUI 实例登录，不保证任务按 NAS 用户隔离；单实例默认管理员操作。不能将只读 API Key 当成完整 WebUI 会话。
- Jellyfin：先走部署已支持的 OIDC 配置/插件（不擅自安装额外组件）；其浏览器客户端 token/state 需要单独审查，不伪造前端存储，不把 Panel 媒体 Token 自动提升为 WebUI 登录。Navidrome、Dockcg 等同理，按实际版验证。Aria2 RPC secret 是全局资源权限，不当成可登录的 WebUI；关联已部署前端或通过 Panel 既有只读展示。

## 5. 实施与验收

1. 本地认证 adapter PoC：固定接口，HTTP transport 复用现有 DNS/IP allowlist、TLS/大小限制、无代理及禁止重定向。先独立验证 webMusic + qBittorrent。此时不提供公共路由、不会读取实际凭据、不生成生产配置、不改变上游。
2. 新的独立加密绑定、版本/权限和撤权；一次性票据及不透明短期会话。实现前需逐项复核 auth/service store 契约；针对登录状态、权限变化、账号变更、重复/过期 ticket、并发、重启、CSRF、恶意域名、SSRF、Cookie 注入、日志泄漏测试。
3. 用既有 HAProxy 配置生成器增加关闭状态的桥接路由预览，不改已有 native OIDC/ForwardAuth。运行真实隔离 HAProxy/Authelia/Panel 和两个测试用户、WebMusic/合成 qBit，端到端浏览器实现：Panel 登录 -> 初次账号绑定 -> 退出/重新登录 -> 自动进入不同上游用户，资源不串，直接打开可信子域和 UI 中的链接均正常。测试所有网络故障、伪造身份头/主机、旧 session、上游停机、注入 cookie、原生授权撤回、WebSocket/Range 性能、直接访问绕过。未通过不得启用生产桥接。
4. 最终区分原生 SSO、已验证桥接、仅入口保护及需独立登录，不宣称万能。普通用户只在连接时处理一次凭据，维护范围是应用适配器而非上游项目，未知 app 可照常关联而不自动登录。


## 6. 当前内部 HTTP 合同及验收阻断（本地）

现有 Panel OIDC callback 在已成功签名、nonce、issuer、UserInfo subject 验证后，另保存绑定本地 session hash 的加密 issuer/subject/明确 preferred_username；没有明确账号名的 IdP 只保留普通 Panel 登录。代理不能以一个同名 Remote-User 作为稳定身份。桥接时必须经 HAProxy 对当前真实 Authelia Cookie 做 ForwardAuth，并在 Panel 登录会话内绑定其 HMAC 指纹。实际 Cookie 缺失或改变、用户名改变、Panel 注销、主体冲突都拒绝使用旧证明，应从现有 OIDC 重新进入（仍可复用已登录的 IdP，不复用旧会话票据）。不会在内存/日志保存原始 Authelia Cookie。

私有路由工厂 `create_private_bridge_router` 默认关闭，只在部署侧明确启用并限制具体实例修订时挂载；当前候选仅完成隔离验证，固定 peer allowlist + 内部 secret（仅通过部署私网和只读 secret/env 提供）。以下前两步实际请求体必须经正常 backend 发送，不能用只传 header 的 Lua auth-intercept：

1. Panel origin 的 `POST /api/browser-bridge/bind`、`start`、`unbind`：先 Authelia ForwardAuth，再校验 Panel cookie 和 CSRF Origin。绑定 revision 是十进制字符串，浏览器不得解析成 JS Number。
2. 应用 origin 的 `POST /.nas-panel-bridge/redeem` 接收单一 form ticket。成功内部响应仅设置 `__Host-nasp_bridge`（不含上游凭据）和 303 /。要求 Origin 精确为 Panel、短时且一次性票据、真实代理验证的应用域与服务 ID 一致。
3. 每个应用数据请求先通过 Authelia ACL；第二次内部 `HEAD /internal/browser-bridge/authorize` 通过当前 broker cookie、IdP cookie HMAC、session hash、ACL/路由/凭据 revision 获取 204 与唯一 `X-Nasp-Upstream-Cookie`。只允许此一个响应头注入实际业务请求 Cookie；拒绝任何失败/缺头。禁止向浏览器暴露此内部响应。
4. 本地 `POST /.nas-panel-bridge/logout` 先撤权再尝试原生注销，状态明确（若远端故障本地仍拒绝）。原生应用的已知 logout 路径需由代理定点映射，并保留各产品所需返回格式。
5. HAProxy 两次调用现有 auth-intercept 时，第一次的身份和刷新 Cookie 变量必须保存到单独 transaction 变量，第二次必须独立检查成功和头数量、清理输入头。不得将第一步的成功误作第二步的成功。官方 [Lua 子请求合同](https://github.com/TimWolla/haproxy-auth-request) 与 [实现](https://github.com/TimWolla/haproxy-auth-request/blob/main/auth-request.lua) 说明 header allowlist、2xx 判定及变量；Lua 子请求不带 body，后端不直接支持 TLS，故仅私网/回环内部校验监听。不将字符串配置预览视为运行验收。
6. 代理只生成受审查的固定路由，业务目标不得收到 Panel/Auth Cookie 或任何内部密钥/身份头。网关 `X-Nasp-Gateway-*` 来源是受信私网代理；禁止客户端传入或返回。真实部署必须禁 Uvicorn 的 forwarded-client-IP 重写，否则 source allowlist 不可靠。外部路径不允许直接路由到内部授权端点。所有不属于当前 service scope 的 cookie、Authorization、Set-Cookie（除经确认的非认证 cookie 模式与 Authelia 刷新 cookie 外）不得透传。
7. 真实 HAProxy/Authelia 及上游应用未通过前不挂载生产 router、不增加公开 route、不把实际登录功能标为完成。现有真实 NAS 配置不变。

   
普通应用请求的安全边界：中间层会注入原生认证 Cookie，不能依赖应用本来的 SameSite 防护处理跨子域攻击。所有非 GET/HEAD 请求只接受唯一且等于应用公开 origin 的 Origin；旧式可能修改状态的 /api GET 也必须是浏览器的同源请求（现代 Sec-Fetch-Site 或同源 Origin）。已验证的 webMusic 浏览器及 qBittorrent WebUI 以普通 HTTP 访问为主；首次桥接明确拒绝 Upgrade、SSE，原生 MCP 与其他独立 API 保持原有专用认证入口。普通音频 Range/文件响应继续 HAProxy 直连，不承诺中断已经授权开始的传输。实际媒体/Firefox/Chromium 与撤权矩阵上机验收前不启用。
- Bridge 路由工厂必须提供明确经审核的 `service_id -> revision` 激活 allowlist（最大 128，默认不启用，不从请求动态扩大）。未列入或变更 revision 的服务拒绝绑定/启动/授权；即使用户本来有服务 ACL，也不能越过管理员启用范围。用户仍能清除自己的旧绑定，不将清除功能与启用状态混淆。
- 15 分钟是空闲会话期限，不是播放期间固定断开时间；同一授权会话实际访问时延长至最多 12 小时绝对上限，且始终受 Panel/Authelia 会话期限限制。退役原生会话按有界内存队列（64，单次最多 4）由现有维护任务机会性注销，只向仍登记的原始目标发请求，不对迁移后的地址发送凭据。不额外启动轮询/常驻服务；失败不会恢复本地访问，也不无限重试。
- 直接打开已审核的应用根地址时，未取得有效桥接 Cookie 的浏览器 GET 可仅重定向至固定 Panel `/bridge-launch/<service_id>`，由现有 OIDC 登录及授权服务列表重新验证，用户已有绑定时自动 POST 新票据。禁止将返回 URL 或任意地址作为代理目标；API/其他路径失败不重定向。候选 LaunchPage 只记短时间非秘密尝试标记，防止身份提供方 Cookie 旋转或错误代理引发跳转循环。当前候选已接入默认关闭的正式入口，需与真实部署及浏览器一起验收。

## 7. 非 Cookie 应用的兼容策略（官方合同调研）
- **Navidrome** 原生外部认证已支持受信头（官方 [Quick Start](https://navidrome.org/docs/getting-started/extauth-quickstart/) 与 [配置项](https://www.navidrome.org/docs/usage/configuration-options/)）：只在确认实际为 Navidrome 并配置精确的 HAProxy 受信来源 CIDR、固定 Remote-User 时选择此模式，不存储浏览器密码、不改动源码。通用 OpenSubsonic API ping 不能证明这一 WebUI 认证能力，不能直接将通用 Adapter 全部升级成可信头模式。
- **Jellyfin** 原生 Web 客户端与 Cookie 应用不同。现有已部署的原生 OIDC 插件仅配置即可（不得自动安装）。若无插件，官方 [Quick Connect](https://jellyfin.org/docs/general/server/quick-connect/) 和 [服务器控制器](https://github.com/jellyfin/jellyfin/blob/master/Jellyfin.Api/Controllers/QuickConnectController.cs) 提供真正协议：当前源码 Initiate/Authorize 为 POST，Connect 为 GET，Authorize 必须已认证。可进一步做专门中间层：截获用户在同一受保护应用入口实际发起的原生 Quick Connect 请求，把服务器新返回的 code/secret 与本次一次性票据、当前 Panel 用户和 Jellyfin 用户绑定；只使用用户明确授权的独立 Jellyfin 会话凭据批准该请求，绝不接受任意客户端上传 code，不传可代他人授权的 userId，不将读采集 Token 自动升级成登录凭据。浏览器仍由原生客户端完成认证，避免修改 localStorage 或前端源码。须研究所部署客户端版本的入口/轮询与原生 token 账号切换、媒体/WebSocket、撤权；没有证据不能承诺完全无感。当前只是协议调研，不部署、不抓取真实用户账号。

### 2026-12-22 原生实现核对与边界收紧

- qBittorrent [5.1.4 WebApplication](https://github.com/qbittorrent/qBittorrent/blob/release-5.1.4/src/webui/webapplication.cpp) 与 [5.3.0 WebApplication](https://github.com/qbittorrent/qBittorrent/blob/release-5.3.0/src/webui/webapplication.cpp) 的 `isAuthNeeded()` 均允许本机或白名单网段跳过认证，原生会话可在未检查密码时建立。因此适配器在发送密码前，先用无 Cookie、无 Authorization 的固定版本接口确认返回 401/403；若匿名成功，则拒绝绑定并给出配置诊断。既有无认证的应用应单独评估入口保护，不伪称验证过账号。已经收到且严格验证为新原生会话 Cookie，但身份检查失败时，尽力用原始固定目标及该唯一 Cookie 注销，不重试、不覆盖原始错误；无可靠 Cookie 时不猜测。
- Jellyfin Web [登录控制器](https://github.com/jellyfin/jellyfin-web/blob/master/src/apps/legacy/controllers/session/login/index.js) 中 Quick Connect 只在用户点击原生按钮后启动，5 秒轮询，然后调用 AuthenticateWithQuickConnect；[连接管理器](https://github.com/jellyfin/jellyfin-web/blob/master/src/lib/jellyfin-apiclient/connectionManager.js) 会把返回的 AccessToken 与 UserId 放入客户端认证状态并恢复既有登录。结论：不修改上游客户端时，最多可提供显式点击 Quick Connect 后的安全代批准（仍免再次输入密码）；无法凭空使原生页面自动开启 Quick Connect。对已有不同账号的 token 必须独立验证和拒绝，不以代理层自动改写身份、存储或 HTML/脚本实现假免登入；需验证同源 token 身份、旧会话和撤权、媒体 Range 与 WebSocket。不把此方案标为透明 SSO。
- [HAProxy 官方集成文档](https://www.authelia.com/integration/proxies/haproxy/) 引用的 [auth-intercept Lua 源码](https://github.com/TimWolla/haproxy-auth-request/blob/main/auth-request.lua) 每次调用起始将成功变量置为 false，源码支持独立失败拒绝；仍需实际批准的版本、原生配置验证、真实 Cookie 刷新与双阶段流转。

### 实验性主入口接线（未部署）

- 默认关闭。新增 `NASP_BRIDGE_ENABLED=1`、独立 `NASP_BRIDGE_GATEWAY_SECRET`、精确宿主 peer CIDR（IPv4/IPv6 全位长）`NASP_BRIDGE_TRUSTED_PEERS`、受审核服务 ID → revision JSON `NASP_BRIDGE_REVIEWED_REVISIONS`。格式错误、未配置 HTTPS Panel origin 或 Secure Cookie 时保持关闭；不能代替代理部署。现有镜像启动参数必须保留不信任转发身份 IP（`--forwarded-allow-ips ""`），实际部署还需证明 HAProxy 唯一私有网络源。
- 主 FastAPI app 仅在明确 opt-in 时挂载既有私有路由，内部授权路径不能落入 SPA fallback。服务列表/首页在当前 ACL、真实修订和明确应用类型均满足时，只给出本地 `/bridge-launch/<id>` 入口；原始 public_url 仍独立保存用于明确验证目标。qBittorrent 仅管理员桥接。其他服务继续原生链接。
- React App 识别固定本地 launch path，并先完成既有 OIDC 用户验证；launch page 必须从服务列表获得服务端标记 `browser_bridge:true`，再请求 HAProxy 保护的状态/绑定/兑换流程。未授权、旧 revision、错误或未审核域、配置关闭均不能启用。这个候选尚未生产发布，不代表真实 HAProxy/Authelia 已接线或通过真实登录。

## 认证能力优先排序（17:32 用户最新方案）

优先原生 OIDC，其次官方支持且与实际版本兼容的 SSO 插件、可信代理身份头、HTTP Basic Auth，再使用少量传统应用的会话适配；不支持则保留原生登录。入口 ForwardAuth 与真正应用登录必须分开显示。保留 Authelia + HAProxy，不新增常驻认证服务。

- [qBittorrent 官方 Basic Authentication](https://github.com/qbittorrent/qBittorrent/wiki/Basic-Authentication-(%E2%89%A5v5.2.0)) 自 v5.2.0 支持 Basic Auth，但只在没有有效 Cookie 时使用，随后仍签发原生会话。优先使用该原生方式：HAProxy 按当前批准账户安全注入认证，保留和校验原生会话以避免每次请求创建新会话；不得在明文生成配置中写密码、把认证头传给客户端或把旧 Cookie 跨账号重用。实际代理链需证明 Cookie 绑定/轮换/退出与 ACL；旧版保留已验证的专用会话兼容适配。当前已实现按已审核版本选择的原生 Basic 会话适配，真实 5.3.1 二进制通过独立验证；完整应用浏览器链路仍待验。
- [Authelia Jellyfin 官方 OIDC 集成](https://www.authelia.com/integration/openid-connect/clients/jellyfin/) 明确需要已安装合适插件；具体插件维护分支和版本按实际 Jellyfin 版本核对，不自动安装或修改源码。
- [Navidrome 官方 Subsonic 开发说明](https://github.com/navidrome/website/blob/master/content/en/docs/developers/subsonic-api.md) 说明响应的 `type: navidrome` 可识别产品；检测器仅按这个精确值提供推荐，普通 OpenSubsonic 不推断可信头能力。该远端声明是能力线索，非可信身份、非已配置 SSO 证明。
- 注册发现、设置向导、服务详情显示认证推荐和未验证标签；只在已确认的产品/稳定版本基础上推荐 Basic/可信头，不擅自应用配置。qBittorrent 未确认版本时提示先核验而不是猜测。原生认证或插件实际成功之前不得标为免二次登录。

### 新版 qBittorrent 原生 Basic 合同接线（本地待验）

- 审核配置对 qBittorrent 实例另需提供 `NASP_BRIDGE_QBIT_VERSIONS` JSON（已登记服务 ID → 已验证稳定应用版本），与审核 revision 一起固定。未知、预发行版、未审核产品或版本不生成自动进入入口；5.2.0+ 调用原生 Basic GET 版本接口，仅首次在受信上游发送 Basic Header，收到合法原生 Cookie 后以 Cookie-only 方式复核。旧稳定版本才使用兼容表单适配，再次核对实际版本。版本不匹配、不接受二次认证或发现局域网认证绕过立即拒绝，不自动试其他方式。仅管理员共享上游语义，不当作多用户隔离。实际 HAProxy/Authelia/MFA/浏览器环境仍须完整验证；默认未启用。

### 配置生效边界（自动化设计待真实验证）

HAProxy master CLI 支持 reload 并报告加载结果；Authelia 的 SIGHUP 是日志文件重新打开，不是通用配置热加载。按实际版本使用 `authelia config validate --config …`，配置变更需重启 Authelia。参见 [HAProxy management](https://docs.haproxy.org/3.5/management.html)、[Authelia validate](https://www.authelia.com/reference/cli/authelia/authelia_config_validate/) 和 [Authelia SIGHUP](https://www.authelia.com/blog/4.39-release-notes/)。现有手动计划已修正，但不会伪报自动生效。

后续自动化应采用部署侧可选的权限隔离 helper：只消费有上限、经审核的结构化服务路由及修订，固定可信宿主路径、命令、上游目标与服务身份，不执行 Panel 提交的任意文本或暴露 Docker socket；宿主独立渲染并验证，配置更改必须具备同一批准版本、原子写入、有界健康确认及失败恢复。未真实验证 HAProxy/Authelia 及恢复链路之前不默认启用。


## 正式配置入口与共享规则

管理员在服务配置向导或详情的认证模式中可选择「原生会话接入（独立预览）」。
webMusic 支持个人原生账号绑定；qBittorrent 必须限管理员，配置向导中验证账号后，服务端仅在同一认证会话、同一服务修订、15 分钟内保留实际稳定版本证据，根据 5.2.0 分界选择原生 Basic 或旧版本兼容会话。客户端提交的版本不会影响选择。未知版本或变更后重新验证，不自动放宽认证。

预览复用正常独立域名、注册域名冲突、上游传输及权限组校验。共享 HAProxy Panel 控制网关、私有 broker backend、精确 Authelia 控制路径规则仅需一次；各实例业务 frontend/backend 独立，生成的配置不包含实际密码或密钥。部署操作员必须配置独立 TLS 子域、私网及精确对端、真实 cookie 域、应用网段、明确的修订与版本 allowlist。已有其他入口规则和 OIDC client 不可覆盖；共享网关路由须在通用 Panel 路由之前，添加业务域到现有默认拒绝允许表。批量预览可以将指定实例合并为一个独立中间层组合：共享控制路由/后端/Authelia 路径规则只生成一次，版本 JSON 合并且各业务 ACL 保留。旧版批量配置写入器暂不允许直接应用此新模式，避免未验证共享入口被覆盖或混用。实际配置应用/自动生效仍需要独立验证。

隔离验收使用真实 HAProxy 3.0 + Lua：从正式预览生成两个独立实例，拼接唯一共享网关，实际 `haproxy -c` 并启动代理，通过合成身份/业务 HTTP 验证账号 Cookie 注入、伪造头、跨 origin/跨实例拒绝与退出撤权。另已在重构前通过实际 Authelia 4.39.28 + Panel 签名 OIDC + HAProxy + 发布版 webMusic HTTP/TLS 链路及真实 qBittorrent 5.3.1 原生 Basic 独立测试。不是实际浏览器、MFA 或生产 NAS 验收；默认关闭。

- qBittorrent 实际 5.3.1 全链路：真实 Authelia first-factor/OIDC → Panel 签名身份 → HAProxy → qBit native Basic / cookie 会话；查询版本、空下载列表、跨身份/跨域拒绝、原生退出和 IdP 退出均通过。初次代理 401 定位为上游 WebUI Host 域名配置；将明确内部/公开主机白名单正确设置为分号分隔列表（QSettings INI 多值需正确引用），未关闭 CSRF/Host 校验，也未启用认证绕过。正式预览给出该配置要求。未触及真实 NAS 或其下载任务。
- 隔离 HAProxy master-worker 实际热重载测试：原生 `-c` 先验证，master CLI `reload` 返回确切 Success=1；无效配置 Success=0，旧 worker 继续服务；原子恢复与再次热重载通过。部署侧 master socket 必须为专用受信 Unix socket，绝不开放给 Panel 或网络。容器配置需使用目录挂载，单一文件 bind mount 遇到原子替换会继续指向旧 inode；后续 helper 必须在目标容器验证可见的实际配置，不能只校验宿主文件。[HAProxy master CLI](https://docs.haproxy.org/3.0/management.html)。
