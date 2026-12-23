"""Conservative, root-approved stage-one creation of a dedicated Compose profile.

No start/stop, update/recreate, pull/build, network/volume creation, seed or
authorization. Existing roles must remain unchanged. A durable intent prevents
repeating ambiguous creation. The production reader/mutator is the fixed
enrollment_preflight Docker CLI; tests inject command observations only.
"""
from __future__ import annotations
import fcntl
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import time
import stat
from contextlib import contextmanager

from . import enrollment_setup as setup
from . import enrollment_host as h
from . import enrollment_preflight as pf
from . import enrollment_transition as tr
from .enrollment_files import directory, secure_parents, file_bytes, put

STATE=setup.STATE
JOURNAL="setup-create-v1.json"
STAGES={"intent","creating","project_created","prepared_not_applied","blocked"}
SERVICE_KEYS={"image","user","entrypoint","command","environment","networks","ports","volumes","security_opt",
              "cap_drop","restart","pull_policy","extra_hosts","platform","read_only"}
VOLUME_FMT="{{json .Config.Volumes}}"


def _obj(v,required,allowed):
    h.check(isinstance(v,dict) and required<=set(v)<=allowed,"create_config_schema")
    return v


def _strings(v):
    # JSON inputs must be literal, never Compose variable interpolation. No
    # env_file, indirect files or shell command strings reach Compose.
    if isinstance(v,dict):
        for k,x in v.items():_strings(k);_strings(x)
    elif isinstance(v,list):
        for x in v:_strings(x)
    elif isinstance(v,str):
        h.check(len(v)<=4096 and "$" not in v and all(ord(c)>=32 and ord(c)!=127 for c in v),
                "create_no_interpolation_or_control")
    else:
        h.check(type(v) in (bool,int,type(None)),"create_config_scalar")


def _projects(q):
    projects={}
    for role,r in sorted(q["roles"].items()):
        name=r["compose_project"]
        h.check(len(r["compose_files"])==1 and r["compose_files"][0].endswith(".json"),"create_requires_single_literal_json")
        entry={"name":name,"file":r["compose_files"][0],"directory":r["working_dir"]}
        group=projects.setdefault(name,{**entry,"roles":{}})
        h.check(all(group[k]==v for k,v in entry.items()),"create_compose_paths_changed")
        group["roles"][role]=r["compose_service"]
    return projects


def _compose(project):
    # No inherited COMPOSE_FILE/COMPOSE_PROFILES/HOME context (pf.docker
    # sanitizes its env). An explicit empty env file disables default .env.
    return ["compose","--ansi","never","--project-name",project["name"],
            "--project-directory",project["directory"],"--env-file","/dev/null","--file",project["file"]]


def _literal(path):
    raw=setup._read_root(path,private=True,limit=131072)
    return h.decode(raw),setup.sha(raw)


def _net(networks,names,*,effective=False):
    h.check(isinstance(networks,dict) and networks and len(networks)<=3,"create_network_manifest")
    out={}
    for key,v in networks.items():
        # Compose 5.1.3 adds precisely ipam:{} to canonical external networks.
        # Validate source JSON with no such extension; never accept a driver,
        # subnet, gateway, config, option or any other effective IPAM change.
        if effective and isinstance(v,dict) and v.get("ipam")=={}:
            v={k:x for k,x in v.items() if k!="ipam"}
        h.match(key,h.NAME);h.obj(v,"name external")
        h.check(v["external"] is True and v["name"] in names,"create_external_network_required")
        out[key]=names[v["name"]]
    h.check(len(set(out.values()))==len(out),"create_duplicate_network_alias")
    return out


def _addresses(q,role,value,aliases):
    h.check(isinstance(value,dict),"create_explicit_networks")
    out={}
    for alias,v in value.items():
        h.check(alias in aliases,"create_unknown_network_alias")
        k=aliases[alias]
        _obj(v,{"ipv4_address"},{"ipv4_address","gw_priority"})
        h.check(k not in out and v["ipv4_address"]==q["roles"][role]["addresses"].get(k),"create_endpoint_changed")
        # An explicit independent egress is the only permitted default route.
        priority=v.get("gw_priority",0)
        expect=1 if role=="webmusic" and k=="egress" else 0
        h.check(type(priority) is int and priority==expect,"create_egress_priority")
        out[k]={"ip":v["ipv4_address"],"gw_priority":priority}
    h.check(set(out)==set(q["roles"][role]["addresses"]),"create_network_scope_changed")
    return out


def _ports(role,ports):
    h.check(isinstance(ports,list) and len(ports)<=2,"create_ports_shape")
    if role!="haproxy":h.check(not ports,"create_native_ports_refused")
    out=[]
    import ipaddress
    for p in ports:
        _obj(p,{"target","published"},{"target","published","protocol","mode","host_ip"})
        h.check(type(p["target"]) is int and p["target"]==443 and str(p["published"])=="443" and
                p.get("protocol","tcp")=="tcp" and p.get("mode","ingress")=="ingress","create_edge_port")
        host=p.get("host_ip")
        if host is not None:
            h.check(isinstance(host,str) and str(ipaddress.ip_address(host))==host,"create_edge_bind_address")
        out.append([host or "",443,"tcp","ingress"])
    h.check(len({tuple(v) for v in out})==len(out),"create_duplicate_port_binding")
    return sorted(out)


def _volumes(q,role,volumes):
    h.check(isinstance(volumes,list) and 1<=len(volumes)<=32,"create_explicit_bind_mounts")
    rows=[]
    for v in volumes:
        _obj(v,{"type","source","target","bind"},{"type","source","target","read_only","bind"})
        b=_obj(v["bind"],{"create_host_path"},{"create_host_path","propagation"})
        h.check(v["type"]=="bind" and b["create_host_path"] is False and b.get("propagation","rprivate")=="rprivate"
                and type(v.get("read_only",False)) is bool,"create_no_implicit_host_paths")
        setup._mount_source(v["source"]);setup._path(v["target"])
        rows.append(["bind",v["source"],v["target"],"false" if v.get("read_only",False) else "true"])
    setup._safe_mounts(q,role,rows)
    if role=="webmusic" and q["profile"]==setup.RELAY:
        by={row[2]:row for row in rows}
        # Only the official AOT's two explicit data/library directories.
        h.check(set(by)=={"/data","/music"} and by["/data"][3]=="true","create_native_data_mounts")
    return sorted(rows)


def _env(q,role,env,missing):
    h.check(isinstance(env,dict) and len(env)<=64,"create_literal_environment")
    for k,v in env.items():
        h.match(k,r"[A-Z_][A-Z0-9_]{0,127}")
        h.check(isinstance(v,str),"create_literal_environment")
    if role=="haproxy":
        h.check(set(env)=={"NASP_BRIDGE_GATEWAY_SECRET"} and 32<=len(env["NASP_BRIDGE_GATEWAY_SECRET"])<=256 and
                env["NASP_BRIDGE_GATEWAY_SECRET"].isascii() and not any(ord(c)<33 for c in env["NASP_BRIDGE_GATEWAY_SECRET"]),
                "create_gateway_secret_shape")
    elif role=="authelia":
        h.check(set(env)<={"TZ"},"create_unapproved_idp_environment")
    elif role=="webmusic" and q["profile"]==setup.RELAY:
        h.check(set(env)<={"YPM_HOST","YPM_PORT","YPM_DATA_DIR","YPM_MUSIC_DIR","TZ"} and
                env.get("YPM_HOST")==q["roles"][role]["addresses"]["app"] and env.get("YPM_PORT")=="7654" and
                env.get("YPM_DATA_DIR")=="/data" and env.get("YPM_MUSIC_DIR")=="/music","create_native_environment")
    elif role=="panel":
        # The existing Panel is NOT a create target. Prevent planning a relay
        # shape with incompatible static authority or an undefined deployment.
        h.check(not missing and env.get("NASP_BRIDGE_ENABLED")=="1" and env.get("NASP_SSO_ENROLLMENT_ENABLED")=="1" and
                env.get("NASP_BRIDGE_ACTIVE_DEPLOYMENT")==q["deployment"] and
                env.get("NASP_BRIDGE_TRUSTED_PEERS")==q["roles"]["haproxy"]["addresses"]["identity"]+"/32" and
                env.get("PANEL_PUBLIC_ORIGIN")==q["panel_origin"] and env.get("OIDC_ISSUER_URL")==q["issuer_origin"] and
                sorted(set(g.strip() for g in env.get("OIDC_ADMIN_GROUPS","").split(",") if g.strip()))==q["admin_groups"] and
                env.get("DOCKER_SOCK","") in ("","none") and env.get("UPSTREAM_ALLOW_HTTP_CREDENTIALS","0")=="0" and
                "NASP_BRIDGE_REVIEWED_REVISIONS" not in env and "NASP_BRIDGE_QBIT_VERSIONS" not in env,
                "create_existing_panel_profile_required")
        h.check(isinstance(env.get("NASP_BRIDGE_GATEWAY_SECRET"),str),"create_gateway_secret_shape")
    # Never place this mapping (which may contain secrets) in the review.
    return env


def _extra_hosts(q,role,value):
    if isinstance(value,dict):v=value
    else:
        h.check(isinstance(value,list),"create_hosts_shape")
        v={}
        for row in value:
            h.check(isinstance(row,str),"create_hosts_shape")
            terms=row.split("=") if "=" in row else row.split(":")
            h.check(len(terms)==2 and terms[0] not in v,"create_hosts_shape")
            v[terms[0]]=terms[1]
    allowed={h.origin(q["panel_origin"]),h.origin(q["issuer_origin"])}
    h.check(not v or (role=="panel" and set(v)<=allowed and all(ip==q["roles"]["haproxy"]["addresses"]["identity"] for ip in v.values())),
            "create_host_alias_scope")
    return v


def _program(q,role,v,missing):
    entry=v.get("entrypoint");cmd=v.get("command")
    h.check(entry is None or (isinstance(entry,list) and all(isinstance(x,str) for x in entry)),"create_entrypoint_array")
    h.check(cmd is None or (isinstance(cmd,list) and all(isinstance(x,str) for x in cmd)),"create_command_array")
    user=v["user"];h.check(isinstance(user,str),"create_explicit_user")
    if role=="haproxy":
        h.check(entry==["haproxy"] and cmd==tr.ARGS_EDGE and user in ("0","0:0"),"create_edge_program")
    elif role=="authelia":
        h.check(entry==["authelia"] and cmd==tr.ARGS_IDP and user in ("0","0:0"),"create_idp_program")
    elif role=="panel":
        valid=(cmd is None or cmd==["python",*setup.PANEL_ARGS]) if entry is None else (entry in (["python"],["python3"],["python3.12"]) and cmd==setup.PANEL_ARGS)
        h.check(not missing and valid and re.fullmatch(str(q["panel_uid"])+r"(?::[1-9][0-9]*)?",user),
                "create_existing_panel_program")
    elif q["profile"]==setup.RELAY:
        h.check(re.fullmatch(r"[1-9][0-9]*(?::[1-9][0-9]*)?",user) and
                (entry==["/app/ypm_server"] if missing else entry in (None,["/app/ypm_server"])) and
                cmd in (None,[]),"create_native_program")
        if missing:h.check(cmd==[],"create_explicit_native_command")
    else:
        h.check(not missing,"create_direct_native_must_exist")
    return [entry,cmd,user]


def _service(q,role,v,aliases,missing):
    _obj(v,{"image","user","networks","volumes","cap_drop","security_opt","restart","pull_policy"},SERVICE_KEYS)
    h.check(v["image"]==q["roles"][role]["image_ref"] and v["pull_policy"]=="never","create_image_reference_or_pull")
    h.check(v.get("platform","linux/amd64")=="linux/amd64","create_platform")
    h.check(v["restart"] in (("no",) if missing else ("no","unless-stopped")),"create_restart_policy")
    sec=v["security_opt"]
    h.check(isinstance(sec,list) and sec in (["no-new-privileges"],["no-new-privileges:true"]),"create_no_new_privileges")
    drops=v["cap_drop"]
    h.check(isinstance(drops,list) and len(drops)==len(set(drops)) and set(drops) in ({"ALL"},{"NET_RAW","NET_ADMIN"}),
            "create_capability_scope")
    if role=="panel" or (role=="webmusic" and missing):h.check(set(drops)=={"ALL"},"create_unprivileged_caps")
    env=_env(q,role,v.get("environment",{}),missing)
    readonly=v.get("read_only",False);h.check(type(readonly) is bool,"create_readonly_type")
    return {"image":v["image"],"platform":"linux/amd64","pull_policy":"never","restart":v["restart"],
            "program":_program(q,role,v,missing),"sec":"no-new-privileges","cap_drop":sorted(drops),
            "networks":_addresses(q,role,v["networks"],aliases),"ports":_ports(role,v.get("ports",[])),
            "volumes":_volumes(q,role,v["volumes"]),"environment":env,"extra_hosts":_extra_hosts(q,role,v.get("extra_hosts",{})),
            "readonly":readonly}


def _model(q,project,raw,missing,*,effective=False):
    # Strict root literal JSON subset; no Compose dependency graph, extensions,
    # includes, env-file, labels, builds, health hooks or new named volumes.
    _strings(raw)
    h.obj(raw,"name services networks")
    h.check(raw["name"]==project["name"],"create_project_name")
    services=raw["services"]
    h.check(isinstance(services,dict) and set(services)==set(project["roles"].values()),"create_project_unknown_service")
    aliases=_net(raw["networks"],{v["name"]:k for k,v in q["networks"].items()},effective=effective)
    needed={key for role in project["roles"] for key in q["roles"][role]["addresses"]}
    h.check(set(aliases.values())==needed,"create_project_network_scope")
    return {role:_service(q,role,services[name],aliases,role in missing) for role,name in sorted(project["roles"].items())}


def _project_container_set(project,facts,run):
    raw=run(["ps","--all","--no-trunc","--quiet","--filter","label=com.docker.compose.project="+project["name"]])
    ids=raw.splitlines()
    h.check(len(ids)<=len(project["roles"]) and len(ids)==len(set(ids)) and all(re.fullmatch(h.HASH,x) for x in ids),
            "create_existing_unknown_service")
    expected={facts["roles"][r]["cid"] for r in project["roles"] if facts["roles"][r] is not None}
    h.check(set(ids)==expected,"create_existing_unknown_service")


def _volume_declarations(image_id,role,model,run):
    declared=h.decode(run(["image","inspect","--format",VOLUME_FMT,image_id]).encode())
    h.check(declared is None or (isinstance(declared,dict) and len(declared)<=32),"create_image_volume_shape")
    targets={r[2] for r in model[role]["volumes"]}
    # Prevent Docker create from allocating unapproved anonymous volumes.
    h.check(declared is None or set(declared)<=targets,"create_implicit_image_volume")
    return sorted(declared or {})


def _hashes(project,run):
    raw=run([*_compose(project),"config","--hash=*"])
    rows=[line.split() for line in raw.splitlines() if line]
    h.check(len(rows)==len(project["roles"]) and all(len(r)==2 and re.fullmatch(h.HASH,r[1]) for r in rows) and
            set(r[0] for r in rows)==set(project["roles"].values()),"create_compose_hashes")
    return dict(rows)


# Private fixed read only: the ordinary Docker runner retains its smaller cap.
# The literal input (<=128 KiB) was already schema-checked. A normal four-role
# canonical JSON with OIDC can exceed 8 KiB purely from indentation and defaults.
CANONICAL_LIMIT=262144

def _read_canonical(proc):
    end=time.monotonic()+20
    with proc.stdout:
        try:
            data=bytearray()
            while True:
                remaining=end-time.monotonic()
                h.check(remaining>0 and select.select([proc.stdout],[],[],remaining)[0],"create_canonical_read_timeout")
                part=os.read(proc.stdout.fileno(),min(16384,CANONICAL_LIMIT+1-len(data)))
                if not part:break
                data.extend(part)
                h.check(len(data)<=CANONICAL_LIMIT,"create_canonical_read_too_large")
            h.check(proc.wait(timeout=max(0,end-time.monotonic()))==0,"create_canonical_read_failed")
        finally:
            if proc.returncode is None:
                # Bound both the CLI and its Compose plugin, never a daemon.
                try:os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                proc.wait()
    return h.decode(bytes(data))


def _effective(project,run):
    args=[*_compose(project),"config","--format","json"]
    if run is not pf.docker:
        raw=run(args).encode()
        h.check(len(raw)<=CANONICAL_LIMIT,"create_canonical_read_too_large")
        return h.decode(raw)
    st=os.lstat(pf.SOCKET)
    h.check(stat.S_ISSOCK(st.st_mode) and st.st_uid==0 and not st.st_mode&0o002,"untrusted_docker")
    proc=subprocess.Popen(["/usr/bin/docker","--host","unix://"+pf.SOCKET,*args],
                          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          env={"PATH":"/usr/bin:/bin","HOME":"/var/empty"},start_new_session=True)
    return _read_canonical(proc)


def _verify(q,facts,projects,missing,run):
    h.check(all(n is not None for n in facts["networks"].values()),"create_preexisting_external_networks_required")
    for role in missing:
        ref=q["roles"][role]["image_ref"]
        # A mutable tag could be retargeted outside our lock between the final
        # review and create, potentially adding unreviewed image volumes.
        # The approved file itself must name a content identity.
        h.check(ref==facts["images"][role] or re.fullmatch(r".+@sha256:[a-f0-9]{64}",ref),
                "create_immutable_missing_image_ref")
    h.check(facts["roles"]["panel"] is not None and facts["roles"]["panel"]["status"]=="running" and
            facts["service"] is not None and facts["service"]["base_matches"],"create_existing_panel_and_association_required")
    # Newly started credentials must match root-reviewed existing Panel config;
    # never print or persist env values. No root query of the live secret:
    # actual Panel gateway handshake remains part of later production proof.
    secret=None;panel_secret=None;out={}
    for key,project in sorted(projects.items()):
        _project_container_set(project,facts,run)
        source,sha=_literal(project["file"])
        h.check(sha==facts["files"]["sha256"][project["file"]],"create_source_changed")
        want=_model(q,project,source,missing)
        # Only after source has passed the restrictive JSON validator let the
        # Compose CLI load it. No ambient dotenv/extra project configuration.
        eff=_effective(project,run)
        actual=_model(q,project,eff,missing,effective=True)
        h.check(actual==want,"create_effective_model_changed")
        hashes=_hashes(project,run)
        volumes={}
        for role,service in project["roles"].items():
            existing=facts["roles"][role]
            if existing is not None:
                h.check(existing["config_hash"]==hashes[service],"create_existing_service_config_changed")
                h.check(existing["mounts_sha256"]==h.digest(want[role]["volumes"]),"create_existing_service_mounts_changed")
            volumes[role]=_volume_declarations(facts["images"][role],role,want,run)
            if role=="haproxy":secret=want[role]["environment"]["NASP_BRIDGE_GATEWAY_SECRET"]
            if role=="panel":panel_secret=want[role]["environment"]["NASP_BRIDGE_GATEWAY_SECRET"]
        out[key]={**project,"source_sha256":sha,"effective_sha256":h.digest(want),"config_hashes":hashes,
                  "image_volumes":volumes}
    h.check(secret is not None and secret==panel_secret,"create_gateway_secret_mismatch")
    return out


def _setup_setup(plan,digest):
    h.check(h.digest(plan)==h.match(digest,h.HASH),"create_setup_plan_digest")
    h.obj(plan,"version state request facts")
    h.check(plan["version"]==1 and plan["state"]=="setup_plan_not_applied","create_setup_plan_type")
    return setup.normalize(plan["request"])


def create_plan(plan,plan_sha,*,run=pf.docker):
    """Purely read-only, immutable reviewed mutation scope."""
    q=_setup_setup(plan,plan_sha)
    facts,_=setup._observe(q,run,seed=True)
    setup._compare(plan["facts"],facts)
    missing=sorted(k for k,v in facts["roles"].items() if v is None)
    h.check("panel" not in missing,"create_existing_panel_and_association_required")
    if q["profile"]==setup.DIRECT:h.check("webmusic" not in missing,"create_direct_native_must_exist")
    projects=_projects(q)
    checked=_verify(q,facts,projects,set(missing),run)
    again,_=setup._observe(q,run,seed=True)
    h.check(again==facts,"create_plan_observation_changed")
    return {"version":1,"state":"create_plan_not_applied","setup":plan,"setup_sha256":plan_sha,
            "facts":facts,"projects":checked,"missing":missing}


def create_summary(plan):
    missing=set(plan["missing"])
    targets={project:sorted(name for role,name in value["roles"].items() if role in missing)
             for project,value in plan["projects"].items()}
    return {"state":"NOT_APPLIED","create_plan_sha256":h.digest(plan),
            "missing_roles":plan["missing"],"create_targets":{p:v for p,v in targets.items() if v},
            "actions":"create_missing_only_no_start","authorization_issued":False}


@contextmanager
def _lock():
    # Same cooperative host lock name as Host.db, but do not open/create an
    # authority SQLite ledger before seed. Root operator must be exclusive.
    secure_parents(STATE/"lock");directory(STATE,0,0o700)
    fd=os.open(STATE/"lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        st=os.fstat(fd);h.check(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1 and stat.S_IMODE(st.st_mode)==0o600,
                              "create_lock_unsafe")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:os.close(fd)


def _journal(body):
    h.check(body["stage"] in STAGES)
    put(STATE/JOURNAL,h.data(body),0o600)


def _same_noncreated(before,after,targets):
    setup._compare(before,after)
    h.check(before["files"]==after["files"] and before["daemon_id"]==after["daemon_id"] and
            before["images"]==after["images"] and before["service"]==after["service"],"create_post_identity_changed")
    for role,old in before["roles"].items():
        new=after["roles"][role]
        if role in targets:
            h.check(old is None and new is not None and new["status"]=="created","create_role_not_created_stopped")
        else:
            h.check(old==new,"create_unrequested_role_changed")


def create_only(approved,approved_sha,*,run=pf.docker):
    """Explicitly reviewed new container creation. No start/seed/approval issue."""
    h.check(h.digest(approved)==h.match(approved_sha,h.HASH),"create_approved_digest")
    h.obj(approved,"version state setup setup_sha256 facts projects missing")
    h.check(approved["version"]==1 and approved["state"]=="create_plan_not_applied","create_approved_type")
    q=_setup_setup(approved["setup"],approved["setup_sha256"])
    with _lock():
        h.check(not os.path.lexists(STATE/JOURNAL),"create_prior_attempt_requires_root_reconciliation")
        fresh=create_plan(approved["setup"],approved["setup_sha256"],run=run)
        h.check(fresh==approved,"create_review_or_observation_changed")
        missing=set(approved["missing"]);facts=approved["facts"];projects=_projects(q)
        record={"version":1,"plan_sha256":approved_sha,"setup_sha256":approved["setup_sha256"],
                "stage":"intent","projects_done":[],"current_project":None,
                "confirmed_roles":facts["roles"]}
        _journal(record)
        try:
            for key,project in sorted(projects.items()):
                targets=missing & set(project["roles"])
                if not targets:continue
                current,_=setup._observe(q,run,seed=True)
                h.check(current==facts and _verify(q,current,projects,missing,run)==approved["projects"],
                        "create_pre_mutation_cas")
                record={**record,"stage":"creating","current_project":key,
                        "targets":sorted(project["roles"][r] for r in targets)}
                _journal(record)
                # Exact approved role arguments only. No recreate, no build,
                # pull never. No deps because any dependency graph is refused.
                run([*_compose(project),"create","--pull","never","--no-build","--no-recreate",
                     *sorted(project["roles"][r] for r in targets)],output=False,timeout=120)
                after,_=setup._observe(q,run,seed=True)
                _same_noncreated(facts,after,targets)
                h.check(_verify(q,after,projects,missing,run)==approved["projects"],"create_post_compose_changed")
                facts=after
                record={**record,"stage":"project_created","confirmed_roles":facts["roles"],
                        "projects_done":record["projects_done"]+[key],"current_project":None}
                _journal(record)
            h.check(all(r is not None for r in facts["roles"].values()),"create_roles_missing")
            policy,recheck=setup.prepare_created(approved["setup"],approved["setup_sha256"],run=run)
            h.check(recheck==facts and _verify(q,recheck,projects,missing,run)==approved["projects"],"create_final_readback_changed")
            record={**record,"stage":"prepared_not_applied","policy_sha256":h.digest(policy)}
            _journal(record)
            return policy,recheck
        except BaseException:
            # Do NOT inspect-to-guess a timed out mutation, resume or remove
            # anything. Previous intent remains if this final journal write fails.
            _journal({**record,"stage":"blocked"})
            raise
