# 同一 HAProxy + Authelia 的双应用结构化候选

> 此代码仅生成并核验**闭合的双应用候选**。目前不可使用旧的
> `runtime-seed`、`enroll`、自动 apply/activate/renew 或私网发行器
> 来安装/启用。真实双应用发行、实际原生组件闭合切换、浏览器及
> 权限隔离尚需本候选的后续联合验收。既有单 webMusic HTTPS /
> 私网 TLS relay 生成和运行流程保持不变。不创建第二个网关、
> 认证服务或额外常驻进程。

### 升级已有的授权与宿主机配置

服务数据库 v4 将每个实例当时的全局配置版本逐行迁移为 `sso_revision`。
现有 catalog、policy、active lease 中的字段名仍是 `config_revision`，值对应
面板返回的 `sso_revision`，不是采集/编辑使用的 `config_revision`。有效的旧值
不需重签；升级前已失效的值不会恢复。宿主证明工具和 Panel 应使用同一版代码。
名称、图标、采集参数或采集密码不要求重新审核；相同表单保存不变更版本。
变更上游、公开入口、适配器、访问组、代理组或账号隔离模式后，即使改回原值也
需要重新审核。面板不会以版本变化替代宿主对目标、TLS、策略及 qBit 版本的核实。
真实的共享网关证明失败时，两条路由仍会安全关闭。恢复备份需停机并重新核对宿主
策略与运行证明，不能把备份当作开通凭据。

## Explicit root-reviewed scope

新 profile 采用现有 root-owned policy 格式，额外明确：

```json
{"managed_profile":"dual_webmusic_qbittorrent_closed_v1"}
```

只能有两个候选，顺序为一个 webMusic 和一个 qBittorrent；不同
候选、服务、公开域、实例、实际 Docker 角色、IP、内网 TLS DNS
及叶证书身份。公开域仍需同一受审父域及实际 HAProxy TLS 证书。
普通旧的多候选暂存格式没有此字段，不会隐式升级成此运行 profile。
现有 authority、receipts、desired revisions、退役 tombstone 及
租约高水位不得删除以更换 profile；本候选不实现从现有已安装
单实例的在线迁移。

- webMusic：原个人账号/个人权限与数据 Token，不修改上游源码。
  可用**独立已审核 TLS 上游**，或使用既有私网 relay 可选
  `native_transport`（同一 HAProxy、单独双期限表；原版 HTTP
  webMusic 仍需精确管理 IP 监听）。
- qBit：原版稳定版本 **5.2.0 或以上、支持 native Basic**，实际
  版本必须与 root 及运行态核对。当前真实 adapter 基准为 5.2.4。
  不支持旧版免认证或 IP 免登录。visibility 必须 admin，
  credential_mode 必须 shared（原生管理实例本质为共享管理权限），
  panel_groups=[]、allowed_groups=顶层 admin_groups，
  root 明确 `"shared_admin_confirmed": true`。
  每个实际 Panel 管理员浏览器的 native 登录仍须使用既有独立
  绑定确认/凭据/独立 SID；这个 root 标记不替代个人操作确认。
- 每一候选原有 `upstream_tls_name` 精确 DNS SAN 与
  `upstream_leaf_sha256` 双 IP/DNS SAN 叶身份审核必须填写且彼此
  不同，也不能与公开证书/公开域重复。
- 每一候选增加 `upstream_ca_sha256`（实际 root-reviewed CA
  PEM 文件的 SHA256）。独立文件固定
  `upstream-webmusic-ca.pem`、`upstream-qbittorrent-ca.pem`，
  不能用公共证书、任意上游的 CA 或关闭 verify。已有直接 HTTPS
  Panel 客户端和 root trust store 仍须正确验证原生 TLS 身份。
  私网 relay 则审核 relay 的独立 CA，不声称最后 HTTP 段有 TLS。

## Network topology: exact membership, not a wide trust subnet

| Network | Type | Members |
|---|---|---|
| Shared identity | IPv4 internal local bridge | HAProxy, Authelia, Panel |
| webMusic direct TLS app link (optional) | IPv4 internal local bridge | HAProxy, Panel, webMusic |
| Alternatively webMusic native HTTP app link | IPv4 internal local bridge | HAProxy, webMusic (Panel native access only through audited private relay) |
| qBit direct TLS app link | IPv4 internal local bridge | HAProxy, Panel, qBit |
| Optional per-app data/egress links | separate IPv4 non-internal local bridges | only the named app on its own link |

Identity bridge, both application links and egress links are all distinct
and non-overlapping. Each endpoint, bridge gateway, actual container ID,
Compose project/service and immutable image ID is independently checked.
No unknown peers, IPv6 endpoints, privileged containers, shared host or
container namespaces, arbitrary published WebUI ports, NET_RAW/NET_ADMIN,
or new capability grants. Panel must retain existing nonroot/capabilities/
read-only root-control boundary; exact runtime verification of this boundary
is part of future acceptance, not inferred from a generic Compose example.

A direct TLS candidate instead of `native_transport` adds this exact object
(example qBit; insert actual reviewed network IDs/addresses):
```json
{
  "direct_network": {
    "network_id": "<qBit management bridge Docker 64hex ID>",
    "edge_ip": "172.24.12.2",
    "panel_ip": "172.24.12.3",
    "egress": {
      "network_id": "<qBit independent data bridge Docker 64hex ID>",
      "ip": "172.24.13.2",
      "gateway_ip": "172.24.13.1"
    },
    "p2p": {"port":6881,"host_ips":["0.0.0.0"]}
  }
}
```

`role.ip` is the app management address (e.g. `172.24.12.4`).
Panel `base_url` is the **native reviewed HTTPS** address
(e.g. `https://172.24.12.4:8443`), not an HTTP credential exception or
public SSO URL. HAProxy connects from its approved direct app-link address
while Panel uses its own reviewed IP there. Native WebUI binds that exact
management IP/port, not all interfaces; verify the actual kernel listener
and actual reachability/no bypass independently. Panel-to-native TLS
must identify the same reviewed endpoint as HAProxy, including exact DNS
SNI where appropriate and an IP SAN for the actual Panel connector.
Neither qBit nor either app has direct access to the other app's management
link. The trusted root must manage network changes; an application role
with egress must not impersonate the identity link.

WebMusic direct uses the same direct_network shape with `p2p: null`;
either app may use `egress: null` if no independent data network is needed.
WebMusic private HTTP relay instead uses the already documented
`native_transport` unchanged; only private relay traffic and public app
HTTP forwarding require the independent default-empty timed native permit.
Public retirement does not imply that the root-approved connector's
renewal should stop.

qBit may declare no inbound peer publication (`p2p: null`), or one exact
data port and explicitly reviewed, sorted IPv4 host binds. Both TCP and
UDP mappings must use the same approved peer port, distinct from the
native WebUI and other managed endpoints. The example wildcard bind
is an explicit approval of that one data port on all IPv4 host addresses,
not an approval of any administrative port. Docker's actual declared
PortBindings must match the selected mappings exactly. Do not allow an
empty/implicit wildcard or additional published ports. Actual qBit peer
listener must use the reviewed data route, without exposing WebUI there;
data/P2P reachability and no-bypass are acceptance requirements.
**This first profile deliberately does not accept IPv6 publication or
implicit dual-stack port mappings.** Reject an existing such configuration
rather than silently altering/removing the user's IPv6 or P2P access.
Retain the current original-login route until a compatible IPv6 profile
is independently supported, or the owner expressly chooses an IPv4 scope.
No downloads or external trackers are needed for the acceptance fixture.

## Candidate API / future runtime contract

- `enrollment_host.validate/schema/process/render` support this explicit
  structural profile, CAS proposals, idempotent receipts, per-candidate
  groups/retirement and exact existing Panel registration binding digest.
  These do not grant any runtime permission. Generic review fragments are
  marked `requires_dedicated_managed_dual`, not installable config.
- `enrollment_dual.validate`, `role_networks`, `check_networks`,
  `readback(p,run=...,cert_check=...)` derive actual exact network and
  role pins with targeted read-only Docker inspection; `readback`
  independently enforces the audited TCP/UDP peer port mappings and the
  actual public/relay cert mounts. It returns installed=false/active=false.
  It does not examine or mutate personal credentials or runtime state.
- `enrollment_dual.verify_upstreams(p,inputs_dir)` uses secure root-owned
  per-app CA files with exact approved hashes; then actual same-leaf
  IP+DNS SAN handshakes via default trust **and** corresponding app CA.
  This is a bounded read-only TLS identity check, not an auth/version proof.
- `enrollment_dual.render_closed(plan,p,idp_base,runtime_inputs=...)`
  accepts the exact authoritative plan and root-fixed input digests:
  auth-request.lua, http.lua, lpeg.so, upstream-webmusic-ca.pem,
  upstream-qbittorrent-ca.pem. Returns immutable source/worker markers,
  hold.cfg, target.cfg, configuration.json, closed.map, exact per-staged
  backend/server health names (qBit direct/native HTTPS L6OK; private
  webMusic HTTP L7OK on anonymous /api/version) and
  `production_enable: false`/`maintenance_scope: all_managed_routes`.
  Existing single-instance root driver explicitly refuses the new profile.
  This module does not write selectors or a positive active head.
- One shared public HAProxy frontend and default deny, one shared Panel
  MFA rule, one internal Authelia ForwardAuth relay, one broker relay,
  distinct canonical app ACLs/backends. qBit preserves original auth/CSRF
  and canonical Host rewriting **only after both auth stages**.
  Independent CA/SNI/peer source per direct backend. No shared native
  cookies or cross-application identity injection.
- Both generated phases load a fresh `release closed` map. HOLD always
  refuses all managed hosts and all Panel bridge controls, even if the
  runtime map were opened. Target still defaults closed; unselected
  available/retired hosts remain unconditionally denied. Authelia rules
  are exact currently selected groups, not a wider static ceiling.
  The one root-led maintenance transition will withdraw all managed public
  grants, prove closure, switch existing shared HAProxy/IdP once and prove
  same-generation runtime before granting any new lease. This initial
  scope may briefly interrupt all managed public routes; no claim of
  independent unchanged-route renewal. Dependent relay credentials also
  must be protected by the separate timed private permit after worker
  reload. Do not manually open the generated target map.

## Required actual isolated acceptance before enabling anything

One disposable fixture using the actual existing HAProxy 3.2 + Authelia +
nonroot Panel, original webMusic and official qBit 5.2.4 image, not two
gateways, not a real household NAS. Fixed distinct CAs/DNS/IP leaf proofs,
actual app link peer sets/listeners (qBit TLS WebUI only at management IP;
optional data TCP/UDP port only), egress/no cross-link access; real
HAProxy `-c` and Authelia config validation using this exact renderer,
same-root-worker private control and exact container image/CID. Check
actual closed503 on both public hosts and shared Panel bridge controls,
old worker drain, graceful same-CID IdP reload, new exact generation,
native health readback and actual anonymous native `/api/me` and
`/api/v2/app/version` denial plus version/API/TLS evidence. For qBit,
TLS health alone cannot prove authentication: actual native Basic
version and separately issued cookie-only SIDs must pass.

A future production issuer must independently prove the actual runtime
and publish the existing schema2 lease format with both exact service
bindings/epochs. Verify real OIDC/MFA sessions: separate normal music
accounts A/B and admin shared-qBit accounts, users outside qBit admin
group cannot reach qBit native business path even with a music grant,
distinct qBit SID scope and exact logout A while B remains; both services'
native API/HTML, CSRF/Host, invalid/tampered tickets, bad CA/SNI/role,
wrong source, no bypass, retirement of one route and broad generation
maintenance/withdrawal. Use synthetic accounts/jobs only; no real
torrent downloading. Test qBit auth version and old/revoked SID via
native endpoint rather than trusting a mock. Private relay additionally
must prove high-frequency requests don't extend its native permit,
worker reload empties and independent renewal/expiry/retirement behavior.

Do not enable independent per-service continuous release merely by
preinstalling wider Authelia groups; fresh per-request trusted live
Authelia group proof intersected with current Panel ACL/lease would be
required for that later architecture. Keep actual selected IdP rules and
global closed maintenance in this first profile. Local schema/render
tests and targeted readback fault simulations are not production
positive runtime acceptance.

## Subsequent closed runtime candidate (not a positive issuer)

This independent candidate adds actual root-only observers and a single
global **closed** maintenance path. It remains experimental/unpublished until
the disposable Docker lane proves the complete actual transition. No existing
single-application runtime command is promoted to dual. No existing real NAS
or single-service authority migration is implemented. The dedicated CLI is
not installed or scheduled by default.

In an explicitly authorized disposable setup, with exactly the reviewed
already-created roles and the root-owned per-app input files, the fixed
trusted release provides these commands (the numeric UID and two reviewed
root input files must be the actual correct values):

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-seed /root/dual-policy.json /root/dual-idp-base.json
```

Seed creates only immutable HOLD/target files and selectors; no native
container start, role recreation or positive grant. After the **original
reviewed exact CIDs** are actually running their closed seed and their
listeners are ready:

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-enroll /root/dual-policy.json
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-poll
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-stage /root/dual-idp-base.json
```

Only the actual confirmed closed seed may enroll. Poll is still bounded
typed stage-only; stage yields exact immutable generation, plan digest and
runtime key. Root maintenance for the exact reviewed new target:

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-install-closed <generation> <plan_sha256> <runtime_key> --maintenance
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-prove-closed
```

The whole operation shares one Host.db lock. Empty authorization head is
published before native mutation. The prior exact selected plan is retained
as an immutable root-only artifact, allowing actual prior IdP rule reproof.
Public webMusic and qBit and shared Panel bridge controls must all show
closed 503 for the correct worker; the independent webMusic native table
must be empty. One global HOLD reload, one graceful same-CID Authelia
restart and policy evaluation, then one target reload are permitted.
Both HOLD/target table emptiness is independently reread; unknown mutation
or failed proof blocks, no blind restart/reload. Final
`dual_closed_installed` and the read-only `dual_closed_proved` **always**
mean `active:false, production_enable:false`. There is no dual activate,
renew, boot or positive fixture authority.

Readback uses actual immutable artifact bytes, exact five pinned roles,
network memberships, actual Linux namespace identity, process incarnation,
RO mount bytes, listener address and kernel socket ownership, approved
egress route, separate per-app TLS CA/leaf and source IP, live anonymous
native HTTP/TLS responses, actual shared worker backend health, and actual
nonroot Panel service bindings/TLS transport. qBit must be the approved
stable official `/usr/bin/qbittorrent-nox` version: the observed native WebUI
listener's live executable inode is compared to the exact binary used for
the bounded `--version` read, and anonymous protected version requests
return 401/403 from both actual reviewed TLS IP and DNS identities without
identity cookies. qBit and music cannot connect to the other's management
link, and the IdP cannot access either management endpoint. Independently
reviewed optional qBit data egress/P2P checks kernel TCP/UDP listener ownership
and a real root-gateway TCP handshake without any torrent traffic.
For music relay, Panel's actual trusted private endpoint returns 503 without
a backend hit before any private admission; restricted root version and
anonymous identity probes still reach actual native HTTP. qBit (including
its optional egress) and IdP cannot use the private relay. An already
unexpected positive map or table in an actual maintenance attempt is only
cleared by the exact owned worker, then refused; a read-only prove never
changes it.

### Later positive implementation boundary

The first positive dual profile should keep one short **global** grant epoch
for exactly the staged records, and one global maintenance interval when
changing group/route structure. The existing per-service schema 2 binding
digest/config revision/qBit version/edge groups must be reproduced for every
record; no omitted or broader entry, no prior head import. Root highwater,
all-role live proof and shared edge/IdP source bind the batch. After independent
real private transport proof, new public opening requires real anonymous
ForwardAuth and broker refusal on both public app origins, actual native
auth/identity capability, correct target and fresh positive issuer.
Retirement of one app omits it from the head and leaves it hard closed.
Preserving unrelated service epochs across a worker/IdP policy change is a
later feature requiring independently verified unchanged live per-service
groups/route policy; no promise of that in this global closed candidate.
Actual browser MFA and native account isolation must be tested on both
applications before any positive product enablement. No family passwords,
TOTP or fake root proof belong in the host issuer.

## Later manual positive candidate (experimental; actual dual browser acceptance required)

This independent incremental implementation provides a **manual** dual
issuer, not dual automatic apply, boot recovery, a migration from an
installed single scope, or a verified household installation. It remains
disabled by default until actual paired native/browser/IdP acceptance.
Do not use the single-webMusic activation/renewal tools. The structural
stage's `production_enable:false` still conveys that a staged plan itself
authorizes nothing; only the new concrete root live issuer can write a
short positive runtime grant after the separate actual installed-target
proof.

For an independently verified dual **closed installed** target, root
explicitly approves one global activation:

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-activate <generation> <plan_sha256> <runtime_key> --enable
```

A staged webMusic HTTP relay requires its independently timed private
admission in the same operation. If only qBit is staged, the root may
explicitly add `--enable-private` to also permit the still separately
reviewed webMusic collector; a previously live same-generation independent
private approval can remain live. No app credentials, user MFA secrets or
test proof are passed to this issuer.

The output `dual_active_admission` includes exactly the number of staged
service grants, global fresh epoch, expiry and independent private activity.
The schema 2 public head has one exact record per staged service: config
revision, binding digest, native qBit version (or null for music), granted
edge groups and shared newly reserved global epoch. Retired/available app
hosts remain hard 503. Both actual staged public anonymous API paths prove
403 plus no native cookie; while the public head is still empty, neither
public native backend may receive anonymous traffic. Actual native
Authelia policy queries check each currently approved group and other
groups per app in addition to live anonymous ForwardAuth/broker refusals.
A real logged-in household member's native account binding is still an
independent user flow, not implied by the root grant.

The manual renewal command is:

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-renew
```

It maintains the same global epoch only while the full previous head,
actual immutable shared worker/IdP policy and both approved app scopes are
continuous. Each round reads actual role/network/kernel pins again, real
per-app anonymous TLS/native source checks, and actual cross-link denial.
A bounded fresh snapshot combines Docker inspections and read-only
isolation probes; it does not cache authority across renewal rounds.
Separate private admission also needs a real same-worker scope proof and
worker-local short TTL. Ordinary authenticated traffic can legitimately
increase a public backend counter during renewal, so only the initial
empty-head anonymous opening uses a strict unchanged public backend count.

After actual disposable dual acceptance and explicit opt-in, the optional
`nas-panel-sso-dual-renew@.service/.timer` are alternative manual scheduling
examples, not installed/enabled automatically. They conflict with the
single-profile auto/renew timers, have no startup installation target,
run a short oneshot only while public or private cursors exist, and never
reopen across an expired/unknown interval.

Global public-only withdrawal:
```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-withdraw
```

This burns the old public reserved high water and closes the public map.
A separately approved live private webMusic collector can continue with the
same dual renewal command (private-only branch); it is not a public SSO
login. An independently authorized new private session on an actual
closed target may instead use `runtime-dual-private-enable <generation>
<plan_sha256> <runtime_key> --enable` followed by
`runtime-dual-private-renew`. Explicit full revocation and any structural
update must first stop scheduling and use:

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-private-withdraw
```

This revokes public grants as well and verifies clear of the actual known
worker's independent private table. With the exact old closed generation
proved, root can stage and install the new closed target then explicitly
activate. Changing one application's route/group policy therefore involves
short global maintenance and a new public epoch; **normal personal
credential changes do not create that global change**. Ordinary public
retirement does not itself cancel a separately approved collector; after
the required closed structural transition root can explicitly restore that
same reviewed independent private scope. No old ticket/cookie/epoch is
restored, and failed/unknown mutation or expired authorization cannot
automatically reopen. Actual browser MFA, per-user music identity and
shared-admin qBit separate native SID/cleanup/retirement must be proved in a
real dual Docker fixture before calling this feature production-ready.

## 后续实验性双应用页面自动应用候选（仍需真实双应用验收）

这是一份独立的双应用自动编排候选，不是把目前手动验收中的 profile
自动升级为正式生产、不是现有单应用部署迁移、不是开机恢复，也不
允许不同角色或镜像未经审核自动接管。默认不启用。必须先完成实际
双应用手动业务、多身份隔离、全局撤权与独立私网验收，再在单独的
真实自动应用夹具中验证以下流程。

新的、实际闭合的双应用部署处于 dual_seed_verified、期望代次 0、
两个服务均未接入时，宿主管理员可明确一次批准固定双应用范围：

```sh
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-auto-enable /root/dual-idp-base.json --maintenance
```

如果审核的 webMusic 使用原版 HTTP 私网 TLS relay，必须另外明确加
--enable-private，表示允许**独立音乐采集**在准确新代次的真实
证明后重新发行短私网权限；即使两个公开入口均退役，也只保留获此
明确批准的独立采集连接。不会要求家庭成员提供宿主密码或 MFA。
该许可不公开原生 HTTP，不改变第三方应用，不扩大组上限。

返回 dual_automatic_ready 后，管理员可从页面对已审核的两个
服务提交接入、更改授权组、退役申请。宿主每轮最多处理一个准确
CAS proposal；在同一个 Host.db 根锁中先记录持久 attempt、实际撤回
全局旧授权和私网 gate，核验真实闭合并安装准确新代次，再对所有
仍 staged 的服务发行一个新全局 epoch。两项共用一个网关/认证配置，
全局维护时两项受管入口可能短时中断，旧会话票据换发，不会清除
个人账号绑定，退役本身不停止、不卸载应用。未接受或者被拒绝的
proposal 不触发 reload；旧租约失续、scope/源/角色漂移或未明确
完成的外层操作不会被自动重发或重新激活。

可选 nas-panel-sso-dual-auto@.service/.timer 与已有
nas-panel-sso-dual-renew@.service/.timer 是同一 UID 的 root oneshot
样例。完成真实自动验收、明确 root 批准后才由操作者安装并启动：

```sh
sudo systemctl stop nas-panel-sso-poll@9912.timer nas-panel-sso-auto@9912.timer nas-panel-sso-renew@9912.timer
sudo systemctl start nas-panel-sso-dual-auto@9912.timer nas-panel-sso-dual-renew@9912.timer
```

两个双应用 timer 均没有 [Install] 或开机恢复，不增加常驻进程；
auto 每轮结束 30 秒后处理下一项，renew 仍以实际短租约为限。
双应用自动历史一旦存在，手动 stage/install/activate/private
mutation 及独立 stage-only poll 入口就不能绕开这份外层账本，
即使明示停用也不能隐式退回手动模式。外层 attempt 未完成或
blocked 时，续租会独立撤回正向 projection，不因内层曾写过
head 就继续；真实已知闭合与未知物理运行态须分别报告。

页面的只读 auto-apply.json v2 是一个原子两行状态集合，保留旧
单应用 v1 格式。每行期望 revision 必须准确对应目前 catalog，
任何一个 revision 不一致时两行都显示待核对、不再接收新申请。
全局 applying/blocked/disabled 不显示为已验证 active；applied
仍需实际匹配当前 service 的活动 epoch，并不等同于每个用户已
成功完成其业务登录。

完全停止此双自动范围：

```sh
sudo systemctl stop nas-panel-sso-dual-auto@9912.timer nas-panel-sso-dual-renew@9912.timer
sudo python3 -IB /opt/nas-panel/server/enrollment_dual_admin.py --panel-uid 9912 runtime-dual-auto-stop
```

停止同时持久 disarm、撤销两个公开入口和此前独立批准的 private
连接，必须实际回读确认物理闸门；如果根操作结果不明，不删除
authority/attempt/highwater 或强制重试。若只想退役公开入口且保留
已明确批准的独立音乐采集，使用页面退役操作而非完整 root stop。
自动恢复、升级与未知中断后的独立根对账属于另行验收功能。
