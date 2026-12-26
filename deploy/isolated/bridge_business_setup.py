"""Infrastructure setup ONLY for a fresh, offline-after-pull disposable runner.

No credentials are read from a production deployment; never alter host trust,
Docker daemon configuration, an existing Compose project or live proxy.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import tempfile
import urllib.request

NATIVE = "ghcr.io/strange-dragon/webmusic@sha256:e164ef54af5afa958de8ba5d6c1e4f7c1be88b8c273a4b5a2ab59f4c9b768083"
IDP = "authelia/authelia:4.39.28"
EDGE = "haproxy:3.2-trixie"
PANEL_UID = 10001
# Exact production host paths are used only by this guarded disposable runner.
# It must refuse every preexisting object at these paths before creating any.
STATE = Path("/var/lib/nas-panel-enrollment")
ACTIVE = Path("/run/nas-panel-active")
PRIVATE = Path("/run/nas-panel-active-state")
CATALOG = Path("/run/nas-panel-enrollment")
INBOX = Path("/run/nas-panel-enrollment-inbox")
FIXED_PATHS = (STATE, ACTIVE, PRIVATE, CATALOG, INBOX)
HOSTS = ("panel.r09.test", "auth.r09.test", "music.r09.test")
# HAProxy 3.2 verifyhost authenticates DNS SANs, not IP SANs. The
# witness retains its separate fixed IP SAN for the Panel connector.
WITNESS_TLS_NAME = "witness.r09.test"
LUA = {
    "auth-request.lua": ("https://raw.githubusercontent.com/TimWolla/haproxy-auth-request/f91c81eccc1d2a45ea170a2f6f2474054962a256/auth-request.lua",
                         "f2a504a543ee14d85253df55a68bda418fc3ebc918b8f424f8140395f3faeb75"),
    "http.lua": ("https://raw.githubusercontent.com/haproxytech/haproxy-lua-http/670d0d278182902f252faffc17eeb51a7ecb4b9d/http.lua",
                 "e1ef01995fb040f82cad2e142d01662d1209fed81c19a6c9768d19924eb0efde"),
}
LPEG = "6ce883c2ead19e09be95a7cf94f6ac131200d0e64566d8f4f2d55a54540de354"
CLEAN = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
         "HOME": "/root", "COMPOSE_DISABLE_ENV_FILE": "1"}
DOCKER = ["/usr/bin/docker", "--host", "unix:///run/docker.sock"]


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def cmd(args, *, stdin=None, cwd=None, env=None, limit=262144, timeout=120, include_stderr=False):
    r=subprocess.run([str(a) for a in args], input=stdin, env=env or CLEAN, cwd=cwd,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT if include_stderr else subprocess.DEVNULL, timeout=timeout)
    require(r.returncode==0 and len(r.stdout)<=limit, "native fixture operation failed")
    return r.stdout


def docker(*args, **kw):
    return cmd(DOCKER+list(args), **kw)


def dump(v):
    return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()


def write(path, blob, mode=0o600):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    with os.fdopen(fd,"wb") as f:
        os.fchmod(f.fileno(),mode);f.write(blob)


def ensure(path,mode=0o700,uid=0,gid=0):
    path.mkdir(mode=mode)
    os.chown(path,uid,gid);os.chmod(path,mode)


def require_fresh_paths(paths):
    # lexists is intentional: a dangling link is still occupied and never ours.
    for path in paths:
        require(not os.path.lexists(path),"fixed production path already occupied")


def download(url,sha,path,limit=262144):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url,timeout=40) as r:
        require(r.geturl()==url,"source redirected")
        b=r.read(limit+1)
    require(len(b)<=limit and hashlib.sha256(b).hexdigest()==sha,"source checksum")
    write(path,b)
    return b


def source_setup(root,source,project,revision,inputs):
    # All package/registry/network operations occur BEFORE any fixture service
    # exists. The private network is internal; runtime uses pull_policy never.
    for img in (EDGE,IDP,NATIVE):
        docker("pull","--platform","linux/amd64",img,timeout=240)
    panel=f"{project}-panel:fixture"
    docker("build","--target","clear","--label",f"org.opencontainers.image.revision={revision}",
           "-t",panel,"-f",str(source/"deploy/isolated/Dockerfile"),str(source),timeout=900)
    hdir=root/"edge-build";ensure(hdir)
    # Debian package downloads from apt's signed trixie package metadata; pin
    # both versions. Verify amd64 package digest independently as well.
    write(hdir/"Dockerfile",f"""FROM {EDGE}
USER 0:0
RUN set -eu; apt-get update; cd /tmp; apt-get download lua-json=1.3.4-3 lua-lpeg=1.1.0-2; \
    echo '{LPEG}  lua-lpeg_1.1.0-2_amd64.deb' | sha256sum -c -; \
    expected="$(apt-cache show lua-json=1.3.4-3 | awk '/^SHA256:/ {{print $2;exit}}')"; test -n "$expected"; \
    echo "$expected  lua-json_1.3.4-3_all.deb" | sha256sum -c -; \
    dpkg -i lua-lpeg_1.1.0-2_amd64.deb lua-json_1.3.4-3_all.deb; \
    mkdir -p /fixture; cp -L /usr/lib/x86_64-linux-gnu/lua/5.4/lpeg.so /fixture/lpeg.so; \
    sha256sum lua-lpeg_1.1.0-2_amd64.deb lua-json_1.3.4-3_all.deb /fixture/lpeg.so >/fixture/package.sha256; \
    rm -f /tmp/*.deb; rm -rf /var/lib/apt/lists/*
""".encode())
    edge=f"{project}-edge:fixture"
    docker("build","-t",edge,str(hdir),timeout=360)
    # Official Lua sources verified byte-for-byte. One explicit loader-name
    # alias adaptation only: our immutable runtime inputs call it http.lua.
    manifest={}
    for name,(url,sha) in LUA.items():
        b=download(url,sha,root/(name+".upstream"))
        if name=="auth-request.lua":
            old=b'require("haproxy-lua-http")';require(b.count(old)==1,"loader alias changed")
            b=b.replace(old,b'require("http")')
        write(inputs/name,b)
        manifest[name]={"source":url,"source_sha256":sha,"runtime_sha256":hashlib.sha256(b).hexdigest()}
    # No install on host. Use pinned derived image to provide matching native
    # Lua 5.4 LPeg ABI and JSON dependency inside the edge only.
    raw=docker("run","--rm","--network","none","--pull","never","--entrypoint","cat",edge,"/fixture/lpeg.so")
    write(inputs/"lpeg.so",raw)
    manifest["debian_trixie"]={"lua_lpeg":"1.1.0-2","lua_json":"1.3.4-3",
                     "package_manifest":docker("run","--rm","--network","none","--pull","never","--entrypoint","cat",edge,"/fixture/package.sha256").decode()}
    write(root/"runtime-sources.json",dump(manifest))
    print("Disposable reviewed dependency digests: "+dump(manifest).decode(),flush=True)
    certifi=docker("run","--rm","--network","none","--pull","never","--entrypoint","python",panel,
                   "-c","import certifi;print(certifi.where())").decode().strip()
    require(re.fullmatch(r"/usr/local/lib/python3\.12/site-packages/certifi/cacert\.pem",certifi),"unexpected Panel trust path")
    return panel,edge,certifi


def certificates(root,witness_ip,inputs,browser,*,native_tls_name=WITNESS_TLS_NAME,native_cert_name="witness"):
    require(native_cert_name in ("witness","relay"),"native fixture certificate name")
    tls=root/"tls";ensure(tls)
    def openssl(*args):
        return cmd(["/usr/bin/openssl",*args],cwd=tls,timeout=30)
    openssl("req","-x509","-newkey","rsa:2048","-noenc","-days","1","-subj","/CN=Disposable NAS fixture CA",
            "-addext","basicConstraints=critical,CA:TRUE","-addext","keyUsage=critical,keyCertSign,cRLSign","-keyout","ca.key","-out","ca.pem")
    for name,san in (("edge",",".join("DNS:"+i for i in HOSTS)),(native_cert_name,"IP:"+witness_ip+",DNS:"+native_tls_name)):
        openssl("req","-new","-newkey","rsa:2048","-noenc","-subj","/CN="+name,"-keyout",name+".key","-out",name+".csr")
        write(tls/(name+".ext"),("subjectAltName="+san+"\nextendedKeyUsage=serverAuth\n").encode())
        openssl("x509","-req","-in",name+".csr","-CA","ca.pem","-CAkey","ca.key","-CAcreateserial","-days","1",
                "-extfile",name+".ext","-out",name+".crt")
        os.chmod(tls/(name+".crt"),0o600);os.chmod(tls/(name+".key"),0o600)
    write(tls/"edge.pem",(tls/"edge.crt").read_bytes()+(tls/"edge.key").read_bytes())
    ca=(tls/"ca.pem").read_bytes();write(inputs/"upstream-ca.pem",ca);write(root/"panel-ca.pem",ca,0o644)
    write(browser/"ca.pem",ca,0o644)
    os.environ["SSL_CERT_FILE"]=str(tls/"ca.pem") # process local only
    return tls


def idp_setup(root,source,subjects):
    d=root/"authelia";ensure(d)
    for f in ("init.sh","configuration.example.yml","users_database.example.yml"):
        write(d/f,(source/"deploy/authelia"/f).read_bytes())
    # Reuse the official project bootstrap for OIDC keys/client hashes. The
    # generated YAML is not a production merge base; render typed disposable
    # JSON from the exact generated secrets for the root renderer.
    cmd(["/bin/bash",d/"init.sh",HOSTS[1],HOSTS[0],"r09.test"],env=CLEAN|{"AUTHELIA_IMAGE_TAG":"4.39.28","DOCKER_HOST":"unix:///run/docker.sock"},timeout=300)
    cfg=d/"config"
    users={}; passwords={}
    for who,(name,group) in subjects.items():
        out=docker("run","--rm","--network","none","--pull","never",IDP,"authelia","crypto","hash","generate","argon2","--random").decode()
        pw=re.findall(r"^Random Password:\s*([!-~]{16,256})\s*$",out,re.M)
        digest=re.findall(r"^Digest:\s*(\$argon2id\$[^\s]+)\s*$",out,re.M)
        require(len(pw)==len(digest)==1,"Authelia CLI seed")
        passwords[who]=pw[0]
        users[name]={"displayname":name,"email":name+"@example.invalid","groups":[group],"password":digest[0]}
    # Official source template keeps empty users for bootstrap; replace only
    # this private synthetic file.
    path=cfg/"users_database.yml";path.unlink();write(path,dump({"users":users}))
    def secret(name):
        return (cfg/"secrets"/name).read_text().strip()
    # Dedicated JSON shape mirrors configuration.example.yml. It contains no
    # guessed template interpolation and policy is handed to the host renderer.
    base={
        "theme":"dark","default_2fa_method":"totp","server":{"address":"tcp://:9091/"},
        "log":{"level":"error","format":"json"},"totp":{"issuer":"NAS Panel Fixture"},
        "authentication_backend":{"password_change":{"disable":True},"password_reset":{"disable":True},"file":{"path":"/config/users_database.yml","watch":True}},
        "access_control":{"default_policy":"deny","rules":[{"domain":HOSTS[1],"policy":"deny"}]},
        "regulation":{"modes":["user","ip"],"max_retries":3,"find_time":"2 minutes","ban_time":"5 minutes"},
        "session":{"cookies":[{"name":"nas_panel_identity","domain":"r09.test","authelia_url":"https://"+HOSTS[1],
                    "same_site":"lax","inactivity":"30 minutes","expiration":"12 hours","remember_me":"30 days"}]},
        "identity_validation":{"reset_password":{"jwt_secret":secret("reset_password_jwt_secret")}},
        "storage":{"encryption_key":secret("storage_encryption_key"),"local":{"path":"/config/db.sqlite3"}},
        "notifier":{"disable_startup_check":False,"filesystem":{"filename":"/config/notification.txt"}},
        "identity_providers":{"oidc":{"hmac_secret":secret("oidc_hmac_secret"),
          "jwks":[{"key_id":"naspnl1","algorithm":"RS256","use":"sig","key":secret("oidc_private_key.pem")}],
          "clients":[{"client_id":"nas-panel","client_name":"NAS Panel","client_secret":secret("nas_panel_client_secret.hash"),
                      "public":False,"redirect_uris":["https://"+HOSTS[0]+"/api/auth/callback"],"scopes":["openid","profile","email","groups"],
                      "grant_types":["authorization_code"],"response_types":["code"],"authorization_policy":"two_factor",
                      "pre_configured_consent_duration":"30 days","require_pkce":True,"pkce_challenge_method":"S256",
                      "token_endpoint_auth_method":"client_secret_basic","id_token_signed_response_alg":"RS256"}]}}
    }
    env={}
    for line in (d/"panel-oidc.env").read_text().splitlines():
        if line and not line.startswith("#"):
            k,v=line.split("=",1);env[k]=v
    return cfg,base,passwords,env


def compose_spec(root,source,project,network,ips,panel,edge,certifi,cfg,env,tls,art):
    # No Docker socket, public ports, privileged containers, host network,
    # environment passthrough or implicit project .env.
    def mount(src,dst,ro=True):
        return {"type":"bind","source":str(src),"target":dst,"read_only":ro,"bind":{"create_host_path":False}}
    def role(image,user,ip,spec):
        return {"image":image,"user":user,"pull_policy":"never","restart":"no","security_opt":["no-new-privileges:true"],
                "networks":{"fixture":{"ipv4_address":ip}},**spec}
    policy_env={**env,"NASP_BRIDGE_ENABLED":"1","NASP_BRIDGE_ACTIVE_DEPLOYMENT":env["NASP_FIXTURE_DEPLOYMENT"],
        "NASP_BRIDGE_TRUSTED_PEERS":ips["haproxy"]+"/32","NASP_SSO_ENROLLMENT_ENABLED":"1",
        "UPSTREAM_ALLOWED_CIDRS":ips["witness"]+"/32","DOCKER_SOCK":"none","WEATHER_ENABLE":"0","UPDATES_ENABLE":"0",
        "SSL_CERT_FILE":certifi,"SESSION_COOKIE_SECURE":"1"}
    policy_env.pop("NASP_FIXTURE_DEPLOYMENT")
    services={
      "panel":role(panel,"10001:10001",ips["panel"],{"environment":policy_env,
         "extra_hosts":[h+":"+ips["haproxy"] for h in HOSTS[:2]],
         "volumes":[mount(root/"panel-data","/app/server/data",False),mount(ACTIVE,"/run/nas-panel-active"),
                    mount(CATALOG,"/run/nas-panel-enrollment"),mount(INBOX,"/run/nas-panel-enrollment-inbox",False),
                    mount(root/"panel-ca.pem",certifi)],"cap_drop":["ALL"]}),
      "haproxy":role(edge,"0:0",ips["haproxy"],{"entrypoint":["haproxy"],
         "command":["-W","-db","-S","/run/nas-proxy-control/master.sock,mode,600,level,admin","-f","/run/nas-managed/current/haproxy.cfg"],
         "environment":{"NASP_BRIDGE_GATEWAY_SECRET":env["NASP_BRIDGE_GATEWAY_SECRET"]},
         "volumes":[mount(art.root/"edge","/run/nas-managed"),mount(art.root/"control","/run/nas-proxy-control",False),
                    mount(tls/"edge.pem","/etc/nas-enrollment/tls.pem")]}),
      "authelia":role(IDP,"0:0",ips["authelia"],{"entrypoint":["authelia"],"command":["--config","/run/nas-managed/current/configuration.json"],
         "volumes":[mount(art.root/"idp","/run/nas-managed"),mount(cfg,"/config",False)]}),
      # The production authority enrolls exactly four attached bridge peers.
      # Native AOT still runs in its own unmodified image/CID, with no extra
      # attached bridge endpoint: share only the reviewed TLS terminator's
      # network namespace. The fixture independently pins both actual PIDs.
      "webmusic":{"image":NATIVE,"user":"1000:1000","pull_policy":"never","restart":"no",
         "security_opt":["no-new-privileges:true"],"network_mode":"service:witness","depends_on":["witness"],
         "environment":{"YPM_HOST":ips["witness"],"YPM_PORT":"7654","YPM_DATA_DIR":"/data","YPM_MUSIC_DIR":"/music"},
         "volumes":[mount(root/"native-data","/data",False),mount(root/"native-music","/music")],"cap_drop":["ALL"]},
      "witness":role(panel,"0:0",ips["witness"],{"entrypoint":["python","/fixture/witness.py","--disposable-peer"],
         "environment":{"NASP_DISPOSABLE_WITNESS":"1","NASP_FIXTURE_NATIVE_IP":ips["witness"]},
         "healthcheck":{"disable":True},"volumes":[mount(source/"deploy/isolated/bridge_business_tls_witness.py","/fixture/witness.py"),
                    mount(tls/"witness.crt","/fixture/tls.crt"),mount(tls/"witness.key","/fixture/tls.key"),
                    mount(root/"observer","/observer",False)]}),
    }
    return {"name":project,"services":services,"networks":{"fixture":{"external":True,"name":network}}}
