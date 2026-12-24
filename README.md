# NAS Panel

NAS Panel 是面向家庭 NAS 的统一服务门户，提供统一登录、服务关联、状态摘要和卡片式界面。

## 功能

- NAS 主机状态、存储、网络和系统更新摘要
- Jellyfin 影视、qBittorrent/Aria2 下载、ES-DE 游戏库、OpenSubsonic/webMusic 音乐摘要
- 服务中心：发现、登记、健康检查、权限管理和凭据配置
- Docker 项目、容器和已发布 TCP 端口的只读清单
- 管理员设置页可热应用天气、ES-DE 游戏目录和 Docker 快照选项；认证密钥仍由部署环境管理
- Docker WebUI 地址预填，减少首次关联输入
- OIDC 登录、多用户隔离、管理员与成员权限
- WebSocket 实时更新，断线自动降级为轮询
- SQLite 数据存储、凭据加密、布局版本控制和备份校验

Docker 清单默认关闭。启用后仍是只读采集，管理员必须手动确认服务关联，不会自动扫描网络、注册服务或修改代理配置。

## 系统要求

手动安装需要 Linux、Python 3.11+；构建前端需要 Node.js 20+。

Docker 安装需要 Docker Engine 和 Docker Compose v2.24.4 或更高版本。

## 手动安装

### 1. 获取代码和安装依赖

```bash
git clone https://github.com/strange-dragon/nas-panel.git
cd nas-panel/server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd ../web
npm install
npm run build
```

### 2. 启动

不配置任何环境变量也可以启动面板。首次启动默认监听 `8788`：

```bash
cd ../server
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8788
```

浏览器访问 `http://<NAS-IP>:8788/`。

生产环境请通过 HTTPS 反向代理访问，并配置 OIDC。可以在启动前用环境变量覆盖默认值，不需要手动创建配置文件：

```bash
export OIDC_ISSUER_URL=https://auth.example.com
export OIDC_CLIENT_ID=nas-panel
export OIDC_CLIENT_SECRET='你的客户端密钥'
export OIDC_REDIRECT_URI=https://panel.example.com/api/auth/callback
export PANEL_PUBLIC_ORIGIN=https://panel.example.com
export SESSION_SECRET='至少32字节的随机值'
export SERVICE_ENCRYPTION_KEY='用于凭据加密的随机值'
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8788
```

OIDC 未配置时面板可以启动，但登录和受保护业务接口不会启用。生产环境建议使用 Authelia 或其他兼容 OIDC 的身份提供商。

### 首次启动检查

首次启动不需要先创建 `.env`，但这只代表进程可以启动，并不代表面板已经可登录。打开页面会显示“面板尚未完成配置”，在第一次登录前必须设置：

- `OIDC_ISSUER_URL`、`OIDC_CLIENT_ID`、`OIDC_CLIENT_SECRET`
- `OIDC_REDIRECT_URI` 与 `PANEL_PUBLIC_ORIGIN`，两者必须使用相同的 HTTPS 主机
- `SESSION_SECRET`（至少 32 字节随机值）

登录成功后，天气、ES-DE 根目录、Docker 只读快照等非敏感选项可直接在“系统设置”修改，不需要重启。保存服务账号或 Token 前，还必须设置 `SERVICE_ENCRYPTION_KEY`。该密钥和会话密钥不会在面板中显示或修改。


## Docker Compose 安装

下面的 Compose 可以直接复制运行，无需先创建 `.env`：

```yaml
services:
  nas-panel:
    image: ghcr.io/strange-dragon/nas-panel:latest
    restart: unless-stopped
    env_file:
      - path: .env
        required: false
    ports:
      - "${PANEL_PORT:-8788}:8788"
    volumes:
      - nas-panel-data:/app/server/data
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL

volumes:
  nas-panel-data:
```

启动：

```bash
docker compose up -d
docker compose ps
```

查看日志和进程状态：

```bash
docker compose logs -f nas-panel
curl http://127.0.0.1:${PANEL_PORT:-8788}/api/health
```

### 可选变量

Compose 会自动读取同目录的 `.env` 作为变量覆盖；不需要修改 Compose 文件。

| 变量 | 默认值 | 使用场景 |
|---|---|---|
| `PANEL_PORT` | `8788` | 修改面板宿主机端口 |
| `OIDC_ISSUER_URL` | 空 | 首次登录必须设置 OIDC 身份提供商 |
| `OIDC_CLIENT_ID` | 空 | 首次登录必须设置 OIDC 客户端 ID |
| `OIDC_CLIENT_SECRET` | 空 | 首次登录必须设置 OIDC 客户端密钥 |
| `OIDC_REDIRECT_URI` | 空 | 首次登录必须设置回调地址 |
| `PANEL_PUBLIC_ORIGIN` | 空 | 首次登录必须与 `OIDC_REDIRECT_URI` 使用相同 HTTPS 主机 |
| `OIDC_ADMIN_GROUPS` | 空（初始化工具生成 `nas-admins`） | 必须配置身份提供商中真实存在的管理员组，多个组用逗号分隔 |
| `SESSION_SECRET` | 空 | 登录前必须设置随机长密钥 |
| `SERVICE_ENCRYPTION_KEY` | 空 | 保存服务凭据前必须设置随机长密钥 |
| `DOCKER_SNAPSHOT_FILE` | 空 | 可选部署默认值；也可在管理员设置页填写只读快照路径 |
| `DOCKER_SNAPSHOT_ENABLE` | 跟随快照路径 | 可选部署默认开关；设置页可随时关闭 |
| `HOST_METRICS_FILE` | 空 | 可选，现有宿主清单 timer 的[只读宿主指标快照](docs/host-metrics.md) |
| `ESDE_ROOT` | 空 | 可选部署默认值；也可在管理员设置页填写 ES-DE 根目录 |
| `DOCKER_SOCK` | 空 | 高级扩展：需额外挂载 Socket，不建议开启 |
| `DOCKER_WEBUI_HOST` | 空 | 关联表单的部署默认值，可在面板中覆盖 |
| `DOCKER_WEBUI_SCHEME` | `https` | 关联表单的部署默认值，可在面板中覆盖 |
| `WEATHER_ENABLE` | `1` | 设置为 `0` 关闭天气 |
| `UPDATES_ENABLE` | `1` | 设置为 `0` 关闭系统更新提示 |
| `METRICS_HISTORY_ENABLE` | `1` | 每分钟记录 CPU 和下载速率，保留七天；可在管理员设置中关闭 |

### 生产环境

生产部署至少通过同目录 `.env` 覆盖 OIDC 和密钥：

```dotenv
OIDC_ISSUER_URL=https://auth.example.com
OIDC_CLIENT_ID=nas-panel
OIDC_CLIENT_SECRET=修改为你的客户端密钥
OIDC_REDIRECT_URI=https://panel.example.com/api/auth/callback
PANEL_PUBLIC_ORIGIN=https://panel.example.com
OIDC_ADMIN_GROUPS=nas-admins
SESSION_SECRET=随机生成的长密钥
SERVICE_ENCRYPTION_KEY=随机生成的长密钥
```

然后执行：

```bash
docker compose pull
docker compose up -d
```

更新到最新镜像：

```bash
docker compose pull nas-panel
docker compose up -d --no-deps nas-panel
```

数据保存在命名卷 `nas-panel-data` 中，删除容器不会删除数据卷。

## OIDC 配置

生产环境需要一个 OIDC Provider。使用 Authelia 时，可以先运行项目提供的初始化工具：

```bash
cd deploy/authelia
./init.sh auth.example.com panel.example.com
```

将生成的客户端配置作为 Compose 可选变量传入。Authelia 初始化工具生成 `OIDC_ADMIN_GROUPS=nas-admins`；手动配置时必须填写身份提供商中实际存在的管理员组，不能省略。

生产环境必须使用 HTTPS。浏览器回调地址必须精确为：

```text
https://panel.example.com/api/auth/callback
```

## 服务级认证预览（HAProxy + Authelia）

**部署方式：** 普通 Compose 安装或升级不会创建、启动或启用单点登录网关。全新的专用单 webMusic 受管环境可按[安装规划](deploy/enrollment/SETUP-PLAN.md)、[只创建缺失容器](deploy/enrollment/SETUP-CREATE-ONLY.md)、[审核后闭合启动](deploy/enrollment/SETUP-START-CLOSED.md)进行；启动不等于授权。专用双应用环境可按[双应用受管配置与自动应用](deploy/enrollment/DUAL-CLOSED-CANDIDATE.md)由宿主管理员明确启用；预先允许重新接入的已审核实例，在退役并核实关闭后可从页面再次申请。不自动迁移普通 YAML Compose、共享网关或已有身份库；专用安装助手需要审核实际的字面 JSON Compose 文件和独占拓扑，不可用导出的 JSON 冒充原运行配置。

以下是独立的旧版配置预览/手动重载路径，仍然保留：

服务详情中的“生成预览”以及管理员批量预览只生成可审查的配置片段，不会写入外部 HAProxy/Authelia 配置、下载 Lua 文件、执行 reload，或伪造第三方身份提供商已经完成免登录。接口响应中的 `required_runtime` 是部署清单，始终包含 `applied: false`：

- `required_files`：需要由部署管理员提供的文件。ForwardAuth/trusted proxy/local 模式所需 Lua 文件标记为 `repository_owned: false`，路径使用 `<deployment>` 占位符；
- `mounts`：只读挂载源和目标占位符；
- `haproxy` / `authelia`：最低运行能力和外部配置依赖；
- `reload`：仅供人工审查的校验、重载命令，不会由面板执行。

请先提供并挂载部署环境依赖，替换占位符并完成 HAProxy/Authelia 配置审查，再由部署管理员手动校验和重载。OIDC 模式仍要求按应用文档填写回调地址与 Authelia Secret Hash。面板不会把不存在于仓库的 Lua 路径当作已经安装的文件。

### 管理员显式部署 bundle（可选）

默认仍是 dry-run。若希望由管理员在面板中写入**已明确挂载**的配置目录，必须同时设置：

```dotenv
SSO_DEPLOYMENT_ROOT=/etc/nas-panel/sso-bundle
SSO_APPLY_ENABLED=1
```

挂载目录必须由部署者预先创建，并包含内容为 `NAS_PANEL_SSO_BUNDLE_V1` 的
`.nas-panel-deployment-bundle`、`version: 1` 的 `bundle.json`，以及三个目标类型：
`haproxy_frontend`、`haproxy_backends`、`authelia`。目标文件需包含各自唯一的一对固定标记：

- `# NAS_PANEL_MANAGED_HAPROXY_FRONTEND_BEGIN/END`
- `# NAS_PANEL_MANAGED_HAPROXY_BACKENDS_BEGIN/END`
- `# NAS_PANEL_MANAGED_AUTHELIA_BEGIN/END`

面板只会在这些标记之间生成候选内容；路径必须位于挂载根目录内、不是符号链接或全局可写文件。
选择 `forward_auth`、`trusted_proxy` 或 `local` 时，还必须在根目录下提供非空的
`haproxy-lua/http.lua` 和 `haproxy-lua/auth-request.lua`，并在 HAProxy 配置中显式加载它们；
面板不会下载或生成这些第三方运行时文件。并在写入前完成结构检查和 SHA-256 竞态检查。管理员先调用 preflight（默认只读），确认返回的
`ready` 后，再显式调用 apply 并提交 `confirm=APPLY`。apply 会在根目录的
`.nas-panel-backups/` 生成备份；任何写入失败都会尽力回滚。面板不会写 Docker Socket、
创建 OIDC/Authelia 账号、下载 Lua 文件或执行 reload，成功后仍需按返回的固定命令人工校验和重载。

## Docker 只读清单

Docker 清单默认关闭。首次部署无需创建 `.env`：管理员登录后在“系统设置”中打开“Docker 只读快照”并填写面板容器内的绝对路径即可。快照文件所在目录必须以只读方式挂载；面板只读取有限大小、有限容器数的快照，不会写 Docker。

也可以用环境变量提供部署默认值：

```dotenv
DOCKER_SNAPSHOT_ENABLE=1
DOCKER_SNAPSHOT_FILE=/path/to/docker-snapshot.json
```

也可以明确配置 Docker Socket，但 Socket 具有较高权限，仅建议在可信主机上启用：

```dotenv
DOCKER_SOCK=/var/run/docker.sock
```

为了减少首次关联时的输入，可设置 WebUI 预填模板：

```dotenv
DOCKER_WEBUI_HOST=nas.local
DOCKER_WEBUI_SCHEME=https
```

选择已发布端口后，面板会预填主机和协议；管理员仍需检查地址并手动确认关联。IPv6 主机请使用 `[fd00::2]` 格式。模板不包含端口或路径。


## ES-DE 游戏库

ES-DE 是可选集成。管理员登录后在“系统设置”填写面板容器内的 ES-DE 根目录（绝对路径），保存后下一次采集会使用新路径。目录只读扫描 `gamelists` 和封面，不会修改游戏文件。

## 服务接入

服务中心支持管理员登记和管理已有服务：

- Jellyfin：当前账号的影视摘要和受保护图片
- qBittorrent：速度和任务摘要
- Aria2：只读下载任务摘要
- OpenSubsonic：最近专辑和播放状态
- webMusic：当前曲目、播放状态、队列及曲库；默认只读，使用已验证账号与对应的显式控制授权后，按上游能力提供播放、切歌、音量、队列、点播及本地收藏等操作。
- ES-DE：游戏库、最近游玩和封面
- Docker：容器状态和已发布端口

服务凭据默认按用户隔离保存；只有明确选择共享模式时才使用共享账号。面板不会把上游密码、Token 或 Cookie 返回给浏览器。


## 恢复运行时设置

在“系统设置 → 运行时设置”中点击“恢复部署默认值”，可以清除面板数据库中保存的天气、ES-DE 和 Docker 快照覆盖，回到环境变量默认值；不会删除服务、布局或账号。

## 数据与备份

SQLite 数据位于 `server/data` 或 Docker 命名卷中。请同时备份数据库、用户数据、实际使用的环境变量文件和密钥。备份工具不会从当前进程自动导出变量；如果启动时使用 `export`，请先把相同内容保存为权限受限的环境变量文件，再传给 `--env-file`。

```bash
python3 server/tools/panel_backup.py create \
  --db server/data/auth.sqlite3 \
  --data-dir server/data \
  --env-file /path/to/panel.env \
  --output /path/to/backup

python3 server/tools/panel_backup.py verify /path/to/backup
```

备份文件可能包含密钥和加密配置，请存放在受限目录，不要提交到 Git 或公开分享。

## 开发与测试

后端测试：

```bash
cd server
python -m unittest discover -s tests -v
```

前端开发和构建：

```bash
cd web
npm install
npm run dev
npm run build
```

## 许可证

本项目当前未声明开源许可证。除非仓库另有明确授权，请不要将代码用于再发布或商业分发。

> `/api/health` 只检查进程存活，不需要登录或数据库；`/api/ready` 检查 OIDC 与数据库是否就绪。
