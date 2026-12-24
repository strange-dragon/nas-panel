"""Setup planner: local read-only driver contracts and real metadata files.

The fake Docker reader is deliberately a unit-test seam. No real Docker run,
mutation, runtime authorization, or actual Created-container proof here.
"""
import copy
import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from app import enrollment_setup as s, enrollment_host as h
from app import enrollment_preflight as pf, enrollment_transition as tr, enrollment_runtime as rt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import ipaddress


def pem(ip=None, name=None, hosts=None):
    key=ec.generate_private_key(ec.SECP256R1())
    subject=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"setup-test")])
    sans=[x509.DNSName(n) for n in (hosts or [name])]
    if ip:sans.append(x509.IPAddress(ipaddress.ip_address(ip)))
    now=datetime.datetime.now(datetime.timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-datetime.timedelta(hours=1))
          .not_valid_after(now+datetime.timedelta(hours=1)).add_extension(x509.SubjectAlternativeName(sans),critical=False)
          .sign(key,hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


def request(relay=True):
    names=("haproxy","authelia","panel","webmusic")
    roles={}
    for i,n in enumerate(names,2):
        roles[n]={"compose_project":"nasp-"+n,"compose_service":n,"compose_files":[f"/review/{n}/compose.json"],
                  "working_dir":f"/review/{n}","image_ref":f"example.test/{n}:latest",
                  "addresses":{"identity":"172.25.10."+str(i)}}
    nets={"identity":{"name":"nasp-id","subnet":"172.25.10.0/24","gateway":"172.25.10.1"}}
    if relay:
        nets["app"]={"name":"nasp-app","subnet":"172.25.20.0/24","gateway":"172.25.20.1"}
        nets["egress"]={"name":"nasp-out","subnet":"172.25.30.0/24","gateway":"172.25.30.1"}
        roles["haproxy"]["addresses"]["app"]="172.25.20.2"
        roles["webmusic"]["addresses"]={"app":"172.25.20.5","egress":"172.25.30.5"}
    return {"version":1,"profile":s.RELAY if relay else s.DIRECT,"deployment":None,"panel_uid":10001,
            "panel_origin":"https://panel.example.test","issuer_origin":"https://auth.example.test","admin_groups":["admin"],
            "roles":roles,"networks":nets,"candidate":{"candidate_id":None,"public_url":"https://music.example.test","allowed_groups":["admin","family"],
            "upstream_tls_name":"private.example.test","native_port":7654 if relay else 8443,"native_version":"3.1.1-web" if relay else None},
            "files":{k:"/review/inputs/"+k for k in s.FILES},"idp_data_dir":"/review/idp-data"}


class Driver:
    def __init__(self,q):
        self.q=q;self.calls=[];self.created=set();self.networks=set()
        self.running=set();self.netids={k:f"{j:064x}" for j,k in enumerate(sorted(q["networks"]),100)}
        self.cids={k:f"{j:064x}" for j,k in enumerate(sorted(q["roles"]),20)}
        self.images={k:"sha256:"+f"{j:064x}" for j,k in enumerate(sorted(q["roles"]),40)}
        self.extra_peer=False;self.duplicate=False;self.bad_mount=False;self.bad_ip=False;self.bad_proc=False
        self.bad_base=False;self.duplicate_service=False;self.rev=7
        self.panel_service=True;self.extra_port=False
    def ready(self):
        self.created=set(self.q["roles"]);self.networks=set(self.q["networks"])
        self.running={"panel","webmusic"}
    @staticmethod
    def J(x):return h.data(x).decode()
    def __call__(self,args,**kw):
        self.calls.append(args)
        if args==["info","--format","{{.ID}}"]:return "12345678-1234-1234-1234-123456789abc"
        if args[:3]==["image","inspect","--format"]:
            n=next(k for k,r in self.q["roles"].items() if r["image_ref"]==args[-1]);return self.images[n]+"|linux|amd64"
        if args[:2]==["network","ls"]:
            n=next(k for k,v in self.q["networks"].items() if v["name"].replace("-","\\-") in args[-1])
            return self.netids[n]+"|"+self.q["networks"][n]["name"] if n in self.networks else ""
        if args[:3]==["network","inspect","--format"]:
            k=next(k for k,v in self.netids.items() if v==args[-1]);n=self.q["networks"][k]
            peers="".join(self.cids[r]+"="+v["addresses"][k]+"/24,;" for r,v in self.q["roles"].items()
                          if r in self.running and k in v["addresses"])
            if self.extra_peer:peers+="e"*64+"="+n["gateway"]+"/24,;"
            return "|".join([self.netids[k],n["name"],"bridge","local","false" if k=="egress" else "true","false",
                             self.J([{"Subnet":n["subnet"],"Gateway":n["gateway"]}]),peers])
        if args[:4]==["ps","--all","--no-trunc","--quiet"]:
            name=args[-1].split("=")[-1]
            if name not in self.created:return ""
            return self.cids[name]+("\n"+"f"*64 if self.duplicate else "")
        if args[:4]==["inspect","--type","container","--format"]:
            name=next(k for k,v in self.cids.items() if v==args[-1]);r=self.q["roles"][name]
            live=name in self.running
            if args[-2]==s.ROLE_FMT:
                return "|".join([self.cids[name],self.images[name],r["compose_project"],r["compose_service"],"running" if live else "created",
                                 "true" if live else "false","123" if live else "0",",".join(r["compose_files"]),r["working_dir"],"f"*64])
            if args[-2]==s.NETWORKS_FMT:
                return "".join("|".join([self.q["networks"][k]["name"],self.netids[k] if live else "",
                          self.J(ip if not self.bad_ip or name!="haproxy" else "172.25.10.99"),self.J(""),self.J(ip if live else ""),self.J("")])+";"
                          for k,ip in r["addresses"].items())
            if args[-2]==tr.PROC:
                paths={"haproxy":("haproxy",tr.ARGS_EDGE,"0:0"),"authelia":("authelia",tr.ARGS_IDP,"0:0"),
                       "panel":("python",s.PANEL_ARGS,"10001:10001"),"webmusic":("/app/ypm_server",[],"1000:1000")}
                path=paths[name]
                if self.bad_proc and name=="haproxy":path=("haproxy",["-f","/etc/old.cfg"],"0:0")
                return "|".join(map(self.J,path))
            if args[-2]==pf.RELAY_SHAPE_FMT:
                ports={"443/tcp":[{"HostIp":"0.0.0.0","HostPort":"443"}]} if name=="haproxy" else {}
                if self.extra_port and name=="webmusic":ports={"7654/tcp":[{"HostIp":"0.0.0.0","HostPort":"7654"}]}
                mode=self.q["networks"][next(iter(r["addresses"]))]["name"]
                return "|".join(["false","false",*map(self.J,[ports,mode,None,["ALL"],["no-new-privileges:true"],"","private"])])
            if args[-2]==tr.MOUNTS:
                rows=[]
                def m(src,dst,rw="false"):rows.append(["bind",str(src),dst,rw])
                if name in ("haproxy","authelia"):
                    m(s.STATE/"runtime"/("edge" if name=="haproxy" else "idp"),rt.ROOT)
                if name=="haproxy":
                    m(s.STATE/"runtime/control",tr.CONTROL,"true");m(self.q["files"]["public_cert"],rt.EDGE)
                    if self.q["profile"]==s.RELAY:m(self.q["files"]["upstream_cert"],"/etc/nas-enrollment/relay.pem")
                    if self.bad_mount:m("/etc/old","/run/nas-managed/old.cfg","true")
                if name=="authelia":m(self.q["idp_data_dir"],"/config","true")
                if name=="panel":
                    for path,rw in s.PANEL_BINDINGS.items():m(path,path,rw)
                    m("/data/panel","/app/server/data","true")
                if name=="webmusic":m("/data/music","/data","true")
                return "\n".join("|".join(x) for x in rows)
        if args[:2]==["exec","--user"]:
            assert args[2:]==["10001",self.cids["panel"],"python","-IB","-c",s.CATALOG_QUERY,self.q["candidate"]["public_url"]]
            rows=[]
            if self.panel_service:
                rows.append(["a"*32,self.rev,"Music","webmusic","http://old.example.test:7654" if self.bad_base else s.expected_base(self.q),
                             self.q["candidate"]["public_url"],"groups",'["family"]',"per-user"])
            if self.duplicate_service:rows+=rows
            return self.J(rows)
        raise AssertionError("Unexpected or mutating Docker command: "+repr(args))


class SetupTest(unittest.TestCase):
    def start(self,relay=True):
        self.q=request(relay);self.d=Driver(self.q);self.files={}
        for r in self.q["roles"].values():
            for f in r["compose_files"]:self.files[f]=b'{"services":{},"sentinel":"never_project_this"}'
        for key,p in self.q["files"].items():self.files[p]=("root-input-"+key).encode()
        self.files[self.q["files"]["idp_base"]]=h.data({"server":{"address":"tcp://:9091/"},
            "access_control":{"default_policy":"deny","rules":[{"domain":"auth.example.test","policy":"deny"}]},
            "session":{"cookies":[{"name":"nas_panel_identity","domain":"example.test","authelia_url":"https://auth.example.test"}]},
            "authentication_backend":{"file":{"path":"/config/users.yml"}},
            "storage":{"local":{"path":"/config/db.sqlite3"}}})
        ip=self.q["roles"]["haproxy" if relay else "webmusic"]["addresses"]["identity"]
        self.files[self.q["files"]["public_cert"]]=pem(hosts=["panel.example.test","auth.example.test","music.example.test"])
        self.files[self.q["files"]["upstream_cert"]]=pem(ip=ip,name=self.q["candidate"]["upstream_tls_name"])
        for k in s.INPUT_NAMES:self.files[str(s.STATE/"runtime/edge/inputs"/k)]=self.files[self.q["files"][k]]
        self.mocks=ExitStack();self.addCleanup(self.mocks.close)
        self.mocks.enter_context(patch.object(s,"_fresh",lambda:None))
        self.mocks.enter_context(patch.object(s,"_root_dir",lambda _:None))
        self.mocks.enter_context(patch.object(s,"directory",lambda *args:None))
        self.mocks.enter_context(patch.object(s,"secure_parents",lambda *args:None))
        self.mocks.enter_context(patch.object(s,"_mount_source",lambda x:s._path(x)))
        self.mocks.enter_context(patch.object(s,"_read_root",lambda path,**kw:self.files[path]))

    def plan(self):return s.setup_plan(self.q,run=self.d)
    def prepare(self,p):return s.prepare_created(p,h.digest(p),run=self.d)

    def test_missing_to_created_exact_relay_and_no_mutation(self):
        self.start();p=self.plan();view=s.summary(p)
        self.assertEqual(set(view["roles"].values()),{"not_created"});self.assertFalse(view["runtime_proved"])
        self.assertNotIn("sentinel",h.data(p).decode())
        self.d.ready()
        policy,facts=self.prepare(p)
        self.assertEqual(policy["candidates"][0]["service_id"],"a"*32)
        self.assertEqual(policy["candidates"][0]["config_revision"],7)
        self.assertEqual(policy["candidates"][0]["base_url"],"https://172.25.10.2:19765")
        self.assertEqual(policy["roles"]["haproxy"]["cid"],self.d.cids["haproxy"])
        self.assertEqual(policy["network_id"],self.d.netids["identity"])
        self.assertEqual(policy["candidates"][0]["native_transport"]["app_network_id"],self.d.netids["app"])
        self.assertEqual(facts["roles"]["haproxy"]["status"],"created")
        self.assertEqual(facts["roles"]["haproxy"]["observed"],{"identity":None,"app":None})
        self.assertEqual(facts["roles"]["panel"]["observed"],{"identity":"172.25.10.4"})
        self.assertEqual(set(x[0] for x in self.d.calls),{"info","image","network","ps","inspect","exec"})

    def test_reenroll_must_be_explicit_in_root_setup_request(self):
        self.start();self.d.ready()
        self.q["candidate"]["allow_reenroll"]="true"
        with self.assertRaisesRegex(ValueError,"invalid_reenroll_policy"):self.plan()
        self.q["candidate"]["allow_reenroll"]=True
        p=self.plan();policy,_=self.prepare(p)
        self.assertIs(policy["candidates"][0]["allow_reenroll"],True)

    def test_direct_profile_and_native_leaf(self):
        self.start(False);self.d.ready();p=self.plan();policy,_=self.prepare(p)
        self.assertNotIn("native_transport",policy["candidates"][0])
        self.assertEqual(policy["candidates"][0]["base_url"],"https://172.25.10.5:8443")

    def test_plan_digest_and_exact_existing_identity(self):
        self.start();self.d.ready();p=self.plan()
        with self.assertRaisesRegex(ValueError,"setup_plan_digest_changed"):s.prepare_created(p,"0"*64,run=self.d)
        self.d.cids["haproxy"]="d"*64
        with self.assertRaisesRegex(ValueError,"setup_container_replaced"):self.prepare(p)
        self.d.cids["haproxy"]=p["facts"]["roles"]["haproxy"]["cid"]
        self.d.netids["identity"]="e"*64
        with self.assertRaisesRegex(ValueError,"setup_network_replaced"):self.prepare(p)

    def test_role_or_network_drift_and_unknown_shared(self):
        self.start();self.d.ready()
        for attr in ("extra_peer","duplicate","bad_mount","bad_ip","bad_proc","extra_port"):
            setattr(self.d,attr,True)
            with self.assertRaises(ValueError,msg=attr):self.plan()
            setattr(self.d,attr,False)
        self.d.running.add("haproxy")
        with self.assertRaisesRegex(ValueError,"setup_existing_running_gateway_refused"):self.plan()

    def test_endpoint_typed_and_legacy_json_scalars_fail_closed(self):
        self.start();self.d.ready()
        # Legacy string empty/"IPv4" and v29 netip.Addr serialize identically.
        original=self.d
        def reader(args):
            raw=original(args)
            if args[:4]==["inspect","--type","container","--format"] and args[-2]==s.NETWORKS_FMT and args[-1]==original.cids[role]:
                rows=[v.split("|") for v in raw[:-1].split(";")]
                rows[0][column]=value
                return ";".join("|".join(row) for row in rows)+";"
            return raw
        for role,column,value,reason in [
            ("panel",1,"f"*64,"network_identity"),("panel",2,"null","configured_ipv"),
            ("panel",2,'""',"configured_ipv"),("panel",2,'"172.31.99.99"',"configured_ipv"),
            ("panel",3,'"2001:db8::1"',"ipv_six"),("panel",3,'null',"ipv_six"),
            ("panel",5,'"2001:db8::2"',"ipv_six"),("panel",5,'"invalid IP"',"ipv_six"),
            ("panel",4,'""',"observed_ipv"),("panel",4,"null","observed_ipv"),
            ("haproxy",4,'"172.31.99.99"',"observed_ipv"),("haproxy",4,"null","observed_ipv")]:
            with self.subTest(role=role,column=column,value=value),self.assertRaisesRegex(ValueError,reason):
                s.setup_plan(self.q,run=reader)

    def test_source_image_idp_drift_refuses(self):
        self.start();p=self.plan();self.d.ready()
        f=self.q["roles"]["panel"]["compose_files"][0];self.files[f]+=b" "
        with self.assertRaisesRegex(ValueError,"setup_plan_identity_changed"):self.prepare(p)
        self.files[f]=self.files[f][:-1]
        self.d.images["panel"]="sha256:"+"a"*64
        with self.assertRaisesRegex(ValueError,"setup_plan_identity_changed"):self.prepare(p)
        self.d.images["panel"]=p["facts"]["images"]["panel"]
        base=h.decode(self.files[self.q["files"]["idp_base"]]);base["access_control"]["rules"].append({"domain":"other.example.test","policy":"bypass"})
        self.files[self.q["files"]["idp_base"]]=h.data(base)
        with self.assertRaisesRegex(ValueError,"setup_shared_idp_not_supported"):self.plan()

    def test_running_panel_readonly_exact_row_required(self):
        self.start();self.d.ready();self.d.bad_base=True
        p=self.plan()
        self.assertEqual(s.summary(p)["panel_service"],"address_change_requires_explicit_reset_and_rebind")
        with self.assertRaisesRegex(ValueError,"setup_normal_admin_update_and_rebind_required"):self.prepare(p)
        self.d.bad_base=False;self.d.rev+=1
        with self.assertRaisesRegex(ValueError,"setup_panel_service_changed"):self.prepare(p)
        self.d.duplicate_service=True
        with self.assertRaisesRegex(ValueError,"setup_ambiguous_panel_service"):self.plan()

    def test_missing_service_no_policy_and_install_inputs_required(self):
        self.start();self.d.ready();self.d.panel_service=False;p=self.plan()
        with self.assertRaisesRegex(ValueError,"setup_panel_admin_association_required"):self.prepare(p)
        self.d.panel_service=True
        self.files[str(s.STATE/"runtime/edge/inputs/auth-request.lua")]=b"different bytes"
        with self.assertRaisesRegex(ValueError,"setup_runtime_input_not_installed"):self.prepare(p)

    def test_bad_scope_and_path_never_docker(self):
        self.start()
        for transform in (lambda q:q["roles"]["panel"].update(image_ref="--privileged"),
                          lambda q:q["roles"]["panel"].update(compose_files=["/review/../secret"]),
                          lambda q:q["candidate"].update(allowed_groups=["family"]),
                          lambda q:q["networks"]["app"].update(subnet="172.25.10.0/24",gateway="172.25.10.1"),
                          lambda q:q["roles"]["webmusic"]["addresses"].update(app="172.25.20.2")):
            bad=copy.deepcopy(self.q);transform(bad)
            with self.assertRaises((TypeError,ValueError)):s.setup_plan(bad,run=self.d)
        self.assertEqual(self.d.calls,[])

    def test_actual_sql_query_excludes_sensitive_column_and_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"catalog.sqlite"
            with sqlite3.connect(p) as db:
                db.execute("CREATE TABLE services(id,revision,sso_revision,name,adapter_id,base_url,public_url,visibility,allowed_groups_json,credential_mode,credentials_ciphertext)")
                db.execute("INSERT INTO services VALUES(?,?,?,?,?,?,?,?,?,?,?)",("a"*32,9,4,"Music","webmusic","https://x","https://music.example.test",
                           "members","[]","per-user","secret_never_read"))
            before=p.read_bytes()
            raw=subprocess.check_output([sys.executable,"-IB","-c",s.CATALOG_QUERY,"https://music.example.test"],
                                        env={**os.environ,"AUTH_DB_PATH":str(p)})
            self.assertNotIn(b"secret_never_read",raw)
            self.assertEqual(len(json.loads(raw)[0]),9)
            self.assertEqual(json.loads(raw)[0][1],4)
            self.assertEqual(p.read_bytes(),before)

    def test_symlink_mount_source_and_private_output(self):
        from app.enrollment_files import file_bytes
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);real=root/"real";real.mkdir();link=root/"alias";link.symlink_to(real)
            with self.assertRaisesRegex(ValueError,"setup_mount_source_symlink"):s._mount_source(str(link))
            out=root/"plan.json"
            with patch.object(s,"secure_parents",lambda *args:None),patch.object(s,"file_bytes",
                lambda path,uid,mode,limit:file_bytes(path,os.getuid(),mode,limit)):
                s.private_output(out,b'{}')
                self.assertEqual(out.stat().st_mode&0o777,0o600)
                s.private_output(out,b'{}')
                with self.assertRaises(ValueError):s.private_output(out,b'{"changed":1}')
                self.assertEqual(out.read_bytes(),b'{}')

    def test_actual_leaf_requires_both_exact_sans(self):
        raw=pem(ip="172.25.10.2",name="private.example.test")
        self.assertEqual(len(s._cert(raw,ip="172.25.10.2",name="private.example.test")),64)
        with self.assertRaisesRegex(ValueError,"setup_leaf_exact_san"):s._cert(raw,ip="172.25.10.3",name="private.example.test")

if __name__=="__main__":unittest.main()
