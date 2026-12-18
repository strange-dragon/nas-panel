# NAS Panel · 前后端工程

> Vite + React 18 + TypeScript 前端 + FastAPI 后端。前端由 3668 行单文件按模块拆分而来，版式/CSS/逻辑逐字保留；后端由已验证的 BFF 移植，数据契约不变。
>
> **目标架构**：本项目正演进为自动化服务集成平台，支持服务识别、适配器驱动 UI、统一身份认证和多用户隔离。设计基线见 [SERVICE-INTEGRATION-PLATFORM.md](SERVICE-INTEGRATION-PLATFORM.md)。第一阶段 OIDC 身份底座已实现；默认身份提供商为 Authelia。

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
    collectors/    system/docker/transfers/jellyfin 采集器
  data/
    content.json   内容型数据（天气/紫微/媒体/游戏/音乐）
    layout.json    布局持久化（运行时生成）
```

## 本地启动

```
# 后端（需 Python 3.11+）
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # 按需填 Jellyfin/qBittorrent/Docker 地址
.venv/bin/python -m uvicorn app.main:app --port 8788

# 前端开发（可选，Vite 已把 /api 代理到 8788）
cd web
npm install
npm run dev               # http://localhost:5173
```

生产环境只需后端：**前端构建产物 `web/dist` 由 FastAPI 同源托管**，访问 `http://<host>:8788/` 即可，无跨域问题。`npm run build` 会更新 dist。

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

所有业务 API、SSE、WebSocket 和用户数据接口均要求同源 OIDC 会话 Cookie。浏览器不持有 Bearer Token。身份认证默认由 Authelia 通过 OIDC 提供，NAS Panel 后端负责授权码 + PKCE 回调、ID Token 验签和本地会话管理。静态 `PANEL_TOKEN` 已弃用，不再提供安全保护。

## Authelia OIDC 配置

NAS Panel 只把 Authelia 当作后台身份提供商（OIDC Provider），不会向普通用户展示 Authelia 管理界面或应用目录。用户访问 NAS Panel 时由前端自动发起 OIDC 授权，不需要先打开单独的登录门户或点击登录按钮；已有 Authelia 会话会直接 SSO 返回面板。若没有已有会话，浏览器仍必须显示 Authelia 的密码 / MFA 认证界面，这是 OIDC 的必要交互；Authelia 管理后台与应用目录不会暴露给普通用户。

> **版本注意：** Authelia 的 OIDC Provider 官方仍标注为 Open Beta。它支持 Authorization Code、PKCE 和 `groups` Claim；正式部署前必须在实际 Authelia 实例完成登录回归。官方文档：[OIDC Provider](https://www.authelia.com/configuration/identity-providers/openid-connect/provider/)、[OIDC Clients](https://www.authelia.com/configuration/identity-providers/openid-connect/clients/)。

1. 配置 Authelia 用户后端（YAML 文件或 LDAP）及 OIDC Provider 的核心配置。OIDC Provider 需要单独生成 `hmac_secret` 与签名 `jwks`，不要复制文档中的示例密钥。
2. 将 [deploy/authelia/client.example.yml](deploy/authelia/client.example.yml) 中的 `nas-panel` Client 配置合并到现有 `identity_providers.oidc.clients` 列表，不要覆盖已有 Client。
3. 为 NAS Panel 生成高熵随机 Client Secret。Authelia 配置文件保存该 Secret 的 PBKDF2 哈希，`server/.env` 保存同一 Secret 的原始值。可使用 Authelia CLI：`authelia crypto hash generate pbkdf2 --variant sha512`。
4. 精确注册 Redirect URI：`https://panel.example.com/api/auth/callback`。Issuer 使用 Authelia 根地址，例如 `https://auth.example.com`；Discovery 默认地址为 `https://auth.example.com/.well-known/openid-configuration`。
5. 在 `server/.env` 设置 `OIDC_ISSUER_URL`、`OIDC_CLIENT_ID`、`OIDC_CLIENT_SECRET`、`OIDC_REDIRECT_URI`、`PANEL_PUBLIC_ORIGIN` 和 `SESSION_SECRET`。执行 `openssl rand -hex 32` 生成 SESSION_SECRET。
6. 在 Authelia 用户后端为管理员加入 `nas-admins` 组，并设置 `OIDC_ADMIN_GROUPS=nas-admins`。请求的 `groups` Scope 会通过 OIDC UserInfo 端点返回用户组；后端会核对 UserInfo 的 `sub` 与已验签 ID Token 一致后，才采用用户组及个人资料。没有该组的已认证用户映射为 member。
7. 保留客户端 `authorization_policy: two_factor` 可要求通过 MFA；`consent_mode: pre-configured` 可记住授权一段时间，减少重复授权确认。用户组仍由 NAS Panel 根据已验证的 `groups` Claim 映射为本地角色。
8. 重载 Authelia 配置并启动 NAS Panel 后端，测试登录、管理员组映射和普通成员数据隔离。

Authelia 当前的 Discovery 文档没有发布 `end_session_endpoint`，因此 NAS Panel 的「退出」会立即撤销本地 HttpOnly Session Cookie，但不会主动注销 Authelia 自身的 SSO 会话。下次访问面板时，如果 Authelia 会话仍有效，用户可能直接完成 SSO。通用 OIDC 客户端仍保留对其他 Provider 标准 RP-Initiated Logout 的支持；不能把它描述成 Authelia 已支持的全局登出。本项目也没有实现 Authelia Back-Channel Logout。

生产环境要求 HTTPS；HTTP 仅允许明确启用后用于 localhost 开发。OIDC Client Secret 不会下发到浏览器。会话 Token 只以 HMAC 摘要形式存入 SQLite；ID Token 若 Provider 支持 RP-Initiated Logout，则仅在服务端加密保存。

## 服务接入

所有采集器均「真采集优先、失败/未配置回退 `content.json` 静态示例」，面板不会空。配置见 `server/.env.example`。

**实时服务**（需填地址/key 才出真数据）：

- **Docker Engine API** — `/containers/json` + `/containers/{id}/stats?stream=false`，CPU 按官方公式。配置 `DOCKER_SOCK`（Linux 通常 `/var/run/docker.sock`）。
- **qBittorrent WebUI API** — `POST /api/v2/auth/login` 取 SID，`GET /api/v2/torrents/info`。配置 `QBIT_URL/USER/PASSWORD`。
- **Jellyfin API** — `X-Emby-Token` 鉴权，`/Items` 取最近 + 续播。配置 `JELLYFIN_URL/KEY`。图片改为经由登录保护的后端代理，避免 API Key 暴露在浏览器 URL。
- **紫微斗数** — 转调本机已做好的只读 API（`2026-11-03-18-49-04/work/server.js` 的 `/api/divine`），iztro 2.6.4 真排盘 + 第二引擎核对。配置 `ZIWEI_API`（如 `http://127.0.0.1:3011`）+ `ZIWEI_DATE/HOUR/GENDER/SIHUA` 生辰。目标机需先起该服务：`PORT=3011 node server.js`。API 强制的 limitations 前端不可剔除。
- **天气** — Open-Meteo 免 key，当前值 + 7 天预报。配置 `WEATHER_LAT/LON/CITY`（默认深圳），`WEATHER_ENABLE=0` 可关。
- **系统升级** — Linux `apt list --upgradable` 查可升级包/安全更新，派生到待办卡。配置 `UPDATES_ENABLE`，非 Linux 自动跳过。
- **音乐** — OpenSubsonic 兼容（Navidrome/Ampache 等），`getAlbumList2` + `getNowPlaying`。配置 `MUSIC_API/USER/KEY`（密码鉴权加 `MUSIC_AUTH=password`）。封面通过受保护的后端代理加载，不向浏览器返回 API Key。
- **游戏** — 解析 ES-DE `gamelist.xml` + 封面目录，无 REST API。配置 `ESDE_ROOT`（如 `/home/nas/ES-DE`）。

未配置的服务自动降级到静态示例或空状态（非报错）。静态兜底数据在 `server/data/content.json`，可自行替换；图片走 `picsum.photos` 占位，加载失败有兜底。缓存：紫微 1h / 天气 10min / 升级 30min，避免频繁打外部 API。

## 身份与数据隔离说明

- 登录身份使用 OIDC 的 `issuer + sub` 作为稳定用户标识；用户名或邮箱变化不会导致账号串号。
- 会话 Cookie 为 HttpOnly、SameSite=Lax；生产 HTTPS 下自动启用 Secure。会话 Token 只以 HMAC 摘要形式存入 SQLite；ID Token 使用 SESSION_SECRET 派生密钥加密保存，以供 OIDC 登出使用。恢复认证数据库时必须同时恢复相同的 SESSION_SECRET。
- 布局和紫微个人资料按用户分开存储；旧版全局 `profile.json` 不会自动分配给某个家庭成员，避免把原有个人资料泄露给其他账号。
- 旧版共享 LocalStorage 布局不会自动导入新用户空间；原键保留在浏览器中，可在确认归属后手工导出迁移。
- 图片代理、HTTP API、SSE 和 WebSocket 都要求登录；WebSocket 使用同源 Cookie，校验 Origin。
- 当前服务采集凭据仍属于 NAS 管理端配置；多用户级别的独立上游账号将在服务适配器阶段实现。

## 后端测试

在 `server/` 目录执行：

```bash
python -m unittest discover -s tests -v
```

## 部署提示

- 2 核 2G 环境跑 FastAPI + 这些采集器内存占用很低，无需额外调优。
- 若前端域名与 API 不同源，需配反向代理把 `/api` 和 `/api/ws` 转发到后端，WS 需代理支持 upgrade（Caddy/Nginx 默认支持）。
- 前端版式规范见 `CARD-SPEC.md`，项目进度见 `STATUS.md`。
