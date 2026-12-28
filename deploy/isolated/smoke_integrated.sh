#!/usr/bin/env bash
# Disposable local Docker runner only; never uses a real household deployment.
set -Eeuo pipefail
umask 077
[[ "$(id -u)" != 0 && -z ${DOCKER_HOST:-} ]] || { echo 'Disposable local Docker runner required.' >&2; exit 1; }
docker context inspect --format '{{.Endpoints.docker.Host}}' "$(docker context show)" | grep -Eq '^unix:///'
version="$(docker version --format '{{.Server.Version}}')"
[[ "$version" =~ ^([0-9]+)\. ]] && (( BASH_REMATCH[1] >= 28 )) || { echo 'Docker Engine 28+ required for loopback isolation.' >&2; exit 1; }
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(mktemp -d)"
project="nasp-single-$(basename "$tmp" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
compose=(docker compose -p "$project" -f "$tmp/compose.yaml" -f "$tmp/override.yaml")
started=0
cleanup() {
  rc=$?
  trap - EXIT
  if (( started )); then
    "${compose[@]}" down --volumes --remove-orphans --rmi local >/dev/null 2>&1 || rc=1
    docker image rm "$project:local" >/dev/null 2>&1 || true
  fi
  rm -rf "$tmp"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
unset COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES COMPOSE_PROFILES
export COMPOSE_DISABLE_ENV_FILE=1
# Exact production recipe, with only a disposable image, volume,
# and loopback host port override; generated private CA is the real default.
cp "$repo/compose.integrated.yaml" "$tmp/compose.yaml"
python3 - "$tmp" "$repo" "$project" <<'PY'
import json,sys
from pathlib import Path
path,repo,project=sys.argv[1:]
p=Path(path)
lines=[
"services:", "  nas-panel:", f"    image: {project}:local", "    pull_policy: never",
"    build:", f"      context: {json.dumps(repo)}", "      dockerfile: deploy/isolated/Dockerfile", "      target: integrated",
"    environment:",
"      WEATHER_ENABLE: '0'", "      UPDATES_ENABLE: '0'",
"    volumes: !override", "      - fixture-data:/data",
"    ports: !override", '      - "127.0.0.1::8788"',
"volumes:", "  fixture-data:",
]
(p/"override.yaml").write_text("\n".join(lines)+"\n")
PY
"${compose[@]}" config --quiet
started=1
"${compose[@]}" up -d --build
refresh_proxy_address() {
  proxy_addr="$("${compose[@]}" port nas-panel 8788)"
  [[ "$proxy_addr" =~ ^127\.0\.0\.1:([1-9][0-9]{3,4})$ ]] && (( BASH_REMATCH[1] >= 1024 && BASH_REMATCH[1] <= 65535 ))
}
wait_ready() {
  for ((i=0;i<60;i++)); do
    if "${compose[@]}" exec -T nas-panel python -m app.integrated_stack health >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  "${compose[@]}" ps --all
  echo 'Single-container readiness failed.' >&2; return 1
}
wait_ready
# New installations have one private configuration and no password file in the bind mount.
"${compose[@]}" exec -T nas-panel python -c '
import json, os, stat
from pathlib import Path
assert "INITIAL_ADMIN_PASSWORD" not in os.environ and "INITIAL_ADMIN_EMAIL" not in os.environ
path=Path("/data/config.json")
info=path.lstat()
assert stat.S_ISREG(info.st_mode) and info.st_uid==0 and stat.S_IMODE(info.st_mode)==0o600
state=json.loads(path.read_text())
assert state["password_change_required"] is True
assert state["users"]["admin"]["password"].startswith("$argon2id$")
assert not Path("/data/identity/users_database.yml").exists() and not Path("/data/initial-admin.txt").exists()
assert Path("/dev/shm/nas-panel/users.yml").is_file()
'
"${compose[@]}" exec -T nas-panel cat /data/ca.pem >"$tmp/ca.pem"
chmod 644 "$tmp/ca.pem"
verify_external_tls() {
  refresh_proxy_address
  tls=(curl --silent --show-error --fail --noproxy '*' --cacert "$tmp/ca.pem" --max-time 5
     --connect-to "panel.home.arpa:8788:$proxy_addr" --connect-to "auth.home.arpa:8788:$proxy_addr")
  "${tls[@]}" https://panel.home.arpa:8788/api/ready >"$tmp/ready.json"
  "${tls[@]}" https://auth.home.arpa:8788/.well-known/openid-configuration >"$tmp/discovery.json"
  python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1]);assert json.loads((p/"ready.json").read_text())=={"ok":True}
assert json.loads((p/"discovery.json").read_text())["issuer"]=="https://auth.home.arpa:8788"
PY
}
verify_external_tls
[[ "$("${compose[@]}" ps --status running -q | wc -l)" == 1 ]]
"${compose[@]}" exec -T nas-panel python -c '
import psutil
from pathlib import Path
children=psutil.Process(1).children()
assert {p.uids().effective for p in children}=={10001,10002,10003}
for p in children:
 text=Path(f"/proc/{p.pid}/status").read_text()
 assert "CapEff:\t0000000000000000" in text and "NoNewPrivs:\t1" in text
'
"${compose[@]}" exec -T -u 10001:10001 nas-panel python -c '
import os
assert not os.access("/data/config.json", os.R_OK)
assert not os.access("/dev/shm/nas-panel/users.yml", os.R_OK)
assert os.access("/data/panel-config/panel.json",os.R_OK)
assert not os.access("/data/identity/secrets/oidc_private_key.pem",os.R_OK)
assert not os.access("/data/tls/ca.key",os.R_OK)
assert not os.access("/data/proxy/hosts.pem",os.R_OK)
'
"${compose[@]}" exec -T -u 10002:10002 nas-panel python -c '
import os
assert not os.access("/data/config.json", os.R_OK)
assert os.access("/dev/shm/nas-panel/users.yml", os.R_OK)
assert os.access("/data/identity/secrets/oidc_private_key.pem",os.R_OK)
assert not os.access("/data/panel-config/panel.json",os.R_OK)
assert not os.access("/data/tls/ca.key",os.R_OK)
'
"${compose[@]}" exec -T -u 10003:10003 nas-panel python -c '
import os
assert not os.access("/data/config.json", os.R_OK)
assert not os.access("/dev/shm/nas-panel/users.yml", os.R_OK)
assert os.access("/data/proxy/hosts.pem",os.R_OK)
assert not os.access("/data/panel-config/panel.json",os.R_OK)
assert not os.access("/data/identity/secrets/oidc_private_key.pem",os.R_OK)
'
state_hash() {
  "${compose[@]}" exec -T nas-panel python -c 'import hashlib; from pathlib import Path; print(hashlib.sha256(Path("/data/config.json").read_bytes()+Path("/data/panel-config/panel.json").read_bytes()+Path("/data/ca.pem").read_bytes()).hexdigest())'
}
before="$(state_hash)"
"${compose[@]}" restart nas-panel
wait_ready
[[ "$before" == "$(state_hash)" ]]
# Docker may assign a different ephemeral published port after restart. The
# browser must use the current mapping, and both TLS origins must be reachable.
previous_proxy_addr="$proxy_addr"
verify_external_tls
if [[ "$previous_proxy_addr" != "$proxy_addr" ]]; then
  echo 'Disposable host port changed after restart; verified the current mapping.'
fi
echo 'One container, three unprivileged service identities, local trusted TLS, restart identity preservation passed.'
"${compose[@]}" exec -T -u 10002:10002 -e X_AUTHELIA_CONFIG_FILTERS=template nas-panel   /usr/local/bin/authelia storage user totp generate admin --config /data/identity/configuration.yml >"$tmp/totp" 2>/dev/null
PYTHONPATH="$repo/deploy/isolated" timeout --kill-after=18 210 python3 - "$tmp" "$proxy_addr" <<'PY'
from pathlib import Path
import sys
import secrets, time
import smoke_browser as b
# Exercise the actual default private DNS names, not the older external fixture names.
b.AUTH="https://auth.home.arpa:8788"; b.PANEL="https://panel.home.arpa:8788"
b.ME=b.PANEL+"/api/auth/me"; b.READY=b.PANEL+"/api/ready"
b.DISCOVERY=b.AUTH+"/.well-known/openid-configuration"; b.FLOW=b.PANEL+"/api/auth/login?next=/api/auth/me"
original=b.webdriver_args
def args(*a,**kw):
    result=original(*a,**kw)
    result["goog:chromeOptions"]["args"]=[v.replace("auth.r09.test","auth.home.arpa").replace("panel.r09.test","panel.home.arpa") for v in result["goog:chromeOptions"]["args"]]
    return result
b.webdriver_args=args
root=Path(sys.argv[1]);profile=root/"browser-home";profile.mkdir(mode=0o700)
progress=b.SmokeProgress()
try:
    password=secrets.token_hex(24); key=b.totp_config(b.private_read(root/"totp"))
    progress.passed()
    progress.start("local browser startup")
    with b.browser(profile,sys.argv[2],root/"ca.pem") as driver:
        progress.passed()
        b.verify_login(driver,"admin",key,"admin",progress=progress,fixture_identity=("admin","nas-admins"),first_login=True)
        progress.start("Mandatory password replacement")
        driver.send('input[name="password"]',password)
        driver.send('input[name="confirm"]',password)
        driver.send('button[type="submit"]')
        b.wait_for(driver,b.ELEMENT_IS,[b.PANEL,["#password-saved"]],"password replacement",15)
        progress.passed()
    # Wait for the service restart and a fresh one-time password interval.
    time.sleep(max(8,31-time.time()%30))
    fresh=root/"browser-after-setup";fresh.mkdir(mode=0o700)
    with b.browser(fresh,sys.argv[2],root/"ca.pem") as driver:
        b.verify_login(driver,password,key,"admin",progress=progress,fixture_identity=("admin","nas-admins"))
        progress.start("Panel audit and logout")
        b.verify_logout(driver,"admin")
        progress.passed()
except (b.SmokeError,OSError,ValueError,TypeError,KeyError) as exc:
    cause=b.public_smoke_cause(exc) if isinstance(exc,b.SmokeError) else "unexpected local result"
    sys.exit(f"Single-container browser login/logout failed: stage={progress.stage}; last completed={progress.last}; cause={cause}.")
except Exception:
    sys.exit("Single-container browser login/logout failed: unexpected local failure.")
print("Single-container mandatory password change, fresh MFA, OIDC login/logout passed.")
PY
"${compose[@]}" restart nas-panel
wait_ready
verify_external_tls
"${compose[@]}" exec -T nas-panel python -c '
import json
from pathlib import Path
state=json.loads(Path("/data/config.json").read_text())
assert state["password_change_required"] is False
assert json.loads(Path("/dev/shm/nas-panel/users.yml").read_text())["users"] == state["users"]
'
