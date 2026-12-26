# Docker 项目与端口：只读清单接口（v1 / v2）

默认不读取 Docker。如果部署环境已有能定期生成下列脱敏 JSON 的可信采集源，可将**仅含该文件的专用目录**只读挂入 Panel，并将 `DOCKER_SNAPSHOT_FILE` 设为容器内文件的绝对路径。宿主端用临时文件再原子替换，不要给 Panel 写权限。挂目录而不是单个文件，才能读到替换后的版本。无需上传文件、改面板数据库或手动导入。不要挂宿主根目录、Docker socket、Compose 项目目录或实际配置文件。

Linux 主机 没有现成发布者时，可按[仓库提供的可选采集模板](../deploy/docker-inventory/README.md)一次设置；它在宿主机定时更新，Panel 只读。

Panel 本身**只读取**，不创建清单、不安装采集器或宿主任务；若部署中尚无兼容的自动数据源，仅设置路径并不能完成自动发现。两个配置都为空时保持关闭；文件模式优先于显式 `DOCKER_SOCK`，读取失败也绝不会改走 socket。保留原有主动配置的直接 socket 模式不代表建议开启它。

合成示例（示意格式，时间必须由采集源生成）：

```json
{
  "schema_version": 1,
  "sampled_at": "2026-01-01T12:00:00Z",
  "truncated": false,
  "containers": [
    {"name":"example-player-1","project":"example","service":"player","state":"running",
     "ports":[{"host_port":7654,"container_port":80,"protocol":"tcp","binding":"any"}]}
  ]
}
```

- 使用 UTF-8；字段严格按示例，不要加入镜像、凭据、容器环境、原始 IP 或网络地址、标签全集、路径、统计原文。文件最大 4 MiB，最多 200 个容器，每个最多 128 个已发布 TCP 映射。源截断时必须标记 `truncated: true`。建议每分钟生成一次；超过 180 秒返回过期，未来超过 30 秒视为不可用。读文件须为普通文件，不接受文件符号链接。目录仅可信发布者可写。
- `name` 唯一；项目/服务字段未知用 null，未关联项目不能指定服务；名称仅 ASCII 字母、数字及后续的点/短线/下划线，1–128 字符。`state` 为 running 或 stopped。端口是 1–65535 整数；`binding` 仅 any、loopback、specific，表示通配、本机回环、特定地址，同一容器中映射不重复。没有端口时给空数组。无法取得运行状态时不要发布空快照作为成功结果。
- 管理员打开服务中心的「Docker 项目与端口」时自动读取；只展示运行中的 Compose 容器或已发布端口。不探测局域网，不自动把任意 TCP 口当成 WebUI，不注册或修改服务。v1 无镜像识别信息，只支持手工关联。v2 在每条记录上增加严格的 `hint` 字段，未识别或显式关闭时为 `null`；命中时仅携带已知适配器代号 `adapter` 和该应用端口的唯一通配宿主端口 `ipv4` / `ipv6` / `hostname`，不能确定时为 `null`。不会上传镜像名、原始标签或地址。管理员在服务中心预览并明确确认后才会创建服务。
- 已配置 Docker 服务实例沿用原有权限与采样缓存读取清单。项目/容器计数仅从完整清单计算；有效完整空清单才会报告零。CPU、内存未采集；不可用、过期或截断时不会显示虚构总数。连接检查在此模式下仅验证清单可读且新鲜，不证明 Docker daemon 可以访问。

### 无标签识别范围

在已有 Jellyfin、qBittorrent、webMusic 规则之外，以下签名同时用于运行中容器的直读和 v2 快照。识别是建议，不证明连通或已登录；需管理员复核实际宿主映射再确认。快照模式先升级 Panel，再把同一版本的 `docker_hints.py` 安装到宿主采集器。

| 服务 | 识别依据 | 确认后用途 |
|---|---|---|
| Aria2 | [SuperNG6](https://github.com/SuperNG6/docker-aria2) 的 `superng6/aria2`、`ghcr.io/superng6/aria2`，或 [`p3terx/aria2-pro`](https://github.com/P3TERX/Aria2-Pro-Docker/blob/master/docker-compose.yml)，且已发布容器 TCP 6800 | 服务端使用 RPC；不会将 RPC、BT 端口或 AriaNg 网页推断为彼此。需在服务中验证 RPC Secret；需要浏览器入口时另填 WebUI 地址。 |
| Dockcg | [官方 Compose](https://github.com/strange-dragon/dockcg/blob/master/compose.yaml) 使用 `ghcr.io/strange-dragon/dockcg` + TCP 5001 | 已有 Web 管理界面入口，不提供容器控制或自动登录。 |
| metaX | [官方 Compose](https://github.com/strange-dragon/metaX/blob/main/docker-compose.yml) 的本地 `metax-backend`，且 [Dockerfile](https://github.com/strange-dragon/metaX/blob/main/Dockerfile) 的 OCI source 标签精确匹配和 TCP 18080 已发布 | 仅管理员后端身份检测，不产生浏览器入口。 |

仅发布 WebUI、非标准容器内端口、重命名或未知镜像不会按端口猜测；可用显式标签或手动关联。端口采用已发布的宿主端口，不猜容器 IP。来源标签只在采集时比较，绝不导出。

### 候选关联与非标准端口

候选不会创建服务、修改已有服务或授予访问权限。管理员预览时，依次核对显式 `nas-panel.service-id`、已记录的容器标识、Compose 项目与服务标识、同一适配器的完整地址。高优先级命中不受服务排列顺序影响；身份冲突、类型不符或过期的显式 ID 均停止关联。请更正标签后重新扫描，不要拿其他服务的地址或凭据代替。

对于已识别的 qBittorrent 镜像，非默认内部端口只说明产品类型，不足以确定 WebUI。管理员应在预览中填写 Panel 可达的 WebUI 地址，或在 Compose 中显式声明应用端口；不要使用 BT 端口。没有配置可用的 NAS 主机名时同样由管理员填写地址，不会猜测容器 IP。

只读采集器仅在需要上述扩展字段时输出 v4，其余仍使用 v2/v3。v4 仅增添受限的应用端口、需填写地址标记或服务 ID 的摘要/无效标记，不包含原始标签、Token 或完整 URL。先更新 Panel，再更新宿主采集器及随附的 `docker_hints.py`。旧采集器没有记录的显式身份不能由旧快照恢复。


启用可选容器指标时，采集源按完整有效容器 ID 排序，每个 60 秒窗口只采一组至多 8 个运行容器；稳定清单连续的 ceil(运行容器数/8) 个窗口覆盖全部。快照只保留当前有效数值，未轮到或采样失败明确显示未知。旧直连模式按 15 秒窗口分别在当前首页预览与全列表的实际返回范围内轮换，不查询不返回的条目。时间跳跃、清单变化及未运行的采集窗口可能延后覆盖；不存在额外后台任务或持久游标。
