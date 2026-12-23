"""Dual closed observer regression: no fake positive authority or Docker apply."""
import copy
import csv
import hashlib
from http.server import ThreadingHTTPServer
import shutil
import ssl
import subprocess
from threading import Thread
import io
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import enrollment_dual as dual, enrollment_host as h, enrollment_runtime as rt
from app import enrollment_dual_runtime as dr, enrollment_dual_probe as probe
from app import enrollment_relay_runtime as relay
from app.enrollment_transition import Artifacts
from app.enrollment_release_runtime import RuntimeProof
import test_enrollment_dual_closed as fixture
from test_enrollment_runtime import base
from test_enrollment_relay_kernel import word, Handler, QuietServer


def stats(rows):
    f=io.StringIO();w=csv.DictWriter(f,fieldnames=["pxname","svname","status","check_status","stot"]);w.writeheader()
    for name,check in rows:w.writerow({"pxname":name,"svname":"application","status":"UP","check_status":check,"stot":3})
    return "# "+f.getvalue()


class DualRuntimeTest(unittest.TestCase):
    def test_exact_original_version_not_suffix_or_lookalike(self):
        for v in ("qBittorrent v5.2.4","qBittorrent 5.2.4"):
            self.assertEqual(dr.qbit_version(v,"v5.2.4"),"5.2.4")
        for v in ("qBittorrent v5.2.40","qBittorrent v5.2.4rc1","foo qBittorrent v5.2.4","qBittorrent v5.2.4\nextra","5.2.4"):
            with self.assertRaisesRegex(ValueError,"dual_qbit_binary_version"):dr.qbit_version(v,"5.2.4")

    def test_each_app_and_private_backend_exact_native_health(self):
        p=fixture.policy();plan=fixture.plan(p)
        rows=[("be_nasp_"+p["candidates"][0]["service_id"],"L7OK"),
              ("be_nasp_"+p["candidates"][1]["service_id"],"L6OK"),(rt.RELAY_BACKEND,"L7OK")]
        self.assertEqual(set(dr.health_rows(stats(rows),p,plan)),{r[0] for r in rows})
        for bad in (rows[1:],rows[:2],rows+rows[:1],[(rows[0][0],"L6OK"),*rows[1:]]):
            with self.assertRaisesRegex(ValueError,"dual_native_backend_unready"):dr.health_rows(stats(bad),p,plan)
        empty=fixture.plan(p,music=False,qbit=False)
        self.assertEqual(set(dr.health_rows(stats(rows[-1:]),p,empty)),{rt.RELAY_BACKEND})

    def test_udp_exact_data_ip_and_not_management_or_ipv6(self):
        raw="sl local_address rem_address st tx_queue tr tm->when retrnsmt uid timeout inode\n"
        raw+=f" 1: {word('172.24.0.2')}:1AE1 00000000:0000 07 0:0 0:0 0 0 0 123\n"
        self.assertEqual(dr.udp_rows(raw,6881),[("172.24.0.2",123)])
        self.assertEqual(dr.udp_rows(raw,6881,ipv6=True),[("ipv6",123)])
        self.assertFalse(dr.udp_rows(raw,8443))

    def test_immutable_dual_plan_and_separate_ca_files(self):
        with TemporaryDirectory() as name:
            a=dr.DualArtifacts(Path(name)/"runtime",os.getuid());p=fixture.policy()
            inp=a.root/"edge/inputs"
            for path in ("auth-request.lua","http.lua","lpeg.so"):
                f=inp/path;f.write_bytes(path.encode());f.chmod(0o600)
            for k,v in (("webmusic",fixture.music_ca()),("qbittorrent",fixture.qbit_ca())):
                f=inp/dual.CA_FILES[k];f.write_bytes(v);f.chmod(0o600)
            plan=fixture.plan(p);m=a.build(plan,p,base(p))
            self.assertEqual(a.get(m["key"],p),m);self.assertEqual(a.plan(m["key"],p),plan)
            self.assertEqual(a.build(plan,p,base(p)),m)
            self.assertEqual(a.read(a.path("edge",m["key"],"target")/"closed.map"),b"release closed\n")
            self.assertNotIn("upstream-ca.pem",a.inputs())
            # Old Artifacts path cannot consume new dual input set.
            with self.assertRaises(ValueError):Artifacts(a.root,os.getuid()).get(m["key"],p)
            f=a.root/("plan-"+m["key"]+".json");f.write_bytes(h.data(plan|{"production_enable":True}))
            with self.assertRaises(ValueError):a.get(m["key"],p)
            f.write_bytes(h.data(plan));(inp/dual.CA_FILES["qbittorrent"]).write_bytes(b"changed")
            with self.assertRaises(ValueError):a.get(m["key"],p)

    def test_no_positive_native_command_even_with_actual_root_type(self):
        # Exercising an isolated command allowlist only, not a live observer.
        x=object.__new__(dr.DualRuntimeProof)
        for c in (f"@!9 set map {rt.MAP} release open",f"@!9 set table {rt.RELAY_TABLE} key reviewed data.gpc0 1 data.gpt0 1790000000"):
            with self.assertRaisesRegex(ValueError,"dual_positive_command_forbidden"):x.master(c)
        with patch.object(RuntimeProof,"master",return_value="") as read:
            x.master(f"@!9 set map {rt.MAP} release closed")
            x.master(f"@!9 show table {rt.RELAY_TABLE}")
            self.assertEqual(read.call_count,2)

    def test_actual_local_tls_requires_exact_ca_leaf_ip_and_dns_and_anon(self):
        # Synthetic local server only exercises actual TCP/TLS and HTTP probe
        # mechanics. It is NOT actual qBit or positive business acceptance.
        if not shutil.which("openssl"):self.skipTest("openssl missing")
        with TemporaryDirectory() as tmp:
            p=Path(tmp);cert=p/"cert.pem";key=p/"key.pem"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=qbit.example.test","-addext","subjectAltName=IP:127.0.0.1,DNS:qbit.example.test",
                "-keyout",str(key),"-out",str(cert)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cert,key)
            with QuietServer(("127.0.0.1",0),Handler) as server:
                server.socket=ctx.wrap_socket(server.socket,server_side=True)
                t=Thread(target=server.serve_forever,daemon=True);t.start()
                try:
                    port=server.server_address[1]
                    pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
                    for name in ("127.0.0.1","qbit.example.test"):
                        out=probe.tls("127.0.0.1","127.0.0.1",port,name,pin,str(cert),"/api/v2/app/version")
                        self.assertTrue(relay.refused(out))
                    with self.assertRaises(ValueError):
                        probe.tls("127.0.0.1","127.0.0.1",port,"qbit.example.test","0"*64,str(cert),"/api/v2/app/version")
                    with self.assertRaises(ssl.SSLError):
                        probe.tls("127.0.0.1","127.0.0.1",port,"wrong.example.test",pin,str(cert),"/api/v2/app/version")
                    with self.assertRaises(OSError):
                        probe.connect("192.0.2.1","127.0.0.1",port,blocked=True)
                finally:server.shutdown();t.join(2)

    def test_single_runtime_concrete_constructor_still_rejects_dual(self):
        with self.assertRaises(ValueError):RuntimeProof(fixture.policy(),None,{},10001,10)


if __name__=="__main__":unittest.main()
