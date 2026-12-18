"""NAS Panel FastAPI 后端。

端点（与原 nas-panel-bff.mjs 契约一致）：
  GET  /api/panel   聚合快照（?fresh=1 强制刷新）
  GET  /api/stream  SSE 推送（兼容旧前端）
  WS   /api/ws      WebSocket 增量推送（实时模式，主通道）
  GET  /api/layout  读取布局
  PUT  /api/layout  保存布局
  GET  /api/profile/birth  读取用户生辰（紫微流日用）
  PUT  /api/profile/birth  保存用户生辰
  GET  /api/health  健康检查
  /*            同源静态托管 web/dist 前端产物
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import config, profile
from .snapshot import snapshot

app = FastAPI(title="NAS Panel API", version="1.0.0")

LAYOUT_FILE = config.DATA_DIR / "layout.json"
VALID_TOKEN = config.PANEL_TOKEN


def _authorized(request: Request) -> bool:
    if not VALID_TOKEN:
        return True
    return request.headers.get("authorization") == f"Bearer {VALID_TOKEN}"


@app.middleware("http")
async def cors_and_auth(request: Request, call_next):
    origin = request.headers.get("origin", "*")
    if request.method == "OPTIONS":
        resp = Response(status_code=204)
    elif request.url.path.startswith("/api/") and not _authorized(request):
        resp = JSONResponse({"error": "unauthorized"}, status_code=401)
    else:
        resp = await call_next(request)
    resp.headers["access-control-allow-origin"] = origin
    resp.headers["access-control-allow-headers"] = "content-type, authorization"
    resp.headers["access-control-allow-methods"] = "GET, PUT, OPTIONS"
    return resp


@app.get("/api/panel")
async def get_panel(request: Request):
    fresh = request.query_params.get("fresh") is not None
    return JSONResponse(await snapshot(fresh), headers={"cache-control": "no-store"})


@app.get("/api/stream")
async def stream(request: Request):
    async def gen():
        while True:
            if await request.is_disconnected():
                break
            snap = await snapshot(force=True)
            for key in ("system", "monitor", "docker", "transfers"):
                yield f"event: {key}\ndata: {json.dumps(snap.get(key), ensure_ascii=False)}\n\n"
            await asyncio.sleep(config.SNAPSHOT_INTERVAL)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "cache-control": "no-cache", "connection": "keep-alive",
    })


@app.websocket("/api/ws")
async def websocket_panel(ws: WebSocket):
    """实时主通道：首帧全量，之后只推变化的 key（diff）。

    消息格式严格对齐前端 store.startWs()：
      {key: "<数据键>", data: <该键的值>, patch: bool}
    前端用 msg.key 取单键、把 msg.data 整体 push 为该键的值；
    若把多个键塞进一条消息的 data，会让每个键都变成同一个嵌套大对象，组件会崩。
    因此这里每个 key 单独发一帧。
    - patch=false：整体替换该 key
    """
    if VALID_TOKEN and ws.headers.get("authorization") != f"Bearer {VALID_TOKEN}":
        await ws.close(code=1008)
        return
    await ws.accept()

    last: dict[str, str] = {}
    try:
        while True:
            snap = await snapshot(force=True)
            if not last:
                # 首帧：全部 key 逐条给全（generatedAt 不是面板数据键，跳过）
                for k, v in snap.items():
                    if k == "generatedAt":
                        continue
                    await ws.send_json({"key": k, "data": v, "patch": False})
                    last[k] = json.dumps(v, ensure_ascii=False, sort_keys=True)
            else:
                # 增量：只推内容变了的 key，每个 key 单独一帧
                for k, v in snap.items():
                    if k == "generatedAt":
                        continue
                    sig = json.dumps(v, ensure_ascii=False, sort_keys=True)
                    if last.get(k) != sig:
                        last[k] = sig
                        await ws.send_json({"key": k, "data": v, "patch": False})
            await asyncio.sleep(config.SNAPSHOT_INTERVAL)
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass


@app.get("/api/layout")
async def get_layout():
    try:
        with open(LAYOUT_FILE, "r", encoding="utf-8") as f:
            return JSONResponse(json.load(f))
    except Exception:
        return JSONResponse({"groups": None, "services": None})


@app.put("/api/layout")
async def put_layout(request: Request):
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    if not isinstance(data.get("groups"), list) or not isinstance(data.get("services"), list):
        return JSONResponse({"error": "groups/services required"}, status_code=400)
    LAYOUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LAYOUT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return JSONResponse({
        "ok": True,
        "groups": len(data["groups"]),
        "services": len(data["services"]),
    })


@app.get("/api/profile/birth")
async def get_birth():
    """读取用户生辰配置（未配置时返回示例默认 + configured:false）。"""
    return JSONResponse(profile.load())


@app.put("/api/profile/birth")
async def put_birth(request: Request):
    """保存用户生辰。校验真实日历日/时辰范围，非法输入回 400。"""
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    try:
        saved = profile.save(data)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    # 生辰变了，紫微卡的缓存 key 自动失效；主动触发一次快照让 WS 立刻推新盘
    try:
        await snapshot(force=True)
    except Exception:
        pass
    return JSONResponse({"ok": True, **saved})


@app.get("/api/health")
async def health():
    return JSONResponse({
        "ok": True,
        "host": config.WEB_DIST.name,
        "python": __import__("sys").version.split()[0],
        "docker": bool(config.DOCKER_SOCK),
        "qbit": bool(config.QBIT_URL),
        "jellyfin": bool(config.JELLYFIN_URL),
    })


# 同源静态托管：构建产物存在时挂载，否则仅提供 API（便于前后端分开开发）
if config.WEB_DIST.is_dir():
    assets = config.WEB_DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        candidate = config.WEB_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(config.WEB_DIST / "index.html"))
