# NAS Panel · 项目台账

> 唯一进度台账。每项完成立即更新；收尾追加当日日志。
> **主交付（新）**：`web/`（Vite+React+TS 前端）+ `server/`（FastAPI 后端），数据通道默认 WS 实时。
> 历史交付：`nas-panel-framework.html`（单文件 SPA，file:// 可跑，版式基线已迁入 web/）
> 规范：`CARD-SPEC.md`　启动/接入说明：`README.md`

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
