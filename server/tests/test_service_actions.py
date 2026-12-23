"""Credential and review-only preview contracts through the authenticated ASGI API."""
from pathlib import Path
import json
import os
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import auth, config, main, service_actions
from app.integrations import store


def _r09_fixture_routes(config_text):
    """Read only the exact route forms in the repository-owned R09 fixture.

    This is not a general HAProxy parser or a deployment validator.
    """
    allowed_names = re.findall(r"^    http-request deny unless (.+)$", config_text, re.M)
    host_acls = re.findall(r"^    acl (\w+) hdr\(host\) -i (.+)$", config_text, re.M | re.I)
    routes = re.findall(r"^    use_backend (\w+) if (\w+)$", config_text, re.M)
    backends = re.findall(r"^backend (\w+)$", config_text, re.M)
    if len(allowed_names) != 1 or re.search(r"^\s*default_backend\b", config_text, re.M):
        raise ValueError("r09-default-deny")
    guard = set(allowed_names[0].split(" or "))
    acl_names = {name for name, _ in host_acls}
    targets = {name: backend for backend, name in routes}
    if guard != acl_names or len(host_acls) != len(acl_names):
        raise ValueError("r09-host-allowlist")
    if set(targets) != acl_names or len(routes) != len(targets):
        raise ValueError("r09-route-mapping")
    if not set(targets.values()) <= set(backends) or len(backends) != len(set(backends)):
        raise ValueError("r09-backend-definition")
    out = {}
    for name, aliases in host_acls:
        for host in aliases.lower().split():
            if host in out:
                raise ValueError("r09-duplicate-host")
            out[host] = targets[name]
    return out


class ServiceActionContracts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config, AUTH_DB_PATH=root / "auth.db",
                                         SESSION_SECRET="x" * 40, SERVICE_ENCRYPTION_KEY="y" * 40,
                                         PANEL_PUBLIC_ORIGIN="https://panel.test",
                                         OIDC_ISSUER_URL="https://auth.panel.test",
                                         AUTHELIA_COOKIE_DOMAIN="panel.test", OIDC_ADMIN_GROUPS=["admins"]))
        self.enterContext(patch.object(auth, "is_configured", return_value=True))
        await main.startup()
        self.users = [
            {"id": "a" * 64, "role": "admin", "groups": ["admins"]},
            {"id": "b" * 64, "role": "member", "groups": []},
            {"id": "c" * 64, "role": "member", "groups": []},
        ]
        self.headers = [{
            "origin": config.PANEL_PUBLIC_ORIGIN, "X-NAS-User-ID": user["id"],
            "cookie": f"{auth.SESSION_COOKIE}={auth.create_session(user, '')}",
        } for user in self.users]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://panel.test")
        self.addAsyncCleanup(self.client.aclose)
        self.service = store.create_service({
            "adapter_id": "jellyfin", "name": "Test server", "base_url": "https://media.internal.test",
            "public_url": "https://media.panel.test", "visibility": "members",
            "settings": {"authelia_groups": ["family"]},
        }, self.users[0]["id"])
        self.url = "/api/services/" + self.service["id"]
        self.credentials = self.url + "/credentials"
        self.preview = self.url + "/provision/preview"

    async def test_bridge_preview_requires_current_server_verified_qbit_version_and_never_batch_applies(self):
        with patch.multiple(config,PANEL_PUBLIC_ORIGIN="https://panel.example.test",
                            OIDC_ISSUER_URL="https://auth.example.test",AUTHELIA_COOKIE_DOMAIN="example.test",
                            SESSION_COOKIE_SECURE=True):
            h={**self.headers[0],"origin":config.PANEL_PUBLIC_ORIGIN}
            q=store.create_service({"adapter_id":"qbittorrent","name":"QB","base_url":"https://qb.internal.test",
                                   "public_url":"https://qb.example.test","visibility":"admin"},self.users[0]["id"])
            base="/api/services/"+q["id"]
            mode={"auth_mode":"session_bridge","reviewed_qbit_version":"v5.3.1"}
            r=await self.client.post(base+"/provision/preview",headers=h,json=mode)
            self.assertEqual(r.status_code,400,r.text)
            async def verified(service,user,credentials,*,evidence):
                evidence["observed_version"]="v5.3.1"
                return "verified"
            with patch.object(service_actions.integration_runtime,"verify_draft_credentials",side_effect=verified):
                r=await self.client.post(base+"/credentials/verify-and-save",headers=h,json={
                    "revision":q["revision"],"credentials":{"username":"test","password":"test-password"}})
            self.assertEqual(r.status_code,200,r.text)
            revision=r.json()["service"]["config_revision"]
            r=await self.client.post(base+"/provision/preview",headers=h,json=mode)
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.json()["preview"]["required_runtime"]["bridge"]["strategy"],"qbittorrent_native_basic")
            self.assertNotIn("test-password",r.text)
            another={**h,"cookie":f"{auth.SESSION_COOKIE}={auth.create_session(self.users[0],'')}"}
            r=await self.client.post(base+"/provision/preview",headers=another,json=mode)
            self.assertEqual(r.status_code,400,r.text)
            payload={"services":[{"service_id":q["id"],"revision":revision,"auth_mode":"session_bridge"}]}
            r=await self.client.post("/api/services/provision/batch-preview",headers=h,json=payload)
            self.assertEqual(r.status_code,200,r.text)
            self.assertFalse(r.json()["combined_bridge"]["applied"])
            self.assertEqual(r.json()["combined_bridge"]["service_revisions"],{q["id"]:revision})
            r=await self.client.post("/api/services/provision/bundle/preflight",headers=h,json=payload)
            self.assertEqual(r.status_code,400,r.text)
            store.update_service(q["id"],{"name":"Changed"},self.users[0]["id"])
            r=await self.client.post(base+"/provision/preview",headers=h,json=mode)
            self.assertEqual(r.status_code,400,r.text)

    async def test_malformed_credentials_are_not_returned_or_passed_to_verification(self):
        verify = AsyncMock()
        revision = self.service["revision"]
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            for payload in ({"token": ["fixture-private"]}, {"token": 42},
                            {"token": "y" * 8193}, {"invalid field": "fixture-private"}):
                for method, path in (("PUT", self.credentials), ("POST", self.credentials + "/verify-and-save")):
                    r = await self.client.request(method, path, headers=self.headers[1],
                                                  json={"revision": revision, "credentials": payload})
                    self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_credentials"))
                    self.assertNotIn("fixture-private", r.text)
            verify.assert_not_awaited()
        self.assertEqual(store.load_credentials(self.service["id"], self.users[1]["id"]), {})

    async def test_incomplete_or_mixed_drafts_leave_existing_credentials_unchanged(self):
        cases = (
            ("qbittorrent", {"username": "fixture-user", "password": "fixture-saved"},
             {"username": "fixture-incomplete"}),
            ("opensubsonic", {"api_key": "fixture-saved"},
             {"api_key": "fixture-mixed-key", "username": "fixture-user", "password": "fixture-mixed-password"}),
            ("jellyfin", {"token": "fixture-saved"}, {"api_key": "fixture-first", "token": "fixture-second"}),
        )
        uid = self.users[1]["id"]
        verify = AsyncMock()
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            for adapter, saved, invalid in cases:
                with self.subTest(adapter=adapter):
                    service = store.create_service({
                        "adapter_id": adapter, "name": adapter, "base_url": "https://adapter.internal.test",
                        "visibility": "members", "public_url": "https://adapter.panel.test",
                    }, self.users[0]["id"])
                    sid = service["id"]
                    path = f"/api/services/{sid}/credentials"
                    store.save_credentials(sid, uid, saved, uid)
                    revision = store.get_service(sid,uid)["revision"]
                    with store._connect() as db:
                        audit_count = db.execute("SELECT COUNT(*) FROM service_audit_events").fetchone()[0]
                    for method, target in (("PUT", path), ("POST", path + "/verify-and-save")):
                        response = await self.client.request(method, target, headers=self.headers[1],
                                                             json={"revision": revision, "credentials": invalid})
                        self.assertEqual((response.status_code, response.json()["error"]),
                                         (400, "invalid_credentials"))
                        for value in invalid.values():
                            self.assertNotIn(value, response.text)
                    self.assertEqual(store.load_credentials(sid, uid), saved)
                    self.assertEqual(store.get_service(sid,uid)["revision"], revision)
                    with store._connect() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM service_audit_events").fetchone()[0],
                                         audit_count)
            verify.assert_not_awaited()

    async def test_direct_save_accepts_replacement_and_still_allows_clearing(self):
        uid = self.users[1]["id"]
        verify = AsyncMock()
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            for credentials in ({"token": "fixture-token"}, {"api_key": "fixture-key"}, {"api_key": ""}, {}):
                revision = store.get_service(self.service["id"],uid)["revision"]
                result = await self.client.put(self.credentials, headers=self.headers[1],
                                               json={"revision": revision, "credentials": credentials})
                self.assertEqual(result.status_code, 200)
                expected = {key: value for key, value in credentials.items() if value}
                self.assertEqual(result.json(), {"ok": True, "credentials_configured": bool(expected)})
                self.assertEqual(store.load_credentials(self.service["id"], uid), expected)
                self.assertNotIn("fixture-", result.text)
            verify.assert_not_awaited()

    async def test_account_authorization_precedes_combination_validation(self):
        service = store.create_service({
            "adapter_id": "aria2", "name": "Aria2", "base_url": "https://aria2.internal.test",
            "visibility": "members", "public_url": "https://aria2.panel.test",
        }, self.users[0]["id"])
        path = f"/api/services/{service['id']}/credentials"
        payload = {"revision": service["revision"], "credentials": {"token": "token:fixture-secret"}}
        blocked = await self.client.put(path, headers=self.headers[1], json=payload)
        self.assertEqual((blocked.status_code, blocked.json()["error"]), (403, "admin_required_for_shared_credentials"))
        denied = await self.client.put(path, headers=self.headers[0], json=payload)
        self.assertEqual((denied.status_code, denied.json()["error"]), (400, "invalid_credentials"))
        self.assertNotIn("fixture-secret", denied.text)
        payload["credentials"] = {"token": "fixture-rpc-secret"}
        accepted = await self.client.put(path, headers=self.headers[0], json=payload)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(store.load_credentials(service["id"]), {"token": "fixture-rpc-secret"})

    async def test_credential_revision_conflict_before_verifying_and_stale_delete_bound_to_user(self):
        verify = AsyncMock()
        uid = self.users[2]["id"]
        store.save_credentials(self.service["id"], uid, {"token": "unrelated-fixture"}, uid)
        revision = store.get_service(self.service["id"],uid)["revision"]
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            r = await self.client.post(self.credentials + "/verify-and-save", headers=self.headers[1],
                                       json={"revision": revision, "credentials": {"token": "draft-fixture"}})
            self.assertEqual((r.status_code, r.json()["error"]), (409, "service_changed"))
            verify.assert_not_awaited()
        switched = {**self.headers[2], "X-NAS-User-ID": self.users[1]["id"]}
        r = await self.client.delete(self.credentials, headers=switched, params={"revision": revision})
        self.assertEqual((r.status_code, r.json()["error"]), (409, "service_user_mismatch"))
        self.assertEqual(store.load_credentials(self.service["id"], uid), {"token": "unrelated-fixture"})
        self.assertEqual((await self.client.delete(self.credentials, headers=self.headers[2],
                                                  params={"revision": revision})).json(), {"ok": True})
        self.assertEqual(store.load_credentials(self.service["id"], uid), {})

    async def test_credential_body_budget_streamed_without_length(self):
        async def chunks():
            for _ in range(129):
                yield b" " * 1024
        verify = AsyncMock()
        with patch.object(service_actions.integration_runtime, "verify_draft_credentials", verify):
            r = await self.client.post(self.credentials + "/verify-and-save", headers=self.headers[1], content=chunks())
            self.assertNotIn("content-length", r.request.headers)
            self.assertEqual((r.status_code, r.json()["error"]), (413, "request_body_too_large"))
            verify.assert_not_awaited()

    async def test_preview_rejects_duplicate_registered_https_host(self):
        first = await self.client.post(self.preview, headers=self.headers[0])
        self.assertEqual(first.status_code, 200)
        self.assertIs(first.json()["preview"]["applied"], False)
        store.create_service({
            "adapter_id": "jellyfin", "name": "Second test server",
            "base_url": "https://second.internal.test",
            "public_url": "https://MEDIA.panel.test:443/",
        }, self.users[0]["id"])
        member = await self.client.post(self.preview, headers=self.headers[1])
        self.assertEqual(member.status_code, 403)
        admin = await self.client.post(self.preview, headers=self.headers[0])
        self.assertEqual(admin.status_code, 400)
        self.assertIn("相同", admin.json()["message"])
        self.assertNotIn("preview", admin.json())
        self.assertNotIn("second.internal.test", admin.text)

    async def test_malformed_issuer_rejects_preview_without_500(self):
        service = store.create_service({
            "adapter_id": "jellyfin", "name": "Malformed issuer",
            "base_url": "https://media.internal.test",
            "public_url": "https://media.panel.test", "visibility": "admin",
        }, self.users[0]["id"])
        with patch.object(config, "OIDC_ISSUER_URL", "https://["):
            response = await self.client.post(
                f"/api/services/{service['id']}/provision/preview",
                headers=self.headers[0],
            )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["error"], "provisioning_preview_invalid")

    async def test_preview_rejects_panel_and_authelia_hosts_to_avoid_auth_loops(self):
        for public_url in ("https://panel.test", "https://auth.panel.test"):
            service = store.create_service({
                "adapter_id": "jellyfin", "name": "Protected host",
                "base_url": "https://media.internal.test",
                "public_url": public_url, "visibility": "admin",
            }, self.users[0]["id"])
            response = await self.client.post(
                f"/api/services/{service['id']}/provision/preview",
                headers=self.headers[0],
            )
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIn("认证循环", response.json()["message"])

    async def test_preview_defaults_only_when_empty_and_never_generates_on_invalid_input(self):
        builder = service_actions.service_provisioning.build_preview
        with patch.object(service_actions.service_provisioning, "build_preview", wraps=builder) as preview:
            r = await self.client.post(self.preview, headers=self.headers[1], content=b"not JSON")
            self.assertEqual((r.status_code, r.json()["error"]), (403, "admin_required"))
            for body, code, err in ((b"{", 400, "invalid_json"),
                                    (b"[]", 400, "provisioning_preview_invalid"),
                                    (b'{"auth_mode":[]}', 400, "provisioning_preview_invalid"),
                                    (b" " * 4097, 413, "request_body_too_large")):
                r = await self.client.post(self.preview, headers=self.headers[0], content=body)
                self.assertEqual((r.status_code, r.json()["error"]), (code, err))
            preview.assert_not_called()
            r = await self.client.post(self.preview, headers=self.headers[0])
            self.assertEqual(r.status_code, 200, r.text)
            result = r.json()["preview"]
            self.assertEqual(result["auth_mode"], "forward_auth")
            self.assertTrue(result["requires_manual_merge"])
            self.assertFalse(result["applied"])
            runtime = result["required_runtime"]
            self.assertFalse(runtime["applied"])
            self.assertEqual(runtime["managed_by"], "deployment_operator")
            self.assertEqual(len(runtime["required_files"]), 2)
            self.assertTrue(all(not item["repository_owned"] for item in runtime["required_files"]))
            self.assertTrue(all(item["path"].startswith("<deployment>/") for item in runtime["required_files"]))
            self.assertEqual(runtime["mounts"][0]["target"], "<haproxy-lua-dir>")
            self.assertIn("lua", runtime["haproxy"]["required_features"])
            self.assertIn("systemctl reload haproxy", runtime["reload"]["reload"])
            self.assertNotIn("/usr/local/etc/haproxy/auth-request.lua", result["haproxy_global"])
            self.assertIn("Lua 文件不在 NAS Panel 仓库中", " ".join(result["warnings"]))
            self.assertIn("HAProxy", result["warnings"][0])
            preview.assert_called_once()


    async def test_reviewed_route_removal_preserves_others_and_guards_registry_delete(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = SsoBundleApplyContracts()
        fixture._bundle(root)
        self.enterContext(patch.multiple(config, SSO_DEPLOYMENT_ROOT=str(root), SSO_APPLY_ENABLED=True))
        sid = self.service["id"]
        orphan = "0" * 32
        own = {**fixture._preview(), "service_id": sid}
        old = {k: v.replace("media", "other") for k, v in fixture._preview().items()}
        old["service_id"] = orphan
        # Seed reviewed synthetic route fragments for an existing and orphaned service.
        seed = service_actions._bundle_plan([own, old])
        self.assertTrue(service_actions._apply_bundle(seed, self.users[0]["id"], [sid, orphan], [own, old])["applied"])
        base = "/api/services/provision/bundle/routes"
        admin, member = self.headers[:2]
        async def req(id_, apply=None, headers=admin):
            payload = {} if apply is None else {"confirm": "REMOVE_ROUTE", "plan_id": apply}
            return await self.client.post(f"{base}/{id_}/" + ("preview-removal" if apply is None else "remove"),
                                          json=payload, headers=headers)
        self.assertEqual((await self.client.get(base, headers=member)).status_code, 403)
        self.assertEqual((await req(sid, headers=member)).status_code, 403)
        rows = (await self.client.get(base, headers=admin)).json()["routes"]
        self.assertEqual({(r["service_id"], r["host"]) for r in rows},
                         {(sid, "media.panel.test"), (orphan, "other.panel.test")})
        self.assertEqual((await self.client.delete(self.url, headers=admin)).json()["error"], "managed_route_present")
        self.assertIsNotNone(store.get_service(sid))
        haproxy = root / "haproxy.cfg"
        authelia = root / "authelia/configuration.yml"
        originals = [p.read_bytes() for p in (haproxy, authelia)]
        plan = (await req(sid)).json()
        self.assertTrue(plan["ready"], plan)
        self.assertFalse(plan["applied"])
        self.assertEqual(plan["removed_host"], "media.panel.test")
        self.assertEqual(plan["retained_service_ids"], [orphan])
        self.assertEqual((await req(orphan, plan["plan_id"])).status_code, 409)
        with patch.object(config, "SSO_APPLY_ENABLED", False):
            self.assertEqual((await req(sid, plan["plan_id"])).status_code, 409)
        self.assertEqual([p.read_bytes() for p in (haproxy, authelia)], originals)
        # Any edit to the reviewed target, even outside managed markers, requires a fresh plan.
        haproxy.write_text(haproxy.read_text() + "# kept operator comment\n")
        self.assertEqual((await req(sid, plan["plan_id"])).status_code, 409)
        plan = (await req(sid)).json()
        removed = (await req(sid, plan["plan_id"])).json()
        self.assertTrue(removed["applied"], removed)
        self.assertTrue(removed["reload_required"])
        self.assertTrue(removed["reload"]["manual_only"])
        self.assertTrue((root / removed["backup"]).is_dir())
        for p in (haproxy, authelia):
            self.assertNotIn("media.panel.test", p.read_text())
            self.assertIn("other.panel.test", p.read_text())
        self.assertIn("# kept operator comment", haproxy.read_text())
        self.assertIsNotNone(store.get_service(sid))
        self.assertEqual((await self.client.delete(self.url, headers=admin)).status_code, 200)
        self.assertEqual((await req(sid, plan["plan_id"])).status_code, 409)
        # Legacy orphan doesn't require resurrection of a registry row. Remove last route.
        plan = (await req(orphan)).json()
        self.assertEqual(plan["retained_service_ids"], [])
        self.assertTrue((await req(orphan, plan["plan_id"])).json()["applied"])
        self.assertEqual((await self.client.get(base, headers=admin)).json()["routes"], [])
        self.assertNotIn("other.panel.test", haproxy.read_text())
        self.assertIn("default_policy: deny", authelia.read_text())
        self.assertIn("# kept operator comment", haproxy.read_text())
        self.assertTrue(service_actions._bundle_plan([own])["ready"])  # public domain is reusable

    async def test_uninspectable_bundle_never_silently_deletes_service_or_edits_files(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = SsoBundleApplyContracts()
        fixture._bundle(root)
        self.enterContext(patch.multiple(config, SSO_DEPLOYMENT_ROOT=str(root), SSO_APPLY_ENABLED=True))
        # Plain unmanaged, nonempty legacy marker: no reliable service ID, require operator review.
        auth_file = root / "authelia/configuration.yml"
        original = auth_file.read_text().replace("# NAS_PANEL_MANAGED_AUTHELIA_END", "legacy: true\n# NAS_PANEL_MANAGED_AUTHELIA_END")
        auth_file.write_text(original)
        removed = await self.client.delete(self.url, headers=self.headers[0])
        self.assertEqual(removed.status_code, 409)
        self.assertEqual(removed.json()["error"], "managed_routes_unavailable")
        self.assertIsNotNone(store.get_service(self.service["id"]))
        self.assertEqual(auth_file.read_text(), original)

    async def test_partial_bundle_preserves_routes_and_rejects_stale_review(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        SsoBundleApplyContracts()._bundle(root)
        self.enterContext(patch.multiple(config, SSO_DEPLOYMENT_ROOT=str(root), SSO_APPLY_ENABLED=True))
        lua = root / "haproxy-lua"
        lua.mkdir()
        for filename in ("http.lua", "auth-request.lua"):
            (lua / filename).write_text("-- fixture")
        path = root / "haproxy.cfg"
        active = "    lua-prepend-path /lib/?.lua\n    lua-load /lib/auth-request.lua\n"
        original = path.read_text()
        path.write_text(original.replace("global\n", "global\n" + active.replace("    lua-", "    # lua-")))
        second = store.create_service({
            "adapter_id": "qbittorrent", "name": "QB", "base_url": "https://qb.internal.test",
            "public_url": "https://qb.panel.test", "visibility": "admin"}, self.users[0]["id"])
        base = "/api/services/provision/bundle/"
        async def post(rows, *, plan=None):
            body = {"services": [{"service_id": item["id"], "revision": item["revision"],
                                  "auth_mode": "forward_auth"} for item in rows]}
            if plan:
                body.update(plan_id=plan, confirm="APPLY")
            return await self.client.post(base + ("apply" if plan else "validate"), headers=self.headers[0], json=body)
        batch = [self.service, second]
        invalid = (await post(batch)).json()
        self.assertFalse(invalid["ready"])
        self.assertIn("haproxy_lua_not_loaded", [err["code"] for err in invalid["errors"]])
        path.write_text(original.replace("global\n", "global\n" + active))
        first = (await post(batch)).json()
        self.assertTrue(first["ready"], first)
        applied = await post(batch, plan=first["plan_id"])
        self.assertTrue(applied.json()["applied"], applied.text)
        self.assertEqual((await post(batch, plan=first["plan_id"])).status_code, 409)
        later = (await post([second])).json()
        self.assertEqual(later["retained_service_ids"], [self.service["id"]])
        self.assertFalse(later["reload_required"])
        self.assertTrue((await post([second], plan=later["plan_id"])).json()["applied"])
        for target in (path, root / "authelia/configuration.yml"):
            for host in ("media.panel.test", "qb.panel.test"):
                self.assertIn(host, target.read_text())
        path.write_text(path.read_text().replace("media.panel.test", "edited.panel.test"))
        self.assertFalse((await post([second])).json()["ready"])

    async def test_mixed_bundle_preserves_builtin_panel_client_and_default_deny(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        SsoBundleApplyContracts()._bundle(root)
        self.enterContext(patch.multiple(config, SSO_DEPLOYMENT_ROOT=str(root), SSO_APPLY_ENABLED=True))
        path = root / "haproxy.cfg"
        path.write_text(path.read_text().replace("global\n",
            "global\n    lua-prepend-path /lib/?.lua\n    lua-load /lib/auth-request.lua\n"))
        lua = root / "haproxy-lua"
        lua.mkdir()
        for filename in ("http.lua", "auth-request.lua"):
            (lua / filename).write_text("-- fixture")
        auth_file = root / "authelia/configuration.yml"
        template = Path(__file__).resolve().parents[2] / "deploy/authelia/configuration.example.yml"
        auth_file.write_text(template.read_text())
        second = store.create_service({
            "adapter_id": "qbittorrent", "name": "QB", "base_url": "https://qb.internal.test",
            "public_url": "https://qb.panel.test", "visibility": "admin"}, self.users[0]["id"])
        base = "/api/services/provision/bundle/"
        qb = {"service_id": second["id"], "revision": second["revision"], "auth_mode": "forward_auth"}
        oidc = {"service_id": self.service["id"], "revision": self.service["revision"], "auth_mode": "oidc",
                "redirect_uri": "https://media.panel.test/callback",
                "client_secret_hash": "$pbkdf2-sha512$310000$" + "A" * 24 + "$" + "B" * 86}
        for choices in ([oidc], [qb]):
            plan = await self.client.post(base + "validate", headers=self.headers[0], json={"services": choices})
            self.assertTrue(plan.json()["ready"], plan.text)
            result = await self.client.post(base + "apply", headers=self.headers[0],
                json={"services": choices, "plan_id": plan.json()["plan_id"], "confirm": "APPLY"})
            self.assertTrue(result.json()["applied"], result.text)
        merged = auth_file.read_text()
        self.assertIn("client_id: 'nas-panel'", merged)
        self.assertIn("default_policy: 'deny'", merged)
        self.assertIn("qb.panel.test", merged)
        self.assertIn(oidc["redirect_uri"], merged)
        self.assertEqual(merged.count("access_control:"), 1)
        self.assertEqual(merged.count("identity_providers:"), 1)

    async def test_oidc_bundle_binds_callback_and_never_echoes_hash(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        SsoBundleApplyContracts()._bundle(root)
        self.enterContext(patch.multiple(config, SSO_DEPLOYMENT_ROOT=str(root), SSO_APPLY_ENABLED=True))
        auth_file = root / "authelia/configuration.yml"
        existing = ("identity_providers:\n  oidc:\n    clients:\n      - client_id: panel\n")
        auth_file.write_text(existing + auth_file.read_text())
        base = "/api/services/provision/bundle/"
        digest = "$pbkdf2-sha512$310000$" + "A" * 24 + "$" + "B" * 86
        callback = "https://media.panel.test/sso/callback"
        choice = {"service_id": self.service["id"], "revision": self.service["revision"], "auth_mode": "oidc"}
        async def post(**fields):
            return await self.client.post(base + "validate", headers=self.headers[0], json={"services": [{**choice, **fields}]})
        for uri, value in [(callback, "plain"), ("https://other.test/callback", digest), (callback + "\n", digest)]:
            error = await post(redirect_uri=uri, client_secret_hash=value)
            self.assertEqual(error.status_code, 400)
            self.assertNotIn(value, error.text)
        choice.update(redirect_uri=callback, client_secret_hash=digest)
        self.assertFalse((await post()).json()["ready"])
        auth_file.write_text(existing + "      # NAS_PANEL_MANAGED_CLIENTS_BEGIN\n"
                             "      # NAS_PANEL_MANAGED_CLIENTS_END\n" + auth_file.read_text()[len(existing):])
        result = await post()
        self.assertTrue(result.json()["ready"], result.text)
        self.assertNotIn(digest, result.text)
        rejected = await post(oidc_client_auth_method="none")
        self.assertEqual(rejected.status_code, 400)
        choice["oidc_client_auth_method"] = "client_secret_post"
        stale = await self.client.post(base + "apply", headers=self.headers[0],
            json={"services": [choice], "confirm": "APPLY", "plan_id": result.json()["plan_id"]})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertNotIn(digest, auth_file.read_text())
        updated = await post()
        self.assertTrue(updated.json()["ready"], updated.text)
        self.assertNotEqual(result.json()["plan_id"], updated.json()["plan_id"])
        result = updated
        applied = await self.client.post(base + "apply", headers=self.headers[0],
            json={"services": [choice], "confirm": "APPLY", "plan_id": result.json()["plan_id"]})
        self.assertTrue(applied.json()["applied"], applied.text)
        self.assertNotIn(digest, applied.text)
        content = auth_file.read_text()
        self.assertIn("token_endpoint_auth_method: client_secret_post\n", content)
        self.assertIn(callback, content)
        self.assertIn(digest, content)
        self.assertIn("client_id: panel", content)
        self.assertEqual(content.count("identity_providers:"), 1)
        self.assertNotIn("REPLACE_WITH", content)
        self.assertFalse((await post()).json()["reload_required"])

    async def test_batch_preview_is_ordered_explicit_and_read_only(self):
        second = store.create_service({
            "adapter_id": "jellyfin", "name": "Second test server",
            "base_url": "https://second.internal.test",
            "public_url": "https://second.panel.test", "visibility": "admin",
        }, self.users[0]["id"])
        items = [{"service_id": s["id"], "revision": s["revision"], "auth_mode": mode}
                 for s, mode in ((self.service, "forward_auth"), (second, "oidc"))]
        url = "/api/services/provision/batch-preview"
        first = await self.client.post(url, headers=self.headers[0], json={"services": items})
        reverse = await self.client.post(url, headers=self.headers[0], json={"services": items[::-1]})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), reverse.json())
        payload = first.json()
        self.assertFalse(payload["applied"])
        self.assertTrue(payload["requires_manual_merge"])
        self.assertEqual([item["service_id"] for item in payload["previews"]],
                         sorted(item["service_id"] for item in items))
        self.assertEqual({item["service_id"]: item["auth_mode"] for item in payload["previews"]},
                         {item["service_id"]: item["auth_mode"] for item in items})

    async def test_batch_oidc_preview_matches_r09_fixture_only_with_host_and_route_blocks(self):
        # In-memory candidate only: synthetic services, ASGI transport and the
        # tracked source template; no deployed config, certificate or DNS access.
        template_path = Path(__file__).resolve().parents[2] / "deploy/isolated/haproxy.cfg"
        template = template_path.read_text(encoding="utf-8")
        baseline_routes = _r09_fixture_routes(template)
        services = [store.create_service({
            "adapter_id": "jellyfin", "name": f"Fixture {name}",
            "base_url": f"http://10.0.0.1:{port}",
            "public_url": f"https://{name}.r09.test", "visibility": "admin",
        }, self.users[0]["id"]) for name, port in (("media", 18096), ("archive", 18097))]
        items = [{"service_id": row["id"], "revision": row["revision"], "auth_mode": "oidc"}
                 for row in services]
        url = "/api/services/provision/batch-preview"
        first = await self.client.post(url, headers=self.headers[0], json={"services": items})
        reversed_input = await self.client.post(url, headers=self.headers[0], json={"services": items[::-1]})
        self.assertEqual((first.status_code, reversed_input.status_code), (200, 200))
        self.assertTrue(first.content == reversed_input.content, "batch order must be stable")
        payload = first.json()
        self.assertIs(payload["applied"], False)
        self.assertIs(payload["requires_manual_merge"], True)
        self.assertEqual(len(payload["previews"]), 2)

        acls, labels, mappings, backends = [], [], [], []
        for preview in payload["previews"]:
            self.assertEqual(preview["auth_mode"], "oidc")
            self.assertIs(preview["applied"], False)
            self.assertIs(preview["requires_manual_merge"], True)
            self.assertTrue("REPLACE_WITH_APPLICATION_CALLBACK_URI" in preview["authelia_oidc_client"])
            self.assertTrue("REPLACE_WITH_AUTHELIA_CLI_HASH" in preview["authelia_oidc_client"])
            runtime = preview["required_runtime"]
            self.assertFalse(runtime["applied"])
            self.assertEqual(runtime["required_files"], [])
            self.assertEqual(runtime["mounts"], [])
            self.assertEqual(runtime["haproxy"]["required_features"], ["http"])
            self.assertNotIn("lua-load", preview["haproxy_global"])
            frontend = preview["haproxy_frontend"].splitlines()
            self.assertEqual(len(frontend), 2)
            acl, mapping = frontend
            label = re.fullmatch(r"    acl (\w+) hdr\(Host\) -i ([.a-z0-9-]+) \2:443", acl)
            self.assertIsNotNone(label, "expected a single Host ACL with an exact :443 alias")
            self.assertTrue(mapping.endswith(" if " + label[1]))
            acls.append(acl)
            labels.append(label[1])
            mappings.append(mapping)
            backends.append(preview["haproxy_backend"])

        guard = "    http-request deny unless host_auth or host_panel"
        route_anchor = "    use_backend r09_authelia if host_auth"
        self.assertEqual(template.count(guard), 1)
        self.assertEqual(template.count(route_anchor), 1)
        acl_block = "\n".join(acls) + "\n"
        route_block = "\n".join(mappings) + "\n"
        updated_guard = guard + " or " + " or ".join(labels)
        with_hosts = template.replace(guard, acl_block + updated_guard)
        with_routes = template.replace(route_anchor, route_block + route_anchor) + "\n" + "\n".join(backends)
        candidate = with_routes.replace(guard, acl_block + updated_guard)
        candidates = _r09_fixture_routes(candidate)

        for existing, backend in baseline_routes.items():
            self.assertEqual(candidates.get(existing), backend, "existing route changed")
        for host, backend in (("media.r09.test", "be_fixture_media"), ("archive.r09.test", "be_fixture_archive")):
            self.assertTrue(host not in baseline_routes and candidates.get(host) == backend)
            self.assertTrue(candidates.get(host + ":443") == backend)
        self.assertEqual(len(candidates), len(baseline_routes) + 4)
        self.assertIsNone(candidates.get("unmatched.r09.test"))
        self.assertTrue("    http-request del-header Remote-User" in candidate)
        self.assertNotIn("lua.auth-intercept", candidate)

        missing_allowlist_update = with_routes.replace(guard, acl_block + guard)
        duplicate_host = candidate.replace("archive.r09.test", "media.r09.test")
        missing_backend = candidate.replace(backends[-1], "", 1)
        for incomplete, reason in ((missing_allowlist_update, "r09-host-allowlist"),
                                   (with_hosts, "r09-route-mapping"),
                                   (duplicate_host, "r09-duplicate-host"),
                                   (missing_backend, "r09-backend-definition")):
            with self.assertRaisesRegex(ValueError, reason):
                _r09_fixture_routes(incomplete)

    async def test_batch_preview_refuses_implicit_mode_stale_duplicates_and_nonadmin(self):
        url = "/api/services/provision/batch-preview"
        item = {"service_id": self.service["id"], "revision": self.service["revision"],
                "auth_mode": "forward_auth"}
        for index, items, expected in (
            (1, [item], 403),
            (0, [{k: v for k, v in item.items() if k != "auth_mode"}], 400),
            (0, [{**item, "revision": item["revision"] + 1}], 409),
            (0, [item, item], 400),
            (0, [item] * 21, 400),
        ):
            response = await self.client.post(url, headers=self.headers[index], json={"services": items})
            self.assertEqual(response.status_code, expected, response.text)
            self.assertNotIn("previews", response.json())
        store.create_service({
            "adapter_id": "jellyfin", "name": "Collision",
            "base_url": "https://confidential.internal.test",
            "public_url": "https://MEDIA.panel.test:443/",
        }, self.users[0]["id"])
        response = await self.client.post(url, headers=self.headers[0], json={"services": [item]})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("相同", response.json()["message"])
        self.assertNotIn("previews", response.json())
        self.assertNotIn("confidential.internal.test", response.text)


class SsoBundleApplyContracts(unittest.TestCase):
    def _bundle(self, root: Path) -> None:
        (root / "authelia").mkdir()
        (root / ".nas-panel-deployment-bundle").write_text(
            "NAS_PANEL_SSO_BUNDLE_V1\n", encoding="utf-8",
        )
        (root / "bundle.json").write_text(json.dumps({
            "version": 1,
            "targets": [
                {"kind": "haproxy_frontend", "path": "haproxy.cfg"},
                {"kind": "haproxy_backends", "path": "haproxy.cfg"},
                {"kind": "authelia", "path": "authelia/configuration.yml"},
            ],
        }), encoding="utf-8")
        (root / "haproxy.cfg").write_text(
            "global\n"
            "frontend https-in\n"
            "    # NAS_PANEL_MANAGED_HAPROXY_FRONTEND_BEGIN\n"
            "    # NAS_PANEL_MANAGED_HAPROXY_FRONTEND_END\n"
            "backend old\n"
            "    # NAS_PANEL_MANAGED_HAPROXY_BACKENDS_BEGIN\n"
            "    # NAS_PANEL_MANAGED_HAPROXY_BACKENDS_END\n",
            encoding="utf-8",
        )
        (root / "authelia/configuration.yml").write_text(
            "# NAS_PANEL_MANAGED_AUTHELIA_BEGIN\n"
            "# NAS_PANEL_MANAGED_AUTHELIA_END\n", encoding="utf-8",
        )
        for path in (root / ".nas-panel-deployment-bundle", root / "bundle.json",
                     root / "haproxy.cfg", root / "authelia/configuration.yml"):
            os.chmod(path, 0o640)

    def _preview(self):
        return {
            "service_id": "a" * 32,
            "haproxy_common": "    option forwardfor\n",
            "haproxy_frontend": "    acl host_media hdr(Host) -i media.panel.test\n"
                                "    use_backend be_media if host_media\n",
            "haproxy_authelia_backend": "backend be_authelia\n    mode http\n",
            "haproxy_backend": "backend be_media\n"
                               "    mode http\n"
                               "    server media 127.0.0.1:8096 check\n",
            "authelia_access_control": "access_control:\n"
                                       "  default_policy: deny\n"
                                       "  rules:\n"
                                       "    - domain: media.panel.test\n"
                                       "      policy: two_factor\n",
            "authelia_oidc_client": "",
        }

    def test_default_preflight_is_read_only_and_requires_explicit_mount(self):
        with TemporaryDirectory() as directory, patch.multiple(
            config, SSO_DEPLOYMENT_ROOT="", SSO_APPLY_ENABLED=False,
        ):
            plan = service_actions._bundle_plan([self._preview()])
            self.assertFalse(plan["ready"])
            self.assertFalse(plan["applied"])
            self.assertFalse(plan["can_apply"])
            self.assertEqual(plan["errors"][0]["code"], "deployment_bundle_not_configured")

    def test_marker_manifest_and_managed_blocks_gate_apply(self):
        with TemporaryDirectory() as directory, patch.multiple(
            config, SSO_DEPLOYMENT_ROOT=directory, SSO_APPLY_ENABLED=True,
        ), patch.object(service_actions.service_store, "record_audit_event"):
            root = Path(directory)
            self._bundle(root)
            preview = self._preview()
            plan = service_actions._bundle_plan([preview])
            self.assertTrue(plan["ready"], plan["errors"])
            self.assertFalse(plan["applied"])
            self.assertTrue(any(item["changed"] for item in plan["files"]))
            applied = service_actions._apply_bundle(plan, "a" * 64, ["service"], [preview])
            self.assertTrue(applied["applied"], applied)
            self.assertTrue((root / applied["backup"]).is_dir())
            self.assertIn("be_media", (root / "haproxy.cfg").read_text(encoding="utf-8"))
            self.assertIn("access_control:", (root / "authelia/configuration.yml").read_text(encoding="utf-8"))

    def test_forward_auth_requires_explicit_lua_runtime_mount_and_loader(self):
        with TemporaryDirectory() as directory, patch.multiple(
            config, SSO_DEPLOYMENT_ROOT=directory, SSO_APPLY_ENABLED=True,
        ):
            root = Path(directory)
            self._bundle(root)
            preview = self._preview()
            preview["required_runtime"] = {
                "required_files": [
                    {"path": "<deployment>/haproxy-lua/http.lua"},
                    {"path": "<deployment>/haproxy-lua/auth-request.lua"},
                ],
            }
            plan = service_actions._bundle_plan([preview])
            self.assertFalse(plan["ready"])
            self.assertIn(
                "deployment_runtime_file_missing",
                {item["code"] for item in plan["errors"]},
            )

    def test_write_failure_rolls_back_already_replaced_target(self):
        with TemporaryDirectory() as directory, patch.multiple(
            config, SSO_DEPLOYMENT_ROOT=directory, SSO_APPLY_ENABLED=True,
        ), patch.object(service_actions.service_store, "record_audit_event"):
            root = Path(directory)
            self._bundle(root)
            preview = self._preview()
            plan = service_actions._bundle_plan([preview])
            original = (root / "haproxy.cfg").read_text(encoding="utf-8")
            real_write = service_actions._atomic_bundle_write
            calls = {"count": 0}

            def fail_on_second_backup(path, content, mode):
                calls["count"] += 1
                if calls["count"] == 3:
                    raise OSError("fixture write failure")
                return real_write(path, content, mode)

            with patch.object(service_actions, "_atomic_bundle_write", side_effect=fail_on_second_backup):
                result = service_actions._apply_bundle(plan, "a" * 64, ["service"], [preview])
            self.assertFalse(result["applied"])
            self.assertEqual(result["errors"][-1]["code"], "sso_apply_rolled_back")
            self.assertEqual((root / "haproxy.cfg").read_text(encoding="utf-8"), original)
