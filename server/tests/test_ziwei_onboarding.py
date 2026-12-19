"""Exercise the real profile and panel routes with no external provider."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from app import auth, config, main, profile
from app.collectors import ziwei

ORIGIN = "https://panel.example.test"
PROVIDER = "https://ziwei.example.test"
FIXTURE = {"date": "2000-2-29", "hour": 4, "gender": "女", "sihua": "feixing"}


class ZiweiOnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_profile_opens_own_chart_only_with_a_configured_source(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(
            config, AUTH_DB_PATH=root / "auth.sqlite3", PANEL_PUBLIC_ORIGIN=ORIGIN,
            SESSION_SECRET="synthetic-session-key-at-least-32-bytes", ZIWEI_API="", WEATHER_ENABLE=False,
        ))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        self.enterContext(patch.object(profile, "BASE", root / "profiles"))
        self.enterContext(patch.object(ziwei, "_cache", {}))
        await main.startup()

        first, second = "a" * 64, "b" * 64
        tokens = {uid: auth.create_session({"id": uid, "role": "member", "groups": []}, "fixture-token")
                  for uid in (first, second)}
        seen = []
        outcome = "success"

        def upstream(request):
            seen.append(request)
            self.assertEqual((request.method, request.url.host, request.url.path),
                             ("GET", "ziwei.example.test", "/api/daily"))
            self.assertEqual({k: request.url.params[k] for k in FIXTURE}, {k: str(v) for k, v in FIXTURE.items()})
            if outcome == "failure":
                return httpx.Response(503)
            if outcome == "malformed":
                return httpx.Response(200, json={"ok": True, "data": {}})
            if outcome == "redirect":
                return httpx.Response(302, headers={"Location": "https://not-authorized.example.test/"})
            return httpx.Response(200, json={"ok": True, "data": {
                "chart": {"target_date": request.url.params["targetDate"], "daily_ganzhi": "fixture-day"},
                "daily": {"sign": "synthetic-chart",
                          "summary": ("temporary provider " + PROVIDER) if outcome == "echo" else ""},
                "meta": {"limitations": ["fixture-only note"]},
            }})

        sync_client = httpx.Client
        self.enterContext(patch.object(ziwei.httpx, "Client",
                                      side_effect=lambda **opts: sync_client(transport=httpx.MockTransport(upstream), **opts)))

        def headers(uid):
            return {"Cookie": auth.SESSION_COOKIE + "=" + tokens[uid], "Origin": ORIGIN, "X-NAS-User-ID": uid}

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url=ORIGIN) as client:
            async def panel(uid, state):
                response = await client.get("/api/panel", headers=headers(uid))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn(PROVIDER, response.text)
                data = response.json()
                self.assertEqual(data["sourceStatus"]["ziwei"], {"state": state, "last_success": None})
                if state != "fresh":
                    self.assertIsNone(data["ziwei"])
                    self.assertNotIn(FIXTURE["date"], response.text)
                return data

            await panel(first, "disabled")
            for invalid in ("not-a-configured-url", PROVIDER + "?", PROVIDER + "#",
                            "https://name:secret@example.test", "https://example.test\\other"):
                with patch.object(config, "ZIWEI_API", invalid):
                    await panel(first, "disabled")
            self.assertFalse((root / "profiles").exists())
            self.assertEqual(seen, [])

            with patch.object(config, "ZIWEI_API", PROVIDER):
                await panel(first, "profile_required")
                await panel(second, "profile_required")
                self.assertEqual(seen, [])
                path = "/api/profile/birth"
                self.assertEqual((await client.put(path, headers=headers(first),
                                                   json={**FIXTURE, "date": "2001-2-29"})).status_code, 400)
                self.assertEqual((await client.put(path, headers={**headers(second), "X-NAS-User-ID": first},
                                                   json=FIXTURE)).status_code, 409)
                self.assertEqual((await client.put(path, headers=headers(first), json=FIXTURE)).status_code, 200)
                chart = (await panel(first, "fresh"))["ziwei"]
                self.assertEqual(chart["sign"], "synthetic-chart")
                self.assertEqual(chart["detail"]["limitations"], ["fixture-only note"])
                await panel(second, "profile_required")
                await panel(first, "fresh")
                self.assertEqual(len(seen), 1)

                # Simulate the next uncached observation after the prior sample expired.
                for outcome in ("failure", "malformed", "redirect", "echo"):
                    with patch.object(ziwei, "_cache", {}):
                        await panel(first, "unavailable")
                await panel(second, "profile_required")
                self.assertEqual(len(seen), 5)
                auth.revoke_session(tokens[first])
                self.assertEqual((await client.get("/api/panel", headers=headers(first))).status_code, 401)
                self.assertEqual((await client.get("/api/panel")).status_code, 401)
                await panel(second, "profile_required")
                self.assertEqual(len(seen), 5)
