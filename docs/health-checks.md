# NAS Panel 存活和就绪检查

两个端点都不需要会话，不应在代理层要求 OIDC 登录。建议仅从部署内网访问，不用增加持续监控服务。

| 端点 | 成功 | 用途 |
|---|---|---|
| `GET /api/health` | HTTP 200，`{"ok":true}` | 仅验证进程能回答 HTTP，不探测数据库 |
| `GET /api/ready` | HTTP 200，`{"ok":true}` | Panel 的本地身份配置符合要求，初始化已完成，SQLite 可读且存在应用所需的表 |

`/api/ready` 返回 HTTP 503 时只给固定的 `reason`：`initializing`（尚未完成初始化）、`authentication_unconfigured`（本地身份配置不满足）、`database_unavailable`（数据库或其 schema 不可读、锁等待或检查超时）或 `database_uninitialized`（缺少应用所需的表）。响应不包含配置值、数据库路径、原始异常或上游信息。启动时迁移失败仍使应用拒绝启动；检查不会创建或修复 SQLite 数据库。

就绪检查按请求触发，每个进程共享一次短期缓存（2 秒）和一个在途检验，SQLite 锁等待限制为 75 毫秒，调用最多等待检验结果约 250 毫秒。它不写业务记录、不做全库完整性扫描，也不检查数据库写权限或密钥有效性，也不会访问 Authelia、Docker 或关联服务。真实登录、代理和服务连通性仍需单独验收；不要因为短时 readiness 失败就重启仍存活的进程。
