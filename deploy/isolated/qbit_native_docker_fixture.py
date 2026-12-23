"""Trusted-main disposable original qBit + HAProxy adapter observation.

No production profile, browser/Authelia/MFA claim, lease, upstream source
modification, host trust change, external torrent or published port.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import configparser
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

import bridge_business_setup as s

# Docker Hub official amd64 manifests (not mutable tags/index digests).
IMAGES={
    "5.2.4":("docker.io/qbittorrentofficial/qbittorrent-nox",
            "sha256:f5d34c27db7853bef7262666561d1b6e84fbffde0ffa7e9e24ed21337f006ef1"),
    "5.3.0":("docker.io/qbittorrentofficial/qbittorrent-nox",
            "sha256:b8647ac72268a8982d4013ddab7f093a48534e8a80074cc72a4cdd0d78d3fc2e"),
}
EDGE=("docker.io/amd64/haproxy","sha256:607db61d91ae5c9ae3694e21d5bb66bce7d17f470de2e0337698ce3234d737a7")
UID=10003
PORT=8443
# Actual upstream release tags have migration schema 8 and 12 respectively.
PROFILE_MIGRATIONS={"5.2.4":8,"5.3.0":12}
PROFILE_SUBDIR=Path("qBittorrent")
PROFILE_CONFIG=PROFILE_SUBDIR/"config/qBittorrent.conf"
PROFILE_LOG=PROFILE_SUBDIR/"data/logs/qbittorrent.log"
PUBLIC="qb.r09.test"
TLS_NAME="qb-native.r09.test"
ID=r"[0-9a-f]{64}"
LABEL="nasp.qbit.fixture"
PHASES={"guard","qbit_image","haproxy_image","fixture_source","native_start","native_tls","haproxy_start",
        "native_ca_rejection","native_basic","native_cookie_reads","native_canonical","haproxy_canonical",
        "native_retirement","cleanup"}
_phase="guard"


class FixtureRefusal(RuntimeError):
    pass


def phase(name):
    global _phase
    require(name in PHASES,"unknown fixture phase")
    _phase=name


def require(ok,msg):
    if not ok:raise FixtureRefusal(msg)

def dk(*args,**kw):
    return s.docker(*args,**kw).decode().strip()

def guard(expected):
    require(os.getresuid()==(0,0,0) and os.uname().machine=="x86_64" and sys.platform=="linux" and sys.version_info[:2]==(3,12)
            and re.fullmatch(r"[0-9a-f]{40}",expected)
            and all(os.getenv(k)==v for k,v in {"GITHUB_ACTIONS":"true","CI":"true","RUNNER_ENVIRONMENT":"github-hosted",
                "GITHUB_REF":"refs/heads/main","GITHUB_EVENT_NAME":"push","GITHUB_REPOSITORY":"strange-dragon/nas-panel",
                "GITHUB_SHA":expected}.items()),"trusted hosted main only")
    require(not any(os.getenv(k) for k in ("DOCKER_HOST","DOCKER_CONTEXT","DOCKER_TLS_VERIFY","DOCKER_CERT_PATH")),"remote Docker refused")
    sock=Path("/run/docker.sock").lstat()
    require(stat.S_ISSOCK(sock.st_mode) and sock.st_uid==0 and not(sock.st_mode&0o002),"local Docker socket")
    repo=Path(__file__).resolve().parents[2]
    git=["/usr/bin/git","-c","safe.directory="+str(repo),"-C",str(repo)]
    require(Path(os.environ["GITHUB_WORKSPACE"]).resolve()==repo and s.cmd(git+["rev-parse","HEAD"]).decode().strip()==expected,
            "exact checkout")
    for path in ("deploy/isolated/qbit_native_docker_fixture.py","deploy/isolated/bridge_business_setup.py"):
        require(s.cmd(git+["hash-object","--no-filters",str(repo/path)]).decode().strip()
                ==s.cmd(git+["rev-parse",expected+":"+path]).decode().strip(),"fixture source drift")
    return repo,git

def archive(root,repo,git,expected):
    # Refuse executable files, symlinks, unusual paths and any untracked
    # entry before extraction. Only regular reviewed app blobs may be imported.
    rows=s.cmd(git+["ls-tree","-r","--full-tree",expected,"server/app"],limit=262144).decode().splitlines()
    require(0<len(rows)<=512,"app archive entry limit")
    files={}
    for row in rows:
        m=re.fullmatch(r"100644 blob ([a-f0-9]{40})\t(server/app/[A-Za-z0-9_./-]+)",row)
        require(m is not None and ".." not in Path(m[2]).parts and m[2] not in files,"app archive entry unsafe")
        files[m[2]]=m[1]
    source=root/"source";s.ensure(source)
    with tempfile.TemporaryFile(dir=root) as f:
        subprocess.run(git+["-c","tar.umask=0022","archive",expected,"server/app"],stdout=f,stderr=subprocess.DEVNULL,
                       env=s.CLEAN,umask=0o022,timeout=20,check=True)
        f.seek(0)
        subprocess.run(["/bin/tar","--no-same-owner","--no-same-permissions","-xf","-","-C",str(source)],
                       stdin=f,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=s.CLEAN,umask=0o022,timeout=20,check=True)
    root_stat=source.lstat()
    require(stat.S_ISDIR(root_stat.st_mode) and root_stat.st_uid==os.geteuid() and stat.S_IMODE(root_stat.st_mode)==0o700,
            "private archive root")
    observed=set()
    for item in source.rglob("*"):
        st=item.lstat();mode=stat.S_IMODE(st.st_mode)
        require(st.st_uid==os.geteuid(),"archive owner mismatch")
        if stat.S_ISDIR(st.st_mode):
            require(mode==0o755,"archive directory mode")
            continue
        require(stat.S_ISREG(st.st_mode) and mode==0o644 and st.st_nlink==1 and st.st_size<=1048576,"archive file unsafe")
        name=str(item.relative_to(source));buf=item.read_bytes()
        sha=hashlib.sha1(b"blob "+str(len(buf)).encode()+b"\0"+buf).hexdigest()
        require(files.get(name)==sha,"archive blob mismatch");observed.add(name)
    require(observed==set(files),"archive incomplete")
    return source

def choose_subnet():
    occupied=[]
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        v=line.split()
        if len(v)>=8:
            addr,mask=[ipaddress.IPv4Address(bytes.fromhex(v[i])[::-1]) for i in (1,7)]
            if int(mask):occupied.append(ipaddress.ip_network(f"{addr}/{mask}",strict=False))
    for _ in range(64):
        net=ipaddress.ip_network(f"172.{24+secrets.randbelow(6)}.{8+secrets.randbelow(240)}.0/24")
        if not any(net.overlaps(x) for x in occupied):return net
    raise RuntimeError("no isolated subnet")

def image(pin):
    repo,digest=pin
    ref=repo+"@"+digest
    dk("pull","--platform","linux/amd64",ref,timeout=180)
    val=dk("image","inspect","--format","{{.Id}}|{{.Os}}|{{.Architecture}}|{{json .RepoDigests}}",ref).split("|")
    require(len(val)==4 and re.fullmatch("sha256:"+ID,val[0]) and val[1:3]==["linux","amd64"],"image platform")
    refs={r.removeprefix("docker.io/") for r in json.loads(val[3])}
    require(ref.removeprefix("docker.io/") in refs,"manifest pin mismatch")
    return val[0]

class Fixture:
    def __init__(self,tag):
        self.tag=tag;self.name="nasp-qbit-"+tag;self.net=None;self.ids=[]
        self.daemon=dk("info","--format","{{.ID}}")

    def network(self,net):
        ident=dk("network","create","--internal","--subnet",str(net),"--label",LABEL+"="+self.tag,self.name)
        require(re.fullmatch(ID,ident),"network id");self.net=ident
        require(dk("network","inspect","--format",'{{.Id}}|{{.Driver}}|{{.Internal}}|{{index .Labels "'+LABEL+'"}}',ident)
                ==ident+"|bridge|true|"+self.tag,"isolated network scope")

    def run(self,role,pin,ip,opts,cmd):
        require(dk("info","--format","{{.ID}}")==self.daemon,"daemon changed")
        cid=dk("run","-d","--pull","never","--name",self.name+"-"+role,"--label",LABEL+"="+self.tag,
               "--network",self.net,"--ip",ip,"--cap-drop","ALL","--security-opt","no-new-privileges",
               "--read-only","--pids-limit","128","--memory","768m",
               *opts,pin,*cmd)
        require(re.fullmatch(ID,cid),"container id");self.ids.append(cid)
        self.pinned(cid,pin,ip)
        return cid

    def pinned(self,cid,pin,ip):
        require(dk("info","--format","{{.ID}}") == self.daemon,"daemon changed")
        fmt='{{.Id}}|{{.Image}}|{{.State.Running}}|{{index .Config.Labels "'+LABEL+'"}}|{{.HostConfig.Privileged}}|{{json .HostConfig.PortBindings}}|{{range .NetworkSettings.Networks}}{{.NetworkID}}={{.IPAddress}};{{end}}'
        vals=dk("inspect","--type","container","--format",fmt,cid).split("|")
        require(len(vals)==7 and vals[:5]==[cid,pin,"true",self.tag,"false"] and json.loads(vals[5]) in (None,{})
                and vals[6]==self.net+"="+ip+";","exact isolated container")
        return True

    def cleanup(self):
        # Force only our synthetic fixture containers on disposable CI, never
        # any existing service; no name-based removal or global prune.
        require(dk("info","--format","{{.ID}}")==self.daemon,"cleanup daemon changed")
        for cid in reversed(self.ids):
            own=dk("inspect","--type","container","--format",'{{index .Config.Labels "'+LABEL+'"}}',cid)
            require(own==self.tag,"cleanup container not ours")
            dk("rm","-f",cid)
        if self.net:
            own=dk("network","inspect","--format",'{{index .Labels "'+LABEL+'"}}',self.net)
            require(own==self.tag,"cleanup network not ours")
            dk("network","rm",self.net)

def certs(root,ip):
    d=root/"tls";s.ensure(d);native=root/"native-tls";s.ensure(native,uid=UID,gid=UID)
    def openssl(*args):
        s.cmd(["/usr/bin/openssl",*args],cwd=d,timeout=20)
    openssl("req","-x509","-newkey","rsa:2048","-noenc","-days","1","-subj","/CN=Disposable QBit CA",
            "-addext","basicConstraints=critical,CA:TRUE","-addext","keyUsage=critical,keyCertSign,cRLSign",
            "-keyout","ca.key","-out","ca.crt")
    openssl("req","-new","-newkey","rsa:2048","-noenc","-subj","/CN=fixture-native",
            "-keyout","leaf.key","-out","leaf.csr")
    s.write(d/"leaf.ext",f"subjectAltName=IP:{ip},DNS:{TLS_NAME}\nextendedKeyUsage=serverAuth\n".encode())
    openssl("x509","-req","-in","leaf.csr","-CA","ca.crt","-CAkey","ca.key","-CAcreateserial","-days","1",
            "-extfile","leaf.ext","-out","leaf.crt")
    for n in ("leaf.key","leaf.crt"):
        s.write(native/n,(d/n).read_bytes());os.chown(native/n,UID,UID)
    return d,native

def qbit_config(state,ip,password,version="5.2.4"):
    # Official image entrypoint passes --profile=/config; its CustomProfile
    # is qBittorrent/{config,data,cache,downloads} beneath that exact root.
    s.ensure(state,uid=UID,gid=UID)
    for n in ("home","runtime"):s.ensure(state/n,uid=UID,gid=UID)
    profile=state/PROFILE_SUBDIR;s.ensure(profile,uid=UID,gid=UID)
    for n in ("config","data","cache","downloads"):s.ensure(profile/n,uid=UID,gid=UID)
    salt=secrets.token_bytes(16);digest=hashlib.pbkdf2_hmac("sha512",password.encode(),salt,100000,64)
    encoded=base64.b64encode(salt).decode()+":"+base64.b64encode(digest).decode()
    lines=["[Meta]",f"MigrationVersion={PROFILE_MIGRATIONS[version]}","[BitTorrent]",r"Session\DHTEnabled=false",r"Session\LSDEnabled=false",r"Session\PeXEnabled=false",
           r"Session\InterfaceAddress="+ip,r"Session\UseUPnP=false",r"Session\DefaultSavePath=/fixture/state/qBittorrent/downloads",
           "[Preferences]",r"Connection\UPnP=false",r"WebUI\Enabled=true",r"WebUI\Address="+ip,
           rf"WebUI\Port={PORT}",r"WebUI\Username=fixture-admin",r"WebUI\Password_PBKDF2=@ByteArray("+encoded+")",
           r"WebUI\HTTPS\Enabled=true",r"WebUI\HTTPS\CertificatePath=/fixture/native-tls/leaf.crt",
           r"WebUI\HTTPS\KeyPath=/fixture/native-tls/leaf.key",r"WebUI\LocalHostAuth=true",
           r"WebUI\AuthSubnetWhitelistEnabled=false",r"WebUI\UseUPnP=false",r"WebUI\ServerDomains="+f'"{ip};{PUBLIC}"',
           r"WebUI\CSRFProtection=true",r"WebUI\HostHeaderValidation=true",r"WebUI\ReverseProxySupportEnabled=false",""]
    f=state/PROFILE_CONFIG;s.write(f,"\n".join(lines).encode());os.chown(f,UID,UID)

def canonical_cfg(ip):
    """Isolated root-Unix fixture, NOT the full managed SSO renderer."""
    from app.integrations.bridge_proxy_plan import build_preview
    p=build_preview({"id":"a"*32,"adapter_id":"qbittorrent","public_url":"https://"+PUBLIC+":443"},
                    "https://panel.r09.test",authelia_backend="be_auth",broker_backend="be_broker",app_backend="be_qbit")
    rules=[l for l in p["app_frontend_rules"] if l.startswith(("http-request set-header Host "+PUBLIC+" ",
                                                             "http-request set-header X-Forwarded-Host "+PUBLIC+" "))]
    require(len(rules)==2,"exact production canonical rules")
    acl=rules[0].split()[-1];require(acl==rules[1].split()[-1] and re.fullmatch(r"nasp_[a-f0-9]{10}_normal",acl),"canonical ACL")
    # The native adapter fixture deliberately uses two private Unix frontends;
    # no fake identity/broker and no claim of authenticated browser behavior.
    return (f"""global
    maxconn 32
defaults
    mode http
    timeout connect 3s
    timeout client 8s
    timeout server 8s
frontend raw
    bind /fixture/control/raw.sock mode 600
    http-request deny unless {{ hdr(host) -i {PUBLIC}:443 }}
    default_backend be_qbit
frontend canonical
    bind /fixture/control/canonical.sock mode 600
    acl {acl} hdr(host) -i {PUBLIC}:443
    http-request deny unless {acl}
"""+ "".join("    "+line+"\n" for line in rules)+f"""    default_backend be_qbit
backend be_qbit
    server native {ip}:{PORT} ssl verify required ca-file /fixture/config/ca.crt verifyhost {TLS_NAME} sni str({TLS_NAME}) ssl-min-ver TLSv1.2
""").encode()

def wait(fn,seconds=30):
    end=time.monotonic()+seconds
    while True:
        try:
            if fn():return
        except (OSError,ValueError,RuntimeError):pass
        if time.monotonic()>=end:raise RuntimeError("fixture endpoint not proven ready")
        time.sleep(.25)

def private_native_read(state,relative,limit):
    """Only bounded fixture-owned regular files; never emit their contents."""
    try:
        fd=os.open(state/relative,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as stream:
            st=os.fstat(stream.fileno())
            opened=Path("/proc/self/fd")/str(stream.fileno())
            if (st.st_uid!=UID or not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or
                    st.st_size>limit or not opened.resolve(strict=True).is_relative_to(state.resolve(strict=True))):
                return None
            data=stream.read(limit+1)
            return data if len(data)<=limit else None
    except (OSError,ValueError,RuntimeError):
        return None


def profile_observation(state,ip,version):
    data=private_native_read(state,PROFILE_CONFIG,131072)
    result={"config_readable":data is not None}
    flags=("https_enabled","cert_path_exact","key_path_exact","address_exact","port_exact",
           "password_present","migration_exact")
    result.update(dict.fromkeys(flags,False))
    if data is None:return result
    try:
        conf=configparser.ConfigParser(interpolation=None,strict=True)
        conf.optionxform=str;conf.read_string(data.decode("utf-8"))
        prefs=conf["Preferences"]
        password=prefs.get(r"WebUI\Password_PBKDF2","")
        result.update(https_enabled=prefs.get(r"WebUI\HTTPS\Enabled")=="true",
                      cert_path_exact=prefs.get(r"WebUI\HTTPS\CertificatePath")=="/fixture/native-tls/leaf.crt",
                      key_path_exact=prefs.get(r"WebUI\HTTPS\KeyPath")=="/fixture/native-tls/leaf.key",
                      address_exact=prefs.get(r"WebUI\Address")==ip,port_exact=prefs.get(r"WebUI\Port")==str(PORT),
                      password_present=re.fullmatch(r"@ByteArray\([A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+\)",password) is not None,
                      migration_exact=conf["Meta"].get("MigrationVersion")==str(PROFILE_MIGRATIONS[version]))
    except (configparser.Error,KeyError,UnicodeError,ValueError):
        pass
    return result


def log_observation(data):
    # Release 5.2.4 webui.cpp and application.cpp exact English messages.
    # Match fixed byte fragments only; no line/argv/URL/password echoed.
    return {name:fragment in data for name,fragment in {
        "https_setup_ok":b"WebUI: HTTPS setup successful",
        "http_fallback":b"WebUI: HTTPS setup failed, fallback to HTTP",
        "listener_announced":b"WebUI: Now listening on IP:",
        "bind_failed":b"Unable to bind to IP:",
        "https_announced":b"To control qBittorrent, access the WebUI at: https://",
        "http_announced":b"To control qBittorrent, access the WebUI at: http://",
        "credentials_missing":b"Credentials are not set",
        "temp_password":b"A temporary password is provided for this session:",
        "disabled":b"The WebUI is disabled!",
        "no_ssl_backend":b"No functional TLS backend was found",
        "no_ssl_support":b"QSslSocket::supportsSsl() is false",
    }.items()}


def tls_failure(exc):
    # No exception message or upstream body ever leaves this function.
    if isinstance(exc,ssl.SSLCertVerificationError):
        return {62:"hostname_mismatch",64:"ip_mismatch",10:"expired"}.get(exc.verify_code,"chain_verification")
    if isinstance(exc,ssl.SSLEOFError):return "tls_eof"
    if isinstance(exc,ssl.SSLError):
        return {"WRONG_VERSION_NUMBER":"tls_wrong_protocol","UNEXPECTED_EOF_WHILE_READING":"tls_eof",
                "SSLV3_ALERT_HANDSHAKE_FAILURE":"tls_handshake_alert"}.get(exc.reason,"tls_other")
    if isinstance(exc,TimeoutError):return "timeout"
    if isinstance(exc,ConnectionRefusedError):return "connection_refused"
    if isinstance(exc,OSError):
        return "unreachable" if exc.errno in (errno.EHOSTUNREACH,errno.ENETUNREACH) else "socket_error"
    return "contract_error"


def native_tls_wait(base,tls_name,ca,expected_leaf,upstream_leaf,seconds=30):
    """Retry only anonymous readiness, never a password or HTTP write."""
    end=time.monotonic()+seconds
    result={"tcp":"not_checked","ip":"not_checked","dns":"not_checked","production_peer":"not_checked"}
    from urllib.parse import urlsplit
    u=urlsplit(base);addr=(u.hostname,u.port)
    ctx=ssl.create_default_context(cafile=str(ca))
    if hasattr(ctx,"hostname_checks_common_name"):ctx.hostname_checks_common_name=False
    def remaining():return max(0.01,min(3,end-time.monotonic()))
    def peer(name,san_type):
        with socket.create_connection(addr,timeout=remaining()) as sock:
            with ctx.wrap_socket(sock,server_hostname=name) as tls:
                sans=tls.getpeercert().get("subjectAltName",())
                if san_type=="IP Address":
                    exact=any(k==san_type and ipaddress.ip_address(v)==ipaddress.ip_address(name) for k,v in sans)
                else:
                    exact=any(k==san_type and v.lower()==name for k,v in sans)
                if not exact:return "exact_san_missing"
                if hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()!=expected_leaf:return "leaf_mismatch"
                return "verified"
    while time.monotonic()<end:
        result.update(tcp="not_checked",ip="not_checked",dns="not_checked",production_peer="not_checked")
        try:
            with socket.create_connection(addr,timeout=remaining()):pass
            result["tcp"]="connected"
        except OSError as exc:result["tcp"]=tls_failure(exc)
        if result["tcp"]=="connected":
            try:result["ip"]=peer(u.hostname,"IP Address")
            except (OSError,ValueError,RuntimeError) as exc:result["ip"]=tls_failure(exc)
            if result["ip"]=="verified":
                try:result["dns"]=peer(tls_name,"DNS")
                except (OSError,ValueError,RuntimeError) as exc:result["dns"]=tls_failure(exc)
                if result["dns"]=="verified":
                    # Keep the actual unchanged production verifier as the
                    # required success condition, not our diagnostic alone.
                    try:
                        if upstream_leaf(base,tls_name,cafile=str(ca))==expected_leaf:
                            result["production_peer"]="verified";return result
                        result["production_peer"]="leaf_mismatch"
                    except (OSError,ValueError,RuntimeError) as exc:result["production_peer"]=tls_failure(exc)
        time.sleep(min(.25,max(0,end-time.monotonic())))
    return result


def anonymous_plaintext_observation(ip):
    # Only on a failed TLS readiness check, on our exact private fixture IP.
    # No creds; a plaintext response is diagnostic FAILURE, never success.
    try:
        with socket.create_connection((ip,PORT),timeout=1) as sock:
            sock.sendall(("GET / HTTP/1.0\r\nHost: "+ip+":"+str(PORT)+"\r\n\r\n").encode("ascii"))
            return re.match(rb"HTTP/1\.[01] [1-5][0-9]{2}(?: |\r)",sock.recv(128)) is not None
    except OSError:return False


def native_failure_observation(fixture,app,appimage,state,ip,version):
    # Verify our exact disposable lineage before read-only docker diagnostics;
    # stopped containers retain a label/image even if endpoint is absent.
    result={"container":"unverified","plaintext_http":False}
    try:
        if dk("info","--format","{{.ID}}")!=fixture.daemon:return result
        fmt='{{.Id}}|{{.Image}}|{{index .Config.Labels "'+LABEL+'"}}|{{.State.Status}}'
        v=dk("inspect","--type","container","--format",fmt,app).split("|")
        if len(v)!=4 or v[:3]!=[app,appimage,fixture.tag]:return result
        result["container"]=v[3] if v[3] in ("created","running","paused","restarting","removing","exited","dead") else "unknown"
    except Exception:return result
    result.update(profile_observation(state,ip,version))
    log=private_native_read(state,PROFILE_LOG,262144) or b""
    try:stdout=s.docker("logs","--tail","80",app,timeout=5,limit=262144,include_stderr=True)
    except Exception:stdout=b""
    result.update(log_observation(log+b"\n"+stdout))
    if result["container"]=="running":
        try:fixture.pinned(app,appimage,ip)
        except Exception:return result
        for name,path in (("config",str(Path("/fixture/state")/PROFILE_CONFIG)),("cert","/fixture/native-tls/leaf.crt"),
                          ("key","/fixture/native-tls/leaf.key")):
            try:
                dk("exec","--user",f"{UID}:{UID}",app,"/bin/busybox","test","-r",path,timeout=3)
                result["native_"+name+"_readable"]=True
            except Exception:result["native_"+name+"_readable"]=False
        result["plaintext_http"]=anonymous_plaintext_observation(ip)
    return result


async def exercise(base,password,version,ca,edge_root,fixture,appcid,appimage,appip,edgecid,edgeimage,edgeip):
    import certifi
    import httpx
    from app import config
    from app.integrations import browser_session as bs
    from app.integrations.bridge_state import BridgeState,BridgeScope
    from app.integrations.bridge_coordinator import BridgeCoordinator
    from app.integrations.upstream import upstream_client
    from dataclasses import replace

    # Real existing production transport. Only the test process's CA source
    # and exact allowed network are supplied; never patch HTTP requests,
    # PinnedTransport, native version, or bypass certificate verification.
    require(config.UPSTREAM_ALLOWED_CIDRS==[appip+"/32"] or config.UPSTREAM_ALLOWED_CIDRS==(appip+"/32",),"exact fixture allowed subnet")
    ctx=ssl.create_default_context(cafile=str(ca))
    phase("native_ca_rejection")
    # The real production connector must reject our independent temporary CA
    # before any credential request when its normal trust bundle is in use.
    try:await bs.establish_qbit_native_basic(base,"fixture-admin",password,verified_version=version)
    except bs.BrowserSessionError as e:require(str(e)=="upstream_unavailable","untrusted TLS rejection")
    else:raise RuntimeError("untrusted fixture CA accepted")
    with patch.object(certifi,"where",return_value=str(ca)):
        phase("native_basic")
        async def reject(pw,v,code):
            try:await bs.establish_qbit_native_basic(base,"fixture-admin",pw,verified_version=v)
            except bs.BrowserSessionError as e:require(str(e)==code,"native rejection mismatch")
            else:raise RuntimeError("native authentication unexpectedly accepted")
        await reject(password+"-bad",version,"login_rejected")
        await reject(password,"5.2.0","session_unverified")
        a=await bs.establish_qbit_native_basic(base,"fixture-admin",password,verified_version=version)
        b=await bs.establish_qbit_native_basic(base,"fixture-admin",password,verified_version=version)
        require(a.account_scope==b.account_scope=="shared-instance" and not(a.account_id or b.account_id)
                and (a.cookie_name,a.cookie_value)!=(b.cookie_name,b.cookie_value),"distinct native SID")
        state=BridgeState();broker=BridgeCoordinator(state=state)
        sa=BridgeScope("fixture-a","fixture-a","digest-a","service",1,1,"https://"+PUBLIC,"qbittorrent","",
                       shared_instance_confirmed=True,upstream_origin=base)
        sb=replace(sa,user_id="fixture-b",provider_username="fixture-b",panel_session_digest="digest-b")
        def issue(scope,session):
            t=state.issue(scope);p=state.consume(t,scope,provider_username=scope.provider_username)
            return state.finish(p,scope,provider_username=scope.provider_username,upstream=session)
        caa,cbb=issue(sa,a),issue(sb,b)
        def hdr(session,origin=base):
            return {"Cookie":f"{session.cookie_name}={session.cookie_value}","Origin":origin,"Referer":origin+"/"}
        async def status(session=None):
            async with await upstream_client(base,timeout=httpx.Timeout(8,connect=3),credentials=True) as c:
                headers=hdr(session) if session else {"Origin":base,"Referer":base+"/"}
                r=await c.get(base+"/api/v2/app/version",headers=headers)
                return r.status_code,r.text.strip()
        phase("native_cookie_reads")
        require((await status())[0] in (401,403),"anonymous native bypass")
        require(await status(a) in ((200,version),(200,"v"+version)) and await status(b) in ((200,version),(200,"v"+version)),
                "cookie-only version")
        async with await upstream_client(base,timeout=httpx.Timeout(8,connect=3),credentials=True) as c:
            for session in (a,b):
                c.cookies.clear()
                r=await c.get(base+"/api/v2/torrents/info",headers=hdr(session));require(r.status_code==200 and r.json()==[],"unexpected torrents")
                r=await c.get(base+"/api/v2/sync/maindata?rid=0",headers=hdr(session));require(r.status_code==200 and isinstance(r.json().get("rid"),int),"actual sync API")
        fixture.pinned(appcid,appimage,appip);fixture.pinned(edgecid,edgeimage,edgeip)
        # Direct native Host behaviour and actual HAProxy canonical requests
        # use root-private test paths (no public port, no false MFA claim).
        phase("native_canonical")
        async with httpx.AsyncClient(verify=ctx,trust_env=False,timeout=5) as c:
            wrong={**hdr(a,"https://"+PUBLIC),"Host":PUBLIC+":443","X-Forwarded-Host":PUBLIC+":443"}
            canonical={**wrong,"Host":PUBLIC,"X-Forwarded-Host":PUBLIC}
            r=await c.get(base+"/api/v2/app/version",headers=wrong);require(r.status_code in (401,403),"native explicit port not rejected")
            c.cookies.clear();r=await c.get(base+"/api/v2/app/version",headers=canonical);require(r.status_code==200,"canonical native Host rejected")
        phase("haproxy_canonical")
        for sock,want in (("raw.sock",False),("canonical.sock",True)):
            f=edge_root/sock;st=f.lstat();require(stat.S_ISSOCK(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600,"private test socket")
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=str(f),trust_env=False),timeout=5,follow_redirects=False) as c:
                request={**hdr(a,"https://"+PUBLIC),"Host":PUBLIC+":443","X-Forwarded-Host":PUBLIC+":443"}
                r=await c.get("http://"+PUBLIC+":443/api/v2/app/version",headers=request)
                require((r.status_code==200 and r.text.strip().lstrip("v")==version) if want else r.status_code in (401,403),
                        "actual HAProxy canonical behavior")
                if want:
                    c.cookies.clear()
                    rr=await c.get("http://"+PUBLIC+":443/",headers=request)
                    require(rr.status_code==200 and "text/html" in rr.headers.get("content-type","") and
                            ("qBittorrent" in rr.text or "logoutLink" in rr.text),"real native HTML")
        # Actual native cleanup through production bridge retirement, while B
        # stays usable. No fixture-invented session or API identity.
        phase("native_retirement")
        state.revoke(user_id=sa.user_id,service_id=sa.service_id)
        retired=state.take_retired()
        require(retired==[(sa,a)] and await broker.retire_native(base,a),"native A retirement")
        require((await status(a))[0] in (401,403),"old native A SID still authorized")
        require(state.authorize(cbb,sb,provider_username=sb.provider_username)==b and (await status(b))[0]==200,"native B was revoked")
        state.discard(cbb,sb);require(await broker.retire_native(base,b),"native B retirement")
        require((await status(b))[0] in (401,403),"old native B SID still authorized")
        require((await status())[0] in (401,403),"post-logout anonymous bypass")
        fixture.pinned(appcid,appimage,appip);fixture.pinned(edgecid,edgeimage,edgeip)
    print("PASS native Basic, two distinct synthetic SID lifecycles, cookie-only version/torrent/sync reads, real HAProxy canonical Host + original HTML; no SSO activation.",flush=True)

def run(expected,version):
    repo,git=guard(expected)
    # Pull known official immutable images before creating isolated network.
    phase("qbit_image");qimage=image(IMAGES[version])
    phase("haproxy_image");edgeimage=image(EDGE)
    phase("fixture_source");net=choose_subnet();ip=str(net.network_address+10);edgeip=str(net.network_address+11)
    tag=secrets.token_hex(12);fixture=Fixture(tag)
    with tempfile.TemporaryDirectory(prefix="nasp-qbit-",dir="/run") as path:
        root=Path(path);os.chmod(root,0o700);source=archive(root,repo,git,expected)
        tls,native=certs(root,ip);ca=tls/"ca.crt"
        os.environ["UPSTREAM_ALLOWED_CIDRS"]=ip+"/32";os.environ["UPSTREAM_ALLOW_HTTP_CREDENTIALS"]="0"
        sys.path.insert(0,str(source/"server"))
        from app.enrollment_preflight import upstream_leaf
        expected_leaf=hashlib.sha256(ssl.PEM_cert_to_DER_cert((tls/"leaf.crt").read_text())).hexdigest()
        password=secrets.token_urlsafe(30);state=root/"state";qbit_config(state,ip,password,version)
        config=root/"edge-config";s.ensure(config);control=root/"edge-control";s.ensure(control)
        s.write(config/"haproxy.cfg",canonical_cfg(ip));s.write(config/"ca.crt",ca.read_bytes())
        base=f"https://{ip}:{PORT}"
        try:
            phase("native_start");fixture.network(net)
            def mount(src,dst,ro=False):return ["--mount",f"type=bind,source={src},target={dst}"+(",readonly" if ro else "")]
            app=fixture.run("app",qimage,ip,["--user",f"{UID}:{UID}","--entrypoint","/usr/bin/qbittorrent-nox",
                 "--tmpfs","/tmp:rw,nosuid,nodev,size=32m,mode=1777","--env","HOME=/fixture/state/home",
                 "--env","XDG_RUNTIME_DIR=/fixture/state/runtime","--env","LANG=C",*mount(native,"/fixture/native-tls",True),*mount(state,"/fixture/state")],
                 ["--confirm-legal-notice","--profile=/fixture/state",f"--webui-port={PORT}","--torrenting-port=6881"])
            actual=dk("exec",app,"/usr/bin/qbittorrent-nox","--version")
            require(re.search(r"\bv?"+re.escape(version)+r"\b",actual),"native binary version mismatch")
            phase("native_tls")
            readback=native_tls_wait(base,TLS_NAME,ca,expected_leaf,upstream_leaf)
            print("Disposable native TLS readiness: "+json.dumps(readback,sort_keys=True),flush=True)
            if readback["production_peer"]!="verified":
                print("Disposable native TLS diagnostics: "+json.dumps(native_failure_observation(
                    fixture,app,qimage,state,ip,version),sort_keys=True),flush=True)
                raise FixtureRefusal("native TLS readiness not verified")
            try:upstream_leaf(base,"wrong.r09.test",cafile=str(ca))
            except ssl.SSLCertVerificationError as exc:
                require(tls_failure(exc)=="hostname_mismatch","wrong name was not specifically rejected")
            else:raise RuntimeError("unreviewed TLS name accepted")
            print("Disposable native profile readback: "+json.dumps(profile_observation(state,ip,version),sort_keys=True),flush=True)
            print("PASS native TLS: exact IP and DNS SAN, same expected leaf, production verifier, wrong DNS rejected.",flush=True)
            phase("haproxy_start");edge=fixture.run("edge",edgeimage,edgeip,["--user","0:0","--entrypoint","haproxy",
                 *mount(config,"/fixture/config",True),*mount(control,"/fixture/control")],
                 ["-db","-f","/fixture/config/haproxy.cfg"])
            wait(lambda:(control/"raw.sock").is_socket() and (control/"canonical.sock").is_socket())
            require(re.search(r"HAProxy version 3[.]2[.]",dk("exec",edge,"haproxy","-v")),"HAProxy version")
            asyncio.run(exercise(base,password,version,ca,control,fixture,app,qimage,ip,edge,edgeimage,edgeip))
        finally:
            # Preserve failed phase after cleanup; if cleanup itself fails,
            # its own fixed phase is more relevant and no blind delete follows.
            prior=_phase
            phase("cleanup");fixture.cleanup();phase(prior)
    print("Observation finished: official stable "+version+" (amd64 pinned manifests).",flush=True)

if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--disposable-runner",action="store_true",required=True)
    cli.add_argument("--expected-sha",required=True)
    cli.add_argument("--version",choices=tuple(IMAGES),default="5.2.4")
    args=cli.parse_args()
    try:run(args.expected_sha,args.version)
    except Exception as exc:
        # No raw Docker logs, qBit configuration, credentials, cookie, URL
        # bodies, stack traces or subprocess argv are displayed.
        p=_phase if _phase in PHASES else "guard"
        # Only our literal require() messages are eligible. Do not reflect
        # upstream BrowserSessionError, Docker output, argv, request bodies,
        # URL, credentials, native cookie, exception text or raw logs.
        reason=("timeout" if isinstance(exc,subprocess.TimeoutExpired) else
                "assertion" if isinstance(exc,FixtureRefusal) else "contract_or_environment")
        print("Disposable qBit adapter observation failed at "+p+" ("+reason+").",file=sys.stderr,flush=True)
        raise SystemExit(1)
