"""Validate the exact generated combined access policy with real Authelia.
This checks policy semantics, not actual second-factor browser enrollment.
"""
from __future__ import annotations
import os,json,pathlib,subprocess,sys,tempfile
from unittest.mock import patch
import yaml
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/"server"))
from app import config
from app.integrations.provisioning import build_preview,combine_bridge_previews

def run():
    authelia=os.environ["NAS_TEST_AUTHELIA"]
    music={"id":"a"*32,"revision":1,"slug":"music","name":"Music","adapter_id":"webmusic",
           "base_url":"https://music.internal.test","public_url":"https://music.bridge.test","visibility":"members",
           "allowed_groups":[],"settings":{"authelia_groups":["family"]}}
    qb={"id":"b"*32,"revision":2,"slug":"qb","name":"QB","adapter_id":"qbittorrent",
        "base_url":"https://qb.internal.test","public_url":"https://qb.bridge.test","visibility":"admin","allowed_groups":[],"settings":{}}
    with patch.multiple(config,PANEL_PUBLIC_ORIGIN="https://panel.bridge.test",OIDC_ISSUER_URL="https://auth.bridge.test",
                        AUTHELIA_COOKIE_DOMAIN="bridge.test",SESSION_COOKIE_SECURE=True,OIDC_ADMIN_GROUPS=["admins"]), \
            tempfile.TemporaryDirectory(prefix="nas-authelia-policy-") as tmp:
        root=pathlib.Path(tmp);cfg=root/"configuration.json";users=root/"users.json"
        combined=combine_bridge_previews([build_preview(music,"session_bridge"),build_preview(qb,"session_bridge",reviewed_qbit_version="v5.3.1")])
        access=yaml.safe_load(combined["authelia_access_control"])["access_control"]
        users.write_text(json.dumps({"users":{}}))
        cfg.write_text(json.dumps({
            "authentication_backend":{"password_reset":{"disable":True},"file":{"path":str(users)}},
            "access_control":access,
            "session":{"secret":"s"*64,"cookies":[{"name":"nas_panel_identity","domain":"bridge.test",
                "authelia_url":"https://auth.bridge.test","default_redirection_url":"https://panel.bridge.test"}]},
            "identity_validation":{"reset_password":{"jwt_secret":"j"*64}},
            "storage":{"encryption_key":"e"*64,"local":{"path":str(root/"db.sqlite3")}},
            "notifier":{"filesystem":{"filename":str(root/"notification.txt")}}
        }))
        check=subprocess.run([authelia,"config","validate","--config",str(cfg)],capture_output=True,text=True,timeout=15)
        assert check.returncode==0,check.stderr[-1000:]+check.stdout[-1000:]
        for url,group,policy in [
          ("https://music.bridge.test/","family","two_factor"),
          ("https://music.bridge.test/","admins","two_factor"),
          ("https://music.bridge.test/","outsider","deny"),
          ("https://qb.bridge.test/","family","deny"),
          ("https://qb.bridge.test/","admins","two_factor"),
          ("https://panel.bridge.test/api/browser-bridge/start","family","two_factor"),
          ("https://panel.bridge.test/api/browser-bridge/status/"+"a"*32,"family","two_factor"),
          ("https://panel.bridge.test/api/browser-bridge/status/invalid","family","deny"),
          ("https://panel.bridge.test/api/auth/callback","family","deny"),
        ]:
            r=subprocess.run([authelia,"access-control","check-policy","--config",str(cfg),"--url",url,
                "--username","fixture-user","--groups",group],capture_output=True,text=True,timeout=15)
            assert r.returncode==0,(r.returncode,r.stderr[-500:])
            # Prioritize exact policy summary rather than occurrence in the
            # tabular list of all candidate rules.
            matches=[line.strip() for line in r.stdout.splitlines() if "policy" in line.lower()]
            print(url.split("bridge.test",1)[1],group,matches[-2:])
            assert any(line.startswith(f"The policy '{policy}' ") and "will be applied to this request" in line for line in matches),(url,group,policy,r.stdout[-1600:])
        print("PASS actual Authelia combined policy verification")
if __name__=="__main__":run()
