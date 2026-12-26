# 高级部署与维护

以下内容为可选配置，普通用户从 [README 安装示例](../README.md) 开始即可。

## 服务级认证预览（HAProxy + Authelia）

**部署方式：** 普通 Compose 安装或升级不会创建、启动或启用单点登录网关。全新的专用单 webMusic 受管环境可按[安装规划](../deploy/enrollment/SETUP-PLAN.md)、[只创建缺失容器](../deploy/enrollment/SETUP-CREATE-ONLY.md)、[审核后闭合启动](../deploy/enrollment/SETUP-START-CLOSED.md)进行；启动不等于授权。专用双应用环境可按[双应用受管配置与自动应用](../deploy/enrollment/DUAL-CLOSED-CANDIDATE.md)由宿主管理员明确启用；预先允许重新接入的已审核实例，在退役并核实关闭后可从页面再次申请。不自动迁移普通 YAML Compose、共享网关或已有身份库；专用安装助手需要审核实际的字面 JSON Compose 文件和独占拓扑，不可用导出的 JSON 冒充原运行配置。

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

Docker 清单默认关闭。首次部署不用开启：管理员登录后在“系统设置”中打开“Docker 只读快照”并填写面板容器内的绝对路径即可。快照文件所在目录必须以只读方式挂载；面板只读取有限大小、有限容器数的快照，不会写 Docker。

也可以在 Compose 的 `environment` 中添加这些部署默认值（以下以环境变量格式表示）：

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

SQLite 数据位于 `server/data` 或 Docker 命名卷中。若密钥直接写在 Compose 中，请妥善备份 Compose 文件，并仅在运行下述备份工具时将实际变量另存至权限受限的环境变量文件。请同时备份数据库、用户数据、实际使用的环境变量文件和密钥。备份工具不会从当前进程自动导出变量；如果启动时使用 `export`，请先把相同内容保存为权限受限的环境变量文件，再传给 `--env-file`。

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
npm ci
npm run dev
npm run build
```

