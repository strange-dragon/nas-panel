# NAS Panel

NAS Panel 是一个面向家庭 NAS 的统一服务门户，提供统一登录、服务关联、状态摘要和可扩展的卡片式界面。

## 功能

- NAS 主机状态、存储、网络和系统更新摘要
- Jellyfin 影视、qBittorrent/Aria2 下载、ES-DE 游戏库、OpenSubsonic/webMusic 音乐摘要
- 服务中心：发现、登记、健康检查、权限管理和凭据配置
- Docker 项目、容器和已发布 TCP 端口的只读清单
- Docker WebUI 地址模板，减少首次关联时的重复输入
- OIDC 登录、多用户隔离、管理员与成员权限
- WebSocket 实时更新，断线自动降级为轮询
- SQLite 数据存储、服务凭据加密、布局版本控制和备份校验
- React + TypeScript 前端、FastAPI 后端，适合单机 NAS 部署

Docker 清单默认关闭。启用后仍是只读采集，管理员必须手动确认服务关联，不会自动扫描网络、注册服务或修改代理配置。

## 系统要求

### 手动安装

- Linux
- Python 3.11 或更高版本
- Node.js 20 或更高版本（仅构建前端时需要）
- 一个可用的 OIDC Provider（生产环境建议使用 Authelia）
- 生产环境建议通过 HTTPS 反向代理访问

### Docker 安装

- Docker Engine
- Docker Compose v2

## 手动安装

### 1. 获取代码

```bash
git clone https://github.com/strange-dragon/nas-panel.git
cd nas-panel
```

### 2. 安装后端

```bash
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

编辑 `server/.env`，至少配置：

```dotenv
OIDC_ISSUER_URL=https://auth.example.com
OIDC_CLIENT_ID=nas-panel
OIDC_CLIENT_SECRET=修改为你的客户端密钥
OIDC_REDIRECT_URI=https://panel.example.com/api/auth/callback
PANEL_PUBLIC_ORIGIN=https://panel.example.com
SESSION_SECRET=随机生成的长密钥
SERVICE_ENCRYPTION_KEY=随机生成的长密钥
OIDC_ADMIN_GROUPS=nas-admins
```

生产环境不要使用示例密钥。可以使用项目提供的初始化工具生成认证所需的配置和密钥：

```bash
cd deploy/authelia
./init.sh auth.example.com panel.example.com
```

然后把生成的 Panel 环境变量合并到 `server/.env`。详细的 OIDC Provider 配置请参考 [Authelia 配置说明](deploy/authelia/README.md)。

### 3. 构建前端

```bash
cd ../../web
npm install
npm run build
```

构建完成后，前端文件位于 `web/dist`。

### 4. 启动

```bash
cd ../server
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8788
```

浏览器访问：

```
http://<NAS-IP>:8788/
```

生产环境请通过 HTTPS 反向代理暴露服务，并确保代理支持 WebSocket Upgrade。

## Docker Compose 安装

下面的 Compose 文件使用官方发布的多架构镜像，适合直接部署。将内容保存为 `compose.yml`：

```yaml
services:
  nas-panel:
    image: ghcr.io/strange-dragon/nas-panel:latest
    pull_policy: always
    restart: unless-stopped
    ports:
      - "8788:8788"
    env_file:
      - .env
    volumes:
      - nas-panel-data:/app/server/data
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL

volumes:
  nas-panel-data:
```

在同一目录创建 `.env`，至少填写：

```dotenv
APP_ENV=production
PORT=8788
OIDC_ISSUER_URL=https://auth.example.com
OIDC_CLIENT_ID=nas-panel
OIDC_CLIENT_SECRET=修改为你的客户端密钥
OIDC_REDIRECT_URI=https://panel.example.com/api/auth/callback
PANEL_PUBLIC_ORIGIN=https://panel.example.com
SESSION_SECRET=随机生成的长密钥
SERVICE_ENCRYPTION_KEY=随机生成的长密钥
OIDC_ADMIN_GROUPS=nas-admins
DOCKER_SOCK=
DOCKER_SNAPSHOT_FILE=
DOCKER_WEBUI_HOST=
DOCKER_WEBUI_SCHEME=https
```

启动或更新：

```bash
docker compose pull
docker compose up -d
docker compose ps
```

查看日志：

```bash
docker compose logs -f nas-panel
```

健康检查：

```bash
curl http://127.0.0.1:8788/api/ready
```

更新到最新镜像：

```bash
docker compose pull nas-panel
docker compose up -d --no-deps nas-panel
```

如果需要固定版本，可将镜像改为对应的 `sha-<commit>` 标签。数据保存在命名卷 `nas-panel-data` 中，删除容器不会删除该卷。

## Docker 只读清单

默认不采集 Docker 信息。需要关联已有 Docker 项目时，可选择以下方式：

1. 使用只读快照文件，在 `DOCKER_SNAPSHOT_FILE` 中填写快照路径。
2. 明确配置 `DOCKER_SOCK` 使用 Docker Socket。Socket 具有较高权限，仅建议在可信主机上启用。
3. 配置 WebUI 预填模板：

```dotenv
DOCKER_WEBUI_HOST=nas.local
DOCKER_WEBUI_SCHEME=https
```

选择已发布端口后，面板会预填主机和协议；管理员仍需检查地址并手动确认关联。IPv6 主机请使用方括号格式，例如 `[fd00::2]`。模板不包含端口或路径。

## 服务接入

服务中心支持管理员登记和管理已有服务：

- Jellyfin：当前账号的影视摘要和受保护图片
- qBittorrent：速度和任务摘要
- Aria2：只读下载任务摘要
- OpenSubsonic：最近专辑和播放状态
- webMusic：当前曲目、播放状态和队列摘要
- ES-DE：游戏库、最近游玩和封面
- Docker：容器状态和已发布端口

服务凭据默认按用户隔离保存；只有明确选择共享模式时才使用共享账号。面板不会把上游密码、Token 或 Cookie 返回给浏览器。

## 数据与备份

- SQLite 数据位于 `server/data` 或 Docker 命名卷中。
- 请同时备份数据库、用户数据、环境变量和密钥。
- 可使用备份工具创建并校验备份：

```bash
python3 server/tools/panel_backup.py create \
  --db server/data/auth.sqlite3 \
  --data-dir server/data \
  --env-file server/.env \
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

前端开发：

```bash
cd web
npm install
npm run dev
```

生产构建：

```bash
npm run build
```

## 许可证

本项目当前未声明开源许可证。除非仓库另有明确授权，请不要将代码用于再发布或商业分发。
