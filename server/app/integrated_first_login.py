"""Temporary, MFA-gated password replacement for a new integrated installation."""
from __future__ import annotations

import asyncio
import os
import secrets
import socket
import time
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import HTMLResponse

from . import auth, integrated_bootstrap as boot


_SHELL = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>首次登录 · NAS Panel</title>
<style>
*{box-sizing:border-box}body{margin:0;padding:16px;min-height:100dvh;display:grid;place-items:center;
background:#101417;color:#e0e6eb;font:15px/1.6 system-ui,'PingFang SC','Microsoft YaHei',sans-serif;color-scheme:dark}
main{width:min(100%,420px);padding:24px;background:#191f23;border:1px solid #303b40;border-radius:20px}
header{display:flex;align-items:center;gap:12px;color:#70dfbd;font-weight:600}
h1{font-size:22px;line-height:1.4;margin:24px 0 8px}p{margin:0;color:#b5c2ca}
label{display:block;margin-top:16px}button,a,input{font:inherit;display:block;border-radius:8px;
width:100%;padding:12px 16px}input{background:#101417;border:1px solid #49575f;margin-top:8px}
button,a{cursor:pointer;background:#70dfbd;color:#10251f;text-decoration:none;text-align:center;border:0;
font-weight:600;margin-top:24px}button:hover,a:hover{background:#94ebd1}
:focus-visible{outline:2px solid #70dfbd;outline-offset:4px}
[role=alert]{color:#ffbd9c;margin-top:12px}
</style></head><body><main><header>
<svg aria-hidden="true" width="24" height="24" stroke="currentColor" fill="none" stroke-width="1.75" viewBox="0 0 24 24">
<rect x="2" y="3" width="20" height="7" rx="2"/><rect x="2" y="14" width="20" height="7" rx="2"/>
<path d="M6 6.5h3M6 17.5h3"/></svg> NAS Panel</header>"""
_FORM = """<h1>设置管理员密码</h1><p>已验证 admin 的身份。首次使用需更换默认密码，长度至少 16 个字符，最多 128 字节。</p>
<form method="post" action="/first-login/password">
<input type="hidden" name="ticket" value="{ticket}">
<label>新密码<input type="password" name="password" autocomplete="new-password" minlength="16" maxlength="128" required></label>
<label>确认新密码<input type="password" name="confirm" autocomplete="new-password" minlength="16" maxlength="128" required></label>
{notice}<button type="submit">保存新密码</button></form>"""
_RETRY = '<a href="/api/auth/login">重新登录</a>'


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_SHELL + body + "</main></body></html>", status_code=status, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    })


class FirstLogin:
    def __init__(self, channel: socket.socket):
        self.channel = channel
        self.ticket = ""
        self.expires = 0.0
        self.busy = False

    def _form(self, error: str = ""):
        notice = f'<p role="alert">{error}</p>' if error else ""
        return _page(_FORM.format(ticket=self.ticket, notice=notice), 400 if error else 200)

    def begin(self, user: dict):
        # Only called after finish_login validated the two-factor OIDC callback.
        if user.get("username") != "admin" or user.get("role") != "admin" or self.busy:
            return _page("<h1>请使用管理员账号重新登录</h1>" + _RETRY, 403)
        self.ticket = secrets.token_urlsafe(32)
        self.expires = time.monotonic() + 300
        response = self._form()
        auth.clear_cookies(response)
        return response

    def _commit(self, password: str) -> bool:
        self.channel.settimeout(10)
        self.channel.sendall(boot._password_digest(password).encode("ascii"))
        return self.channel.recv(8) == b"ok"

    async def submit(self, request: Request):
        reject = _page("<h1>验证已失效，请重新登录</h1>" + _RETRY, 403)
        if (not auth.origin_allowed(request.headers.get("origin")) or
                request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded"):
            return reject
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 2048:
                return reject
            body.extend(chunk)
        try:
            data = parse_qs(body.decode(), keep_blank_values=True, strict_parsing=True,
                            max_num_fields=3, errors="strict")
            if set(data) != {"ticket", "password", "confirm"}:
                return reject
            ticket = data["ticket"][0].encode("ascii")
        except ValueError:
            return reject
        if (self.busy or not self.ticket or time.monotonic() >= self.expires or
                not secrets.compare_digest(self.ticket.encode(), ticket)):
            return reject
        password = data["password"][0]
        if len(password.strip()) < 16 or len(password.encode()) > 128 or "\x00" in password:
            return self._form("请设置至少 16 个字符、最多 128 字节的新密码。")
        if password != data["confirm"][0]:
            return self._form("两次输入的密码不一致，请重新输入。")
        self.busy = True
        self.ticket = ""
        try:
            saved = await asyncio.to_thread(self._commit, password)
        except OSError:
            saved = False
        if not saved:
            return _page("<h1>未能确认密码已保存</h1><p>请检查容器状态后重新登录。</p>" + _RETRY, 503)
        return _page('<h1 id="password-saved">密码已更新</h1><p>登录服务正在重新启动，请稍等几秒后使用新密码登录。</p>' + _RETRY)


def create_app():
    from .main import app

    channel = socket.socket(fileno=int(os.environ.pop("NAS_PANEL_FIRST_LOGIN_FD")))
    gate = FirstLogin(channel)
    app.state.first_login = gate
    app.add_api_route("/first-login/password", gate.submit, methods=["POST"])
    return app
