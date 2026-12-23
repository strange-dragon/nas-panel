# 宿主只读安装计划（候选，默认关闭）

此工具仅为**全新、已经审核的专用单 webMusic 受管部署**整理角色/网络/源文件的计划和待 seed 的 policy，减少手工抄 CID、image ID、网络 ID、Panel 实例 ID/版本。它不是迁移器或安装器，不调用 Docker create/start/recreate/reload/stop/pull，不写 Panel DB 或现有 Compose，不开启 public SSO 或私网 connector，不启动常驻程序。只由 root 在受信安装树运行，Panel 页面没有权限。输出 NOT_APPLIED、runtime_proved=false、authorization_issued=false。当前候选已进行本地测试，真实 Docker 的 Created 字段和完整启动验收另行完成，不能用于自动生产启用。

仅支持已审核专用直接 HTTPS、或审核的同一 HAProxy 私网 TLS relay（最后一跳隔离 HTTP），始终单个 webMusic。正在运行的 HAProxy/Authelia、已有 authority/selector/短租约、共享配置或未知角色直接拒绝；保持原生入口，不覆盖现有配置。qBittorrent 原版适配器等其他应用不在此 profile。

## 1. Root 审核精确输入

在 root 自己的 0700 目录保存 0600 JSON（例如 /root/nasp-review/request.json，绝对路径）。选择确切 Compose project/service、已批准本机 Linux amd64 image ref、Compose 文件与项目路径。填审核过的固定私网地址/网络子网/网关（不用 Docker ID）。确保与现 LAN/Docker 网不冲突；本候选验证所提名网络 IPAM、peer，尚不负责全宿主子网冲突检查/地址分配。deployment/candidate_id 可为 null，由 plan 一次生成。Panel 必须实际普通 OIDC 登录并用现有页面关联真实服务；本工具不制造管理身份。

下面是 relay 的**结构示例**，不可以原样用于真实 NAS。角色均为专用 Compose 服务；无额外常驻容器。Compose 文件和父目录归 root，模式 0600 或 0644；不得使用可写工作目录或 Panel 路径。各输入文件 root/0600，CA/叶证书与 Lua/LPeg 来源独立审核。

~~~json
{
  "version": 1,
  "profile": "edge_private_tls_to_http",
  "deployment": null,
  "panel_uid": 10001,
  "panel_origin": "https://panel.example.test",
  "issuer_origin": "https://auth.example.test",
  "admin_groups": ["admin"],
  "candidate": {
    "candidate_id": null,
    "public_url": "https://music.example.test",
    "allowed_groups": ["admin", "family"],
    "upstream_tls_name": "private-music.example.test",
    "native_port": 7654,
    "native_version": "3.1.1-web"
  },
  "networks": {
    "identity": {"name":"nasp-identity","subnet":"172.23.10.0/24","gateway":"172.23.10.1"},
    "app": {"name":"nasp-native","subnet":"172.23.20.0/24","gateway":"172.23.20.1"},
    "egress": {"name":"nasp-egress","subnet":"172.23.30.0/24","gateway":"172.23.30.1"}
  },
  "roles": {
    "haproxy": {
      "compose_project":"nasp-managed","compose_service":"haproxy",
      "compose_files":["/root/nasp-managed/compose.json"],"working_dir":"/root/nasp-managed",
      "image_ref":"nasp-reviewed-haproxy:local",
      "addresses":{"identity":"172.23.10.2","app":"172.23.20.2"}
    },
    "authelia": {
      "compose_project":"nasp-managed","compose_service":"authelia",
      "compose_files":["/root/nasp-managed/compose.json"],"working_dir":"/root/nasp-managed",
      "image_ref":"authelia/authelia:latest",
      "addresses":{"identity":"172.23.10.3"}
    },
    "panel": {
      "compose_project":"nasp-managed","compose_service":"nas-panel",
      "compose_files":["/root/nasp-managed/compose.json"],"working_dir":"/root/nasp-managed",
      "image_ref":"ghcr.io/strange-dragon/nas-panel:latest",
      "addresses":{"identity":"172.23.10.4"}
    },
    "webmusic": {
      "compose_project":"nasp-managed","compose_service":"webmusic",
      "compose_files":["/root/nasp-managed/compose.json"],"working_dir":"/root/nasp-managed",
      "image_ref":"ghcr.io/strange-dragon/webmusic:latest",
      "addresses":{"app":"172.23.20.3","egress":"172.23.30.2"}
    }
  },
  "files": {
    "idp_base":"/root/nasp-managed/idp-base.json",
    "public_cert":"/root/nasp-managed/public.pem",
    "upstream_cert":"/root/nasp-managed/relay.pem",
    "auth-request.lua":"/root/nasp-managed/auth-request.lua",
    "http.lua":"/root/nasp-managed/http.lua",
    "lpeg.so":"/root/nasp-managed/lpeg.so",
    "upstream-ca.pem":"/root/nasp-managed/upstream-ca.pem"
  },
  "idp_data_dir":"/root/nasp-managed/idp-data"
}
~~~

- 不需要独立在线音乐出口网时删 egress 及 webMusic 对应地址。直接 HTTPS profile 改为 direct_https，只保留 identity network、四个角色各一个该网固定 IPv4，native_port 为实际 HTTPS 上游端口、native_version 为 null、upstream_cert 为独立审核的上游叶证书 PEM，无 relay cert mount。
- IdP base 必须为真实受管完整 JSON，保留 OIDC、users/MFA、storage/secret，default deny、只有 exact issuer deny、专用 nas_panel_identity cookie、file backend 在 /config。共享 access rules/未知模板拒绝，不自动迁移。
- native_version 是审核预期字符串，实际 native 版本仍需运行验证。上游叶文件在本工具中实际解析日期/双 SAN 并取 DER SHA，非运行中的 TLS 链证明。公开叶覆盖三个审核域（允许匹配的单层 wildcard）。私钥不得送进 Panel。
- 已有角色审核 Compose labels 与指定文件/目录、actual image ID、程序、网络端点、权限、端口和挂载。HAProxy/IdP 只容许其精确专用挂载，未知配置拒绝。Panel 拒绝 Docker/socket/私有账本/代码覆盖；relay 禁止额外网络、native published ports/NET_RAW 或 NET_ADMIN。挂载源不得经 symlink。真实 listener/routing/process incarnation/auth 由既有运行 proof 再核对。

## 2. 只读计划

~~~sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_setup.py setup-plan /root/nasp-review/request.json --output /root/nasp-review/plan.json
~~~

记录 plan_sha256。私有计划只有 root 审核输入、文件摘要、已观察的 image/daemon/role/network 身份和最小 Panel 关联元数据。标准输出只给摘要、角色/网状态和关联状态，不显示密码、Token、邮箱清单、原始 Compose/IdP 内容。输出父目录 root/0700，文件 0600，不覆盖不同计划；缺失角色/网显示 not_created，不伪造新 CID，运行中 edge/IdP、共享配置或未知 peers 拒绝。SHA 是内容摘要而非授权令牌。

对已运行精确非 root Panel，只查询指定真实 public_url 对应 webMusic 服务的一行 id、config revision、name、adapter、内部/公开地址（内部地址仅比较匹配）、visibility、groups、credential_mode；固定 SQL mode=ro/query_only，不选凭据列。未运行/未关联显示 admin_association_required。原 HTTP 地址与 relay 不同显示 address_change_requires_explicit_reset_and_rebind；现有 admin 正常页面显式改地址会清旧 Token/绑定，每个人需要一次重绑，然后重新生成/审核计划。绝不隐式执行重置或复制密文。

## 3. Created 元数据复核（仍非安装）

管理员另行审核并完成专用 Compose create、静态网络、runtime-init、准确 root 输入文件安装、真实 Panel admin 关联之后才调用。推荐顺序：普通 OIDC 登录真实关联 → 审核 profile → create 精确 roles（不先启动 edge/IdP）→ 此复核 → root 审核完整 policy → 原 runtime-seed → 原 CID start → 正常 running pinned/TLS/native/gate proof → 原 enroll / auto opt-in。不可为通过它停止或重建未知现存服务。

~~~sh
sudo /opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_setup.py prepare-created /root/nasp-review/plan.json --plan-sha256 <exact-plan-sha256> --output /root/nasp-review/reviewed-policy.json --review-output /root/nasp-review/created-review.json
~~~

再次验证同一计划 SHA、root 文件、image IDs、网 IDs/IPAM/peer、已有 exact CID/config/mount/readback、固定程序/用户/权限、当前关联 ID/revision。先前没有的 role 必须唯一匹配已审核 image/Compose/网络请求/严格结构；已有 role/网的 ID 变化拒绝。批检查前后复读关键事实，漂移拒绝。edge/IdP 必须 Created/PID0、未启动；Panel 必须实际运行且正常关联。Created 仅查 inspect 的明确静态 IPAMConfig 请求，actual IP 可为空、不声称实测；network peer 可未出现。Running role 与网络侧实际 IP 必须匹配。root runtime dirs/input bytes/投影目录权限也要匹配。

输出 reviewed-policy.json 供 root 私有审核，created-review.json 记录实际/预期、exact plan/policy SHA，均 0600、不覆盖不同内容。使用现有 renderer 仅在内存 SQLite 生成 generation0 closed 计划验证；不执行 seed、enroll、安装、重载、用户或租约动作，仍为 NOT_APPLIED。真实启动后必须经过实际运行 preflight、same-origin TLS/IdP/native/kernel/private/public gate 独立证据，此文件不可替代。

## 后续实际自动安装未完成前提

setup-plan 固定 root Compose 文件摘要和具体期望，不执行或解析任意配置的 effective merge/include/extends/环境插值/外部 secret/volumes，不分配网段和安装证书。因此不能仅凭此摘要就安全自动 create/start：后续需要可审核生成且验证的专用 effective Compose、全宿主网段冲突检查、真实 Created 字段 CI 对照、root durable setup job/mutation 意图、受控 CA 信任及真 prepare-created→seed→start→pinned。只读阶段可重新观察，但任何原身份/文件/实例变化需重新审核。不开额外常驻，不给 Panel Docker socket 或私有文件。开机恢复/升级要各自保留原 durable lineage/HWM，不能清账本。
