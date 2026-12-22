from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from app import auth,config
from app.integrations.bridge_authority import BridgeAuthority
from app.integrations.bridge_coordinator import VerifiedPrincipal
from app.integrations.browser_session import BrowserSessionError

ISSUER="https://auth.example.test"
P=VerifiedPrincipal(ISSUER,"subject-1","same-name")
Q=VerifiedPrincipal(ISSUER,"subject-2","same-name")
COOKIE="synthetic-authelia-cookie-value-1"
OTHER="synthetic-authelia-cookie-value-2"

class BridgeAuthorityTests(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(config,AUTH_DB_PATH=root/"auth.db",
            SESSION_SECRET="a"*40,OIDC_ISSUER_URL=ISSUER))
        auth.initialize_store()
        self.token=auth.create_session(auth.build_user({"iss":ISSUER,"sub":P.subject,
                                                       "preferred_username":P.preferred_username}),"fixture-token")
        self.other=auth.create_session(auth.build_user({"iss":ISSUER,"sub":Q.subject,
                                                       "preferred_username":Q.preferred_username}),"fixture-token")
        self.tick=0
        self.authority=BridgeAuthority(clock=lambda:self.tick)

    def capture(self):
        self.authority.capture_verified_callback(self.token,P,COOKIE,validated_remote_user=P.preferred_username)

    def check(self,cookie=COOKIE,name=P.preferred_username):
        return self.authority.for_authenticated_request(auth._hash(self.token),cookie,validated_remote_user=name)

    def test_exact_session_cookie_and_remote_user(self):
        self.capture()
        self.assertEqual(self.check(),P)
        for cookie,name in ((OTHER,P.preferred_username),(COOKIE,"other-user")):
            with self.assertRaises(BrowserSessionError):
                self.check(cookie,name)

    def test_same_username_is_not_same_subject(self):
        self.capture()
        with self.assertRaises(BrowserSessionError):
            self.authority.capture_verified_callback(self.other,Q,COOKIE,validated_remote_user=Q.preferred_username)
        with self.assertRaises(BrowserSessionError):
            self.authority.capture_verified_callback(self.token,Q,OTHER,validated_remote_user=Q.preferred_username)
        with self.assertRaises(BrowserSessionError):
            self.authority.for_authenticated_request(auth._hash(self.other),COOKIE,validated_remote_user=Q.preferred_username)

    def test_rotation_without_fresh_oidc_rejected_and_revocation(self):
        self.capture()
        with self.assertRaises(BrowserSessionError):
            self.authority.capture_verified_callback(self.token,P,OTHER,validated_remote_user=P.preferred_username)
        auth.revoke_session(self.token)
        with self.assertRaises(BrowserSessionError):
            self.check()

    def test_cache_does_not_store_raw_cookie_and_expires(self):
        self.capture()
        self.assertNotIn(COOKIE,repr(self.authority._records))
        self.tick+=43201
        with self.assertRaises(BrowserSessionError):
            self.check()
