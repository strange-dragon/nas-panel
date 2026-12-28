"""Initialize a dedicated, fresh all-in-one deployment without a Docker socket.

This module is also the opt-in Panel launcher for the generated configuration.
Normal externally configured deployments keep their original entry point.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

PANEL_UID, AUTH_UID, PROXY_UID = 10001, 10002, 10003
PANEL_CONFIG = Path("/panel-config")
AUTH_CONFIG = Path("/auth-config")
PROXY_CONFIG = Path("/proxy-config")
CERT = Path("/input/hosts.pem")
TEMPLATE = Path("/app/integrated/configuration.example.yml")
STATE = ".integrated-state.json"
DEFAULT_PASSWORD = "admin"
CONFIG = "config.json"
RUNTIME_USERS = Path("/dev/shm/nas-panel/users.yml")
_DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class SetupError(Exception):
    pass


def domain(value: str) -> str:
    value = value.lower()
    if not _DOMAIN.fullmatch(value) or value.rsplit(".", 1)[-1].isdigit():
        raise SetupError("Set valid fully-qualified AUTH_HOST and PANEL_HOST domain names.")
    return value


def _ab64(data: bytes) -> str:
    return base64.b64encode(data).decode().rstrip("=").replace("+", ".")


def client_digest(password: str, salt: bytes | None = None) -> str:
    salt = salt if salt is not None else secrets.token_bytes(16)
    rounds = 310000
    digest = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, rounds)
    return f"$pbkdf2-sha512${rounds}${_ab64(salt)}${_ab64(digest)}"


def _password_digest(password: str) -> str:
    return Argon2id(salt=secrets.token_bytes(16), length=32, iterations=3,
                    lanes=4, memory_cost=65536).derive_phc_encoded(password.encode())


def _matches(host: str, name: str) -> bool:
    name = name.lower()
    return host == name or (
        name.startswith("*.") and host.count(".") == name.count(".") and host.endswith(name[1:])
    )


def validated_cert(path: Path, hosts: tuple[str, str]) -> bytes:
    if not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise SetupError("Mount a PEM file containing the matching TLS certificate chain and private key.")
    try:
        pem = path.read_bytes()
        cert = x509.load_pem_x509_certificate(pem)
        key_pem = re.search(rb"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----.*?-----END (?:RSA |EC )?PRIVATE KEY-----", pem, re.S)
        if not key_pem:
            raise ValueError
        key = serialization.load_pem_private_key(key_pem.group(0), password=None)
        public = lambda k: k.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if public(key.public_key()) != public(cert.public_key()):
            raise ValueError
        now = dt.datetime.now(dt.timezone.utc)
        if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
            raise ValueError
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
        if not all(any(_matches(h, n) for n in names) for h in hosts):
            raise ValueError
    except (ValueError, TypeError, x509.ExtensionNotFound) as exc:
        raise SetupError("TLS PEM is invalid, expired, or does not cover both configured domains.") from exc
    return pem


def _own(path: Path, uid: int) -> None:
    os.chown(path, uid, uid)


def _directory(path: Path, uid: int) -> None:
    path.mkdir(mode=0o700, parents=False, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise SetupError("Invalid dedicated volume directory.")
    os.chmod(path, 0o700)
    _own(path, uid)


def _write(path: Path, content: str | bytes, uid: int) -> None:
    data = content.encode() if isinstance(content, str) else content
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".bootstrap-")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(name, 0o600)
        _own(Path(name), uid)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def https_port(value: object) -> int:
    # Authelia is already bound on loopback:9091 in a combined container.
    if not re.fullmatch(r"[1-9][0-9]{0,4}", str(value)):
        raise SetupError("Invalid NAS_PANEL_HTTPS_PORT.")
    port = int(str(value))
    if port != 443 and (not 1024 <= port <= 65535 or port == 9091):
        raise SetupError("Use HTTPS port 1024–65535 except 9091, or 443 for legacy deployments.")
    return port


def origin(host: str, port: int) -> str:
    return f"https://{host}" + ("" if port == 443 else f":{port}")


def panel_listener(port: int) -> int:
    # A wildcard HTTPS listener also occupies the corresponding loopback port.
    return 8789 if port == 8788 else 8788


def installation(auth_host: str, panel_host: str, combined: bool, port: int) -> dict:
    state = {"version": 1, "auth_host": auth_host, "panel_host": panel_host}
    if combined:
        state["combined"] = True
        if port != 443:  # Keep the original marker intact for existing installations.
            state["https_port"] = port
    return state


def config_path(panel: Path, combined: bool = True) -> Path:
    legacy = panel / STATE
    if not combined:
        return legacy
    config = panel.parent / CONFIG
    if legacy.is_symlink() or config.is_symlink() or (legacy.exists() and config.exists()):
        raise SetupError("Invalid or conflicting installation configuration.")
    return legacy if legacy.exists() else config


def check_config(path: Path, expected: dict) -> None:
    state = json.loads(path.read_text())
    if not isinstance(state, dict):
        raise SetupError("Invalid installation configuration.")
    if path.name == CONFIG:
        users = state.pop("users", {})
        pending = state.pop("password_change_required", None)
        if type(pending) is not bool or not isinstance(users, dict) or not isinstance(users.get("admin"), dict):
            raise SetupError("Restore the original administrator configuration.")
        if not str(users["admin"].get("password", "")).startswith("$argon2id$"):
            raise SetupError("Invalid administrator password hash.")
    if state != expected:
        raise SetupError("Keep the initialized identity hostnames and HTTPS port. Migration is not automatic.")


def proxy_config(auth_host: str, panel_host: str, *, combined: bool = False,
                 pem_path: str = "/proxy/hosts.pem", port: int = 443) -> str:
    def hosts(host: str) -> str:
        return f"{host} {host}:443" if port == 443 else f"{host}:{port}"

    # Reuse the proven isolated OIDC-only routing shape. Unknown Host is denied,
    # there is no default backend, and incoming identity headers are discarded.
    configuration = f"""global
    log stdout format raw local0
defaults
    log global
    mode http
    timeout connect 5s
    timeout client 65s
    timeout server 65s
    timeout tunnel 1h
resolvers docker
    nameserver docker_dns 127.0.0.11:53
    hold valid 10s
frontend https
    bind :{port} ssl crt {pem_path} ssl-min-ver TLSv1.2
    acl host_auth hdr(host) -i {hosts(auth_host)}
    acl host_panel hdr(host) -i {hosts(panel_host)}
    http-request deny unless host_auth or host_panel
    http-request del-header Forwarded
    http-request del-header Remote-User
    http-request del-header Remote-Groups
    http-request del-header Remote-Name
    http-request del-header Remote-Email
    http-request set-header X-Forwarded-For %[src]
    http-request set-header X-Forwarded-Proto https
    http-request set-header X-Forwarded-Port {port}
    http-request set-header X-Forwarded-Host %[req.hdr(Host)]
    http-request set-header X-Forwarded-Method %[method]
    use_backend identity if host_auth
    use_backend panel if host_panel
backend identity
    server authelia authelia:9091 resolvers docker init-addr libc,none check
backend panel
    server nas-panel nas-panel:8788 resolvers docker init-addr libc,none check
"""
    if combined:
        configuration = configuration.replace("resolvers docker\n    nameserver docker_dns 127.0.0.11:53\n    hold valid 10s\n", "")
        configuration = configuration.replace("authelia:9091 resolvers docker init-addr libc,none", "127.0.0.1:9091")
        configuration = configuration.replace("nas-panel:8788 resolvers docker init-addr libc,none", f"127.0.0.1:{panel_listener(port)}")
    return configuration


def initialize(auth: Path, panel: Path, proxy: Path, cert: Path, template: Path,
               auth_host: str, panel_host: str, password: str, email: str, *, combined: bool = False,
               port: int = 443) -> bool:
    port = https_port(port)
    if not combined and port != 443:
        raise SetupError("Custom ports require the integrated container.")
    auth_host, panel_host = domain(auth_host), domain(panel_host)
    if auth_host == panel_host:
        raise SetupError("The two HTTPS hostnames must be distinct.")
    pem = validated_cert(cert, (auth_host, panel_host))
    for path in (auth, panel, proxy):
        if path.is_symlink() or not path.is_dir():
            raise SetupError("Dedicated Docker volumes are required.")
    marker = config_path(panel, combined)
    expected = installation(auth_host, panel_host, combined, port)
    if marker.is_symlink():
        raise SetupError("Invalid initialization marker.")
    if marker.exists():
        check_config(marker, expected)
        required = [auth / "configuration.yml", panel / "panel.json", proxy / "haproxy.cfg"]
        if marker.name == STATE:
            required.append(auth / "users_database.yml")
        required += [auth / "secrets" / name for name in ("oidc_hmac_secret", "storage_encryption_key",
                     "reset_password_jwt_secret", "oidc_private_key.pem", "nas_panel_client_secret.hash")]
        if not all(p.is_file() and not p.is_symlink() for p in required):
            raise SetupError("Prior initialization is incomplete or the HTTPS endpoints changed. Restore the original configuration.")
        # Certificate rotation is the only automatic update.
        _write(proxy / "hosts.pem", pem, PROXY_UID)
        return False
    if any(any(p.iterdir()) for p in (auth, panel, proxy)):
        raise SetupError("Dedicated volumes are not empty. Refusing to overwrite existing or partially initialized identity data.")
    # The public bootstrap password never grants a Panel session. New installs
    # require a second factor and password replacement before issuing one.
    initial = combined and not password
    if combined:
        email = email or f"admin@{auth_host}"
    if initial:
        password = DEFAULT_PASSWORD
    elif len(password) < 16 or len(password.encode()) > 128 or not password.strip():
        raise SetupError("Set a unique initial administrator password of at least 16 characters (max 128 bytes).")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or len(email) > 254:
        raise SetupError("Set a valid initial administrator email address.")
    # Only URLs carry a port. Cookie and access-control domains remain plain DNS names.
    text = template.read_text().replace("'auth.example.com'", f"'{auth_host}'")
    text = text.replace("'https://auth.example.com'", f"'{origin(auth_host, port)}'")
    text = text.replace("'https://panel.example.com/api/auth/callback'",
                        f"'{origin(panel_host, port)}/api/auth/callback'")
    if combined:
        text = text.replace("/config/users_database.yml", str(RUNTIME_USERS))
        text = text.replace("tcp://:9091/", "tcp://127.0.0.1:9091/").replace("/config/", str(auth) + "/")
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    client_secret = secrets.token_hex(36)
    admin_digest = _password_digest(password)
    oidc_digest = client_digest(client_secret)
    secrets_dir = auth / "secrets"
    for p, uid in ((auth, AUTH_UID), (panel, PANEL_UID), (proxy, PROXY_UID), (secrets_dir, AUTH_UID)):
        _directory(p, uid)
    for name, value in {
        "oidc_hmac_secret": secrets.token_hex(48),
        "storage_encryption_key": secrets.token_hex(32),
        "reset_password_jwt_secret": secrets.token_hex(32),
        "oidc_private_key.pem": key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        "nas_panel_client_secret.hash": oidc_digest,
    }.items():
        _write(secrets_dir / name, value, AUTH_UID)
    _write(auth / "configuration.yml", text, AUTH_UID)
    users = {"admin": {
        "disabled": False, "displayname": "NAS Administrator", "password": admin_digest,
        "email": email, "groups": ["nas-admins"]}}
    if combined:
        expected.update(users=users, password_change_required=initial)
    else:
        _write(auth / "users_database.yml", json.dumps({"users": users}) + "\n", AUTH_UID)
    _write(panel / "panel.json", json.dumps({
        "OIDC_ISSUER_URL": origin(auth_host, port),
        "OIDC_CLIENT_ID": "nas-panel",
        "OIDC_CLIENT_SECRET": client_secret,
        "OIDC_REDIRECT_URI": origin(panel_host, port) + "/api/auth/callback",
        "OIDC_ADMIN_GROUPS": "nas-admins",
        "SESSION_SECRET": secrets.token_hex(32),
        "SERVICE_ENCRYPTION_KEY": secrets.token_hex(32),
        "OIDC_ALLOWED_ALGORITHMS": "RS256",
        "AUTHELIA_COOKIE_DOMAIN": auth_host,
    }) + "\n", PANEL_UID)
    _write(proxy / "haproxy.cfg", proxy_config(auth_host, panel_host, combined=combined, port=port,
           pem_path=str(proxy / "hosts.pem") if combined else "/proxy/hosts.pem"), PROXY_UID)
    _write(proxy / "hosts.pem", pem, PROXY_UID)
    _write(marker, json.dumps(expected, indent=2) + "\n", 0 if combined else PANEL_UID)
    return True


def serve() -> None:
    cfg = json.loads((PANEL_CONFIG / "panel.json").read_text())
    required = {"OIDC_ISSUER_URL", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "OIDC_REDIRECT_URI",
                "OIDC_ADMIN_GROUPS", "SESSION_SECRET", "SERVICE_ENCRYPTION_KEY",
                "OIDC_ALLOWED_ALGORITHMS", "AUTHELIA_COOKIE_DOMAIN"}
    if set(cfg) != required or not all(isinstance(v, str) and v for v in cfg.values()):
        raise SetupError("Missing generated Panel configuration.")
    os.environ.update(cfg)
    os.execv(sys.executable, [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0",
                            "--port", "8788", "--forwarded-allow-ips", ""])


def main() -> None:
    try:
        if sys.argv[1:] == ["serve"]:
            serve()
        elif sys.argv[1:] == ["init"]:
            created = initialize(AUTH_CONFIG, PANEL_CONFIG, PROXY_CONFIG, CERT, TEMPLATE,
                                 os.getenv("AUTH_HOST", ""), os.getenv("PANEL_HOST", ""),
                                 os.getenv("INITIAL_ADMIN_PASSWORD", ""), os.getenv("INITIAL_ADMIN_EMAIL", ""))
            print("Dedicated stack initialized." if created else "Dedicated stack already initialized; TLS PEM refreshed.")
        else:
            raise SetupError("Use init or serve.")
    except SetupError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, TypeError, KeyError):
        print("Stack initialization failed; inspect private volume and certificate configuration.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
