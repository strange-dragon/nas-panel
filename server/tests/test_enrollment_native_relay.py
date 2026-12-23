"""Optional managed native relay: deterministic validation, not production proof."""
import copy
import json
import sqlite3
import unittest

from app import enrollment_host as h, enrollment_runtime as rt, enrollment_preflight as pf
from test_enrollment_runtime import base, p1
from test_host_enrollment import req


def policy(egress=True):
    p=p1();c=p["candidates"][0]
    c["base_url"]="https://172.21.0.2:19765"
    c["role"]["ip"]="172.22.0.3"
    c["upstream_tls_name"]="native-connector.r09.test"
    c["native_transport"]={
        "mode":"edge_private_tls_to_http","native_port":7654,"relay_port":19765,
        "identity_network_id":p["network_id"],"app_network_id":"c"*64,
        "edge_app_ip":"172.22.0.2","host_probe_ip":"172.21.0.1",
        "native_version":"3.1.1-web",
        "egress":{"network_id":"d"*64,"ip":"172.23.0.2","gateway_ip":"172.23.0.1"} if egress else None,
    }
    return p


class Inspect:
    """Targeted typed Docker readbacks; no fake runtime opening or real Docker."""
    def __init__(self,p):
        self.p=p;self.calls=[]
        self.roles={r["cid"]:r for r in list(p["roles"].values())+[p["candidates"][0]["role"]]}
        self.networks=pf.role_networks(p)
        self.n=p["candidates"][0]["native_transport"]
        self.bad={}

    def __call__(self,args,**kw):
        self.calls.append((args,kw));p=self.p;n=self.n
        key=(args[0],args[-2] if args[0]!="info" else "",args[-1])
        if key in self.bad:return self.bad[key]
        if args[0]=="info":return p["daemon_id"]
        if args[0]=="ps":
            return next(r["cid"] for r in self.roles.values() if
                        "label=com.docker.compose.project="+r["compose_project"] in args and
                        "label=com.docker.compose.service="+r["compose_service"] in args)
        if args[0]=="exec":return ""
        if args[0]=="network":
            netid=args[-1];which={p["network_id"]:21,n["app_network_id"]:22}
            if n["egress"]:which[n["egress"]["network_id"]]=23
            k=which[netid]
            ipam=json.dumps([{"Subnet":f"172.{k}.0.0/24","Gateway":f"172.{k}.0.1"}])
            peers="".join(cid+"="+nets[netid]+"/24,;" for cid,nets in self.networks.items() if netid in nets)
            return f"{netid}|bridge|local|{'false' if k==23 else 'true'}|false|{ipam}|{peers}"
        if pf.MOUNT in args:return "bind|/review/public.pem|false"
        if pf.RELAY_MOUNT in args:return "bind|/review/relay.pem|false"
        cid=args[-1];r=self.roles[cid]
        if pf.RELAY_SHAPE_FMT in args:
            return "false|false|null|\"nasp-user-defined\"|null|[\"NET_ADMIN\",\"NET_RAW\"]|[\"no-new-privileges:true\"]|\"\"|\"private\""
        self.assert_format(args)
        net="".join(i+"="+ip+",;" for i,ip in reversed(list(self.networks[cid].items())))
        return "|".join([cid,r["image_id"],r["compose_project"],r["compose_service"],"true",net])

    def assert_format(self,args):
        if pf.FMT not in args:raise AssertionError("unscoped inspect")

    def cert(self,path):
        return {"/review/public.pem":self.p["tls_cert_sha256"],
                "/review/relay.pem":self.p["candidates"][0]["upstream_leaf_sha256"]}[path]


class Tests(unittest.TestCase):
    def plan(self,p,staged=True):
        with sqlite3.connect(":memory:") as db:
            h.schema(db,p)
            if staged:h.process(db,p,req(1,gs=["admin","family"]))
            return h.render(db,p)

    def test_optional_mode_is_exact_and_no_direct_mode_change(self):
        for e in (True,False):
            p=policy(e)
            self.assertEqual(h.validate(p),p)
            self.assertEqual(self.plan(p)["bindings"]["c"*32]["binding_sha256"],
                h.digest(["nas-panel-bridge-binding-v1",p["panel_origin"],"c"*32,7,"webmusic",
                    "https://172.21.0.2:19765","https://webmusic.example.test",
                    "groups",["family"],"per-user",None]))
        # Existing direct HTTPS generation still uses the real DNS/TLS checks.
        p=p1();r=rt.render(self.plan(p),p,base(p));f=r["target.cfg"].decode()
        self.assertNotIn(rt.RELAY_FRONTEND,f);self.assertIn("verify required",f)
        self.assertIn("server application 172.21.0.5:8443 ssl",f)

    def test_reject_transport_policy_scope_and_interpolation(self):
        mods=(
            lambda p,c,n:p["candidates"].append(copy.deepcopy(c)),
            lambda p,c,n:n.update(mode="http_allowed"),
            lambda p,c,n:n.update(unknown=True),
            lambda p,c,n:n.update(native_port=7655),
            lambda p,c,n:n.update(relay_port=443),
            lambda p,c,n:n.update(native_port=True),
            lambda p,c,n:n.update(native_version="3.1.1-web\n"),
            lambda p,c,n:n.update(edge_app_ip=p["roles"]["panel"]["ip"]),
            lambda p,c,n:n.update(edge_app_ip="8.8.8.8"),
            lambda p,c,n:n.update(host_probe_ip="fd00::1"),
            lambda p,c,n:n.update(app_network_id=p["network_id"]),
            lambda p,c,n:n.update(identity_network_id=n["app_network_id"]),
            lambda p,c,n:n["egress"].update(network_id=n["app_network_id"]),
            lambda p,c,n:n["egress"].update(gateway_ip=n["egress"]["ip"]),
            lambda p,c,n:n["egress"].update(gateway_ip="10.0.0.1/24"),
            lambda p,c,n:c.update(base_url="http://172.21.0.2:19765"),
            lambda p,c,n:c.update(base_url="https://172.22.0.3:19765"),
            lambda p,c,n:c.update(base_url="https://172.21.0.2:19765/api"),
            lambda p,c,n:c.pop("upstream_tls_name"),
            lambda p,c,n:c.update(upstream_leaf_sha256=p["tls_cert_sha256"]),
            lambda p,c,n:c.update(adapter_id="qbittorrent"),
            lambda p,c,n:c.update(native_transport=None),
        )
        for i,mut in enumerate(mods):
            with self.subTest(case=i):
                p=policy();c=p["candidates"][0];mut(p,c,c["native_transport"])
                with self.assertRaises((TypeError,ValueError)):h.validate(p)
        p=policy();c=p["candidates"][0];c.pop("native_transport")
        with self.assertRaises(ValueError):h.validate(p)

    def test_managed_public_auth_identical_private_listener_distinct(self):
        p=policy();r=rt.render(self.plan(p),p,base(p));f=r["target.cfg"].decode()
        direct=p1();d=rt.render(self.plan(direct),direct,base(direct))["target.cfg"].decode()
        # No replacement of the actual public broker rules or IdP renderer.
        public,private=f.split("frontend "+rt.RELAY_FRONTEND+"\n")
        before=d.split("backend be_nasp_"+"c"*32+"\n")[0]
        public_before=public.split("backend be_nasp_"+"c"*32+"\n")[0]
        self.assertEqual(before.replace(next(line.split()[1] for line in before.splitlines()
                            if "description " in line),"MARKER"),
                         public_before.replace(next(line.split()[1] for line in public_before.splitlines()
                            if "description " in line),"MARKER"))
        app=public.split("backend be_nasp_"+"c"*32+"\n")[1]
        self.assertIn("http-response del-header Set-Cookie",app)
        self.assertIn("server application 172.22.0.3:7654 source 172.22.0.2 check inter 10s",app)
        self.assertIn("http-check send meth GET uri /api/version ver HTTP/1.1 hdr Host 172.22.0.3:7654",app)
        self.assertNotIn("use_backend "+rt.RELAY_BACKEND,public)
        self.assertIn("bind 172.21.0.2:19765 ssl crt "+rt.RELAY_CERT,private)
        self.assertIn("acl nasp_relay_panel src 172.21.0.4/32",private)
        self.assertIn("acl nasp_relay_probe src 172.21.0.1/32",private)
        self.assertIn("deny unless nasp_relay_panel or nasp_relay_probe",private)
        self.assertIn("req.fhdr(host) -m str 172.21.0.2:19765",private)
        self.assertIn("ssl_fc_sni -m found } !{ ssl_fc_sni -m str native-connector.r09.test",private)
        self.assertIn("url -m str /api/version /api/me",private)
        self.assertIn("nasp_relay_probe { req.fhdr_cnt(Cookie) gt 0 }",private)
        self.assertIn("nasp_relay_probe { req.fhdr_cnt(Authorization) gt 0 }",private)
        self.assertIn("deny unless { url_beg / }",private)
        self.assertIn("del-header x-nasp- -m beg",private)
        self.assertIn("del-header remote- -m beg",private)
        self.assertNotIn("http-response del-header Set-Cookie",private)
        self.assertNotIn("http-request del-header Authorization",private)
        self.assertNotIn("lua.auth-intercept",private)
        self.assertNotIn("path_beg",private)
        self.assertEqual(public.count("server application"),1)
        self.assertEqual(private.count("server application"),1)
        self.assertEqual(r["closed.map"],b"release closed\n")
        self.assertEqual(h.decode(r["configuration.json"]),h.decode(rt.render(self.plan(direct),direct,base(direct))["configuration.json"]))
        for phase in ("hold","target"):
            seed=rt.render(self.plan(p,False),p,base(p))[phase+".cfg"].decode()
            self.assertIn("if nasp_managed\n",seed)
            self.assertIn("frontend "+rt.RELAY_FRONTEND,seed)
            self.assertIn("backend "+rt.RELAY_BACKEND,seed)

    def test_timed_private_grant_is_worker_local_default_empty_and_required_at_both_native_routes(self):
        p=policy()
        for staged in (False, True):
            plan=self.plan(p,staged)
            rendered=rt.render(plan,p,base(p))
            # Native relay generation must never alias earlier static relay
            # whose private credential path did not require a timed grant.
            old_source=h.digest({"plan":plan,"policy":p,
                        "idp_sha":h.hashlib.sha256(rendered["configuration.json"]).hexdigest(),
                        "runtime_inputs":None})
            self.assertNotEqual(rendered["source_sha256"],old_source)
            for phase in ("hold","target"):
                text=rendered[phase+".cfg"].decode()
                table="backend "+rt.RELAY_TABLE
                self.assertEqual(text.count(table+"\n"),1)
                self.assertTrue(text.endswith("    stick-table type string len 16 size 1 expire 55s store gpc0,gpt0\n"))
                for writer in ("track-sc","http-request set-table","stick on","stick match",
                               "table_inc_gpc","sc_inc_gpc","table_clr_gpc","peers ",
                               "server-state-file","set table ","use_backend "+rt.RELAY_TABLE,
                               "default_backend "+rt.RELAY_TABLE):
                    self.assertNotIn(writer,text)
                public,private=text.split("frontend "+rt.RELAY_FRONTEND+"\n")
                app=public.split("backend be_nasp_"+"c"*32+"\n")[1]
                private=private.split("\nbackend "+rt.RELAY_BACKEND+"\n")[0]
                for section in (app,private):
                    self.assertIn("http-request set-var(txn.nasp_native_now) date",section)
                    self.assertIn("str(reviewed),table_gpc0(nasp_native_admission) -m int eq 1",section)
                    self.assertIn("str(reviewed),table_expire(nasp_native_admission,0) -m int 1:55000",section)
                    self.assertIn("str(reviewed),table_gpt0(nasp_native_admission),sub(txn.nasp_native_now) -m int 1:55",section)
                    self.assertIn("nasp_native_flag nasp_native_mono nasp_native_wall",section)
                self.assertIn("return status 503 hdr Cache-Control no-store unless nasp_native_flag nasp_native_mono nasp_native_wall",app)
                self.assertNotIn("nasp_relay_probe",app)
                self.assertIn("return status 503 hdr Cache-Control no-store unless nasp_relay_probe or nasp_native_flag nasp_native_mono nasp_native_wall",private)
                before,_,_=private.partition("http-request return status 503")
                for guard in ("nasp_relay_probe !{ method GET }","nasp_relay_probe !{ url -m str /api/version /api/me }",
                              "nasp_relay_probe { req.fhdr_cnt(Cookie) gt 0 }",
                              "nasp_relay_probe { req.fhdr_cnt(Authorization) gt 0 }",
                              "nasp_relay_probe { req.fhdr_cnt(Transfer-Encoding) gt 0 }",
                              "nasp_relay_probe { req.fhdr_cnt(Content-Length) gt 0 }"):
                    self.assertIn(guard,before)
                self.assertTrue(private.index("http-request return status 503")<private.index("default_backend"))
                self.assertTrue(app.index("http-request return status 503")<app.index("server application"))
        direct=p1();plan=self.plan(direct);rendered=rt.render(plan,direct,base(direct))
        old_source=h.digest({"plan":plan,"policy":direct,
                    "idp_sha":h.hashlib.sha256(rendered["configuration.json"]).hexdigest(),
                    "runtime_inputs":None})
        self.assertEqual(rendered["source_sha256"],old_source)
        for phase in ("hold","target"):
            self.assertNotIn(rt.RELAY_TABLE.encode(),rendered[phase+".cfg"])
            self.assertNotIn(b"nasp_native_flag",rendered[phase+".cfg"])

    def test_public_retirement_does_not_remove_independently_reviewed_collector(self):
        p=policy()
        with sqlite3.connect(":memory:") as c:
            h.schema(c,p);h.process(c,p,req(1))
            h.process(c,p,req(2,verb="retire",rev=1,gs=[]));plan=h.render(c,p)
            self.assertFalse(plan["bindings"])
            for phase in ("hold","target"):
                actual=rt.render(plan,p,base(p))[phase+".cfg"].decode()
                self.assertIn(rt.RELAY_FRONTEND,actual)
                self.assertIn(rt.RELAY_BACKEND,actual)
                self.assertIn("backend "+rt.RELAY_TABLE,actual)
                self.assertIn("unless nasp_relay_probe or nasp_native_flag nasp_native_mono nasp_native_wall",actual)
                self.assertIn("if nasp_managed\n",actual)
                self.assertIn("if nasp_panel nasp_bridge\n",actual)
            self.assertEqual(h.process(c,p,req(3,rev=2))["code"],"invalid_transition")

    def test_staged_review_has_no_recursive_relay_backend_and_remains_closed(self):
        p=policy();plan=self.plan(p);review=plan["review_fragments"]
        self.assertTrue(review["requires_dedicated_managed_relay"])
        self.assertIn("server application 172.22.0.3:7654 source 172.22.0.2",review["haproxy_backends"])
        self.assertNotIn("server application 172.21.0.2:19765",review["haproxy_backends"])
        self.assertNotIn("backend",plan["closed_haproxy"])
        with sqlite3.connect(":memory:") as con:
            h.schema(con,p)
            h.process(con,p,req(1))
            old=con.execute("SELECT policy FROM authority").fetchone()[0]
            direct=p1()
            with self.assertRaisesRegex(ValueError,"authority_changed"):
                h.schema(con,direct)
            self.assertEqual(con.execute("SELECT policy FROM authority").fetchone()[0],old)

    def test_named_prepare_and_exact_readback(self):
        for e in (False,True):
            p=policy(e);run=Inspect(p)
            pf.pinned(p,run,run.cert)
            gateways=pf.check_networks(p,run)
            self.assertEqual(gateways[p["network_id"]],"172.21.0.1")
            if e:self.assertEqual(gateways["d"*64],"172.23.0.1")
            t={k:copy.deepcopy(v) for k,v in p.items() if k not in ("tls_cert_sha256","daemon_id","network_id")}
            for r in list(t["roles"].values())+[t["candidates"][0]["role"]]:
                for k in ("cid","image_id","ip"):del r[k]
            self.assertEqual(pf.prepare(t,run=run,cert_check=run.cert),p)
            self.assertTrue(all(not(a[0]=="inspect" and "--format" not in a) for a,k in run.calls))

    def test_peer_network_family_gateway_port_and_cap_drift(self):
        p=policy();c=p["candidates"][0];n=c["native_transport"];app=c["role"]["cid"];edge=p["roles"]["haproxy"]["cid"]
        run=Inspect(p)
        specs=[
            ("inspect",pf.FMT,app,lambda v:v+"e"*64+"=172.24.0.2,;"),
            ("inspect",pf.FMT,app,lambda v:v.replace(",;",",fd00::4;")),
            ("inspect",pf.FMT,edge,lambda v:v.replace(n["edge_app_ip"],"172.22.0.8")),
            ("network",pf.RELAY_NET_FMT,p["network_id"],lambda v:v.replace("172.21.0.1","172.21.0.254")),
            ("network",pf.RELAY_NET_FMT,n["app_network_id"],lambda v:v+"e"*64+"=172.22.0.6/24,;"),
            ("network",pf.RELAY_NET_FMT,n["app_network_id"],lambda v:v.replace("|true|false|","|false|false|")),
            ("network",pf.RELAY_NET_FMT,n["app_network_id"],lambda v:v.replace("172.22.0.3/24","172.22.0.4/24")),
            ("network",pf.RELAY_NET_FMT,n["egress"]["network_id"],lambda v:v.replace("172.23.0.1","172.23.0.254")),
            ("inspect",pf.RELAY_SHAPE_FMT,app,lambda v:v.replace("false|false|null","false|false|{\"7654/tcp\":[]}")),
            ("inspect",pf.RELAY_SHAPE_FMT,edge,lambda v:v.replace("false|false|null","false|false|{\"19765/tcp\":[]}")),
            ("inspect",pf.RELAY_SHAPE_FMT,edge,lambda v:v.replace("[\"NET_ADMIN\",\"NET_RAW\"]","[\"NET_ADMIN\"]")),
            ("inspect",pf.RELAY_SHAPE_FMT,edge,lambda v:v.replace("[\"no-new-privileges:true\"]","null")),
            ("inspect",pf.RELAY_MOUNT,edge,lambda v:v.replace("|false","|true")),
            ("inspect",pf.RELAY_MOUNT,edge,lambda v:v.replace("/review/relay.pem","/review/public.pem")),
        ]
        for typ,fmt,ident,mut in specs:
            with self.subTest(typ=typ,fmt=fmt,ident=ident):
                run=Inspect(p);args=[typ,"inspect","--format",fmt,ident]
                if typ=="inspect":args=[typ,"--type","container","--format",fmt,ident]
                run.bad[(typ,fmt,ident)]=mut(run(args))
                with self.assertRaises(ValueError):pf.pinned(p,run,run.cert)
        run=Inspect(p)
        with self.assertRaisesRegex(ValueError,"relay_tls_cert_changed"):
            pf.pinned(p,run,lambda path:run.cert(path) if "public" in path else "0"*64)

    def test_preflight_checks_dual_identity_and_syntax_without_install(self):
        p=policy();run=Inspect(p);calls=[]
        def leaf(*args):
            calls.append(args)
            return p["candidates"][0]["upstream_leaf_sha256"]
        with sqlite3.connect(":memory:") as db:
            h.schema(db,p);h.process(db,p,req(1));plan=h.render(db,p)
            got=pf.preflight(db,p,plan["generation"],h.digest(plan),run=run,cert_check=run.cert,leaf_check=leaf)
            self.assertEqual(calls,[(p["candidates"][0]["base_url"],p["candidates"][0]["upstream_tls_name"])])
            self.assertFalse(got["installed"]);self.assertFalse(got["active"])
            syntax=[kw["stdin"] for args,kw in run.calls if args[:2]==["exec","-i"]]
            self.assertEqual(len(syntax),1);self.assertIn(b"frontend nasp_private_native",syntax[0])
            self.assertIn(b"http-request return status 503",syntax[0])
            with self.assertRaisesRegex(ValueError,"upstream_tls_changed"):
                pf.preflight(db,p,plan["generation"],h.digest(plan),run=run,cert_check=run.cert,leaf_check=lambda *_:"0"*64)
