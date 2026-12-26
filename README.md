# NAS Panel

面向家庭 NAS 的统一服务门户。通过一套卡片式界面查看设备状态、管理服务入口，并连接已有的影音、下载、游戏和音乐服务。

- 主机、存储、网络、Docker 容器状态及天气
- Jellyfin、qBittorrent、Aria2、ES-DE、webMusic 和 OpenSubsonic 集成
- 服务发现、健康检查、账号绑定、布局配置及实时更新
- OIDC 登录、多用户数据隔离、角色权限及凭据加密

## 镜像版本

| 镜像 | 适用场景 |
|---|---|
| `ghcr.io/strange-dragon/nas-panel:latest` | **整合版（推荐）**：使用一体化 Compose，自动部署 NAS Panel、Authelia、HAProxy |
| `ghcr.io/strange-dragon/nas-panel:clear-latest` | **纯净版**：仅 NAS Panel，没有一体化初始化组件，接入已有认证服务和反向代理 |

两种镜像均支持 Linux amd64 / arm64。整合版仍通过 Compose 分别运行 Authelia 和 HAProxy 官方镜像，并不把三个常驻进程放在同一容器里。

## 整合版安装（推荐）

一个 Compose 同时启动 NAS Panel、Authelia 和 HAProxy。初始化容器只运行一次，自动生成身份服务配置、OIDC 客户端、签名密钥、会话密钥、凭据加密密钥和管理员密码摘要；不需要单独安装认证服务、下载配置模板或创建 .env。

开始前准备：

- Linux Docker Engine、Docker Compose V2；宿主机 443 端口可使用。
- 两个指向 NAS 的 HTTPS 域名，例如 `auth.example.com`、`panel.example.com`。请使用真实域名，设置可用的内网/公网 DNS。
- 一份覆盖两个域名的、浏览器及容器信任的 TLS 证书（完整证书链与私钥合并为 `./certs/hosts.pem`；支持通配符证书）。不自动签发证书，也不会关闭 TLS 校验。
- 首次管理员邮箱和独立强密码（至少 16 字符）。

将 [compose.integrated.yaml](compose.integrated.yaml) 复制到独立的 Compose 项目目录并保存为 `compose.yaml`。只改开头两个域名与初始化账号设置；证书按上面的路径放好。

```yaml
# Set the two HTTPS names, initial admin email/password, and mount a PEM
# containing a certificate chain and private key covering both names.
x-auth-host: &auth-host "auth.example.com"
x-panel-host: &panel-host "panel.example.com"

services:
  bootstrap:
    image: ghcr.io/strange-dragon/nas-panel:latest
    user: "0:0"
    command: ["python", "-m", "app.integrated_bootstrap", "init"]
    restart: "no"
    healthcheck:
      disable: true
    network_mode: none
    environment:
      AUTH_HOST: *auth-host
      PANEL_HOST: *panel-host
      INITIAL_ADMIN_EMAIL: ""
      INITIAL_ADMIN_PASSWORD: ""  # Compose: use $$ for each literal $ in the password
    volumes:
      - integrated-identity:/auth-config
      - integrated-panel-config:/panel-config
      - integrated-proxy:/proxy-config
      - type: bind
        source: ./certs/hosts.pem
        target: /input/hosts.pem
        read_only: true
        bind:
          create_host_path: false
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE, FOWNER]

  authelia:
    image: authelia/authelia:latest
    user: "10002:10002"
    restart: unless-stopped
    depends_on:
      bootstrap:
        condition: service_completed_successfully
    environment:
      X_AUTHELIA_CONFIG_FILTERS: template
    volumes:
      - integrated-identity:/config
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]

  nas-panel:
    image: ghcr.io/strange-dragon/nas-panel:latest
    restart: unless-stopped
    command: ["python", "-m", "app.integrated_bootstrap", "serve"]
    depends_on:
      bootstrap:
        condition: service_completed_successfully
    volumes:
      - integrated-panel-data:/app/server/data
      - integrated-panel-config:/panel-config:ro
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]

  haproxy:
    image: haproxy:3.2-trixie
    user: "10003:10003"
    restart: unless-stopped
    command: ["haproxy", "-W", "-db", "-f", "/proxy/haproxy.cfg"]
    depends_on:
      bootstrap:
        condition: service_completed_successfully
      authelia:
        condition: service_started
      nas-panel:
        condition: service_started
    ports:
      - "443:443"
    volumes:
      - integrated-proxy:/proxy:ro
    networks:
      default:
        aliases:
          - *auth-host
          - *panel-host
    sysctls:
      net.ipv4.ip_unprivileged_port_start: "443"
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]

volumes:
  integrated-identity:
  integrated-panel-config:
  integrated-panel-data:
  integrated-proxy:
```

```bash
docker compose up -d
docker compose ps -a
```

初始化容器 `bootstrap` 正常完成后应显示退出码 0，其余三个容器保持运行。打开面板域名，通过 Authelia 使用用户名 `admin` 与初始密码登录。密码中的每个字面 `$` 在 Compose 中须写为 `$$`，避免被 Compose 当成变量；实际登录密码仍是原值。初次注册 TOTP 时，默认使用 Authelia 文件通知；如需读取验证码/注册链接，在自己的可信终端执行：

```bash
docker compose exec -T authelia cat /config/notification.txt
```

登录后从 Compose 清除 `INITIAL_ADMIN_PASSWORD`，再运行 `docker compose up -d`。已有的账号、数据库和所有密钥不会重新生成。不要公开 Compose 文件或验证码；请备份四个命名卷与证书。

升级：

```bash
docker compose pull
docker compose up -d
```

证书续期：替换 `./certs/hosts.pem` 后执行 `docker compose run --rm --no-deps bootstrap`，再执行 `docker compose restart haproxy`。一旦已经初始化，域名必须与原配置一致；如果需要更换域名或恢复已有身份数据，请先备份并进行专门迁移，不要删除卷重新初始化。

### 仅内网 / 后续对外访问

仅局域网使用时不需要开放任何公网端口。选择两个稳定的 HTTPS 主机名，在路由器、本地 DNS 或受管客户端 hosts 中将它们解析到 NAS 的局域网地址；不必将它们公开解析至公网。Authelia 的安全会话需要 HTTPS，不支持把裸内网 IP 的普通 HTTP 地址当作登录入口。推荐使用自己已有域名的子域名（可用 DNS-01 申请证书，不需要开放 HTTP/HTTPS 公网入站端口）。

也可采用可信私有 CA：证书必须覆盖两个主机名，客户端浏览器应信任该 CA。Panel 容器也必须信任它，否则不能访问 OIDC Discovery。将包含系统公共根证书和私有 CA 公钥的 CA bundle 保存为 `./certs/ca-bundle.pem`（只包含证书，不包含私钥），在原 Compose 的 `nas-panel` 服务中加入 `environment: { SSL_CERT_FILE: /etc/nas-panel/ca-bundle.pem }`，并在该服务已有的 `volumes` 列表末尾添加 `- ./certs/ca-bundle.pem:/etc/nas-panel/ca-bundle.pem:ro`，保持原有数据卷不变。不要通过关闭 TLS 验证处理证书错误。

后续如要使用已有 Nginx 对外反向代理，保持原来的 `https://auth.域名` 和 `https://panel.域名`，通过 split DNS 使内网直连、外网走 Nginx；两个域名均须可访问并转发至一体化 HAProxy，保留原 Host、TLS SNI 并验证上游证书，支持 WebSocket。若 Nginx 与 HAProxy 在同一台主机，可将 HAProxy 的宿主机映射改为 `127.0.0.1:8443:443`，由宿主机 Nginx 统一监听 443 并代理两个域名；面板和认证的正式 URL 仍是 HTTPS 默认端口。无需重新生成账号或密钥。

> 一体化安装仅自动部署核心身份服务和门户的原生 OIDC；第三方服务是否支持无感登录仍取决于具体应用与适配方式。现有第三方 SSO 网关配置不会自动迁移或启用。若已有 Authelia/HAProxy，建议使用下面的独立部署，避免重复运行服务或占用 443 端口。

## 纯净版安装（已有 OIDC / 反向代理）

支持 Linux `amd64` / `arm64`，需要 Docker Engine 和 Docker Compose V2。适用于已经运行 Authelia + HAProxy 或其他兼容 OIDC 身份提供商及 HTTPS 反向代理的用户。

安装顺序：先部署身份服务、创建管理员及 OIDC 客户端，再准备 HTTPS 反向代理，然后安装 NAS Panel。没有现成身份服务且希望分开安装时，参考 [Authelia + HAProxy 指南](deploy/authelia/README.md)。

将下面完整配置复制为 `compose.yaml`，**不需要克隆仓库、不需要构建镜像，也不需要另建 .env 文件**。独立部署的现成文件：[compose.yaml](compose.yaml)。已有的独立部署只需将原来的镜像标签由 `latest` 改为 `clear-latest`，保留 Compose 项目名、数据卷、OIDC 配置以及原有会话和凭据加密密钥，再执行更新命令。已使用一体化部署的用户继续使用 `latest`，不要直接用纯净版替换其初始化容器。

NAS Panel 使用外部 OIDC 登录。配置已有身份提供商（例如 Authelia）与 HTTPS 反向代理后，填写示例中对应的地址、客户端密钥和管理员组即可。两段随机密钥各生成一次并妥善保存（不要公开包含密钥的 Compose 文件）：

```bash
openssl rand -hex 32
openssl rand -hex 32
```

```yaml
services:
  nas-panel:
    image: ghcr.io/strange-dragon/nas-panel:clear-latest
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
