# 管理员查询服务审计

`GET /api/admin/audit` 使用现有 Panel 会话 Cookie，仅管理员可读；未登录返回 401，普通成员返回 403。没有 UI 增改或外部服务请求。

- 参数 `limit` 默认 50，可设为 1–100；从最新事件开始。后续请求将响应的 `next_before` 作为 `before`，为 `null` 时已到末页。ID 和游标用字符串保留 SQLite 整数精度。并发新增事件不会挤掉已有分页里的旧事件。
- 响应包含 `events`、本页 `count` 和 `next_before`，不查询总条数。每项仅有事件 `id`、固定词表的 `action`、内部 `actor_id` / `service_id` 及 Unix 秒 `created_at`。不能安全展示的旧动作标为 `unknown`，无效或缺失字段为 `null`。不会读取详情 JSON、上游地址、账号名、凭据或原始错误。
- SQLite 按已有整数主键读取，不增加索引或后台任务。此 GET 的会话检查与审计查询均只读，不清理过期会话或修改历史。不可用时返回固定错误 `audit_unavailable`（503）；读取期间会话失效时不会返回事件。接口不缓存结果，不修改现有保留期，也不提供清理、导出或恢复操作。
