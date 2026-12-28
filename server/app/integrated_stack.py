"""Single-container integrated edition: isolated service identities and TLS setup."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import signal
import ssl
import stat
import subprocess
import sys
import time
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import integrated_bootstrap as boot

DATA = Path("/data")
TEMPLATE = Path("/app/integrated/configuration.example.yml")
SYSTEM_CA = Path("/etc/ssl/certs/ca-certificates.crt")
AUTH_BIN = "/usr/local/bin/authelia"
PROXY_BIN = "/usr/local/sbin/haproxy"
CHILDREN = (boot.AUTH_UID, boot.PANEL_UID, boot.PROXY_UID)


def _pem_key(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _persistent_dir(path: Path, uid: int) -> None:
    # Never follow a host-supplied symlink when preparing a root-owned path.
    if path.is_symlink():
        raise boot.SetupError("Invalid integrated data directory.")
    boot._directory(path, uid)


def _ca_certificate(key, now):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "NAS Panel Local CA")])
    return (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-dt.timedelta(days=1))
            .not_valid_after(now+dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False, key_agreement=False,
                key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .sign(key, hashes.SHA256()))


def _leaf_certificate(key, ca, ca_key, hosts, now):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[1])])
    return (x509.CertificateBuilder().subject_name(name).issuer_name(ca.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-dt.timedelta(days=1))
            .not_valid_after(min(now+dt.timedelta(days=365),ca.not_valid_after_utc))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None),critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                key_encipherment=True, data_encipherment=False, key_agreement=False,
                key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False),critical=True)
            .sign(ca_key, hashes.SHA256()))


def local_certificate(data: Path, hosts: tuple[str, str], *, initialized: bool) -> tuple[Path, bytes]:
    tls=data/"tls"
    _persistent_dir(tls,0)
    key_path=tls/"ca.key"
    ca_path=tls/"ca.pem"
    public=data/"ca.pem"
    now=dt.datetime.now(dt.timezone.utc)
    if key_path.is_symlink() or ca_path.is_symlink():
        raise boot.SetupError("Invalid local CA state.")
    if key_path.exists() != ca_path.exists():
        raise boot.SetupError("Local CA state is incomplete; restore its original key and certificate.")
    if not key_path.exists():
        if initialized:
            raise boot.SetupError("Local CA private state is missing; restore the original data.")
        ca_key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
        ca=_ca_certificate(ca_key,now)
        boot._write(key_path,_pem_key(ca_key),0)
        boot._write(ca_path,ca.public_bytes(serialization.Encoding.PEM),0)
    else:
        ca_key=serialization.load_pem_private_key(key_path.read_bytes(),password=None)
        ca=x509.load_pem_x509_certificate(ca_path.read_bytes())
    ca_pem=ca.public_bytes(serialization.Encoding.PEM)
    if ca.public_key().public_numbers()!=ca_key.public_key().public_numbers() or not ca.not_valid_before_utc<=now<ca.not_valid_after_utc:
        raise boot.SetupError("Local CA key/certificate is invalid or expired.")
    if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
        raise boot.SetupError("Local CA is not a CA certificate.")
    if ca.not_valid_after_utc < now+dt.timedelta(days=31):
        raise boot.SetupError("Local CA is near expiry. Rotate it explicitly before use.")
    leaf_path=tls/"hosts.pem"
    if leaf_path.is_symlink():
        raise boot.SetupError("Invalid local TLS state.")
    renewal=True
    if leaf_path.exists():
        try:
            pem=boot.validated_cert(leaf_path,hosts)
            leaf=x509.load_pem_x509_certificate(pem)
            leaf.verify_directly_issued_by(ca)
            renewal=leaf.not_valid_after_utc<now+dt.timedelta(days=30)
        except (ValueError, TypeError, InvalidSignature, boot.SetupError):
            renewal=True
    if renewal:
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        cert=_leaf_certificate(key,ca,ca_key,hosts,now)
        boot._write(leaf_path,cert.public_bytes(serialization.Encoding.PEM)+ca_pem+_pem_key(key),0)
    boot._write(public,ca_pem,0)
    os.chmod(public,0o644)  # Public certificate only; the CA key stays private.
    return leaf_path,ca_pem


def prepare(data: Path = DATA, template: Path = TEMPLATE, system_ca: Path = SYSTEM_CA) -> tuple[Path, Path, Path, Path]:
    auth_host=boot.domain(os.environ.get("AUTH_HOST",""))
    panel_host=boot.domain(os.environ.get("PANEL_HOST",""))
    if auth_host==panel_host: raise boot.SetupError("Use two distinct HTTPS names.")
    if not data.is_dir() or data.is_symlink():
        raise boot.SetupError("Mount a dedicated data directory at /data.")
    auth,panel_config,proxy,panel_data=(data/name for name in ("identity","panel-config","proxy","panel"))
    for path,uid in ((auth,boot.AUTH_UID),(panel_config,boot.PANEL_UID),
                     (proxy,boot.PROXY_UID),(panel_data,boot.PANEL_UID)):
        _persistent_dir(path,uid)
    marker=panel_config/boot.STATE
    if marker.is_symlink(): raise boot.SetupError("Invalid initialization marker.")
    initialized=marker.exists()
    expected={"version":1,"auth_host":auth_host,"panel_host":panel_host,"combined":True}
    if initialized and json.loads(marker.read_text())!=expected:
        raise boot.SetupError("Keep the initialized identity hostnames and data; migration is not automatic.")
    mode=os.getenv("TLS_MODE","local").lower()
    if mode=="local":
        cert,root=local_certificate(data,(auth_host,panel_host),initialized=initialized)
    elif mode=="external":
        cert=data/"certs"/"hosts.pem"
        root_path=data/"certs"/"ca.pem"
        root=root_path.read_bytes() if root_path.is_file() else b""
        if root:
            if len(root)>1024*1024 or b"PRIVATE KEY" in root:
                raise boot.SetupError("External CA bundle must contain only public certificates.")
            try:
                roots=x509.load_pem_x509_certificates(root)
                if not roots or any(not c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca for c in roots):
                    raise ValueError
            except (ValueError,x509.ExtensionNotFound) as exc:
                raise boot.SetupError("External CA bundle must contain public CA certificates.") from exc
    else: raise boot.SetupError("TLS_MODE must be local or external.")
    created=boot.initialize(auth,panel_config,proxy,cert,template,auth_host,panel_host,
                            os.getenv("INITIAL_ADMIN_PASSWORD",""),os.getenv("INITIAL_ADMIN_EMAIL",""),combined=True)
    # Build a specific TLS trust bundle for this installation while preserving public roots.
    bundle=panel_config/"ca-bundle.pem"
    boot._write(bundle,system_ca.read_bytes()+b"\n"+root,boot.PANEL_UID)
    print("Integrated identity initialized." if created else "Integrated identity and keys retained.",flush=True)
    return auth,panel_config,proxy,panel_data


def child_spec(paths):
    auth,panel_config,proxy,panel_data=paths
    env=dict(os.environ)
    for k in ("INITIAL_ADMIN_PASSWORD","INITIAL_ADMIN_EMAIL"):
        env.pop(k,None)
    auth_env={**env,"HOME":str(auth),"X_AUTHELIA_CONFIG_FILTERS":"template"}
    panel_env={**env,**json.loads((panel_config/"panel.json").read_text()),
               "HOME":str(panel_data),"SSL_CERT_FILE":str(panel_config/"ca-bundle.pem"),
               "AUTH_DB_PATH":str(panel_data/"auth.sqlite3")}
    proxy_env={**env,"HOME":str(proxy)}
    return [
        (boot.AUTH_UID,[AUTH_BIN,"--config",str(auth/"configuration.yml")],auth_env,auth),
        (boot.PANEL_UID,[sys.executable,"-m","uvicorn","app.main:app","--host","127.0.0.1",
                         "--port","8788","--forwarded-allow-ips",""],panel_env,Path("/app/server")),
        (boot.PROXY_UID,[PROXY_BIN,"-W","-db","-f",str(proxy/"haproxy.cfg")],proxy_env,proxy),
    ]


def _inventory_groups(env: dict[str, str]) -> list[int]:
    """Pass only the explicitly granted group of the optional read-only inventory."""
    directory = Path("/run/nas-panel-inventory")
    if not any(env.get(key, "").strip() == str(directory / name) for key, name in (
        ("DOCKER_SNAPSHOT_FILE", "inventory.json"),
        ("HOST_METRICS_FILE", "host-metrics.json"),
    )):
        return []
    try:
        # The first sample may arrive after startup. Check the mount itself.
        info = directory.lstat()
        gid = info.st_gid
        if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022
                or gid == 0 or gid in CHILDREN or gid not in os.getgroups()
                or not (os.statvfs(directory).f_flag & os.ST_RDONLY)):
            return []
    except OSError:
        return []
    return [gid]


def supervise(paths) -> int:
    children=[]
    stopping=False
    def stop(*_):
        nonlocal stopping
        stopping=True
    def signal_groups(sig):
        for process in children:
            try: os.killpg(process.pid,sig)
            except ProcessLookupError: pass
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    status=0
    try:
        for uid,cmd,env,cwd in child_spec(paths):
            # Kernel clears elevated capabilities across the non-root exec. No
            # privileged application processes share the supervisor's identity.
            groups = _inventory_groups(env) if uid == boot.PANEL_UID else []
            children.append(subprocess.Popen(cmd,env=env,cwd=cwd,user=uid,group=uid,
                                              extra_groups=groups,start_new_session=True,umask=0o077))
        while not stopping:
            if any(p.poll() is not None for p in children):
                status=1
                break
            time.sleep(0.25)
    finally:
        signal_groups(signal.SIGTERM)
        deadline=time.monotonic()+10
        while any(p.poll() is None for p in children) and time.monotonic()<deadline:
            time.sleep(0.1)
        signal_groups(signal.SIGKILL)
        for p in children: p.wait()
    return status


def check(data: Path = DATA) -> int:
    try:
        state=json.loads((data/"panel-config"/boot.STATE).read_text())
        ctx=ssl.create_default_context(cafile=str(data/"panel-config"/"ca-bundle.pem"))
        opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ctx))
        with opener.open(f"https://{state['panel_host']}/api/ready",timeout=2) as r:
            if json.load(r).get("ok") is not True:return 1
        with opener.open(f"https://{state['auth_host']}/.well-known/openid-configuration",timeout=2) as r:
            return 0 if json.load(r).get("issuer")==f"https://{state['auth_host']}" else 1
    except Exception: return 1


def main():
    os.umask(0o077)
    if sys.argv[1:]==["health"]:sys.exit(check())
    try:
        if sys.argv[1:]!=["run"] or os.getuid()!=0:
            raise boot.SetupError("The integrated launcher requires its dedicated root supervisor.")
        paths=prepare()
        # Validate the generated configuration before launching any services.
        proxy=paths[2]
        subprocess.run([PROXY_BIN,"-c","-f",str(proxy/"haproxy.cfg")],check=True,
                       user=boot.PROXY_UID,group=boot.PROXY_UID,extra_groups=[],stdout=subprocess.DEVNULL)
        sys.exit(supervise(paths))
    except boot.SetupError as exc:
        print(str(exc),file=sys.stderr);sys.exit(1)
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
        print("Integrated startup failed. Check configuration, certificate, and data permissions.",file=sys.stderr)
        sys.exit(1)


if __name__=="__main__":main()
