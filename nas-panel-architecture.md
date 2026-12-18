# NAS 控制面板 · 架构方案

> 本文档沉淀自 2026-11-03 的方案讨论，覆盖数据源接入、游戏模块、跳转链接、特异性 widget、拖拽布局、双输入（键鼠/手柄）等模块，作为后续 `API.md` 与 BFF 实现的依据。

## 1. 目标与形态

- 自研 NAS 控制面板，统一聚合家庭服务状态与快捷操作，并支持对部分服务的直接控制（如启动游戏、跳转管理页）。
- 前端为单文件 `nas-panel.html`：Tailwind CDN + React 18 UMD + Babel standalone，图标全部自绘内联 SVG（`viewBox 0 0 24 24` / `strokeWidth 2`）。
- 双物理形态，**分时使用**（非同时双屏）：
  - 电脑显示器前：键鼠操作，布局可拖拽。
  - 电视前：手柄操作，焦点导航 + 确认。
  - NAS 接显示器即意味着存在 X session，`DISPLAY=:0` 可用，中间层脚本可直接 `exec` GUI 程序。
- 移动端（≤500px）：单列堆叠、无横向溢出、底部导航四项完整、内容不被底部 nav 遮挡（`pb-24`）；禁用拖拽，卡片按默认顺序堆叠。
- 桌面端（≥1280px）：多栏工作台，宽度有上限（1520 / 1840），不能把窄栏版式等比放大。

## 2. 数据源与服务接入判定

| 服务 | 接口形态 | 能喂哪些卡片 | 判定 |
|---|---|---|---|
| Docker | Engine REST，走 `/var/run/docker.sock` | 服务表格、端口、CPU·内存、启停状态、最近活动 | 完整、无缺口 |
| Jellyfin | REST + 完整 OpenAPI | 影视轮播、上次观看、最近添加、正在播放 | 完整、无缺口 |
| qBittorrent | WebUI API v2 | 下载入库左列、进度、上下行速率 | 完整 |
| aria2 | JSON-RPC 2.0（HTTP + WebSocket） | 下载入库右列、全局速率 | 完整 |
| RetroArch | 只有 UDP netcmd（55355） | 只能做遥控按钮，库/封面/时长拿不到 | 半个（靠 ES-DE 补库） |
| YesPlayMusic | 无对外 API，播放状态在客户端 | 拿不到正在播放/队列/进度/歌词 | 不适用（换方案） |

**修正后的可行数据源：**

- **游戏库**：ES-DE 的 `gamelist.xml`（`~/ES-DE/gamelists/<system>/gamelist.xml`）提供 `name/path/image/rating/releasedate/genre/playcount/lastplayed`；封面在 `~/ES-DE/downloaded_media/<system>/covers|screenshots|marquees/`。ES-DE 只作库与元数据来源，不负责启动。
- **音乐**：面板自建播放器，直连 `NeteaseCloudMusicApi`（后端），用 `<audio>` 播 `/song/url/v1`。需要 `MUSIC_U` cookie 登录；VIP/版权受限曲目 `/song/url` 返回 404 或试听片段，UI 需降级。
- **状态/监控**：Glances（`glances -w`），`/api/4/cpu`、`/api/4/mem`、`/api/4/sensors`、`/api/4/network/<iface>`、`/api/4/fs`（存储）、`/api/4/cpu/history/60`（折线）。一个进程同时给当前值与历史值，性价比最高。
- **SMART**：`smartctl -j -a`（BFF 内 exec）或 Scrutiny。
- **天气**：Open-Meteo，免 key；深圳坐标写死 `22.54, 114.06`。
- **紫微斗数**：待用户提供 GitHub 仓库地址，确定是「带 Docker 镜像的 HTTP 服务」还是「纯算法库（如 iztro）」。前者走 HTTP API 转发，后者直接在 BFF `require`。

**关键端点（可直接抄）：**

- Docker：`GET /containers/json?all=true`（状态/端口）、`GET /containers/{id}/stats?stream=false`（CPU/内存，CPU 需自行算 `(Δcontainer_usage/Δsystem_usage)×online_cpus×100`）、`GET /events`（流式，喂「最近活动」）。
- Jellyfin：鉴权用 `X-Emby-Token`；`/Users/{uid}/Items/Resume?Limit=12`（上次观看）、`/Items/Latest?Limit=16&ParentId={库id}`（最近添加）、`/Users/{uid}/Items?IncludeItemTypes=Movie&SortBy=Random&Limit=6`（轮播）、`/Sessions`（正在播放）、`/Items/{id}/Images/Primary?maxHeight=450&quality=90`（海报）、`/socket`（WebSocket 实时状态）。
- qBittorrent：`POST /api/v2/auth/login` 换 SID Cookie，再 `/api/v2/torrents/info`（`progress` 是 0~1）、`/api/v2/transfer/info`（全局速率）、`/api/v2/sync/maindata?rid=` 增量拉取。
- aria2：启动加 `--enable-rpc --rpc-secret=xxx`，`aria2.getGlobalStat` 拿 `numActive/numWaiting/downloadSpeed`，`aria2.tellActive` 拿任务；只有 `files[].path` 与 GID，BT 任务需从 `bittorrent.info.name` 取标题。

## 3. 整体架构：前端 + BFF 聚合层

前端**不直连** 6+ 个服务（API Key 会落浏览器、6 套 CORS 与错误处理）。中间加一层 BFF（Fastify / FastAPI 单文件即可）：

- `GET /api/home` 一次返回首页全部数据。
- `WS /api/stream` 推增量：Docker `/events`、qBittorrent `rid`、Jellyfin `/socket` 三路统一成同一种事件格式。
- Docker 的 unix socket 等价 root，前端绝不能碰 2375；中间加 `tecnativa/docker-socket-proxy` 做端点白名单，只放行 `containers/json`、`containers/*/stats`、`events` 等只读端点。

## 4. 游戏模块

**库来源**：ES-DE `gamelist.xml`（见 §2）。未刮削的游戏不进 xml，需先刮削或自行扫 ROM 目录合并。

**启动链路（中间层脚本）：**

```
点击封面（前端） → POST /api/games/{id}/launch
  → BFF 查 game→core 映射（静态表或 es_systems.cfg）
  → exec: retroarch -L <core.so> <rom> --fullscreen
  → 电视/显示器上 RetroArch 拉起游戏
  → netcmd UDP 55355 控制（QUIT / SAVE_STATE / SCREENSHOT / GET_STATUS）
```

- **game→core 映射**：`gamelist.xml` 只有 `path` 无 core。来源：`es_systems.cfg` 每系统默认 core，或自维护 `{ "snes":"snes9x_libretro.so", ... }` 静态表。
- **双屏分时（分时使用，非同时）**：用 `xrandr --listmonitors` 探测当前 active 屏（带 `*` 标记），取其序号传给 `--monitor-index`。接电脑显示器时游戏在电脑屏全屏，接电视时在电视全屏。不需要手动选 `target`，但端点保留可选覆盖。
- **控制与统计**：中间层在启动时记 `start`，退出（`netcmd QUIT` 或进程结束）记 `end`，累加写回 SQLite/JSON，补全 ES-DE 缺的「累计小时数」；启动后 `GET_STATUS` 校验是否拉起。
- **执行身份**：BFF 需以桌面用户身份 `exec`（autostart 同用户 / `sudo -u <user>` / 带 `DISPLAY` + `XAUTHORITY`），否则拿不到 `DISPLAY`。

## 5. 跳转链接 links（配置驱动，零代码）

新增一个外部服务入口 = 往配置加一行，前端自动出卡，不改 JSX。

```json
[
  { "name": "Portainer",      "url": "https://nas.local:9443", "icon": "P", "group": "管理" },
  { "name": "Home Assistant", "url": "http://nas.local:8123",  "icon": "auto", "group": "智能家居" }
]
```

- 字段：`name` / `url` / `icon` / `group`（可选）。
- 图标三选一：首字母圆形 SVG 徽标（默认，零依赖）、`"auto"` 自动抓 `https://<host>/favicon.ico`、或 `"custom"` 提供内联 SVG（沿用自绘规范）。
- 交互：点击 `window.open(url, "_blank", "noopener")` 新标签打开；可按 `group` 分组。
- 端点：`GET /api/links`；BFF 读 `links.json`，改配置重启即热更新，链接不埋死在前端。

## 6. 特异性 widget（配置 type → 组件注册表）

区别于纯跳转链接，服务可展示自身特定数据（qBittorrent 种子进度、Jellyfin 海报墙、Docker 容器列表等）。三件事分离：

- **配置（services 数组，带 `type`）**：决定显示哪些、顺序与开关。
- **BFF adapter（每 `type` 一个）**：拉该服务原始 API，归一化为统一结构 `{ summary, items[] }`。
- **前端 `widgetRegistry`（`type → React 组件`）**：按配置 `type` 取对应组件渲染。

**通用 UI 原语（保证样式统一好看）：** `StatTile`（数值/状态）、`ProgressBar`（进度）、`CoverGrid`（封面网格）、`Sparkline`（趋势线）、`ActionButton`（操作）。组件只决定「哪个字段塞进哪个原语、怎么排版」。

**qBittorrent 例子（呼应数据规则）：**

```
配置 { type:"qbittorrent" }
  → BFF: /api/v2/transfer/info → summary{downSpeed,upSpeed,active}
         /api/v2/torrents/info → items[{name,progress(0~1→%),state,size}]
         （总览由明细 reduce 算出，progress 在此格式化）
  → <QbittorrentWidget/>: StatTile 显示总下行 + ProgressBar 列表
  → JSX 不手写百分比/计数，只渲染 adapter 给的结构
```

**为什么比 homepage 好**：homepage 是内置白名单式集成，深度特异化内容做不了、样式固定；自研方案中 widget 是自己的 React 组件，展示任意服务任意数据，风格天然统一。

## 7. 拖拽布局

- **两种拖拽**：① 顺序拖拽（reorder，轻量 pointer sortable，推荐起步）；② 自由网格（react-grid-layout UMD，可任意摆放+调大小）。
- **持久化模型**：服务端配置（services/links 数组）是「有哪些卡片、默认顺序」的权威来源；用户拖完只把「顺序/位置覆盖层」存到浏览器本地。渲染时二者合并。
- **稳定 id**：卡片用 `svc:qbittorrent`、`link:portainer` 等稳定 id，覆盖层只记 `id → 位置`，后端增删卡片不错位。
- **移动端禁用拖拽**，保持单列堆叠；桌面/电视端启用。
- 提供「重置布局」按钮，清掉本地覆盖层回退服务端默认。

## 8. 输入层：键鼠 / 键盘 / 手柄统一焦点

**核心**：三路输入只操作一个 `focusedId` 状态，手柄确认直接复用卡片已有 `onClick`（确认 = 点击），零额外适配。

- **Gamepad API 原生**，无需库。轮询 `navigator.getGamepads()` + **边沿检测**（本帧按下、上帧未按才触发，避免连发）。
- **手柄映射（标准布局）**：`0` A=确认、`1`/`8` B/Back=返回、`12–15` 方向键、`axes 0/1` 左摇杆（死区 0.6）、`4`/`5` LB/RB=翻页、`9` Start=唤出菜单。
- **网格焦点导航**：方向/摇杆移动时，用各可聚焦卡片 `getBoundingClientRect()` 按方向挑「当前焦点在那一向上最近的卡片」；焦点变化后 `scrollIntoView({block:'nearest'})`（手柄无滚轮，必须自动滚入视口）。DOM 矩形法在拖拽改完布局后仍正确。
- **焦点视觉**：复用 hover 样式（`-translate-y-1` + 青色阴影 + 描边提亮），键鼠与手柄高亮一致。
- **与拖拽**：手柄场景不做拖拽（焦点导航 + 确认），拖拽留给键鼠。
- **与游戏启动**：`launch` 后 RetroArch 全屏接管手柄，面板应暂停 Gamepad 轮询（`visibilitychange` 或显式 stop），避免与 RetroArch 抢同一手柄；退出后恢复。
- **激活手势**：部分浏览器需页面先获焦/用户手势才暴露手柄，引导「按手柄任意键开始」。

**边沿检测伪代码：**

```js
let prev = [];
function poll() {
  const gp = [...(navigator.getGamepads() || [])].find(p => p);
  if (gp) {
    gp.buttons.forEach((b, i) => {
      if (b.pressed && !prev[i]) onButton(i);   // 边沿触发
      prev[i] = b.pressed;
    });
    const [ax, ay] = gp.axes;
    if (Math.abs(ax) > 0.6 || Math.abs(ay) > 0.6) onStick(ax, ay);
  }
  requestAnimationFrame(poll);
}
```

## 9. 端点设计汇总（草稿）

```
GET  /api/home                      首页全部数据
WS   /api/stream                    增量事件（Docker/qBittorrent/Jellyfin 归一）
GET  /api/links                     跳转链接数组
GET  /api/games/displays            当前连接屏 + 活动屏
POST /api/games/{id}/launch  {target?:"auto"|0|1}   启动游戏（auto 探测当前屏）
POST /api/games/quit                                    退出当前游戏（netcmd QUIT）
GET  /api/games/{id}/runtime                               累计时长/上次游玩
GET  /api/services/<type>                                各服务特异性 widget 数据
```

## 10. 安全要点

- Docker socket 等价 root：经 `docker-socket-proxy` 白名单，只放行只读端点。
- NeteaseCloudMusicApi：需 `MUSIC_U` cookie；VIP/版权曲目播放失败需 UI 降级。
- BFF 集中持有所有密钥（Docker socket、Jellyfin token、网易 cookie），前端不暴露。
- RetroArch 中间层 `exec` 须以桌面用户身份，注意 `DISPLAY` / `XAUTHORITY`。

## 11. 待定项

- 紫微斗数仓库已确认：https://github.com/Renhuai123/ziwei-doushu 。用户计划自行 Docker 化，接入方式为「BFF → 用户自建紫微斗数容器（REST 排盘接口）」，待容器就绪后补全 adapter 字段映射与降级策略。
- 确定后补全各 adapter 字段映射与降级策略，并汇总成 `API.md` 落盘。
