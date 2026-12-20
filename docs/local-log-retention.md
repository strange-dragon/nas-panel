# 运行日志限额与审计保留

NAS Panel 的运行日志和 SQLite 服务审计是两回事。使用现有容器日志或进程日志即可；不需要新增日志采集器、常驻服务、后台扫描或探测。本页是部署建议，不会自动改动正在运行的服务。

## 运行日志

**已有 Compose / Compose 管理界面 部署：** 如果 Panel 容器使用 Docker 的 `json-file`，可按现有 [Authelia 模板](../deploy/authelia/compose.yml) 将以下片段放进 **Panel 的现有服务定义**，与该服务的 `image` 或 `command` 同级。不要新增服务，也不用改 Docker 全局配置。

```yaml
logging:
  driver: json-file
  options:
    max-size: "10m"
    max-file: "3"
```

这让 Docker 为该容器轮转日志，每个文件按 `10m` 阈值轮转，保留最多 3 个文件。Docker 不会为已经存在的容器自动应用新选项，等计划维护时仅更新该容器，并核对生效配置。已有其他日志驱动或上报流程时，不要直接覆盖，改为确认现有驱动的限额。不要直接操作 Docker 管理的日志文件。[Docker：日志驱动与轮转](https://docs.docker.com/engine/logging/drivers/json-file/)

**宿主机直接运行：** 让现有进程管理器接收 Uvicorn 的标准输出和错误输出，确认接收端已经启用容量限制或轮转。不要把输出追加到无人管理的永久文件，也不用为 Panel 新装日志服务。

**敏感字段：** 生产进程如不需要 Uvicorn 的逐请求日志，可在现有启动参数中加 `--no-access-log`，不关闭错误日志。未关闭的请求日志可能包含 OIDC 回调查询串；HAProxy 和 Authelia 有独立日志，需分别核对是否会记录完整查询串或请求头。分享排障片段时只取必要时段，先移除 Cookie、Authorization、OIDC 授权码和 state、账号凭据及私有地址；不要附上环境文件或整份日志。[Uvicorn 0.34.0：日志选项](https://github.com/encode/uvicorn/blob/0.34.0/uvicorn/main.py#L190-L209)

## 服务审计

[服务审计](service-audit.md)记录在应用 SQLite 中，不会随运行日志轮转。界面的条数只是当前页，不是历史总数。当前没有自动保留期限或清理，不增加总数扫描，也不提供删除接口；现有 [Panel 备份](../README.md#nas-panel-备份与校验)保留数据库快照中的审计记录。

如需后续制定保留政策，先明确需要保留多久、谁确认清理、是否另存归档以及备份保留多久。不要因为设置了运行日志限额，就认为旧审计会被删除或备份不再包含它们。真实主机的日志限额和脱敏仍须在部署时单独验收。
