# NAS Panel

轻量化家庭 NAS 服务门户，集中展示设备状态、影视、下载、游戏和音乐，提供统一登录与服务管理。

## 功能

- NAS 资源监控、Docker 状态、天气及实时更新
- Jellyfin、qBittorrent、Aria2、ES-DE、webMusic 和 OpenSubsonic 集成
- 服务发现、账号绑定、自定义布局
- OIDC 单点登录、多用户隔离与权限管理

## Docker Compose

支持 Linux amd64 / arm64，需安装 Docker Engine 和 Docker Compose V2。

### 整合版（推荐）

NAS Panel、Authelia 和 HAProxy 内置于一个容器。修改管理员邮箱及初始密码（至少 16 字符），在内网 DNS 中将两个主机名指向 NAS。

```yaml
services:
  nas-panel:
    image: ghcr.io/strange-dragon/nas-panel:latest
    restart: unless-stopped
    ports:
      - "443:443"
    volumes:
      - ./data:/data
    environment:
      AUTH_HOST: &auth_host "auth.home.arpa"
      PANEL_HOST: &panel_host "panel.home.arpa"
      INITIAL_ADMIN_EMAIL: ""
      INITIAL_ADMIN_PASSWORD: ""  # Compose: use $$ for a literal $
      TLS_MODE: "local"          # local or external
    extra_hosts:
      *auth_host : 127.0.0.1
      *panel_host : 127.0.0.1
    sysctls:
      net.ipv4.ip_unprivileged_port_start: "443"
    security_opt:
      - no-new-privileges:true
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE, FOWNER, SETUID, SETGID, KILL]
```

```bash
docker compose up -d
```

在客户端信任自动生成的 `./data/ca.pem`，访问 `https://panel.home.arpa`，用 `admin` 和初始密码登录。首次登录后可清空初始密码再重建容器；数据和密钥会持久保存。注册双重认证的通知可在可信终端查看：

```bash
docker compose exec nas-panel cat /data/identity/notification.txt
```

内网不需要开放公网端口。如果使用自己的 HTTPS 证书，将 `TLS_MODE` 改为 `external`，证书链和私钥合并放在 `./data/certs/hosts.pem`，私有 CA 公钥可放在 `./data/certs/ca.pem`。需要 Nginx 外部反代时，使用自己的两个域名并保持 HTTPS 地址一致；同机 Nginx 可将端口映射改为 `127.0.0.1:8443:443`。

[compose.integrated.yaml](compose.integrated.yaml)

### 纯净版

仅 NAS Panel，适合已配置 OIDC 身份提供商和 HTTPS 反向代理的用户。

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

分别生成两个随机密钥，填写 Compose 中的认证参数：

```bash
openssl rand -hex 32
openssl rand -hex 32
```

```bash
docker compose up -d
```

[compose.yaml](compose.yaml) · [Authelia 配置](deploy/authelia/README.md)

### 更新

```bash
docker compose pull
docker compose up -d
```

### 可选参数

| 变量 | 默认值 | 说明 |
|---|---|---|
| `WEATHER_ENABLE` | `1` | 天气 |
| `UPDATES_ENABLE` | `1` | 更新提示 |
| `METRICS_HISTORY_ENABLE` | `1` | 资源历史 |
| `ESDE_ROOT` | 空 | ES-DE 容器内目录 |
| `DOCKER_SNAPSHOT_FILE` | 空 | Docker 只读清单 |
| `HOST_METRICS_FILE` | 空 | 宿主指标快照 |

## 手动安装

Linux、Python 3.11+、Node.js 20+。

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

设置纯净版的 OIDC 与密钥环境变量后启动：

```bash
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8788
```
