"""Service configuration semantics must not revoke real shared observation consent.

Both the write path (admin PATCH) and history path (SQLite-backed synthetic
downloader sampling) use the normal runtime routes; no external services.
"""
from contextlib import closing
import json
import sqlite3
import unittest

from app import auth, shared_downloads
from app.integrations import store
from tools.panel_backup import _verify_sqlite

if __package__:
    from . import test_shared_downloads as observation_fixture
else:
    import test_shared_downloads as observation_fixture


class SharedDownloadPolicy(unittest.IsolatedAsyncioTestCase):
    # Share only setup/helpers, keeping this independent regression group
    # from running the other test suite a second time.
    asyncSetUp = observation_fixture.SharedDownloads.asyncSetUp
    make = observation_fixture.SharedDownloads.make
    api = observation_fixture.SharedDownloads.api
    enable = observation_fixture.SharedDownloads.enable
    event_count = observation_fixture.SharedDownloads.event_count

    async def edit(self, data, *, revision=None):
        token = auth.create_session(self.admin,"")
        try:
            return await self.panel.patch(f"/api/services/{self.s['id']}", json={
                "revision":store.get_service(self.s['id'])["config_revision"] if revision is None else revision, **data,
            },headers={"cookie":auth.SESSION_COOKIE+"="+token,"origin":self.url,"X-NAS-User-ID":self.admin["id"]})
        finally:
            auth.revoke_session(token)

    async def before(self, visibility, settings, groups=None, *, legacy=False):
        if groups is None:
            groups=[] if visibility=="members" else ["media"]
        row=store.update_service(self.s["id"],{"visibility":visibility, "allowed_groups":groups}, self.admin["id"])
        if legacy:
            with closing(store._connect()) as db, db:
                db.execute("UPDATE services SET settings_json=? WHERE id=?", (json.dumps(settings),row["id"]))
                if visibility=="groups":
                    db.execute("UPDATE services SET allowed_groups_json=? WHERE id=?", (json.dumps(groups),row["id"]))
        else:
            store.update_service(row["id"],{"settings":settings},self.admin["id"])
        self.s=store.get_service(row["id"])
        self.grant=await self.enable()
        await self.observer.tick()
        self.progress=1
        await self.observer.tick()
        self.assertEqual(self.event_count(),1)
        self.assertEqual(len(shared_downloads.grants()),1)
        self.assertTrue(store.collection_activity(self.alice))

    def assertConsent(self, *, preserved):
        row=store.get_service(self.s["id"])
        self.assertEqual(len(shared_downloads.grants()), int(preserved))
        self.assertEqual(self.event_count(), int(preserved))
        if preserved:
            self.assertEqual(shared_downloads.grants(),[(row["id"],self.s["download_revision"],self.grant)])
            self.assertEqual(row["download_revision"], self.s["download_revision"])
            self.assertEqual(row["sso_revision"], self.s["sso_revision"])
            self.assertTrue(store.collection_activity(self.alice))
        else:
            self.assertGreater(row["download_revision"],self.s["download_revision"])
        return row

    async def test_policy_legacy_member_empty_groups_from_full_form_is_noop(self):
        await self.before("members", {}, legacy=True)
        original=self.s
        # This is the actual browser editing payload for an old member service:
        # it emits an explicit empty Authelia group list, though none was stored.
        body={key:original[key] for key in ("name","icon","adapter_id","base_url","public_url","visibility","allowed_groups","credential_mode")}
        response=await self.edit(body|{"settings":{"authelia_groups":[]}})
        self.assertEqual(response.status_code,200,response.text)
        row=self.assertConsent(preserved=True)
        self.assertEqual(row["config_revision"],original["config_revision"])
        # Also an unrelated real name change does not start a new auth epoch.
        response=await self.edit(body|{"name":"new-name","settings":{"authelia_groups":[]}})
        self.assertEqual(response.status_code,200,response.text)
        row=self.assertConsent(preserved=True)
        self.assertGreater(row["config_revision"],original["config_revision"])
        self.assertEqual((await self.api(rev=row["config_revision"])).json()["grant"],self.grant)

    async def test_policy_legacy_member_reorder_and_duplicate_groups(self):
        await self.before("members", {"authelia_groups":["friends","family","family"]}, legacy=True)
        for settings in ({"authelia_groups":["family","friends"]},
                         {"authelia_groups":["friends","family","friends"]}):
            response=await self.edit({"settings":settings})
            self.assertEqual(response.status_code,200,response.text)
            row=self.assertConsent(preserved=True)
            self.assertEqual(row["config_revision"],self.s["config_revision"])

    async def test_policy_legacy_null_is_equivalent_to_default_empty(self):
        await self.before("members", {"authelia_groups":None}, legacy=True)
        for settings in ({}, {"authelia_groups":[]}, None):
            response=await self.edit({"settings":settings})
            self.assertEqual(response.status_code,200,response.text)
            self.assertConsent(preserved=True)
            self.assertEqual(store.get_service(self.s["id"])["config_revision"],self.s["config_revision"])

    async def test_policy_allowed_groups_order_duplicates_and_actual_removal(self):
        await self.before("groups", {"authelia_groups":["family"]}, groups=["media","music","music"], legacy=True)
        self.assertFalse(store.collection_activity(self.bob))
        response=await self.edit({"allowed_groups":["music","media","media"]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertConsent(preserved=True)
        self.assertFalse(store.collection_activity(self.bob))
        response=await self.edit({"allowed_groups":["games"]})
        self.assertEqual(response.status_code,200,response.text)
        row=self.assertConsent(preserved=False)
        self.assertGreater(row["sso_revision"],self.s["sso_revision"])
        self.assertFalse(store.collection_activity(self.alice))
        self.assertFalse(store.collection_activity(self.bob))
        # Restoring the old policy cannot resurrect revoked consent.
        await self.edit({"allowed_groups":["media","music"]})
        self.assertConsent(preserved=False)

    async def test_policy_actual_edge_group_changes_are_not_equal(self):
        await self.before("members", {"authelia_groups":["Family","family"]}, legacy=True)
        response=await self.edit({"settings":{"authelia_groups":["family"]}})
        self.assertEqual(response.status_code,200,response.text)
        row=self.assertConsent(preserved=False)
        self.assertGreater(row["sso_revision"],self.s["sso_revision"])
        await self.edit({"settings":{"authelia_groups":["Family","family"]}})
        self.assertConsent(preserved=False)

    async def test_policy_unknown_settings_arrays_preserve_meaningful_order(self):
        await self.before("members", {"authelia_groups":["family"],"collector_options":["a","b"]}, legacy=True)
        response=await self.edit({"settings":{"authelia_groups":["family"],"collector_options":["b","a"]}})
        self.assertEqual(response.status_code,200,response.text)
        row=self.assertConsent(preserved=False)
        self.assertEqual(row["sso_revision"],self.s["sso_revision"])

    async def test_policy_stale_requests_still_fail_and_backup_restart_preserves_consent(self):
        await self.before("members", {"authelia_groups":[]}, legacy=True)
        old=self.s
        with closing(store._connect()) as db,db:
            db.execute("ALTER TABLE services DROP COLUMN download_revision")
            db.execute("UPDATE nas_service_schema SET version=4")
        _verify_sqlite(self.path,check_restore_compatibility=True)
        store.initialize_store()
        await self.edit({"name":"new","settings":{}})
        new=self.assertConsent(preserved=True)
        self.assertGreater(new["config_revision"],old["config_revision"])
        response=await self.edit({"name":"new","settings":{"authelia_groups":[]}}, revision=old["config_revision"])
        self.assertEqual(response.status_code,409,response.text)
        # Revisions, grants, events and legacy/normalized JSON remain valid.
        backup=self.path.with_suffix(".copy")
        with closing(store._connect()) as src, closing(sqlite3.connect(backup)) as dest:
            src.backup(dest)
        _verify_sqlite(backup,check_restore_compatibility=True)
        store.initialize_store()
        self.assertConsent(preserved=True)

    async def test_policy_credential_mode_change_still_requires_reset_and_revokes(self):
        await self.before("members", {"authelia_groups":[]}, legacy=True)
        rejected=await self.edit({"credential_mode":"per-user","settings":{}})
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.assertConsent(preserved=True)
        result=await self.edit({"credential_mode":"per-user","settings":{},"confirm_credentials_reset":True})
        self.assertEqual(result.status_code,200,result.text)
        row=self.assertConsent(preserved=False)
        self.assertGreater(row["sso_revision"],self.s["sso_revision"])

    async def test_policy_endpoint_change_with_confirmation_retires_prior_consent(self):
        await self.before("members", {"authelia_groups":["family","family"]}, legacy=True)
        rejected=await self.edit({"base_url":"https://new.test","settings":{"authelia_groups":["family"]}})
        self.assertEqual(rejected.status_code,409,rejected.text)
        self.assertConsent(preserved=True)
        updated=await self.edit({"base_url":"https://new.test","settings":{"authelia_groups":["family"]},
                                 "confirm_credentials_reset":True})
        self.assertEqual(updated.status_code,200,updated.text)
        row=self.assertConsent(preserved=False)
        self.assertGreater(row["sso_revision"],self.s["sso_revision"])

    async def test_policy_visibility_change_retires_prior_consent(self):
        await self.before("members", {}, legacy=True)
        response=await self.edit({"visibility":"groups","allowed_groups":["media"],"settings":{"authelia_groups":[]}})
        self.assertEqual(response.status_code,200,response.text)
        row=self.assertConsent(preserved=False)
        self.assertGreater(row["sso_revision"],self.s["sso_revision"])

    async def test_policy_shared_credential_rotation_remains_distinct(self):
        await self.before("members", {"authelia_groups":[]}, legacy=True)
        self.assertConsent(preserved=True)
        store.save_credentials(self.s["id"],self.admin["id"],{"username":"new","password":"new"},self.admin["id"])
        self.assertConsent(preserved=False)

    async def test_policy_new_records_canonicalize_only_known_set_valued_groups(self):
        fixture={"adapter_id":"qbittorrent","credential_mode":"shared","name":"new",
                 "visibility":"members","base_url":"https://downloads.test","public_url":"https://ui.test"}
        for settings,expected in (
            ({"authelia_groups":[]}, {}),
            ({"authelia_groups":None}, {}),
            ({"authelia_groups":["z","A","z"],"other":["z","A","z"]},
             {"authelia_groups":["A","z"],"other":["z","A","z"]}),
        ):
            result=store.create_service(fixture|{"settings":settings},self.admin["id"])
            self.assertEqual(result["settings"],expected)
            self.assertEqual(result["config_revision"],1)
        # REST retains its original write validator and limit before do-no-harm
        # normalization. Blank, control-containing and overlong lists still fail.
        fixture |= {"adapter_id":"rest-http","credential_mode":"per-user"}
        for groups in (None, ["x"]*33, [" "], ["bad\nname"], [7]):
            with self.assertRaisesRegex(ValueError,"Authelia"):
                store.create_service(fixture|{"settings":{"authelia_groups":groups}},self.admin["id"])
