import copy
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from app import enrollment_host as h
from app.enrollment_files import Host, file_bytes
from app.enrollment_preflight import FMT, MOUNT, preflight

def role(name,n):
    return {"compose_project":"home_"+name,"compose_service":name,"cid":"%064x"%n,"image_id":"sha256:"+"%064x"%(n+10),"ip":"172.21.0."+str(n)}

def policy():
    return {"version":1,"deployment":"4"*32,"daemon_id":"12345678-1234-1234-1234-123456789abc","network_id":"b"*64,
            "tls_cert_sha256":"a"*64,"panel_origin":"https://panel.example.test","issuer_origin":"https://id.example.test",
            "admin_groups":["admin"],"roles":{n:role(n,i) for i,n in enumerate(["haproxy","authelia","panel"],2)},
            "candidates":[{"candidate_id":i*32,"service_id":s*32,"label":a,"adapter_id":a,"config_revision":7,
                           "base_url":"https://172.21.0."+str(n)+":8443","public_url":"https://"+a+".example.test",
                           "visibility":"groups" if music else "admin","panel_groups":["family"] if music else [],
                           "credential_mode":"per-user" if music else "shared","allowed_groups":["admin","family"] if music else ["admin"],
                           "qbit_version":None if music else "5.2.0","upstream_leaf_sha256":"f"*64,"role":role(a,n)}
                          for i,s,a,n,music in [("a","c","webmusic",5,True),("b","d","qbittorrent",6,False)]]}

def req(key,cand="a",verb="create",rev=0,gs=None):
    return {"version":1,"request_id":"%032x"%key,"candidate_id":cand*32,"verb":verb,
            "expected_revision":rev,"groups":["admin"] if gs is None else gs}

class HostTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.r=Path(self.tmp.name);self.p=policy()
        paths=[self.r/x for x in ("state","public","inbox")]
        for d,m in zip(paths,[0o700,0o755,0o700]):d.mkdir();d.chmod(m)
        self.host=Host(*paths, os.getuid(),os.getuid())
        self.host.enroll(self.p)

    def submit(self,q):
        f=self.host.inbox/(q["request_id"]+".json")
        f.write_bytes(h.data(q));f.chmod(0o600)

    def send(self,q):
        self.submit(q);self.host.poll()
        return h.decode((self.host.public/("receipt-"+q["request_id"]+".json")).read_bytes())

    def test_reenroll_identical_only(self):
        self.host.enroll(self.p);p=copy.deepcopy(self.p);p["roles"]["panel"]["ip"]="172.21.0.99"
        with self.assertRaisesRegex(ValueError,"authority_changed"):self.host.enroll(p)
        self.assertEqual(0,h.decode((self.host.state/"desired.json").read_bytes())["generation"])

    def test_identity_groups_noop_retire_and_replay(self):
        q=req(1)
        one=self.send(q);self.assertEqual(one,self.send(q));self.assertEqual(one["revision"],1)
        self.assertEqual("invalid_transition",self.send(req(2,verb="update",rev=1))["code"])
        self.assertEqual("group_scope",self.send(req(3,verb="update",rev=1,gs=["family"]))["code"])
        self.assertEqual("ok",self.send(req(4,verb="update",rev=1,gs=["admin","family"]))["code"])
        self.assertEqual("revision_conflict",self.send(req(5,verb="retire",rev=1,gs=[]))["code"])
        self.assertEqual("ok",self.send(req(6,verb="retire",rev=2,gs=[]))["code"])
        self.assertEqual("invalid_transition",self.send(req(7,rev=3))["code"])
        self.assertEqual("group_scope",self.send(req(8,"b",gs=["admin","family"]))["code"])
        self.assertEqual("ok",self.send(req(9,"b"))["code"])
        self.assertEqual("unknown_candidate",self.send(req(10,"f"))["code"])
        self.assertEqual(one,self.send(q))
        with self.host.db() as c:
            with self.assertRaisesRegex(ValueError,"id_conflict"):h.process(c,self.p,req(1,"b"))
        bound=h.decode((self.host.state/"desired.json").read_bytes())
        self.assertNotIn("c"*32,bound["bindings"])
        self.assertNotIn("family",bound["review_fragments"]["authelia_access_control"])
        self.assertEqual(bound["stage"],"candidate_not_applied")
        self.assertNotIn("backend",bound["closed_haproxy"])

    def test_reenroll_never_implicit_or_stage_only(self):
        # First root review is immutable; changing its opt-in later is not a Panel operation.
        p=copy.deepcopy(self.p);p["candidates"][0]["allow_reenroll"]=True
        with self.assertRaisesRegex(ValueError,"authority_changed"):self.host.enroll(p)
        for opt in (None,False,True):
            with self.subTest(opt=opt), sqlite3.connect(":memory:") as db:
                v=copy.deepcopy(self.p)
                if opt is not None:v["candidates"][0]["allow_reenroll"]=opt
                h.schema(db,v);h.process(db,v,req(1));h.process(db,v,req(2,verb="retire",rev=1,gs=[]))
                self.assertEqual(h.process(db,v,req(3,verb="reenroll",rev=2))["code"],"invalid_transition")
                confirmed={("a"*32,2)}
                q=req(4,verb="reenroll",rev=2)
                if opt is not True:
                    self.assertEqual(h.process(db,v,q,confirmed_retired=confirmed)["code"],"invalid_transition")
                else:
                    # Missing/changed original host evidence must block even an exact known closed row.
                    with db:db.execute("UPDATE receipts SET body_hash=? WHERE id=?",("c"*64,req(2)["request_id"]))
                    self.assertEqual(h.process(db,v,q,confirmed_retired=confirmed)["code"],"invalid_transition")
                self.assertEqual(h.catalog(db,v)["candidates"][0]["state"],"retired")
        for value in (1,"true",None):
            p["candidates"][0]["allow_reenroll"]=value
            with self.assertRaises(ValueError):h.validate(p)

    def test_cas_concurrent_separate_connections(self):
        def direct(k):
            with self.host.db() as c:return h.process(c,self.p,req(k))
        with ThreadPoolExecutor(max_workers=4) as pool:result=list(pool.map(direct,[1,2,3,4]))
        self.assertEqual(["ok"]+["revision_conflict"]*3,sorted(r["code"] for r in result))

    def test_crash_after_commit_before_receipt_repair(self):
        q=req(1);self.submit(q)
        from app import enrollment_files as fs
        put=fs.put
        def broken(path,*args):
            if path.name.startswith("receipt-"): raise OSError("simulated ENOSPC")
            return put(path,*args)
        with patch.object(fs,"put",broken),self.assertRaises(OSError):self.host.poll()
        self.assertTrue((self.host.inbox/(q["request_id"]+".json")).exists())
        self.host.poll()
        self.assertEqual(self.send(q)["revision"],1)
        self.assertEqual(h.decode((self.host.state/"desired.json").read_bytes())["generation"],1)

    def test_input_boundary_and_cycle_bound(self):
        q=req(1);path=self.host.inbox/(q["request_id"]+".json")
        path.symlink_to(self.host.state/"desired.json")
        self.assertEqual(self.host.poll(),[]);path.unlink()
        os.mkfifo(path,0o600);self.assertEqual(self.host.poll(),[]);path.unlink()
        self.submit(q);path.chmod(0o644);self.assertEqual(self.host.poll(),[]);path.unlink()
        for i in range(1,7):self.submit(req(i))
        self.assertEqual(len(self.host.poll()),4);self.assertEqual(len(self.host.poll()),2)
        self.assertEqual(len(list(self.host.inbox.iterdir())),0)
        for invalid in [dict(q,base_url="https://elsewhere"),dict(q,expected_revision=True),dict(q,verb=[]),dict(q,groups=["bad\n"])]:
            with self.host.db() as c, self.assertRaises((TypeError,ValueError)):h.process(c,self.p,invalid)
        with self.assertRaises(ValueError):h.decode(b'{"x":1,"x":2}')

    def test_render_uses_checked_current_main_and_no_ambient_admin(self):
        self.send(req(1,gs=["admin","family"]))
        plan=h.decode((self.host.state/"desired.json").read_bytes())
        fr=plan["review_fragments"]
        self.assertIn("%[pathq]",fr["haproxy_frontend"]);self.assertIn("group:family",fr["authelia_access_control"])
        self.assertIn("172.21.0.3:9091",fr["haproxy_backends"]);self.assertNotIn("authelia:9091",fr["haproxy_backends"])
        self.assertIn("verify required",fr["haproxy_backends"])
        self.assertEqual(plan["bindings"]["c"*32]["binding_sha256"],h.digest(["nas-panel-bridge-binding-v1",
            self.p["panel_origin"],"c"*32,7,"webmusic","https://172.21.0.5:8443","https://webmusic.example.test",
            "groups",["family"],"per-user",None]))
        pub=(self.host.public/"catalog.json").read_text()
        for value in ["172.21","daemon_id","tls_cert","compose_project","binding_sha256"]:self.assertNotIn(value,pub)
        for p in self.host.public.glob("*.json"):self.assertEqual(p.stat().st_mode&0o777,0o644)

    def test_policy_refuses_aliases_and_wrong_scope(self):
        for mut in [lambda p:p["candidates"][1].update(allowed_groups=["admin","family"]),
                    lambda p:p["candidates"][0].update(base_url="http://172.21.0.5:8443"),
                    lambda p:p["candidates"][0].update(public_url=p["issuer_origin"]),
                    lambda p:p["candidates"][0].update(label="invisible\u202etext"),
                    lambda p:p["candidates"][0].update(base_url="https://music.internal:8443"),
                    lambda p:p["candidates"][1].update(qbit_version="5.2.0-beta1"),
                    lambda p:p["roles"]["panel"].update(cid=p["roles"]["haproxy"]["cid"])]:
            p=copy.deepcopy(self.p);mut(p)
            with self.assertRaises(ValueError):h.validate(p)

    def test_real_plan_preflight_driver_seam(self):
        self.send(req(1));p=self.p;runs=[]
        roles={r["cid"]:r for r in list(p["roles"].values())+[c["role"] for c in p["candidates"]]}
        def run(argv,**kw):
            runs.append((argv,kw))
            if argv[0]=="info":return p["daemon_id"]
            if argv[0]=="network":return p["network_id"]+"|bridge|true"
            if argv[0]=="exec":return ""
            if MOUNT in argv:return "bind|/cert/tls.pem|false"
            r=roles[argv[-1]]
            return "|".join([r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true",p["network_id"]+"="+r["ip"]+",;"])
        with self.host.db() as c:
            plan=h.render(c,p);args=(c,p,1,h.digest(plan))
            result=preflight(*args,run=run,cert_check=lambda _:p["tls_cert_sha256"],leaf_check=lambda _:"f"*64)
            self.assertFalse(result["installed"]);self.assertFalse(result["active"])
            exe=[a for a,k in runs if a[0]=="exec"];self.assertEqual(len(exe),2)
            self.assertEqual(exe[0][2],p["roles"]["haproxy"]["cid"])
            with self.assertRaisesRegex(ValueError,"tls_cert_changed"):preflight(*args,run=run,cert_check=lambda _:"x"*64)
            def drift(a,**kw):
                if FMT in a and a[-1]==p["roles"]["haproxy"]["cid"]:return run(a,**kw).replace("home_haproxy","other")
                return run(a,**kw)
            with self.assertRaisesRegex(ValueError,"role_changed"):preflight(*args,run=drift,cert_check=lambda _:p["tls_cert_sha256"])
            with self.assertRaisesRegex(ValueError,"plan_changed"):preflight(c,p,0,h.digest(plan),run=run,cert_check=lambda _:p["tls_cert_sha256"])

    def test_ephemeral_receipts_restored_without_new_transaction(self):
        q=req(1);old=self.send(q)
        for path in self.host.public.iterdir():path.unlink()
        self.assertEqual(self.host.poll(),[])
        self.assertEqual(h.decode((self.host.public/("receipt-"+q["request_id"]+".json")).read_bytes()),old)
        self.assertEqual(h.decode((self.host.public/"catalog.json").read_bytes())["candidates"][0]["revision"],1)

    def test_prepare_named_compose_not_first_discovered_and_no_secrets(self):
        from app.enrollment_preflight import prepare
        p=self.p
        template={k:copy.deepcopy(v) for k,v in p.items() if k not in ("daemon_id","network_id","tls_cert_sha256")}
        rlist=list(p["roles"].values())+[c["role"] for c in p["candidates"]]
        for d in list(template["roles"].values())+[c["role"] for c in template["candidates"]]:
            for k in ("cid","ip","image_id"):del d[k]
        def docker(argv):
            if argv[0]=="ps":
                return next(r["cid"] for r in rlist if "label=com.docker.compose.service="+r["compose_service"] in argv and "label=com.docker.compose.project="+r["compose_project"] in argv)
            if argv[0]=="info":return p["daemon_id"]
            if argv[0]=="network":return p["network_id"]+"|bridge|true"
            if MOUNT in argv:return "bind|/p/tls.pem|false"
            self.assertIn(FMT,argv)
            r=next(r for r in rlist if r["cid"]==argv[-1])
            return "|".join([r["cid"],r["image_id"],r["compose_project"],r["compose_service"],"true",p["network_id"]+"="+r["ip"]+",;"])
        self.assertEqual(prepare(template,run=docker,cert_check=lambda _:p["tls_cert_sha256"]),p)
        with self.assertRaises(ValueError):prepare(template,run=lambda a:("1"*64+"\n"+"2"*64) if a[0]=="ps" else docker(a),cert_check=lambda _:"")

    def test_real_tls_leaf_matches_exact_certificate_and_rejects_untrusted(self):
        import hashlib,socket,ssl,subprocess,threading
        from app.enrollment_preflight import upstream_leaf
        crt=self.r/"cert";key=self.r/"key"
        subprocess.run(["/usr/bin/openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=test","-addext","subjectAltName=IP:127.0.0.1",
                        "-keyout",str(key),"-out",str(crt)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(crt,key)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",0));listener.listen();listener.settimeout(4)
            def serve():
                for _ in range(2):
                    with listener.accept()[0] as s:
                        try:ctx.wrap_socket(s,server_side=True).close()
                        except ssl.SSLError:pass
            thread=threading.Thread(target=serve,daemon=True);thread.start()
            url="https://127.0.0.1:"+str(listener.getsockname()[1])
            with patch.dict(os.environ,{"SSL_CERT_FILE":str(crt)}):
                self.assertEqual(upstream_leaf(url),hashlib.sha256(ssl.PEM_cert_to_DER_cert(crt.read_text())).hexdigest())
            with self.assertRaises(ssl.SSLCertVerificationError):upstream_leaf(url)
            thread.join(4);self.assertFalse(thread.is_alive())


    def test_dns_review_migration_preserves_rev_receipts_and_retired(self):
        self.send(req(1));self.send(req(2,verb="retire",rev=1,gs=[]));new=copy.deepcopy(self.p)
        for c in new["candidates"]:c["upstream_tls_name"]=c["adapter_id"]+".internal.test"
        active=self.r/"active.json"
        with self.host.db() as c:
            prev=c.execute("SELECT * FROM desired ORDER BY id").fetchall()
            receipts=c.execute("SELECT * FROM receipts ORDER BY id").fetchall()
            gen=h.render(c,self.p)["generation"]
            bad=copy.deepcopy(new);bad["candidates"][0]["label"]="bad"
            with self.assertRaises(ValueError):
                h.review_tls_identity(c,self.p,bad,lambda *_:"f"*64,state_root=self.host.state,active_path=active)
            with self.assertRaises(ValueError):
                h.review_tls_identity(c,self.p,new,lambda *_:"0"*64,state_root=self.host.state,active_path=active)
            active.write_text("not permitted")
            with self.assertRaisesRegex(ValueError,"runtime_or_lease"):
                h.review_tls_identity(c,self.p,new,lambda *_:"f"*64,state_root=self.host.state,active_path=active)
            active.unlink()
            rt=self.host.state/"runtime/edge";rt.mkdir(parents=True)
            current=rt/"current";current.symlink_to("missing")
            with self.assertRaisesRegex(ValueError,"runtime_or_lease"):
                h.review_tls_identity(c,self.p,new,lambda *_:"f"*64,state_root=self.host.state,active_path=active)
            current.unlink()
            c.execute("CREATE TABLE active_lease_ledger(singleton INT)");c.commit()
            with self.assertRaisesRegex(ValueError,"runtime_or_lease"):
                h.review_tls_identity(c,self.p,new,lambda *_:"f"*64,state_root=self.host.state,active_path=active)
            c.execute("DROP TABLE active_lease_ledger");c.commit() # isolated temporary test DB only
            h.review_tls_identity(c,self.p,new,lambda *_:"f"*64,state_root=self.host.state,active_path=active)
            self.assertEqual(c.execute("SELECT * FROM desired ORDER BY id").fetchall(),prev)
            self.assertEqual(c.execute("SELECT * FROM receipts ORDER BY id").fetchall(),receipts)
            self.assertEqual(h.render(c,new)["generation"],gen+1)
            self.assertEqual(h.decode(c.execute("SELECT policy FROM authority").fetchone()[0]),new)
            self.assertEqual(h.process(c,new,req(9,rev=2))["code"],"invalid_transition")

    def test_dns_identity_validation_and_review_fragment(self):
        new=copy.deepcopy(self.p)
        for value in ("172.21.0.5","https://witness.r09.test","*.r09.test","witness.r09.test.","WITNESS.r09.test","panel.example.test","a b.test","-a.test"):
            new["candidates"][0]["upstream_tls_name"]=value
            with self.assertRaises(ValueError):h.validate(new)
        new["candidates"][0]["upstream_tls_name"]="witness.r09.test"
        with sqlite3.connect(":memory:") as c:
            h.schema(c,new);h.process(c,new,req(1))
            plan=h.render(c,new);bk=plan["review_fragments"]["haproxy_backends"]
            self.assertIn("server application 172.21.0.5:8443",bk)
            self.assertIn("verifyhost witness.r09.test sni str(witness.r09.test) check-sni witness.r09.test",bk)
            self.assertNotIn("verifyhost 172.21.0.5",bk)

    def test_two_real_tls_san_handshakes_same_ip_same_leaf_and_sni(self):
        import hashlib,socket,ssl,subprocess,threading
        from app.enrollment_preflight import upstream_leaf
        name="witness.r09.test"
        # Two separately trusted leaves with identical SANs distinguish
        # endpoint identity continuity from independent hostname matches.
        def leaf(stem):
            crt=self.r/(stem+".crt");key=self.r/(stem+".key")
            subprocess.run(["/usr/bin/openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=not-the-tls-name","-addext","subjectAltName=IP:127.0.0.1,DNS:"+name,
                "-keyout",str(key),"-out",str(crt)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(crt,key)
            return crt,ctx
        one,a=leaf("one");two,b=leaf("two")
        ca=self.r/"ca";ca.write_bytes(one.read_bytes()+two.read_bytes())
        observed=[];change=[False]
        def sni(sock,asked,ctx):
            observed.append(asked)
            if change[0] and asked==name:sock.context=b
        a.set_servername_callback(sni)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",0));listener.listen();listener.settimeout(4)
            def server():
                for _ in range(6):
                    with listener.accept()[0] as s:
                        try:a.wrap_socket(s,server_side=True).close()
                        except ssl.SSLError:pass
            th=threading.Thread(target=server,daemon=True);th.start()
            url="https://127.0.0.1:"+str(listener.getsockname()[1])
            want=hashlib.sha256(ssl.PEM_cert_to_DER_cert(one.read_text())).hexdigest()
            self.assertEqual(upstream_leaf(url,name,cafile=str(ca)),want)
            change[0]=True
            with self.assertRaisesRegex(ValueError,"upstream_san_leaf_mismatch"):
                upstream_leaf(url,name,cafile=str(ca))
            change[0]=False
            with self.assertRaises(ssl.SSLCertVerificationError):
                upstream_leaf(url,"wrong.r09.test",cafile=str(ca))
            th.join(4);self.assertFalse(th.is_alive())
            self.assertEqual(observed,[None,name,None,name,None,"wrong.r09.test"])
