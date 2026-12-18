# NAS Panel · 前后端工程

> Vite + React 18 + TypeScript 前端 + FastAPI 后端。前端由 3668 行单文件按模块拆分而来，版式/CSS/逻辑逐字保留；后端由已验证的 BFF 移植，数据契约不变。
>
> **目标架构**：本项目正演进为自动化服务集成平台，支持服务识别、适配器驱动 UI、统一身份认证和多用户隔离。设计基线见 [SERVICE-INTEGRATION-PLATFORM.md](SERVICE-INTEGRATION-PLATFORM.md)。第一阶段 OIDC 身份底座正在实现；需配置 Authentik 后才可登录。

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

所有业务 API、SSE、WebSocket 和用户数据接口均要求同源 OIDC 会话 Cookie。浏览器不持有 Bearer Token。身份认证由 Authentik 提供，NAS Panel 后端负责授权码 + PKCE 回调、ID Token 验签和会话管理。静态 `PANEL_TOKEN` 已弃用，不再提供安全保护。

## Authentik OIDC 配置

1. 在 Authentik 创建 OAuth2/OpenID Provider，并附加 Application。
2. Redirect URI 使用面板公开地址的 `/api/auth/callback`，例如 `https://panel.example.com/api/auth/callback`；Post Logout Redirect URI 加入 `https://panel.example.com/`。
3. 把 Provider 的精确 Issuer、Client ID、Client Secret 填入 `server/.env`。
4. 将 `https://panel.example.com/` 加入该 Provider 的 Post Logout Redirect URI 列表。
5. 执行 `openssl rand -hex 32` 生成 `SESSION_SECRET`，并设置 `PANEL_PUBLIC_ORIGIN`。
6. 在 Authentik 创建 `nas-admins` Group，并将管理员加入；`OIDC_ADMIN_GROUPS=nas-admins` 会将该组映射为面板管理员，其余已认证用户为 member。
7. 如需点击 NAS Panel「退出」时同时结束 Authentik 主会话，将 Provider 的 Invalidation Flow 设为 `default-invalidation-flow`。Authentik 默认的 `default-provider-invalidation-flow` 只结束当前应用 Provider 会话，不会结束 Authentik 主会话。
8. 重启后端并访问面板。登录密码只在 Authentik 页面输入。

首次配置示例见 `server/.env.example`。生产环境要求 HTTPS；HTTP 仅允许明确启用后用于 localhost 开发。退出时优先使用 OIDC Discovery 提供的 `end_session_endpoint` 执行 Authentik 单点登出；若身份提供商未暴露该端点，则退化为仅撤销 NAS Panel 本地会话。ID Token 仅在服务端使用 SESSION_SECRET 派生密钥加密后保存。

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
