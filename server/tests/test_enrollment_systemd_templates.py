"""Static install-contract checks; never install/start units or touch /run."""
import configparser
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[2]/"deploy/enrollment/systemd"

def unit(name):
    p=configparser.ConfigParser(interpolation=None,strict=False)
    p.optionxform=str
    p.read(ROOT/name,encoding="utf-8")
    return p

class SystemdTest(unittest.TestCase):
    def service(self,name,command):
        p=unit(f"nas-panel-sso-{name}@.service");s=p["Service"];u=p["Unit"]
        self.assertEqual(s["Type"],"oneshot")
        self.assertEqual(s["User"],"root")
        self.assertEqual(s["Group"],"root")
        self.assertEqual(s["Restart"],"no")
        self.assertEqual(s["UMask"],"0077")
        self.assertEqual(s["ExecStart"],"/opt/nas-panel/venv/bin/python -IB /opt/nas-panel/server/enrollment_admin.py --panel-uid %i "+command)
        self.assertEqual(s["ProtectSystem"],"strict");self.assertEqual(s["NoNewPrivileges"],"yes")
        self.assertNotIn("RuntimeDirectory",s)
        self.assertNotIn("RuntimeDirectoryPreserve",s)
        self.assertNotIn("Wants",u);self.assertNotIn("Requires",u)
        self.assertNotIn("Environment",s);self.assertNotIn("EnvironmentFile",s)
        self.assertNotIn("ExecStartPre",s);self.assertNotIn("ExecStartPost",s)
        self.assertNotIn("ExecStop",s);self.assertNotIn("Install",p)
        return p

    def test_renew_only_when_explicit_and_private_state_exists(self):
        p=self.service("renew","runtime-renew");s=p["Service"]
        # Multiple associative Conditions are intentional; parser keeps last.
        self.assertEqual(p["Unit"]["ConditionPathExists"],"|/run/nas-panel-native-admission/current.json")
        raw=(ROOT/"nas-panel-sso-renew@.service").read_text()
        self.assertIn("ConditionPathExists=|/run/nas-panel-active-state/current.json",raw)
        self.assertIn("ConditionPathExists=/var/lib/nas-panel-enrollment/authority.sqlite",raw)
        self.assertEqual(s["ReadWritePaths"],"/var/lib/nas-panel-enrollment /run/nas-panel-active /run/nas-panel-active-state -/run/nas-panel-native-admission")
        self.assertNotIn("PrivateNetwork",s);self.assertNotIn("ProtectProc",s)
        self.assertEqual(s["RestrictAddressFamilies"],"AF_UNIX AF_INET AF_INET6")
        self.assertEqual(s["TimeoutStartSec"],"25s")
        t=unit("nas-panel-sso-renew@.timer")
        self.assertNotIn("Install",t);self.assertNotIn("OnBootSec",t["Timer"])
        self.assertEqual(t["Timer"]["OnActiveSec"],"1s")
        self.assertEqual(t["Timer"]["OnUnitInactiveSec"],"15s")
        self.assertEqual(t["Timer"]["AccuracySec"],"1s")
        self.assertEqual(t["Timer"]["Unit"],"nas-panel-sso-renew@%i.service")
        self.assertEqual(t["Timer"]["Persistent"],"false");self.assertEqual(t["Timer"]["WakeSystem"],"false")
        self.assertLess(25+15+1,55) # outer timeout + wait + timer accuracy < lease

    def test_proposal_poll_cannot_renew_and_uses_no_network(self):
        p=self.service("poll","poll");s=p["Service"]
        self.assertEqual(p["Unit"]["ConditionPathExists"],"/var/lib/nas-panel-enrollment/authority.sqlite")
        self.assertEqual(s["ReadWritePaths"],"/var/lib/nas-panel-enrollment /run/nas-panel-enrollment /run/nas-panel-enrollment-inbox")
        self.assertEqual(s["CapabilityBoundingSet"],"CAP_DAC_OVERRIDE")
        self.assertEqual(s["PrivateNetwork"],"yes");self.assertEqual(s["RestrictAddressFamilies"],"AF_UNIX")
        t=unit("nas-panel-sso-poll@.timer")
        self.assertEqual(t["Timer"]["Unit"],"nas-panel-sso-poll@%i.service")
        self.assertEqual(t["Timer"]["OnUnitInactiveSec"],"60s")
        self.assertEqual(t["Timer"]["Persistent"],"false")
        self.assertEqual(t["Timer"]["WakeSystem"],"false")
        self.assertEqual(t["Install"]["WantedBy"],"timers.target")

    def test_auto_is_opt_in_and_separate_from_staging_poll(self):
        p=self.service("auto","runtime-auto-reconcile");s=p["Service"]
        self.assertEqual(p["Unit"]["ConditionPathExists"],"/var/lib/nas-panel-enrollment/authority.sqlite")
        self.assertEqual(s["ReadWritePaths"],"/var/lib/nas-panel-enrollment /run/nas-panel-enrollment /run/nas-panel-enrollment-inbox /run/nas-panel-active /run/nas-panel-active-state -/run/nas-panel-native-admission")
        self.assertNotIn("PrivateNetwork",s)
        self.assertEqual(s["RestrictAddressFamilies"],"AF_UNIX AF_INET AF_INET6")
        self.assertEqual(s["TimeoutStartSec"],"300s")
        t=unit("nas-panel-sso-auto@.timer")
        self.assertNotIn("Install",t);self.assertNotIn("OnBootSec",t["Timer"])
        self.assertEqual(t["Unit"]["Conflicts"],"nas-panel-sso-poll@%i.timer")
        self.assertEqual(t["Timer"]["Unit"],"nas-panel-sso-auto@%i.service")
        self.assertEqual(t["Timer"]["OnUnitInactiveSec"],"30s")
        self.assertEqual(t["Timer"]["Persistent"],"false");self.assertEqual(t["Timer"]["WakeSystem"],"false")

    def test_tmpfiles_keeps_bound_directories_and_private_state(self):
        rows=[l.split() for l in (ROOT/"nas-panel-sso.conf.example").read_text().splitlines() if l and not l.startswith("#")]
        self.assertEqual(rows,[
            ["d","/run/nas-panel-enrollment","0755","root","root","-"],
            ["d","/run/nas-panel-enrollment-inbox","0700","9912","9912","-"],
            ["d","/run/nas-panel-active","0755","root","root","-"],
            ["d","/run/nas-panel-active-state","0700","root","root","-"],
            ["d","/run/nas-panel-native-admission","0700","root","root","-"],
        ])
