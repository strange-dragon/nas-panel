# 哪些服务可以复用 NAS Panel 的登录？

Panel、应用和面板适配器是三个不同的客户端。用户在 Authelia 已登录，不等于应用已建立本地会话；应用已登录，也不会自动给 Panel 一个能读取此人数据的 API Token。**不要向其他服务转发 Panel 的 Cookie、OIDC Token 或管理员密码。** 以下是代码和文档核查，不是用户设备实测。

| 服务 | 当前能做到 | 真正免二次输入的边界 |
|---|---|---|
| Jellyfin | Panel 用该用户的 Jellyfin 凭据读续播和片库；HAProxy 可以保护入口。 | Web 可通过兼容的 OIDC 插件建立 Jellyfin 自己的会话；TV 等非浏览器客户端要另外验证，部分只支持 Quick Connect。必须先选择与服务器版本匹配的插件并验证帐号绑定、媒体库/管理组。 |
| webMusic | 自有账号、浏览器会话和每用户 API Token；插件、收藏和播放状态根据本地 `user_id` 隔离。 | 现版不是 OIDC 客户端。通过 Panel 会话中间层绑定个人原生账号，不修改 webMusic；默认关闭，部署需审核。原生 API/MCP 令牌仍按用户单独授权。 |
| qBittorrent | WebUI 自身登录；Panel 可按用户保存提供的凭据，代理可做门禁。 | 同一实例的 WebUI 管理同一套下载任务；独立 Panel 会话或 5.2+ API Key 不是独立任务所有权。不给家庭成员下发共享管理员会话，不启用 IP/子网免认证来伪装 SSO。 |
| Dockcg | 当前 Socket.IO 使用本地账号/二步验证或 Dockcg 自签 token；登录后可进行主机/容器管理。 | 优先使用实际版本支持的原生认证；没有已验证适配和受限角色前保留本地管理员登录，不修改 Dockcg。 |
| aria2 / AriaNg | AriaNg 是网页前端，可单独加门禁；aria2 RPC 有独立的实例级 secret。 | 打开网页不等于允许控制 RPC；一把 secret 对整实例有效，不存在逐用户任务。Panel 只向获准用户返回白名单摘要；不将 secret 填入网页链接，不把 RPC 端口当 WebUI。 |
| metaX | 面向 Jellyfin 插件的元数据后端，没有用户登录。 | 无应用用户会话可复用。推荐服务间内网连接，不把机器 API 改成浏览器跳转登录；Panel 仅管理员可看身份/版本/可达性。 |

### 配置和验证

- 原生 OIDC：每个应用独立 client ID、密钥和精确 HTTPS 回调，使用 Authorization Code + S256 PKCE。按应用文档选择 `client_secret_basic` 或 `client_secret_post`；它们是客户端在令牌端点的认证方式，和用户的密码登录无关。在 Panel 的批量预览中选择方式后重新预检，不能用上一次的 plan 确认变更。应用仍需按组授权；审查挂载文件并不等于已验证或重载。
- Jellyfin：[Authelia 集成指南](https://www.authelia.com/integration/openid-connect/clients/jellyfin/)的示例针对名为 `authelia` 的提供方，使用 `/sso/OID/start/authelia`、回调 `/sso/OID/redirect/authelia`、`client_secret_post`。这些路径不是所有插件的标准。示例依赖的 [9p4 插件](https://github.com/9p4/jellyfin-plugin-sso)已归档，其文档警告同名已有账户的权限可能被覆盖。不要在未排除冲突时用现有管理员试登。可评估[延续原插件的社区 fork](https://github.com/danbro96/jellyfin-plugin-sso)或[独立的 OIDC fork](https://gitea.narnian.us/lordwelch/jellyfin-plugin-oidc)；前者明确未在其 fork 实测 Authelia，后者有版本和帐号关联限制。这里未选择或安装任何插件。
- [HAProxy ForwardAuth](https://www.authelia.com/integration/proxies/haproxy/) 只决定能否通过代理；要用[可信身份头](https://www.authelia.com/integration/trusted-header-sso/introduction/)，应用必须明确支持并且只信任代理，不向浏览器提供身份头。非受信客户端不能直接连接该上游，不用共享容器子网冒充单个可信代理。
- 回归验收：两个已有测试帐号、两个独立浏览器配置，分别验证预期的本地用户、私有收藏/续播、管理员界限；同名未绑定、组外、已禁用、重放回调都应拒绝。分别验证退出应用和退出身份提供方的实际效果；不能假定所有第三方会话同时撤销。
- 不要求现有应用改源码。优先使用原生 OIDC、兼容插件、受信身份头或原生 Basic；仅对已验证的传统应用采用会话中间层，明确绑定账号、修订和权限，不支持则保留原生登录。详见 [会话中间层设计](../../docs/session-broker.md)。

依据：[webMusic 会话](https://github.com/strange-dragon/webMusic/blob/5678049503a64274d42281c540c98b7ba20c849f/server/lib/src/auth.dart)、[webMusic 用户数据](https://github.com/strange-dragon/webMusic/blob/5678049503a64274d42281c540c98b7ba20c849f/server/lib/src/db.dart)、[Dockcg 登录](https://github.com/strange-dragon/dockcg/blob/d29316b9be41cc09486dbd022b57a7a80fe4c45c/backend/socket-handlers/main-socket-handler.ts)、[metaX 路由](https://github.com/strange-dragon/metaX/blob/a3421ea74a94ae065fac724b4ddf573c99f710e0/route/route.go)、[qBittorrent Web API](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29)、[aria2 RPC](https://aria2.github.io/manual/en/html/aria2c.html#rpc-interface)、[AriaNg](https://github.com/mayswind/AriaNg)。
