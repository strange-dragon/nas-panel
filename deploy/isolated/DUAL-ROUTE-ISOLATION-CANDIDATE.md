# 双应用独立失效：隔离验收契约（尚未上线）

本候选不是另一套认证系统，不是可安装的 HAProxy 配置，也不会发行运行授权。现有 Authelia、HAProxy、两个受审服务、管理员范围及原个人绑定完全未改变。任何正式运行部署仍使用已有共同撤权逻辑。候选由两个独立的离线测试组成：

- `dual_route_isolation_candidate.py` 只处理固定的合成标识，有限状态验收器不导入服务器代码，不接受真实配置，不读写权威账本、不生成 lease、cookie、凭据或接入命令。它描述**预期**，不接受调用方的观察结果作为宿主验证。
- `test_dual_route_isolation_candidate.py` 在每种情况启动一个仅返回测试标记的本地临时 HAProxy 进程，验证共同关闭、A/B 单项关闭、A 私有入口单独关闭及缺失/无效状态；没有真实业务 backend、连接真实 IdP、控制 socket 或授权动作。进程重建用于测试不同静态状态，不代表真实 worker 原子切换。
- 同一候选的 `FixtureJournal` 使用真实 SQLite 测试账本，先以 CAS 持久化 pending 和新的世代高水位，再检查完全匹配的本地标记响应；pending、写前后冲突、故障路由未闭合、进程重开、部分记录或迁移重入皆不输出有效测试期望。该测试账本仅有固定 fixture protocol，不能写生产账本或投影 schema2；它不是可替换 root 签发器的实现。
- `server/tests/test_bridge_lease.py` 的 `ReviewedPairSubsetConsumer` 针对原有 schema2，利用真实文件原子替换、现有消费代码及模拟根挂载/时间/登记记录验证短期子集投影。两次相反方向的撤权和恢复都要求独立世代及原 ACL，公共过期、缺失文件仍共同拒绝。这里没有实际的 root 签发者，也没有用户业务会话。

可在隔离验收环境运行：

```sh
python -m unittest discover -s deploy/isolated -p test_dual_route_isolation_candidate.py -v
cd server && PYTHONPATH=.:tests python -m unittest test_bridge_lease.ReviewedPairSubsetConsumer -v
```

第一个测试在有 HAProxy 时才执行实际本地代理标记检查；CI 应显式安装受支持版本并指定测试程序位置（`NASP_TEST_HAPROXY`），不要把跳过算作通过。

## 可进一步复用的部分

原有 Panel schema2 的每服务 `grant_epoch` 和单调全局 publication generation **已支持子集**。同一固定身份、授权范围及连续有效的服务记录可以保留原 epoch；被撤服务必须从投影删除，恢复时使用新 epoch，甚至消费者未看到删除那一代也不能沿用旧 epoch。全局 expiry 可继续使用统一的更短发布窗口：仅发布当前已独立验证并且证据均未过期的子集，且共同基础设施始终重新确认。读者见过中断、回退、未知或全局过期仍保守拒绝，并打断旧会话连续性。因而不必立即发明另一种 Panel on-wire schema。

这只是消费者的兼容性，不构成签发权限。当前宿主发行器要求整份暂存服务集合，覆盖所有 Docker 角色、运行进程、源文件、实际网关 worker 及网络的一个完整 runtime pin；私有 relay 同样引用这个整体 pin。任一个角色停止时，旧证明无法对其他服务续权。不得过滤掉错误后复用旧 pin。

## 尚缺的生产实现与验收门槛

1. **共享证据**：独立重新证明已审核的 Docker daemon、HAProxy/Authelia/Panel 的身份、启动世代、配置、控制访问、证书、非特权边界、共享网络成员和隔离策略。不把任一应用失败错误字符串解释成共享健康；未知成员、容器替换、权限变更或共享证据中断全部安全关闭。
2. **逐应用证据**：确知故障项是原受审实例及隔离边界，不是失去身份的实例。共享核验必须证明它不影响其他应用的网络及访问范围；健康项重新获取它自己的原生身份、监听器、版本和访问拒绝证据。停止项没有可复用的进程/监听器证明。重启项须重新核实，不能恢复旧的签发世代。
3. **物理撤权**：保留共同关闭作为最后安全屏障。在每个受审公开入口增加独立的、默认关闭的同 worker 否决门，且受审私网 relay 按其真实依赖独立否决。已经退役但宿主仍明确允许的私网采集不是故障恢复授权，必须保持独立审批。真实失败路由的公共和私有路径已关闭、共享及健康路由证据均新鲜之后才可以维持健康子集；未知切换结果共同撤权。这要求实际带身份检查的代理、Broker 和 native 路径验收，不能用标记测试代替。
4. **账本与迁移**：root 唯一写入者需以新协议记录逐路由 scope、独立 epoch/撤权、共享和各应用证明、限时续期以及不可回退的全局高水位。安全迁移需部署者显式同意，先停旧发行器、撤掉旧公开及私网授权并验证物理关闭，再提交新账本并重核验。中间崩溃、模糊写入结果、回滚、新旧发行器并行都不得产生正授权。正式迁移/原子 ledger/逐路由原生 runtime 还未实现。
5. **联合实测**：实际完整部署后两个方向分别停止、重启与原身份恢复、替换身份应拒绝、共享 proxy/IdP/Panel 停机、额外网络节点、配置/ACL 漂移、账号切换、退役、并发续期、重启/中断/过期和旧回执，应反复检查两个原生业务入口及私网 relay。只有原有用户权限无变化、失效应用不能接受旧会话、健康应用实际不重登且仍为原身份，才可宣称运行时隔离完成。当前没有真实宿主验收，不默认启用任何候选。


## 第二阶段：实际原配置闭合构件

新增的三个 review-only 构件位于测试目录，不打包进运行镜像，与上面的纯测试 oracle 分开：

- `server/tests/enrollment_dual_split_closed.py`：保留原双应用完整渲染、原 Authelia 配置和原公共 release 全局 gate；新增共享门、两个已审核的精确 Host 及对应已知 service ID 的 launch/status 路径否决、独立 private-native 门。公共应用/Panel bridge 路径和私网 native listener 均同时有**不受 map 控制的最终 review-only 503**。未知或缺失 key 默认关闭，即使全部 map 测试值被设置成 open，仍不能转发这些路径。候选使用独立 profile/source/marker，明确 `installable=false`。没有接入宿主 CLI、旧 Artifacts 或 active issuer，也不新增认证机制。
- `server/tests/enrollment_dual_split_observe.py`：读取旧权威记录规定的五个确切容器及网络，只读检查镜像/标签、公私证书、形态及固定配置 IPAM。只有原已审核应用明确 exited、PID 为零、配置网络完全匹配且实际 endpoint 与 network peer 已不存在时，才可标记已停止；两次观察不一致、动态 IPAM 无法核实、共享服务异常、任意新角色或额外 peer、未知/重启中状态一律拒绝分类。已有环境若没有完整静态 IPAM 证据，不能直接迁移。独立 root-only kernel review 也只对实际仍运行的原角色执行现有进程 stamp/capability/netns/监听器归属、路由、原生 relay 证书及 qBit 可执行文件/数据监听等检查，再复核读回。它不是认证、健康探测或路由的物理闭合证明；返回结果仅含 `active=false`、`installed=false` 和适配器名，不暴露内部数据、不提供令牌。老正向发行器未改动。
- `server/tests/enrollment_dual_split_legacy_review.py`：独立只读的旧 profile 闭合维护状态核对。要求现有 root 记录确认为 withdrawn、head 精确为空且与世代/时间/摘要相符、旧 public/private cursor 不存在、自动应用已停用，然后复用已有**旧闭合类型**的 mounted-file、非特权 Panel、root master/worker incarnation、旧公共 gate、私有空表、IdP 策略和真实匿名 503 路径核对，结合上述静态/kernel review，再读回共同状态。新 profile 未安装，这仅验证旧闭合前置；不发凭据、不迁移甚至不停止旧发行器，不能证明新 split worker 或活业务正常。本轮未在真实 NAS 或 Docker 上执行该 root-only 方法；测试使用真实 SQLite 旧记录匹配、模拟旧 worker/mount/IdP/闭合调用来确认读序与未知结果拒绝。
- `server/tests/test_enrollment_dual_split_closed.py`：原完整候选配置的 hold/target × 直连/relay 渲染，真实 HAProxy `-c` 解析，使用临时合成 TLS 证书、仅用于解析而不会执行的 Lua stub，不运行这些配置。另起只含生成的精确门、无业务 backend 的本地 loopback proxy 验证单路、私路、共同闭合及所有测试 map open 仍硬拒绝。
- `server/tests/test_enrollment_dual_split_observe.py`：合成 Docker inspect/native kernel 读回验证两个停止方向、共享异常、新身份、静态配置/peer 漂移、endpoint 仍存在、未知/模糊状态、运行世代变化与健康候选 native 形态未证实的关闭结果。未连接 Docker 或真实 NAS。

后续仍需联合作业，不可直接删除 hard fence 或把这些检查结果当成 grant：

| 源码范围 | 生产隔离前尚缺 |
| --- | --- |
| `enrollment_dual.py`、`enrollment_transition.py`、`enrollment_dual_runtime.py` | 显式新 profile 的文件契约、已安装 root-owned artifact/同一 worker 真实多键门的核对、全局与逐应用实际物理关断、共享及每应用最新核验。 |
| `enrollment_release_runtime.py`、`enrollment_dual_release.py`、`enrollment_private.py` | 现有整体 pin/私有 lineage 不能续权子集。需真实共享组件/文件/worker/IdP 证明、健康原生身份、访问拒绝及路径、失效项独立负门证明和私网撤权；任何未知或中断共同拒绝。 |
| `enrollment_active.py`、`enrollment_release.py`、`enrollment_dual_auto.py`、`enrollment_dual_admin.py` | 新原子宿主账本及单调逐应用 epoch、高水位、pending/撤权/复核；显式 stop-old 迁移、恢复必须重新审核、回滚与并发不能复活旧授权，不修改既有批准的代码 pin 来提前启用。上面 fixture SQLite 不是这份生产账本。 |
| `sso_enrollment_io.py`、`sso_enrollment_routes.py`、`web/src/sso-enrollment.tsx` | 新独立运行状态投影的逐实例 exact generation/epoch 检查；原全局状态规则必须保持用于旧 profile。旧 schema2 消费者不必改动，前提是新真实发行者正确产生严格、限时、无重放的子集。 |
| 独立 `deploy/isolated/` 联合验收 | 真 Docker/Authelia/HAProxy/Panel/两原生应用，实际分别停、重启、替换、共享组件失败、权限/网络/配置变更、并发、退役、丢帧/进程中断、private relay 核验以及完整用户权限和持续会话行为。真实代理门的 worker-local 切换与原生数据路径仍未运行。 |

本阶段没有给生产环境增加新开关。“具体已停止”的判定只是后续证据的一部分，不能以它代替实际共享信任与健康服务正向证明。
