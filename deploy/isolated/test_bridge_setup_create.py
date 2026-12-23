"""Local test-only fixture contract checks; never invoke real Docker."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import tempfile
import unittest

import bridge_setup_create as f


class SetupCreateFixtureTests(unittest.TestCase):
    def test_canonical_spec_only_replaces_missing_role_image_ids(self):
        spec={"services":{r:{"image":"local/"+r+":fixture","pull_policy":"never","restart":"no",
                             "environment":{"LITERAL":"value"}} for r in f.ROLES}}
        with patch.object(f,"immutable_image",side_effect=lambda x:"sha256:"+("a" if "haproxy" in x else "b")*64) as m:
            out=f.canonical_spec(spec)
        self.assertEqual(m.call_count,2)
        self.assertEqual(out["services"]["panel"]["image"],"local/panel:fixture")
        self.assertEqual(out["services"]["webmusic"]["image"],"local/webmusic:fixture")
        self.assertEqual(out["services"]["haproxy"]["image"],"sha256:"+"a"*64)
        self.assertEqual(out["services"]["authelia"]["image"],"sha256:"+"b"*64)
        self.assertEqual(out["services"]["panel"]["environment"],{"LITERAL":"value"})

    def test_no_fixture_literal_interpolation_or_dependency(self):
        spec={"services":{r:{"image":"local/"+r+":fixture","pull_policy":"never","restart":"no",
                             "environment":{"X":"value"}} for r in f.ROLES}}
        spec["services"]["panel"]["environment"]["X"]="${SECRET}"
        with patch.object(f,"immutable_image",return_value="sha256:"+"a"*64):
            with self.assertRaises(RuntimeError):f.canonical_spec(spec)
        spec["services"]["panel"]["environment"]["X"]="value"
        spec["services"]["webmusic"]["depends_on"]=["other"]
        with patch.object(f,"immutable_image",return_value="sha256:"+"a"*64):
            with self.assertRaises(RuntimeError):f.canonical_spec(spec)

    def test_request_only_expected_networks_and_paths_not_container_ids(self):
        spec={"services":{
            "haproxy":{"image":"sha256:"+"a"*64,"networks":{"fixture":{"ipv4_address":"172.25.10.2"},"app":{"ipv4_address":"172.25.20.2"}}},
            "authelia":{"image":"sha256:"+"b"*64,"networks":{"fixture":{"ipv4_address":"172.25.10.3"}}},
            "panel":{"image":"candidate:fixture","networks":{"fixture":{"ipv4_address":"172.25.10.4"}}},
            "webmusic":{"image":"ghcr.io/owner/webmusic@sha256:"+"c"*64,"networks":{"app":{"ipv4_address":"172.25.20.5"},
                                                                                "egress":{"ipv4_address":"172.25.30.5","gw_priority":1}}}}}
        net={"app":{"name":"app","gateway":"172.25.20.1"},"egress":{"name":"egress","gateway":"172.25.30.1"}}
        q=f.request(spec,Path("/root/review/compose.json"),"dedicated","172.25.10.0/24",
                    {"panel":"172.25.10.4","webmusic":"172.25.20.5"},net,"identity",Path("/root/review/tls"),
                    SimpleNamespace(root=Path("/var/lib/nas-panel-enrollment/runtime")),Path("/root/review/idp"),
                    Path("/root/review/base.json"),"a"*32,("https://panel.r09.test","https://auth.r09.test","https://music.r09.test"))
        self.assertEqual(q["networks"]["identity"]["gateway"],"172.25.10.1")
        self.assertEqual(q["networks"]["egress"]["subnet"],"172.25.30.0/24")
        self.assertEqual(q["roles"]["webmusic"]["addresses"],{"app":"172.25.20.5","egress":"172.25.30.5"})
        self.assertNotIn("cid",q["roles"]["haproxy"])
        self.assertNotIn("service_id",q["candidate"])
        self.assertEqual(q["files"]["upstream_cert"],"/root/review/tls/relay.pem")

    def test_cli_passes_explicit_root_interpreter_no_raw_error(self):
        got={"state":"NOT_APPLIED"}
        with patch.object(f.subprocess,"run",return_value=SimpleNamespace(returncode=0,stdout=json.dumps(got).encode(),stderr=b"")) as mock:
            self.assertEqual(f.cli(Path("/root/source"),"enrollment_setup.py","setup-plan","request","--output","plan"),got)
        self.assertEqual(mock.call_args.args[0][1:4],["-IB","/root/source/server/enrollment_setup.py","setup-plan"])
        safe=b"Create-only operation refused (create_existing_unknown_service). If a creation intent exists, retain stopped candidates and reconcile; no automatic retry."
        with patch.object(f.subprocess,"run",return_value=SimpleNamespace(returncode=1,stdout=b"",stderr=safe)):
            self.assertEqual(f.cli(Path("/root/source"),"enrollment_setup_create.py","create-only","plan",rejected={"create_existing_unknown_service"}),
                             "create_existing_unknown_service")
        with patch.object(f.subprocess,"run",return_value=SimpleNamespace(returncode=1,stdout=b"",stderr=b"secret-value")):
            with self.assertRaises(f.SafeCLIError) as cm:f.cli(Path("/root/source"),"enrollment_setup_create.py","create-only","plan")
            self.assertEqual(cm.exception.reason,"unclassified")
            self.assertNotIn("secret-value",str(cm.exception))

    def test_approved_start_cli_only_uses_disposable_ca_and_redacts_errors(self):
        safe=b"Closed start refused (start_existing_idp_data). Keep the recorded state; no automatic retry or rollback."
        with patch.dict(os.environ,{"SSL_CERT_FILE":"/root/disposable/ca.pem"}),patch.object(
                f.subprocess,"run",return_value=SimpleNamespace(returncode=1,stdout=b"",stderr=safe)) as run:
            self.assertEqual(f.cli(Path("/root/source"),"enrollment_setup_start.py","start-closed","plan",
                rejected={"start_existing_idp_data"}),"start_existing_idp_data")
            self.assertEqual(run.call_args.kwargs["env"]["SSL_CERT_FILE"],"/root/disposable/ca.pem")
            self.assertIn("/root/source/server/enrollment_setup_start.py",run.call_args.args[0])
        with patch.dict(os.environ,{"SSL_CERT_FILE":"/root/disposable/ca.pem"}),patch.object(
                f.subprocess,"run",return_value=SimpleNamespace(returncode=1,stdout=b"",stderr=b"sensitive")):
            with self.assertRaises(f.SafeCLIError) as cm:f.cli(Path("/root/source"),"enrollment_setup_start.py","start-plan")
            self.assertEqual(cm.exception.reason,"unclassified")

    def test_actual_state_shape_and_unchanged_no_mutation_guard(self):
        cid="a"*64;img="sha256:"+"b"*64
        with patch.object(f.s,"docker",return_value=f"{cid}|{img}|created|false|0|0001-01-01T00:00:00Z|0".encode()):
            self.assertEqual(f.state_of(cid)[2:5],["created","false","0"])
        with patch.object(f.s,"docker",return_value=f"{cid}|{img}|created|false|8|0001-01-01T00:00:00Z|0".encode()):
            with self.assertRaises(RuntimeError):f.state_of(cid)
        with tempfile.TemporaryDirectory() as d:
            r=Path(d);state=r/"state";active=r/"active";private=r/"private"
            for p in (state,active,private):p.mkdir()
            before={"panel":[cid,img,"running","true","8","timestamp","0"],"webmusic":[cid,img,"running","true","9","timestamp","0"],
                    "haproxy":None,"authelia":None}
            with patch.object(f,"snapshot",return_value=before),patch.object(f.s,"STATE",state),patch.object(f.s,"ACTIVE",active),patch.object(f,"PRIVATE_CONNECTOR",private):
                f.no_creation("fixture",before)
                (state/"setup-create-v1.json").write_text("intent")
                with self.assertRaises(RuntimeError):f.no_creation("fixture",before)

    def test_private_file_and_drift_restore(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"compose.json"
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,"wb") as stream:stream.write(b"{}")
            f.replace_review(path,b"{}\n")
            self.assertEqual(path.read_bytes(),b"{}\n")
            self.assertEqual(stat_mode(path),0o600)
            f.replace_review(path,b"{}")
            self.assertEqual(path.read_bytes(),b"{}")
            symlink=Path(d)/"alias";symlink.symlink_to(path)
            with self.assertRaises(OSError):f.replace_review(symlink,b"bad")


def stat_mode(path):return path.stat().st_mode&0o777

if __name__=="__main__":unittest.main()
