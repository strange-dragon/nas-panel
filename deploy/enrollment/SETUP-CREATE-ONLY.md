# 创建专用 Compose 容器：严格第一阶段候选（默认不启用）

这是 SETUP-PLAN.md 后续的最小可选工具，**未完成真实 Compose/Docker 验收前不要用于生产执行**。它只创建审核范围中当前缺失的专用容器，保留同一 CID 的已有角色，不启动、不停止、不更新、不删除、不重载任何容器；不新建网络、卷，不 pull/build，不运行 runtime-seed、enroll、公开/私网 admission，不改变用户数据库或现有 Compose。当前真实测试仅模拟 Docker reader/mutator、真实本地 durable journal 和文件；没有验证真实 Docker Compose 的 canonical model 字段/Created 元数据。

## 支持范围（有意收窄）

- root 已完成只读 setup-plan，且完整根输入、目录、文件、当前同一已审核物理网络均有效。只适用新、独立、单个 webMusic 的受管 profile；已有共享代理/IdP、不明状态或其它应用拒绝。已有 Panel 必须真实非 root running、已按正常管理员流程关联准确服务 ID/config revision/base URL、已有正确 profile 配置；没有它不能输出可 seed 的 policy。不会启动刚创建的 Panel 来绕过这点。若现有服务迁移 HTTP→relay 地址，仍需真实管理员明确重置、用户重绑；不复制密文/Token。直接 HTTPS 上游必须已存在；缺失 native AOT 角色仅可在批准 relay profile 用明确原版入口。
- 每个项目只有一份 root/0600 literal JSON，顶层恰为 name/services/networks；服务名恰为审核的角色。不得有 include/extends/env_file、环境插值（含美元符号）、profiles、extra services、build、depends_on、links、volumes_from、自定义 hook/healthcheck 或任意命令。existing Panel 的真实 Compose 最终配置需已审核，工具不会改 env；自定义旧堆栈不满足本子集就保持原状，根以后提供结构化迁移。
- 每个网是已经存在且精确 IPAM/peer 的 external network；只有明确固定 IPv4、已审核 app egress 才有 gw_priority=1。没有 implicit default/new network。只有 explicit 已存在 bind sources，long syntax bind.create_host_path:false，无 named volumes；审核 Docker image Config.Volumes，任何未被显式 bind 覆盖的声明都拒绝（防自动匿名卷）。数据卷保留。新增 native AOT 固定 /data（RW）和 /music；HAProxy 和 IdP 只有审核的专用挂载；Panel 无 root controls；所有 mount/安全/role 程序检查承接 setup-plan。
- 缺失角色的 JSON 必须使用**immutable** image content ID（sha256:...，与实际 local image ID 相同）或 name@sha256:digest，不接受可被重新 tag 的 latest。已存在角色可使用原 latest，但此次不重建/更新。将来 root setup generator 可自动填已观察 digest，而不要求用户手抄。缺失角色 pull_policy:never、restart:"no"、准确非特权配置（专用 root edge/IdP 仅按已审核进程运行），防止此阶段被 restart policy 自动启动。等确切 seed/运行证明后再由另外审核的 boot/upgrade 方案选择持久启动。
- HAProxy entrypoint=["haproxy"]、完整固定受管 master-worker command；Authelia entrypoint=["authelia"]、--config /run/nas-managed/current/configuration.json；新增 relay AOT entrypoint=["/app/ypm_server"]、command=[]、YPM_HOST=审核 app 管理 IP、YPM_PORT="7654"、YPM_DATA_DIR="/data"、YPM_MUSIC_DIR="/music"。Panel 已有码启动配置和 root setup 生成的 bridge/OIDC 范围匹配，literal gateway secret 两侧一致；实际运行握手仍由原 proof 验证。没有其他 native/API 任意环境变更。

## 只读再审核 canonical model

源 JSON 先做全字段白名单检查，再调用固定本机 Docker CLI：用批准的 project/file/directory、--env-file /dev/null（避免默认 .env），读取 compose config --format json，根私有内存中规范化并与源已审核语义相等；额外/改变的 env、端口、挂载、网、命令、image 等直接拒绝。再核对 compose config --hash=* 与现有角色的 config-hash/inspect 及实际挂载，固定项目中只要有未知容器也拒绝。Compose config/hash 可能因实际版本/规范化差异拒绝，此候选不猜测兼容或放宽安全。使用既有 Docker 封装的有界输出，过大模型拒绝。没有输出原始 effective Compose/环境（即使其中有共享 secret）；审阅文件只持有 SHA/固定角色信息。

~~~sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_setup_create.py create-plan /root/nasp-review/plan.json --setup-plan-sha256 <setup-plan-sha256> --output /root/nasp-review/create-plan.json
~~~

这是新的明确变更范围摘要，包含原计划、复查实际身份、项目 SHA、每役 config hash、镜像 volume 声明、准确缺失角色列表。标准输出 NOT_APPLIED、create_plan_sha256、缺失角色，不发授权。只需 root 审核这一个 create-plan digest，不逐角色手工复制 CID。若任何预期/源/运行状态已变化，重新做只读计划；本工具默认不执行任何 mutation。

## 精确 root 授权后仅 create（不会 start）

~~~sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_setup_create.py create-only /root/nasp-review/create-plan.json --approve-sha256 <exact-create-plan-sha256> --confirm-create-stopped --output /root/nasp-review/reviewed-policy.json --review-output /root/nasp-review/created-review.json
~~~

输出路径须 root 0700 目录下新文件，0600，不覆盖现有不同内容。执行中沿用根状态目录 lock 的独占 flock（但不创建/打开 authority SQLite），反复比较 root 文件摘要/actual identities/effective model，写入 root durable setup-create-v1.json。每项目唯一 mutator 为：

~~~sh
docker compose [固定 project、file、directory、env-file] create --pull never --no-build --no-recreate [明确的本项目缺失角色名]
~~~

不会传依赖、强制重建或移除 orphan 的选项。Docker 的 create/no-recreate 语义及 config canonical model 可参阅 [官方 create 文档](https://docs.docker.com/reference/cli/docker/compose/create/) 和 [官方 config 文档](https://docs.docker.com/reference/cli/docker/compose/config/)。实际工具不在 shell 拼用户输入，CLI 固定本机 daemon。调用前 durable intent，调用后真正读回实际容器 CID/image/config hashes、Created 状态/PID0、预期/实际网络/权限/掛载，已有 role 必须 unchanged。新的和已有网络不得有未知 peers。全部确认再用 prepare-created 重验并输出精确 policy，标 NOT_APPLIED、runtime_proved=false、authorization_issued=false。若根管理员以后实际 seed/start，仍必须做生产 running pinned/TLS/native/private/public gate 证明；这不是正向授权。

任何 timeout/中断/CLI不明/身份或 config/CID 变化，停止后续项目，持久 blocked 或未完成 intent，**不**再次 create、stop/start、remove/pull/recreate、清理或推测操作结果。实际启动意外发生也不会擅自停它，只阻塞/报告。存在任何旧 setup-create-v1.json 立即拒绝另一 mutation；操作员在已知实际状态下明确核对，不能删除 ledger 来重试。若全部创建已验证但最后私有输出失败，保留 terminal prepared_not_applied 以及已验证角色、policy SHA，可由 root 按已有只读 prepare-created 重新核验，不需要再 create。root 对账后复审 policy 才走下一步；existing SSO authority/selector/active head 永不接管。

此工具依赖 root 独占受信的维护期，其他 Docker 写入者不应并行替换 root-reviewed files/network 或创建同名服务。不可变镜像、no-recreate、精确已审服务名单和事后实证降低并发误更新；不能承诺恶意 root 不会改变配置。不是通用迁移器，不能直接作用于真实未知共享 Compose/IdP/HAProxy。全宿主网段冲突、现有非受管迁移、完整 root 一键安装、同部署开机恢复和升级 lineage 仍需后续实证，不应为方便扩大信任。
