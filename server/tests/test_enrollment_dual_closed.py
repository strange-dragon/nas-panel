"""Structural/candidate tests only. No actual Docker mutation or positive proof."""
import copy
import hashlib
import ipaddress
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app import enrollment_dual as d, enrollment_host as h, enrollment_preflight as pf, enrollment_runtime as rt
from app import enrollment_auto as auto
from test_host_enrollment import policy as old_policy, req
from test_enrollment_runtime import base


def music_ca():return b"independent-fixture-music-ca"
def qbit_ca():return b"independent-fixture-qbit-ca"


def policy(*,relay=True,p2p=True):
    p=old_policy();p["managed_profile"]=d.PROFILE
    m,q=p["candidates"]
    m.update(base_url="https://172.22.0.4:8443",upstream_tls_name="music-native.r09.test",
             upstream_ca_sha256=hashlib.sha256(music_ca()).hexdigest())
    m["role"]["ip"]="172.22.0.4"
    music_egress={"network_id":"8"*64,"ip":"172.25.0.2","gateway_ip":"172.25.0.1"}
    if relay:
        m["role"]["ip"]="172.22.0.3";m["base_url"]="https://172.21.0.2:19765"
        m["native_transport"]={"mode":"edge_private_tls_to_http","native_port":7654,"relay_port":19765,
            "identity_network_id":p["network_id"],"app_network_id":"c"*64,"edge_app_ip":"172.22.0.2",
            "host_probe_ip":"172.21.0.1","native_version":"3.1.1-web","egress":music_egress}
    else:
        m["direct_network"]={"network_id":"c"*64,"edge_ip":"172.22.0.2","panel_ip":"172.22.0.3",
                             "egress":music_egress,"p2p":None}
    q.update(base_url="https://172.23.0.4:8443",upstream_tls_name="qbit-native.r09.test",
             upstream_leaf_sha256="e"*64,upstream_ca_sha256=hashlib.sha256(qbit_ca()).hexdigest(),
             qbit_version="5.2.4",shared_admin_confirmed=True)
    q["role"]["ip"]="172.23.0.4"
    q["direct_network"]={"network_id":"d"*64,"edge_ip":"172.23.0.2","panel_ip":"172.23.0.3",
                         "egress":{"network_id":"e"*64,"ip":"172.24.0.2","gateway_ip":"172.24.0.1"},
                         "p2p":{"port":6881,"host_ips":["0.0.0.0"]} if p2p else None}
    return p


def inputs(p):
    v={key:"4"*64 for key in d.INPUTS}
    for c in p["candidates"]:v[d.CA_FILES[c["adapter_id"]]]=c["upstream_ca_sha256"]
    return v


def plan(p,*,music=True,qbit=True):
    with sqlite3.connect(":memory:") as db:
        h.schema(db,p)
        if music:h.process(db,p,req(1,gs=["admin","family"]))
        if qbit:h.process(db,p,req(2,cand="b",gs=["admin"]))
        return h.render(db,p)


class Inspect:
    """Typed fake readbacks exercise fail-closed checks, not real proof."""
    def __init__(self,p):
        self.p=p;self.calls=[];self.bad={}
        self.expected=d.role_networks(p)
        self.roles=p["roles"]|{c["adapter_id"]:c["role"] for c in p["candidates"]}
        self.egress={(h.native_transport(c) or d.direct_network(c))["egress"]["network_id"]
                      for c in p["candidates"] if (h.native_transport(c) or d.direct_network(c))["egress"]}
    def cert(self,path):
        return {"/review/public.pem":self.p["tls_cert_sha256"],
                "/review/relay.pem":self.p["candidates"][0]["upstream_leaf_sha256"]}[path]
    def __call__(self,args,**kw):
        self.calls.append((args,kw))
        key=(args[0],args[-2],args[-1])
        if key in self.bad:return self.bad[key]
        if args[0]=="info":return self.p["daemon_id"]
        if args[0]=="network":
            assert args[-2]==pf.RELAY_NET_FMT
            net=args[-1]
            peers={cid:n[net] for cid,n in self.expected.items() if net in n}
            item=ipaddress.IPv4Network(next(iter(peers.values()))+"/24",strict=False)
            cfg=json.dumps([{"Subnet":str(item),"Gateway":str(item.network_address+1)}])
            raw="".join(cid+"="+ip+"/24,;" for cid,ip in peers.items())
            return net+"|bridge|local|"+("false" if net in self.egress else "true")+"|false|"+cfg+"|"+raw
        assert args[:3]==["inspect","--type","container"] and args[3]=="--format"
        fmt=args[-2];cid=args[-1]
        name,r=next((name,r) for name,r in self.roles.items() if r["cid"]==cid)
        if fmt==pf.FMT:
            net="".join(k+"="+v+",;" for k,v in reversed(list(self.expected[cid].items())))
            return "|".join([cid,r["image_id"],r["compose_project"],r["compose_service"],"true",net])
        if fmt==pf.MOUNT:return "bind|/review/public.pem|false"
        if fmt==pf.RELAY_MOUNT:return "bind|/review/relay.pem|false"
        assert fmt==pf.RELAY_SHAPE_FMT
        ports=None
        if name=="haproxy":ports={"443/tcp":[{"HostIp":"0.0.0.0","HostPort":"443"}]}
        if name=="qbittorrent":
            q=d.direct_network(self.p["candidates"][1])["p2p"]
            if q is not None:ports={f"{q['port']}/{proto}":[{"HostIp":v,"HostPort":str(q["port"])} for v in q["host_ips"]]
                                    for proto in ("tcp","udp")}
        fields=[ports,"nasp-managed",None,["NET_RAW","NET_ADMIN"],["no-new-privileges:true"],"","private"]
        return "false|false|"+"|".join(json.dumps(v) for v in fields)


class TestDualClosed(unittest.TestCase):
    def test_explicit_policy_no_production_promotion_or_old_driver(self):
        for relay in (True,False):
            p=policy(relay=relay)
            self.assertEqual(h.validate(p),p)
            desired=plan(p)
            self.assertEqual(desired["managed_profile"],d.PROFILE)
            self.assertIs(desired["production_enable"],False)
            self.assertEqual(set(desired["bindings"]),{"c"*32,"d"*32})
            with self.assertRaisesRegex(ValueError,"single_instance_profile"):rt.render(desired,p,base(p))
            with self.assertRaisesRegex(ValueError,"dual_closed_candidate_only"):pf.pinned(p,lambda _:self.fail(),lambda _:self.fail())
            with self.assertRaisesRegex(ValueError,"dual_closed_candidate_only"):pf.role_networks(p)
            with self.assertRaises(ValueError):auto._candidate(p)
        old=old_policy()
        self.assertEqual(h.validate(old),old) # historical stage only unchanged
        with self.assertRaises(ValueError):d.validate(old)

    def test_policy_reject_cross_instance_and_transport_scope(self):
        def n(c):return c["direct_network"]
        mods=[
            lambda p,m,q:p.update(managed_profile="anything"),
            lambda p,m,q:p["candidates"].reverse(),
            lambda p,m,q:p["candidates"].append(copy.deepcopy(q)),
            lambda p,m,q:q.update(shared_admin_confirmed=False),
            lambda p,m,q:q.update(shared_admin_confirmed=1),
            lambda p,m,q:q.update(credential_mode="per-user"),
            lambda p,m,q:q.update(qbit_version="5.1.4"),
            lambda p,m,q:q.update(qbit_version="5.2.4-beta1"),
            lambda p,m,q:q.update(visibility="groups"),
            lambda p,m,q:q.update(panel_groups=["other"]),
            lambda p,m,q:q.update(allowed_groups=["admin","family"]),
            lambda p,m,q:q.update(base_url="http://172.23.0.4:8443"),
            lambda p,m,q:q.update(public_url=m["public_url"]),
            lambda p,m,q:q.update(service_id=m["service_id"]),
            lambda p,m,q:q.update(upstream_tls_name=m["upstream_tls_name"]),
            lambda p,m,q:q.update(upstream_tls_name=h.origin(m["public_url"])),
            lambda p,m,q:q.update(upstream_leaf_sha256=m["upstream_leaf_sha256"]),
            lambda p,m,q:q.update(upstream_leaf_sha256=p["tls_cert_sha256"]),
            lambda p,m,q:q.pop("upstream_ca_sha256"),
            lambda p,m,q:q.update(upstream_ca_sha256="invalid"),
            lambda p,m,q:q["role"].update(cid=m["role"]["cid"]),
            lambda p,m,q:n(q).update(network_id=p["network_id"]),
            lambda p,m,q:n(q).update(network_id=m["native_transport"]["app_network_id"]),
            lambda p,m,q:n(q).update(panel_ip=n(q)["edge_ip"]),
            lambda p,m,q:n(q).update(panel_ip=p["roles"]["panel"]["ip"]),
            lambda p,m,q:n(q)["egress"].update(network_id=n(q)["network_id"]),
            lambda p,m,q:n(q)["egress"].update(gateway_ip=n(q)["egress"]["ip"]),
            lambda p,m,q:n(q).update(egress=None),
            lambda p,m,q:n(q)["p2p"].update(port=8443),
            lambda p,m,q:n(q)["p2p"].update(port=19765),
            lambda p,m,q:n(q)["p2p"].update(host_ips=["::"]),
            lambda p,m,q:n(q)["p2p"].update(host_ips=["0.0.0.0","192.168.1.2"]),
            lambda p,m,q:n(q)["p2p"].update(host_ips=[""]),
            lambda p,m,q:m.update(direct_network=copy.deepcopy(n(q))),
            lambda p,m,q:q.update(native_transport=copy.deepcopy(m["native_transport"])),
        ]
        for i,mut in enumerate(mods):
            with self.subTest(i=i):
                p=policy();m,q=p["candidates"];mut(p,m,q)
                with self.assertRaises((ValueError,TypeError,KeyError)):h.validate(p)
        p=policy(relay=False);p["candidates"][0]["direct_network"]["p2p"]={"port":6881,"host_ips":["0.0.0.0"]}
        with self.assertRaises(ValueError):h.validate(p)

    def test_two_app_global_maintenance_complete_renderer_and_cert_scope(self):
        for relay in (True,False):
            p=policy(relay=relay);desired=plan(p)
            self.assertTrue(desired["review_fragments"]["requires_dedicated_managed_dual"])
            out=d.render_closed(desired,p,base(p),runtime_inputs=inputs(p))
            self.assertEqual(out["closed.map"],b"release closed\n")
            self.assertFalse(out["production_enable"])
            self.assertEqual(out["maintenance_scope"],"all_managed_routes")
            hold=out["hold.cfg"].decode();target=out["target.cfg"].decode()
            self.assertIn("if nasp_managed !nasp_release",target)
            self.assertIn("if nasp_managed\n",hold);self.assertNotIn("if nasp_managed\n",target)
            self.assertIn("if nasp_panel nasp_bridge\n",hold)
            for name in ("frontend nasp_edge","frontend nasp_authelia_relay","frontend nasp_broker_relay",
                         "backend be_authelia","backend be_nasp_broker"):
                self.assertEqual(target.splitlines().count(name),1)
            self.assertEqual(target.count("acl nasp_gateway_panel hdr(host)"),1)
            self.assertEqual(target.count("lua.auth-intercept be_authelia /api/authz/forward-auth HEAD"),3)
            self.assertEqual(target.count("lua.auth-intercept be_nasp_broker /internal/browser-bridge/authorize HEAD"),2)
            self.assertIn("acl nasp_managed hdr(host) -i webmusic.example.test webmusic.example.test:443 qbittorrent.example.test qbittorrent.example.test:443",target)
            self.assertIn("http-request set-header Host qbittorrent.example.test if ",target)
            self.assertIn("http-request set-header X-Forwarded-Host qbittorrent.example.test if ",target)
            self.assertIn("server application 172.23.0.4:8443 source 172.23.0.2 ssl verify required "
                          "ca-file /run/nas-managed/inputs/upstream-qbittorrent-ca.pem verifyhost qbit-native.r09.test "
                          "sni str(qbit-native.r09.test) check check-sni qbit-native.r09.test inter 10s",target)
            self.assertEqual(out["health"]["d"*32]["check_status"],"L6OK")
            if relay:
                self.assertEqual(target.splitlines().count("frontend "+rt.RELAY_FRONTEND),1)
                self.assertEqual(target.splitlines().count("backend "+rt.RELAY_TABLE),1)
                self.assertIn("server application 172.22.0.3:7654 source 172.22.0.2 check inter 10s",target)
                music=target.split("\nbackend be_nasp_"+"c"*32+"\n")[1].split("\nbackend be_nasp_"+"d"*32+"\n")[0]
                self.assertIn("unless nasp_native_flag nasp_native_mono nasp_native_wall",music)
                self.assertEqual(out["health"]["c"*32]["check_status"],"L7OK")
            else:
                self.assertNotIn(rt.RELAY_TABLE,target)
                self.assertIn("server application 172.22.0.4:8443 source 172.22.0.2 ssl verify required "
                              "ca-file /run/nas-managed/inputs/upstream-webmusic-ca.pem verifyhost music-native.r09.test",target)
                self.assertEqual(out["health"]["c"*32]["check_status"],"L6OK")
            idp=h.decode(out["configuration.json"])["access_control"]
            self.assertEqual([r["domain"] for r in idp["rules"]],
                             ["id.example.test","panel.example.test","webmusic.example.test","webmusic.example.test",
                              "qbittorrent.example.test","qbittorrent.example.test"])
            self.assertEqual(idp["rules"][2]["subject"],["group:admin","group:family"])
            self.assertEqual(idp["rules"][4]["subject"],["group:admin"])
            self.assertEqual(idp["rules"][-1]["policy"],"deny")

    def test_available_and_retired_routes_hard_closed_even_global_map_open(self):
        p=policy()
        with sqlite3.connect(":memory:") as db:
            h.schema(db,p)
            for index,verb,cand,rev,gs in [(None,None,None,None,None),(1,"create","a",0,["admin","family"]),
                  (2,"create","b",0,["admin"]),(3,"retire","b",1,[])]:
                if index:h.process(db,p,req(index,cand=cand,verb=verb,rev=rev,gs=gs))
                current=h.render(db,p)
                out=d.render_closed(current,p,base(p),runtime_inputs=inputs(p))
                f=out["target.cfg"].decode()
                self.assertIn("if nasp_managed !nasp_release",f)
                if index is None:
                    self.assertIn("if nasp_managed\n",f)
                    self.assertIn("nasp_dual_inactive hdr(host) -i webmusic.example.test",f)
                elif index in (1,3):
                    self.assertIn("nasp_dual_inactive hdr(host) -i qbittorrent.example.test qbittorrent.example.test:443",f)
                    self.assertIn("if nasp_dual_inactive",f)
                    self.assertNotIn("if nasp_managed\n",f)
                    qrules=[r for r in h.decode(out["configuration.json"])["access_control"]["rules"] if r["domain"]=="qbittorrent.example.test"]
                    self.assertEqual(qrules,[{"domain":"qbittorrent.example.test","policy":"deny"}])
                else:
                    self.assertNotIn("nasp_dual_inactive",f)
                self.assertIn("frontend "+rt.RELAY_FRONTEND,f)
            self.assertEqual(h.process(db,p,req(4,cand="b",rev=2))["code"],"invalid_transition")
            self.assertEqual(h.catalog(db,p)["candidates"][1]["state"],"retired")
            self.assertNotIn("direct_network",h.catalog(db,p)["candidates"][1])
            self.assertNotIn("upstream_ca_sha256",h.catalog(db,p)["candidates"][1])
            with self.assertRaisesRegex(ValueError,"authority_changed"):h.schema(db,policy(relay=False))

    def test_renderer_reject_unreviewed_plan_ca_or_scope(self):
        p=policy();desired=plan(p)
        for change in (
                lambda z:z.update(production_enable=True),
                lambda z:z.update(authority_sha256="0"*64),
                lambda z:z["bindings"]["d"*32].update(edge_groups=["admin","family"]),
                lambda z:z["bindings"]["d"*32].update(binding_sha256="0"*64),
                lambda z:z["bindings"]["d"*32].update(qbit_version="5.1.4"),
                lambda z:z["bindings"]["d"*32].update(upstream_leaf_sha256="0"*64),
                lambda z:z["bindings"]["d"*32].update(desired_revision=10),
                lambda z:z["bindings"].update({"e"*32:z["bindings"]["d"*32]}),
        ):
            bad=copy.deepcopy(desired);change(bad)
            with self.assertRaises(ValueError):d.render_closed(bad,p,base(p),runtime_inputs=inputs(p))
        bad=inputs(p);bad[d.CA_FILES["qbittorrent"]]="0"*64
        with self.assertRaisesRegex(ValueError,"dual_ca_changed"):d.render_closed(desired,p,base(p),runtime_inputs=bad)
        bad=inputs(p);del bad[d.CA_FILES["webmusic"]]
        with self.assertRaisesRegex(ValueError,"dual_runtime_inputs"):d.render_closed(desired,p,base(p),runtime_inputs=bad)

    def test_exact_network_roles_and_p2p_readback(self):
        for relay in (True,False):
            p=policy(relay=relay);run=Inspect(p);r=d.readback(p,run=run,cert_check=run.cert)
            self.assertFalse(r["installed"]);self.assertFalse(r["active"])
            ns=d.role_networks(p);m,q=p["candidates"]
            panel=ns[p["roles"]["panel"]["cid"]];edge=ns[p["roles"]["haproxy"]["cid"]]
            self.assertEqual(set(edge),{"b"*64,"c"*64,"d"*64})
            self.assertEqual(set(panel),{"b"*64,"d"*64} if relay else {"b"*64,"c"*64,"d"*64})
            self.assertEqual(ns[m["role"]["cid"]],{"c"*64:m["role"]["ip"],"8"*64:"172.25.0.2"})
            self.assertEqual(ns[q["role"]["cid"]],{"d"*64:q["role"]["ip"],"e"*64:"172.24.0.2"})
            self.assertEqual(r["network_gateways"]["e"*64],"172.24.0.1")
            self.assertTrue(all(a[0] in ("info","inspect","network") and "--format" in a for a,k in run.calls))
        p=policy(p2p=False);run=Inspect(p)
        self.assertFalse(d.readback(p,run=run,cert_check=run.cert)["active"])

    def test_readback_reject_rogue_peer_bad_network_published_webui_or_changed_p2p(self):
        p=policy();m,q=p["candidates"];app=q["role"]["cid"];edge=p["roles"]["haproxy"]["cid"]
        for typ,fmt,ident,mut in [
            ("inspect",pf.FMT,app,lambda v:v+"0"*64+"=172.28.0.2,;"),
            ("inspect",pf.FMT,m["role"]["cid"],lambda v:v.replace(",;",",fd00::2;")),
            ("network",pf.RELAY_NET_FMT,"d"*64,lambda v:v+"0"*64+"=172.23.0.6/24,;"),
            ("network",pf.RELAY_NET_FMT,"e"*64,lambda v:v.replace("|false|false|","|true|false|")),
            ("network",pf.RELAY_NET_FMT,"e"*64,lambda v:v.replace("172.24.0.1","172.24.0.254")),
            ("network",pf.RELAY_NET_FMT,"b"*64,lambda v:v.replace("172.21.0.1","172.21.0.254")),
            ("inspect",pf.RELAY_SHAPE_FMT,app,lambda v:v.replace("6881/udp","8443/tcp")),
            ("inspect",pf.RELAY_SHAPE_FMT,app,lambda v:v.replace("0.0.0.0","::")),
            ("inspect",pf.RELAY_SHAPE_FMT,app,lambda v:v.replace('"6881"','"6882"')),
            ("inspect",pf.RELAY_SHAPE_FMT,edge,lambda v:v.replace("443/tcp","19765/tcp")),
            ("inspect",pf.RELAY_SHAPE_FMT,app,lambda v:v.replace('"NET_RAW", "NET_ADMIN"','"NET_ADMIN"')),
            ("inspect",pf.RELAY_MOUNT,edge,lambda v:v.replace("|false","|true")),
        ]:
            with self.subTest(typ=typ,fmt=fmt,ident=ident):
                run=Inspect(p);args=(["network","inspect","--format",fmt,ident] if typ=="network"
                                     else ["inspect","--type","container","--format",fmt,ident])
                run.bad[(typ,fmt,ident)]=mut(run(args))
                with self.assertRaises(ValueError):d.readback(p,run=run,cert_check=run.cert)

    def test_per_app_ca_exact_leaf_checks_separate_files(self):
        p=policy();calls=[]
        with tempfile.TemporaryDirectory() as td:
            r=Path(td)
            (r/d.CA_FILES["webmusic"]).write_bytes(music_ca())
            (r/d.CA_FILES["qbittorrent"]).write_bytes(qbit_ca())
            def leaf(url,name,**kw):
                calls.append((url,name,kw))
                return next(c["upstream_leaf_sha256"] for c in p["candidates"] if c["base_url"]==url)
            # Only root file-ownership verification seam is replaced to
            # exercise on a non-root local temporary tree; actual dual SAN
            # upstream_leaf has separate real TLS regression in host tests.
            with patch.object(d,"secure_parents"),patch.object(d,"file_bytes",side_effect=lambda path,*_:path.read_bytes()):
                self.assertTrue(d.verify_upstreams(p,r,leaf_check=leaf))
                self.assertEqual(len(calls),4)
                self.assertEqual(calls[1][2],{"cafile":str(r/d.CA_FILES["webmusic"])})
                self.assertEqual(calls[3][2],{"cafile":str(r/d.CA_FILES["qbittorrent"])})
                (r/d.CA_FILES["qbittorrent"]).write_bytes(music_ca())
                with self.assertRaisesRegex(ValueError,"dual_ca_changed"):d.verify_upstreams(p,r,leaf_check=leaf)
