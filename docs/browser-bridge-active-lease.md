# 浏览器桥接：已生效授权的只读投影

此接口只读取宿主已经验证生效的路由；不写配置、不重载代理，也不把页面提案当作授权。默认不启用。已有静态部署无需更改。仅在已有独立运行时核验与发布器的部署中，同时配置原有网关身份、HTTPS、精确可信代理以及 `NASP_BRIDGE_ENABLED=1`、`NASP_BRIDGE_ACTIVE_DEPLOYMENT=<32 位小写十六进制部署 ID>`；动态模式与旧的两项静态服务/版本清单互斥。

- 宿主在自己独占的 tmpfs 目录中通过同目录原子替换发布 `active.json`。该目录作为**独立只读挂载**映射到非 root Panel 的固定路径 `/run/nas-panel-active`，不能只绑定文件，也不能把可写操作目录、宿主控制入口或 Docker socket 给 Panel。宿主不能复用已经签发的代际；建议 Panel 丢弃所有 capabilities，启用 no-new-privileges。
- JSON 默认严格匹配下列 schema 2 结构，不接受额外/重复字段。服务 ID 是 32 位小写十六进制；最多 32 项；空对象即全部撤权。时间为整数 Unix 秒，租约最长 60 秒；文件不超过 32 KiB。整数计数在 1 至 2⁵³−1。部署 ID 必须精确一致。
- 每次发布（含续租）递增 `generation`。连续保留同一授权可以沿用其 `grant_epoch`；新增、撤销后重新授予、策略变更时，新 epoch 取新授权首次发布的 generation。发布者必须持久化高水位；无法证明持久状态、时钟或当前运行状态时停止续租。读侧仅保留进程内高水位，旧进程的票据、会话不能带到新进程。
- 示例字段（不是可用授权文件）：
  `{"schema":2,"deployment":"<ID>","generation":17,"issued_at":12345,"expires_at":12390,"services":{"<service ID>":{"config_revision":3,"grant_epoch":14,"binding_sha256":"<64 hex>","qbit_version":null,"edge_groups":["admins","family"]}}}`。
- 摘要为以下数组的 UTF-8 紧凑 JSON（无 ASCII 转义，无空格）SHA-256 小写十六进制：`["nas-panel-bridge-binding-v1", PANEL_PUBLIC_ORIGIN, id, config_revision, adapter_id, base_url, public_url, visibility, sorted(unique(allowed_groups)), credential_mode, qbit_version]`。使用后端注册表原值，不用页面 URL、个人凭据修订号或提案中的自报值。webMusic 对应 null；qBittorrent 要求经核对的稳定版本、管理用户和本人明确绑定。采集器共享凭据不得代替浏览器绑定。
- 缺失、过期、同代际不同内容、来源不可信或回退时拒绝，不继续使用上次成功读取值。管理页仅报告 active / inactive / unknown；展示状态不是授权。动态配置不影响本人本地解绑，也不代表第三方原生会话已随面板撤销。

## 审批组边界（schema 2）

- 正向租约每个服务包含已由宿主当前实际代次审核的 edge_groups（1～16 个排序、去重的组名），与当前注册表可见性、原始 ACL 和实际 OIDC 管理员组上限共同核对。申请收窄后，即便服务仍符合原可见性，收窄掉的用户也不会在注册表获得自动登录入口，不能查看/绑定该浏览器账号、签发/兑换启动票或使用旧桥接会话。只允许当前确切组集合内的已验证 Panel 会话用户；不依据浏览器自报组名，也不省略 Authelia 每次实际认证。管理员也必须满足已批准身份组。qBittorrent 的动态授权只允许实际管理员组。
- 组变化是授权范围变化，须新 grant_epoch；正常续租保留完全相同组集合，不允许同代际或同 epoch 修改组。个人采集 Token 变化仍不会改变服务配置修订或全家授权。本人本地解绑、Panel 注销和撤权始终独立。活动页全局只读状态不披露组或用户成员清单；原始组标签仅位于宿主投影，不透出普通服务 API。
- 新生产发行器、受管自动配置与 Panel 默认只读 schema 2。历史隔离机制如必须读取旧 schema 1，必须同时指定动态部署并显式添加 NASP_BRIDGE_ACTIVE_LEGACY_V1=1；此模式只读旧 schema 1，不能读取新 schema 2，不可用于新生产发行器。不得作为新租约失效的静默回退。升级应先撤回旧活动租约、停止续租，再协调升级宿主和 Panel；新生产发行器拒绝延续旧 schema 1 的 grant_epoch，需按实际运行证明重新开启并取得新代际。
