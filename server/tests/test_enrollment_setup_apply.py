"""Strict root-reviewed create-only orchestration; fake Docker driver only.

No Docker CLI is called by tests. Local root-private-style journal bytes are
real. A fault after the modeled mutation must not issue a second create.
"""
from contextlib import nullcontext,ExitStack
import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import enrollment_host as h, enrollment_setup as s, enrollment_setup_apply as a
from app import enrollment_transition as tr, enrollment_runtime as rt
import test_enrollment_setup as fixture


class CreateDriver(fixture.Driver):
    def __init__(self,q,files):
        super().__init__(q);self.files=files;self.mutations=[];self.fail=None
        self.unknown_project=False;self.bad_effective=False;self.bad_volume=False;self.bad_config_hash=False
        self.created={"panel"};self.running={"panel"};self.networks=set(q["networks"])
    def __call__(self,args,**kw):
        if args[:3]==["image","inspect","--format"] and args[3]==a.VOLUME_FMT:
            self.calls.append(args)
            k=next(n for n,v in self.images.items() if v==args[-1])
            return self.J({"/unknown":{}} if self.bad_volume else {"/data":{}} if k=="webmusic" else {})
        if args[:4]==["ps","--all","--no-trunc","--quiet"] and len(args)==6 and args[-1].startswith("label=com.docker.compose.project="):
            self.calls.append(args);project=args[-1].split("=")[-1]
            ids=[self.cids[k] for k in self.created if self.q["roles"][k]["compose_project"]==project]
            if self.unknown_project:ids.append("a"*64)
            return "\n".join(ids)
        if args[0]=="compose":
            self.calls.append(args)
            path=args[args.index("--file")+1]
            model=h.decode(self.files[path]);project=model["name"]
            assert args[:9]==["compose","--ansi","never","--project-name",project,
                "--project-directory",str(Path(path).parent),"--env-file","/dev/null"]
            if args[-3:]==["config","--format","json"]:
                if self.bad_effective:
                    role=next(iter(model["services"]));model["services"][role]["environment"]["MYSTERY"]="bad"
                return self.J(model)
            if args[-2:]==["config","--hash=*"]:
                return "\n".join(k+" "+("e"*64 if self.bad_config_hash else "f"*64) for k in model["services"])
            if "create" in args:
                index=args.index("create")
                assert args[index+1:index+5]==["--pull","never","--no-build","--no-recreate"]
                targets=args[index+5:]
                assert kw=={"output":False,"timeout":120}
                assert targets and all(t in model["services"] for t in targets)
                self.mutations.append((project,targets))
                for name in targets:
                    role=next(k for k,r in self.q["roles"].items() if r["compose_project"]==project and r["compose_service"]==name)
                    assert role not in self.created
                    self.created.add(role)
                    if self.fail=="timeout":raise subprocess.TimeoutExpired("compose create",120)
                    if self.fail=="running":self.running.add(role)
                    if self.fail=="panel_drift":self.rev+=1
                    if self.fail=="after_config":self.bad_config_hash=True
                return ""
            raise AssertionError("Unexpected Compose command")
        if args[:4]==["inspect","--type","container","--format"] and args[-2]==tr.MOUNTS and args[-1]==self.cids["webmusic"]:
            self.calls.append(args)
            return "bind|/data/music|/data|true\nbind|/media/music|/music|false"
        return super().__call__(args,**kw)


def compose_models(q):
    models={}
    def mount(src,dst,rw=False):
        return {"type":"bind","source":str(src),"target":dst,"read_only":not rw,"bind":{"create_host_path":False}}
    secret="s"*48
    for role,r in q["roles"].items():
        p=r["compose_project"]
        model=models.setdefault(p,{"name":p,"services":{},"networks":{}})
        for key in r["addresses"]:
            model["networks"][key]={"external":True,"name":q["networks"][key]["name"]}
        networks={k:{"ipv4_address":ip,**({"gw_priority":1} if k=="egress" else {})} for k,ip in r["addresses"].items()}
        env={};vols=[];entry=None;cmd=None
        if role=="haproxy":
            env={"NASP_BRIDGE_GATEWAY_SECRET":secret};entry=["haproxy"];cmd=tr.ARGS_EDGE
            vols=[mount(s.STATE/"runtime"/"edge",rt.ROOT),mount(s.STATE/"runtime"/"control",tr.CONTROL,True),
                  mount(q["files"]["public_cert"],rt.EDGE)]
            if q["profile"]==s.RELAY:vols.append(mount(q["files"]["upstream_cert"],"/etc/nas-enrollment/relay.pem"))
        elif role=="authelia":
            entry=["authelia"];cmd=tr.ARGS_IDP;vols=[mount(s.STATE/"runtime"/"idp",rt.ROOT),mount(q["idp_data_dir"],"/config",True)]
        elif role=="panel":
            env={"NASP_BRIDGE_GATEWAY_SECRET":secret,"NASP_BRIDGE_ENABLED":"1","NASP_SSO_ENROLLMENT_ENABLED":"1",
                 "NASP_BRIDGE_ACTIVE_DEPLOYMENT":q["deployment"],"NASP_BRIDGE_TRUSTED_PEERS":q["roles"]["haproxy"]["addresses"]["identity"]+"/32",
                 "PANEL_PUBLIC_ORIGIN":q["panel_origin"],"OIDC_ISSUER_URL":q["issuer_origin"],"OIDC_ADMIN_GROUPS":",".join(q["admin_groups"]),
                 "DOCKER_SOCK":"none","SESSION_SECRET":"not-a-real-secret-value"}
            vols=[mount(path,path,rw=="true") for path,rw in s.PANEL_BINDINGS.items()]+[mount("/data/panel","/app/server/data",True)]
        else:
            entry=["/app/ypm_server"];cmd=[];vols=[mount("/data/music","/data",True),mount("/media/music","/music")]
            env={"YPM_HOST":r["addresses"].get("app",""),"YPM_PORT":"7654","YPM_DATA_DIR":"/data","YPM_MUSIC_DIR":"/music"}
        svc={"image":r["image_ref"],"user":"10001:10001" if role=="panel" else "1000:1000" if role=="webmusic" else "0:0",
             "pull_policy":"never","restart":"no","security_opt":["no-new-privileges:true"],"cap_drop":["ALL"],"networks":networks,
             "volumes":vols,"environment":env}
        if entry is not None:svc["entrypoint"]=entry;svc["command"]=cmd
        if role=="haproxy":svc["ports"]=[{"target":443,"published":"443","protocol":"tcp","mode":"ingress","host_ip":"0.0.0.0"}]
        model["services"][r["compose_service"]]=svc
    return models


class CreateTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture.SetupTest();self.fixture.start();self.addCleanup(self.fixture.doCleanups)
        self.q=self.fixture.q;self.files=self.fixture.files
        self.q["deployment"]="4"*32;self.q["candidate"]["candidate_id"]="5"*32
        for j,role in enumerate(sorted(self.q["roles"]),40):
            if role!="panel":self.q["roles"][role]["image_ref"]="sha256:"+f"{j:064x}"
        self.models=compose_models(self.q)
        self.save_models()
        self.d=CreateDriver(self.q,self.files)
        t=self.enterContext(tempfile.TemporaryDirectory());self.stage=Path(t)
        self.enterContext(patch.object(a,"STATE",self.stage))
        # Real journal writes, but no host root path or lock attached.
        self.enterContext(patch.object(a,"_lock",lambda:nullcontext()))

    def save_models(self):
        for r in self.q["roles"].values():self.files[r["compose_files"][0]]=h.data(self.models[r["compose_project"]])
    def plan(self):
        base=s.setup_plan(self.q,run=self.d)
        return a.create_plan(base,h.digest(base),run=self.d)
    def execute(self,p):return a.create_only(p,h.digest(p),run=self.d)
    def journal(self):return h.decode((self.stage/a.JOURNAL).read_bytes())

    def test_exact_create_only_missing_and_terminal_no_repeat(self):
        p=self.plan();self.assertEqual(p["missing"],["authelia","haproxy","webmusic"])
        self.assertNotIn("not-a-real-secret",h.data(p).decode())
        self.assertEqual(self.d.mutations,[])
        out,facts=self.execute(p)
        self.assertEqual(set(x for _,roles in self.d.mutations for x in roles),{"authelia","haproxy","webmusic"})
        self.assertEqual(self.d.running,{"panel"})
        self.assertEqual(facts["roles"]["haproxy"]["status"],"created")
        self.assertEqual(out["roles"]["haproxy"]["cid"],self.d.cids["haproxy"])
        self.assertEqual(self.journal()["stage"],"prepared_not_applied")
        self.assertEqual(self.journal()["policy_sha256"],h.digest(out))
        before=len(self.d.mutations)
        with self.assertRaisesRegex(ValueError,"create_prior_attempt_requires_root_reconciliation"):self.execute(p)
        self.assertEqual(len(self.d.mutations),before)

    def reject(self,field,key="haproxy"):
        r=self.q["roles"][key];svc=self.models[r["compose_project"]]["services"][r["compose_service"]]
        svc.update(field);self.save_models()
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.d.mutations,[])

    def test_single_project_creates_only_explicit_missing_services_in_one_call(self):
        # A supported user layout may place every exact dedicated role in one
        # Compose project. Existing Panel must still not be a target.
        for r in self.q["roles"].values():
            r["compose_project"]="dedicated"
            r["working_dir"]="/review/dedicated"
            r["compose_files"]=["/review/dedicated/compose.json"]
        self.models=compose_models(self.q);self.save_models()
        p=self.plan();out,_=self.execute(p)
        self.assertEqual(self.d.mutations,[("dedicated",["authelia","haproxy","webmusic"])])
        self.assertEqual(out["roles"]["panel"]["cid"],self.d.cids["panel"])

    def test_direct_existing_app_never_created(self):
        self.fixture=fixture.SetupTest();self.fixture.start(False);self.addCleanup(self.fixture.doCleanups)
        self.q=self.fixture.q;self.files=self.fixture.files
        self.q["deployment"]="4"*32;self.q["candidate"]["candidate_id"]="5"*32
        for j,role in enumerate(sorted(self.q["roles"]),40):
            if role not in ("panel","webmusic"):self.q["roles"][role]["image_ref"]="sha256:"+f"{j:064x}"
        self.models=compose_models(self.q);self.save_models()
        self.d=CreateDriver(self.q,self.files)
        self.d.created.add("webmusic");self.d.running.add("webmusic")
        p=self.plan();out,_=self.execute(p)
        self.assertEqual(p["missing"],["authelia","haproxy"])
        self.assertEqual(set(x for _,roles in self.d.mutations for x in roles),{"authelia","haproxy"})
        self.assertNotIn("native_transport",out["candidates"][0])

    def test_create_requires_content_identity_of_missing_role(self):
        r=self.q["roles"]["haproxy"];r["image_ref"]="example.test/haproxy:latest"
        self.models[r["compose_project"]]["services"]["haproxy"]["image"]=r["image_ref"]
        self.save_models()
        with self.assertRaisesRegex(ValueError,"create_immutable_missing_image_ref"):self.plan()
        self.assertEqual(self.d.mutations,[])

    def test_source_extra_service_and_include_refused(self):
        pr=self.q["roles"]["haproxy"]["compose_project"]
        self.models[pr]["services"]["unknown"]={}
        self.save_models()
        with self.assertRaises(ValueError):self.plan()
        self.models[pr]["services"].pop("unknown")
        self.models[pr]["include"]=["/unreviewed.json"]
        self.save_models()
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.d.mutations,[])

    def test_source_requires_external_network_and_no_native_published_ports(self):
        pr=self.q["roles"]["haproxy"]["compose_project"]
        self.models[pr]["networks"]["identity"]["external"]=False
        self.save_models()
        with self.assertRaisesRegex(ValueError,"create_external_network_required"):self.plan()
        self.models[pr]["networks"]["identity"]["external"]=True
        self.models[self.q["roles"]["webmusic"]["compose_project"]]["services"]["webmusic"]["ports"]=[{"target":7654,"published":"7654"}]
        self.save_models()
        with self.assertRaisesRegex(ValueError,"create_native_ports_refused"):self.plan()
        self.assertEqual(self.d.mutations,[])

    def test_source_forbids_dependency_graph(self):
        self.reject({"depends_on":["other"]})
    def test_source_forbids_env_file(self):
        self.reject({"env_file":["/any/secret"]})
    def test_source_forbids_interpolation(self):
        self.reject({"environment":{"NASP_BRIDGE_GATEWAY_SECRET":"${SECRET}"}})
    def test_source_forbids_volume_creation(self):
        r=self.q["roles"]["haproxy"];svc=self.models[r["compose_project"]]["services"][r["compose_service"]]
        svc["volumes"][0]["bind"]["create_host_path"]=True;self.save_models()
        with self.assertRaisesRegex(ValueError,"create_no_implicit_host_paths"):self.plan()
        self.assertEqual(self.d.mutations,[])
    def test_compose_effective_empty_ipam_only(self):
        external={"edge":{"external":True,"name":"physical-net"}}
        names={"physical-net":"identity"}
        canonical=copy.deepcopy(external);canonical["edge"]["ipam"]={}
        self.assertEqual(a._net(canonical,names,effective=True),a._net(external,names))
        with self.assertRaises(ValueError):a._net(canonical,names)
        for val in (None,[],{"driver":"default"},{"config":[]},{"config":[{"subnet":"172.24.0.0/24"}]}):
            wrong=copy.deepcopy(external);wrong["edge"]["ipam"]=val
            with self.assertRaises(ValueError):a._net(wrong,names,effective=True)
        wrong=copy.deepcopy(canonical);wrong["edge"]["driver"]="bridge"
        with self.assertRaises(ValueError):a._net(wrong,names,effective=True)

    def test_dedicated_canonical_reader_bounded_without_broad_docker_budget(self):
        def cmd(source):
            return subprocess.Popen([sys.executable,"-I","-B","-c",source],
                                    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
        self.assertEqual(a._read_canonical(cmd("import json;print(json.dumps('x'*10000))")),"x"*10000)
        with self.assertRaisesRegex(ValueError,"too_large"):
            a._read_canonical(cmd("import sys;sys.stdout.write('x'*280000)"))
        with self.assertRaisesRegex(ValueError,"read_failed"):
            a._read_canonical(cmd("raise SystemExit(1)"))

    def test_canonical_effective_changed_refused(self):
        self.d.bad_effective=True
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.d.mutations,[])
    def test_unknown_project_container_refused(self):
        self.d.unknown_project=True
        with self.assertRaisesRegex(ValueError,"create_existing_unknown_service"):self.plan()
        self.assertEqual(self.d.mutations,[])
    def test_image_declared_unknown_volume_refused(self):
        self.d.bad_volume=True
        with self.assertRaisesRegex(ValueError,"create_implicit_image_volume"):self.plan()
        self.assertEqual(self.d.mutations,[])
    def test_existing_config_hash_mismatch_refused(self):
        self.d.bad_config_hash=True
        with self.assertRaisesRegex(ValueError,"create_existing_service_config_changed"):self.plan()
        self.assertEqual(self.d.mutations,[])
    def test_missing_external_network_and_panel_refused(self):
        self.d.networks.remove("app")
        with self.assertRaisesRegex(ValueError,"create_preexisting_external_networks_required"):self.plan()
        self.d.networks.add("app");self.d.created.clear();self.d.running.clear()
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.d.mutations,[])
    def test_stale_approval_or_compose_drift_refused_before_journal(self):
        p=self.plan()
        with self.assertRaisesRegex(ValueError,"create_approved_digest"):a.create_only(p,"0"*64,run=self.d)
        r=self.q["roles"]["haproxy"]["compose_files"][0];self.files[r]+=b" "
        with self.assertRaises(ValueError):self.execute(p)
        self.assertFalse((self.stage/a.JOURNAL).exists())
        self.assertEqual(self.d.mutations,[])
    def test_timeout_retains_candidate_and_no_second_create(self):
        p=self.plan();self.d.fail="timeout"
        with self.assertRaises(subprocess.TimeoutExpired):self.execute(p)
        self.assertEqual(self.journal()["stage"],"blocked")
        self.assertEqual(len(self.d.mutations),1)
        self.assertEqual(len(self.d.created),2)
        self.d.fail=None
        with self.assertRaisesRegex(ValueError,"create_prior_attempt_requires_root_reconciliation"):self.execute(p)
        self.assertEqual(len(self.d.mutations),1)
    def test_post_creation_runtime_or_panel_drift_blocks(self):
        p=self.plan();self.d.fail="running"
        with self.assertRaises(ValueError):self.execute(p)
        self.assertEqual(self.journal()["stage"],"blocked");self.assertEqual(len(self.d.mutations),1)
    def test_post_creation_live_panel_revision_drift_blocks_next_project(self):
        p=self.plan();self.d.fail="panel_drift"
        with self.assertRaises(ValueError):self.execute(p)
        self.assertEqual(self.journal()["stage"],"blocked")
        self.assertEqual(len(self.d.mutations),1)

    def test_post_creation_canonical_hash_drift_blocks(self):
        p=self.plan();self.d.fail="after_config"
        with self.assertRaises(ValueError):self.execute(p)
        self.assertEqual(self.journal()["stage"],"blocked");self.assertEqual(len(self.d.mutations),1)
    def test_pending_intent_never_replayed(self):
        p=self.plan()
        # A hard process kill may leave this durable intent without an exception
        # handler. Do not infer completion or try a second time.
        a._journal({"stage":"creating","plan_sha256":h.digest(p)})
        with self.assertRaisesRegex(ValueError,"create_prior_attempt_requires_root_reconciliation"):self.execute(p)
        self.assertEqual(self.d.mutations,[])

if __name__=="__main__":unittest.main()
