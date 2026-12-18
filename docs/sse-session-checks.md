# 旧版 SSE 实时会话本地验收

`GET /api/stream` 是兼容旧客户端的 SSE 接口。面板会在每轮快照生成前后检查本地登录会话。面板退出登录或本地会话到期时，已打开的 SSE 响应会结束；SSE 结束不是 WebSocket 的 4401 关闭帧。重新登录后可用新会话打开另一条连接。

从仓库根目录运行现有环境中的回归：

```bash
cd server
python -m unittest discover -s tests -p test_sse_sessions.py -v
```

回归通过 ASGI 请求实际的 SSE 和本地退出接口，逐帧检查响应，使用临时 SQLite、模拟时钟和固定快照。不请求真实上游、Authelia 或 NAS，不改变前端或传输逻辑。实际代理缓冲/断开、OIDC 身份提供者角色或组撤销、MFA 和限流仍需另做环境验收。
