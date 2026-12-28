# 自动读取宿主机 Docker 清单（可选）

适用：使用 systemd 的 Linux（含 CachyOS）、系统级 Docker（`docker.service`、`/run/docker.sock`）、已含 v2/v3 清单读取器的 Panel（先升级 Panel，再升级采集器）。不支持 rootless / 远程 Engine。默认不安装、不采集。启用后不需要逐项目填写 Compose 路径或手工导入文件。

### 一次设置

1. 在 NAS 上从本仓库根目录运行以下命令。专用账号不供登录；只有采集服务临时获授 Docker 组权限，**不要**把 Panel 加入 Docker 组。使用系统自带 Python 3.9+、systemd 和账号管理工具，不安装 pip 包或镜像。若主机已有同名账号/组，先确认确为此模板专用。

```sh
getent group nas-panel-inventory >/dev/null || sudo groupadd --system nas-panel-inventory
id nas-panel-inventory >/dev/null 2>&1 || sudo useradd --system --no-create-home --home-dir /nonexistent --shell /usr/bin/nologin --gid nas-panel-inventory nas-panel-inventory
sudo install -D -m 0644 deploy/docker-inventory/collect.py /usr/local/lib/nas-panel-inventory/collect.py
sudo install -m 0644 deploy/docker-inventory/host_metrics.py /usr/local/lib/nas-panel-inventory/host_metrics.py
sudo install -m 0644 server/app/collectors/docker_hints.py /usr/local/lib/nas-panel-inventory/docker_hints.py
sudo install -m 0644 deploy/docker-inventory/nas-panel-inventory.service deploy/docker-inventory/nas-panel-inventory.timer /etc/systemd/system/
sudo install -D -m 0644 deploy/docker-inventory/nas-panel-inventory.conf /etc/tmpfiles.d/nas-panel-inventory.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/nas-panel-inventory.conf
sudo systemctl daemon-reload
sudo systemctl enable --now nas-panel-inventory.timer
getent group nas-panel-inventory | cut -d: -f3
```

2. 在 Compose 管理界面将堆栈环境变量 `NAS_PANEL_INVENTORY_GID` 设为上一步输出的组编号。把下面的设置**合并进现有服务**并重新部署，保留原服务名和已有的 `environment`、`volumes` 项。请只读挂载整个清单目录，这样面板才能读到原子替换后的新文件。不要挂载 Docker socket。

```yaml
services:
  nas-panel:
    environment:
      DOCKER_SNAPSHOT_FILE: /run/nas-panel-inventory/inventory.json
      DOCKER_SOCK: 'none'
    group_add:
      - "${NAS_PANEL_INVENTORY_GID:?set NAS_PANEL_INVENTORY_GID in Compose 管理界面}"
    volumes:
      - type: bind
        source: /run/nas-panel-inventory
        target: /run/nas-panel-inventory
        read_only: true
        bind:
          create_host_path: false
```

整合版启动时只为 Panel 子进程保留这里明确授予的清单组。请沿用示例中的容器内目录和文件名，目录必须以只读方式挂载，目录属组需与 `group_add` 中的数字一致，组和其他用户不能有写权限。不要使用 GID 0 或容器内部服务的 10001–10003。更改目录权限、挂载或组后重新创建容器。Authelia 和 HAProxy 不继承清单组。

3. Docker 已启动时，通常 5 秒后有第一份清单，之后每次结束约 60 秒刷新。用 `systemctl list-timers nas-panel-inventory.timer` 和 `stat /run/nas-panel-inventory/inventory.json` 核对刷新，无需打印清单。Docker 停止、不可读或响应失败时不伪造空清单；上次成功样本保留，超过 180 秒由 Panel 判为过期。目录放在 /run（重启清空），由 tmpfiles 在系统启动时预建，oneshot 结束不删目录。Docker 停止时不请求启动它；本模板不添加 Docker unit 启动依赖，也不唤醒休眠机器补采。

### 读取范围

默认每次只向本机 Unix socket 发一个容器列表 GET，请求最多 201 条以判断是否截断；不发 inspect、stats、管理或互联网请求。响应和输出均限 4 MiB，进程限时。输出只有 UTC 时间、版本、截断标记以及最多 200 个容器的名称、Compose 项目/服务名、简化运行状态（非 running 一律记 stopped），以及每个容器最多 128 个去重的已发布 TCP 端口映射（宿主端口、容器端口、绑定范围）。v2 额外导出已识别 WebUI 的适配器代号及唯一通配宿主端口（或 null）。不保存 IP、ID、命令、镜像、路径、环境变量或其他标签。UDP 或未发布端口不会变成 WebUI；端口记录本身不证明它是网页或能从浏览器访问。

### 可选容器资源指标

默认继续输出兼容旧 Panel 的 v2 清单，容器 CPU/内存显示为未采集。升级 Panel 至支持 v3、并安装同版本采集器后，在 NAS 上执行 `sudo systemctl edit nas-panel-inventory.service`，填写：

```ini
[Service]
Environment=NAS_PANEL_INVENTORY_STATS=1
```

保存后 `sudo systemctl daemon-reload`，下一次既有 timer 刷新生效，无需新服务或更高采集频率。按有效运行容器完整 ID 排序，以 60 秒时间窗口轮换，每轮最多对 8 个容器并行发只读双采样 stats GET，共享约 1.8 秒预算；只写 CPU 百分比与内存 MiB，不保存容器 ID、原始统计值或私有字段。使用 Engine 自带双采样而非 one-shot；Docker 未提供有效双 CPU 采样时保持未知，合法零用量显示零，非运行容器和未采集条目也显示未知；稳定清单在连续 ceil(容器数/8) 个窗口内轮到全部，间隔跳过、重启或清单变化可能延后；不记忆上轮数值或补造采样。旧的直连模式同样在 15 秒窗口中轮换，首页在已返回的预览条目内、查看全部在完整有界清单内轮换。不能将缺测当作零。慢或失败的 stats 不应阻止基础清单输出。若不需要资源统计，将变量改为 `0`（回到 v2）。新旧清单格式均支持自动关联；在旧版 Panel 上不要先启用 v3。

首页仍只展示小样本；点「查看全部」后管理员按需读取当前已授权实例的最多 200 条清单，支持搜索和分页，已截断清单明确提示。不在常规实时推送中追加全列表或增加轮询。

源列表本身可能携带其他元数据，程序只在内存中过滤，不落盘或打印原始响应。Docker 组权限通常等同宿主 root：**采集程序和 unit 必须由可信管理员控制**；只读快照并不使 Docker socket 变成只读。清单仍包含内部服务名称和端口，不要公开目录。容器使用 user namespace remapping 时需要按本机映射提供等效只读权限，不要把目录改成所有人可读。

要停用：先从 Compose 管理界面 的 panel 服务移除上述 `DOCKER_SNAPSHOT_FILE`、`group_add` 和挂载（保持 Docker socket 关闭）并重新部署；再运行 `sudo systemctl disable --now nas-panel-inventory.timer`。这不会停止 Docker 或其他服务；最后一份样本保留到重启。

## 可选 WebUI 标签（仅直接 Socket 发现）

如果启用了旧的 `DOCKER_SOCK` 直连模式，并且容器带有 `nas-panel.enable=true` 与 `nas-panel.port`，还可以显式声明浏览器入口。Panel 只把它显示为管理员注册表单中的**草稿**，不会自动探测、注册、保存或修改 Docker：

```yaml
services:
  music:
    labels:
      nas-panel.enable: "true"
      nas-panel.port: "7654"
      nas-panel.adapter: "webmusic"
      nas-panel.name: "webMusic"
      nas-panel.url: "https://music.example/"
      # 或拆开写：nas-panel.host / nas-panel.scheme / nas-panel.path
```

`nas-panel.url` 及组合标签只接受 `http://` 或 `https://`，拒绝用户名/密码、片段（`#...`）、控制字符和非法端口。快照采集器不会落盘或转发 Docker 标签，v2 仅为无显式 Panel 标签、命中已知镜像和已发布应用 TCP 端口的运行容器生成建议；如果使用反向代理，建议使用显式 URL。标签属于管理员控制的 Compose 文件，启用前请先确认其浏览器可达性。

可选：模板已包含默认不采集的宿主指标钩子。设置 NAS_PANEL_HOST_METRICS=1 才启用[宿主 CPU、内存、独立卷与网络快照](../../docs/host-metrics.md)，独立于 Docker 清单。
