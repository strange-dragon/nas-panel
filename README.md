# NAS Panel

面向家庭 NAS 的统一服务门户。通过一套卡片式界面查看设备状态、管理服务入口，并连接已有的影音、下载、游戏和音乐服务。

- 主机、存储、网络、Docker 容器状态及天气
- Jellyfin、qBittorrent、Aria2、ES-DE、webMusic 和 OpenSubsonic 集成
- 服务发现、健康检查、账号绑定、布局配置及实时更新
- OIDC 登录、多用户数据隔离、角色权限及凭据加密

## 安装顺序（首次部署必读）

NAS Panel 的登录依赖 OIDC 身份提供商，**必须先准备好认证服务，才能正常登录和配置面板**。推荐使用 Authelia + HAProxy：

1. **部署 Authelia**：按 [Authelia 安装指南](deploy/authelia/README.md) 初始化配置，创建管理员账号、用户组与 NAS Panel OIDC 客户端，启动身份服务。
2. **配置 HAProxy**：为认证服务与 NAS Panel 准备 HTTPS 域名、证书和反向代理路由。认证服务应先能通过 HTTPS 访问；面板路由在面板启动后验证。
3. **安装 NAS Panel**：复制下方 Compose，填入第 1 步获得的 OIDC 客户端信息和密钥，然后启动面板。
4. **首次登录**：访问面板 HTTPS 域名，用 Authelia 账号登录，在服务中心关联已有的 NAS 应用。

已经有可用的 OIDC 身份提供商和 HTTPS 反向代理的用户，可直接从第 3 步开始，无需重复安装 Authelia 或 HAProxy。

## Docker Compose 安装（推荐）

支持 Linux `amd64` / `arm64`，需要 Docker Engine 和 Docker Compose V2。

将下面完整配置复制为 `compose.yaml`，**不需要克隆仓库、不需要构建镜像，也不需要另建 .env 文件**。现成文件也可直接下载：[compose.yaml](compose.yaml)。

NAS Panel 使用外部 OIDC 登录。配置已有身份提供商（例如 Authelia）与 HTTPS 反向代理后，填写示例中对应的地址、客户端密钥和管理员组即可。两段随机密钥各生成一次并妥善保存（不要公开包含密钥的 Compose 文件）：

```bash
openssl rand -hex 32
openssl rand -hex 32
```

```yaml
services:
  nas-panel:
    image: ghcr.io/strange-dragon/nas-panel:latest
    restart: unless-stopped
    ports:
      - "8788:8788"
    volumes:
      - nas-panel-data:/app/server/data
    environment:
      OIDC_ISSUER_URL: ""              # 例如 https://auth.example.com
      OIDC_CLIENT_ID: "nas-panel"
      OIDC_CLIENT_SECRET: ""           # 身份提供商分配的客户端密钥
      OIDC_REDIRECT_URI: ""            # 例如 https://panel.example.com/api/auth/callback
      OIDC_ADMIN_GROUPS: "nas-admins"  # 身份提供商中的实际管理员组
      SESSION_SECRET: ""              # 独立生成的随机密钥
      SERVICE_ENCRYPTION_KEY: ""      # 另一段独立的随机密钥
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
```

面板默认端口为 `8788`。启动后可在内网访问 `http://NAS的IP:8788` 检查启动状态，**正式登录和使用请通过配置的 HTTPS 域名**。如果上述 OIDC 和密钥字段留空，容器仍然能启动，但只能看到未配置提示，不能登录；不存在默认共享账号和密码。

### 登录与反向代理

- 在身份提供商创建机密 OIDC 客户端，允许 `openid,profile,email,groups` scope，签名算法使用 RS256 等受支持算法，Token 认证方式默认 `client_secret_basic`。
- 回调 URI 精确填写 `https://panel.example.com/api/auth/callback`（替换为实际域名）；管理员组必须由身份提供商实际返回。
- 将面板 HTTPS 域名反向代理至 NAS 的 8788 端口，转发 WebSocket，不能在面板原生 OIDC 回调前叠加 ForwardAuth。不要把内部 HTTP 端口直接暴露到公网。
- 尚未部署身份提供商的用户，可参考 [Authelia + HAProxy 安装配置](deploy/authelia/README.md)。该配置是单独的认证服务，不会由面板容器自动创建。

### 配置参数

必需的登录参数已直接列在 Compose 的 `environment` 中。其余选项按需追加，不必全部填写。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PANEL_PUBLIC_ORIGIN` | 从回调地址自动推导 | 面板 HTTPS 根地址 |
| `OIDC_POST_LOGOUT_REDIRECT_URI` | 面板根地址 | 如身份提供商要求，可注册对应登出回跳地址 |
| `WEATHER_ENABLE` | `1` | 天气 |
| `UPDATES_ENABLE` | `1` | 系统更新提示 |
| `METRICS_HISTORY_ENABLE` | `1` | 七天资源历史 |
| `ESDE_ROOT` | 空 | ES-DE 容器内路径，需挂载并在设置中启用 |
| `DOCKER_SNAPSHOT_FILE` | 空 | 容器内只读 Docker 清单文件 |
| `DOCKER_SNAPSHOT_ENABLE` | 跟随快照路径 | Docker 清单开关 |
| `HOST_METRICS_FILE` | 空 | 只读宿主指标快照 |
| `DOCKER_WEBUI_HOST` | 空 | WebUI 地址预填主机 |
| `DOCKER_WEBUI_SCHEME` | 空 | 可选预填协议 `http` 或 `https` |

修改宿主机端口时仅调整 `ports` 左侧，例如 `"8888:8788"`。天气、ES-DE 和 Docker 清单等普通选项可登录后在系统设置中管理；Docker 清单和 ES-DE 均需按实际部署提供只读挂载，不默认开放 Docker Socket。

数据保存在命名卷 `nas-panel-data` 中，不会随容器重建丢失。优先使用该卷，避免新建宿主目录时遇到非 root 容器写入权限问题。如需改为 `./data:/app/server/data`，请先创建并将该目录交给容器用户 `10001:10001`。已有部署请保留原数据卷（及其 Compose 项目名）、OIDC 配置与密钥，不要重新生成加密密钥或删除卷。

### 更新

```bash
docker compose pull
docker compose up -d
```

### 状态检查

```bash
docker compose ps
docker compose logs --tail=100 nas-panel
```

`/api/health` 检查进程存活，`/api/ready` 检查本地登录配置和数据库就绪（不代表真实 OIDC 登录成功）。

## 手动安装

需要 Linux、Python 3.11+ 和 Node.js 20+。

```bash
git clone https://github.com/strange-dragon/nas-panel.git
cd nas-panel/server
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd ../web
npm ci
npm run build
cd ../server
```

将上方 Compose 中的 OIDC 和密钥配置填到以下命令，同样只需生成一次密钥并保留原值：

```bash
export OIDC_ISSUER_URL='https://auth.example.com'
export OIDC_CLIENT_ID='nas-panel'
export OIDC_CLIENT_SECRET='填写实际客户端密钥'
export OIDC_REDIRECT_URI='https://panel.example.com/api/auth/callback'
export OIDC_ADMIN_GROUPS='nas-admins'
export SESSION_SECRET='填写已生成的第一段密钥'
export SERVICE_ENCRYPTION_KEY='填写已生成的第二段密钥'
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8788
```

正式访问同样需要 HTTPS 和 OIDC。

## 其他安装配置

- [Docker 清单、宿主监控](docs/docker-snapshot.md) · [宿主指标](docs/host-metrics.md)
- [ES-DE 游戏库设置](docs/esde-settings.md)
- [高级部署、服务级 SSO 与数据备份](docs/deployment-advanced.md)

## 许可证

本项目当前未声明开源许可证。
