# NAS Panel

NAS Panel 是家庭 NAS 的统一入口。首页展示资源趋势、存储、容器和下载状态。影视、游戏和音乐页分别接入已有的 Jellyfin、ES-DE、webMusic 或 OpenSubsonic 服务。每个账号可以调整卡片布局、收藏入口，管理员可以控制服务的可见范围。

**首次使用推荐整合版。** 面板可独立启动，首次登录后再关联应用。Docker 清单与宿主机指标需单独接入。面板登录后能否直接打开第三方应用，取决于该应用的认证能力和接入配置。

## 选择部署方式

支持 Linux amd64 / arm64，需要 Docker Engine 和 Docker Compose V2。

| 版本 | 适合的环境 | 镜像标签 | 持久化位置 |
| --- | --- | --- | --- |
| [整合版](#整合版) | 家庭内网，单容器内置 Authelia、HAProxy 和面板 | `latest` | 项目下的 `./data` 目录 |
| [纯净版](#纯净版) | 已有 OIDC 身份提供商和 HTTPS 反向代理 | `clear-latest` | Compose 数据卷 `nas-panel-data` |

**Dockge** 中新建一个堆栈，复制所选版本的完整 YAML，填好参数后部署即可。使用命令行时，把所选示例单独保存到新的项目目录，命名为 `compose.yaml`。下文命令均在这个目录中运行。

> 如果直接使用仓库文件，根目录的 [compose.yaml](compose.yaml) 是纯净版。整合版请使用 [compose.integrated.yaml](compose.integrated.yaml)，并在启动、更新和诊断时都指定 `-f compose.integrated.yaml`，例如 `docker compose -f compose.integrated.yaml up -d`。

## 整合版

1. 在内网 DNS 将 `panel.home.arpa` 和 `auth.home.arpa` 指向 NAS 的局域网地址。可换成自己的两个域名，需在首次启动前确定。已有数据不会自动迁移到新域名。
2. 确认 NAS 的 443 端口可用。内网使用无需开放公网端口。
3. 填写有效的管理员邮箱和初始密码。密码至少 16 个字符，最多 128 字节。Compose 中用 `$$` 表示一个字面量 `$`。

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

命令行启动堆栈。

```bash
docker compose up -d
```

默认使用本地证书。将堆栈目录中生成的 **`./data/ca.pem` 公共证书** 导入访问设备的受信任证书库。打开 [面板首页](https://panel.home.arpa)，使用用户名 `admin` 和初始密码登录。使用自定义域名时请替换访问地址。

首次登录成功后，可清空 `INITIAL_ADMIN_PASSWORD` 并重新部署。该变量仅供初始化，后续修改不会重置现有密码。注册双重认证时，可在可信终端查看通知。

```bash
docker compose exec nas-panel cat /data/identity/notification.txt
```

<details>
<summary>已有证书或使用 Nginx 反向代理</summary>

- 将 `TLS_MODE` 设为 `external`，把覆盖两个域名的证书链与私钥合并放在 `./data/certs/hosts.pem`。若使用私有 CA，将公共 CA 证书放在 `./data/certs/ca.pem`。
- 同机 Nginx 可将容器端口映射改为 `127.0.0.1:8443:443`。两个域名对外仍用标准 HTTPS 443，代理到容器的 HTTPS 入口，保留原始 Host，传递对应的 TLS 服务器名，并为面板的 `/api/ws` 启用 WebSocket 转发。

</details>

## 纯净版

先在[身份提供商](deploy/authelia/README.md)注册 OIDC 客户端。登录回调必须与 `OIDC_REDIRECT_URI` 完全一致，例如 `https://panel.example.com/api/auth/callback`。确认管理员所属的组会出现在身份提供商的 `groups` 声明中，并将组名填入 `OIDC_ADMIN_GROUPS`。

分别运行以下两条命令，将输出依次填入 `SESSION_SECRET` 和 `SERVICE_ENCRYPTION_KEY`。保留这两项密钥，更新时无需重新生成。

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

```bash
docker compose up -d
```

将面板的 HTTPS 域名转发到该服务的 HTTP 8788 端口，保留 Host 并支持 `/api/ws` 的 WebSocket 升级。使用注册回调时的面板域名访问。

## 首次登录后

打开 **服务中心 → 添加服务**，填写面板能访问的服务地址，按向导测试连接、设置凭据和可见范围。浏览器访问地址可与面板采集地址不同。服务注册成功后，对应卡片会按当前账号权限读取数据。选择 **编辑面板** 可调整卡片大小、位置和来源。

| 想看到的内容 | 还需要做什么 |
| --- | --- |
| NAS 整机资源、硬盘和网卡 | 默认首页标注「面板运行环境」，仅反映进程可见资源。按[宿主指标说明](docs/host-metrics.md)启用并挂载宿主快照。 |
| Docker 项目、端口与服务建议 | 按 [Linux 清单采集指南](deploy/docker-inventory/README.md)配置只读目录和访问组，或接入[已有清单](docs/docker-snapshot.md)。在服务中心核对候选后再关联。 |
| 影视与下载进度 | 分别关联 Jellyfin、qBittorrent 或 Aria2，检查对应账号凭据。 |
| 游戏库和最近游玩 | 只读挂载 ES-DE 元数据目录，设置 `ESDE_ROOT`，再[配置 ES-DE 实例](docs/esde-settings.md)。 |
| 音乐与播放控制 | 关联 webMusic 或 OpenSubsonic。webMusic 的选曲和随机播放需要[额外的队列接口](docs/webmusic-native-queue.md)。 |
| 本地天气 | 默认位置为深圳。管理员在 **系统设置 → 运行时设置** 中一并修改城市和经纬度。 |

### 可选环境变量

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `WEATHER_ENABLE` | `1` | 天气 |
| `UPDATES_ENABLE` | `1` | 面板环境的软件包更新提示 |
| `METRICS_HISTORY_ENABLE` | `1` | 资源历史 |
| `ESDE_ROOT` | 空 | 容器内的 ES-DE 根目录 |
| `DOCKER_SNAPSHOT_FILE` | 空 | 容器内 Docker 清单文件的绝对路径 |
| `HOST_METRICS_FILE` | 空 | 容器内宿主指标快照文件的绝对路径 |

## 更新与排查

更新前备份当前版本的持久化数据和 Compose 配置。整合版需保留完整的 `./data` 目录，纯净版需保留数据卷和密钥。两个版本使用不同的数据目录，直接切换镜像标签不会迁移数据。

Dockge 中更新当前堆栈，或在原项目目录执行以下命令。

```bash
docker compose pull
docker compose up -d
```

| 现象 | 先检查 |
| --- | --- |
| 容器反复重启 | 运行 `docker compose logs --tail=80 nas-panel`，核对端口、初始参数、证书与原有域名。 |
| 能打开页面，登录跳转失败 | 检查访问设备能否解析并信任两个 HTTPS 域名。纯净版另核对回调地址和组声明。 |
| 登录正常，卡片没有数据 | 在服务中心确认关联、可见范围和凭据。Docker 清单和宿主快照还要检查文件权限及刷新时间。 |

可访问面板域名下的 `/api/health` 检查进程，访问 `/api/ready` 检查本地认证配置及数据库。返回 200 后仍需实际验证登录与上游服务。[健康检查说明](docs/health-checks.md)

## 从源码运行

使用 Linux、Python 3.11+ 和 Node.js 20+。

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

将纯净版的 OIDC 参数和两项密钥写入 `server/.env` 或设为进程环境变量，再从 `server` 目录启动。

```bash
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8788
```
