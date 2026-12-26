#!/usr/bin/env bash
# Only an authorized disposable local Docker runner. No real NAS inputs.
set -Eeuo pipefail
umask 077
[[ "$(id -u)" != 0 && -z ${DOCKER_HOST:-} ]] || { echo 'Disposable unprivileged local Docker runner required.' >&2; exit 1; }
docker context inspect --format '{{.Endpoints.docker.Host}}' "$(docker context show)" | grep -Eq '^unix:///'
version="$(docker version --format '{{.Server.Version}}')"
[[ "$version" =~ ^([0-9]+)\. ]] && (( BASH_REMATCH[1] >= 28 )) || { echo 'Docker Engine 28+ required for loopback isolation.' >&2; exit 1; }
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(mktemp -d)"
project="naspintegrated-$(basename "$tmp" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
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
mkdir "$tmp/certs"
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Integrated test CA' -keyout "$tmp/ca.key" -out "$tmp/ca.pem" >/dev/null 2>&1
openssl req -newkey rsa:2048 -nodes -subj '/CN=panel.r09.test' -keyout "$tmp/tls.key" -out "$tmp/tls.csr" >/dev/null 2>&1
printf 'subjectAltName=DNS:auth.r09.test,DNS:panel.r09.test\nextendedKeyUsage=serverAuth\n' > "$tmp/tls.ext"
openssl x509 -req -in "$tmp/tls.csr" -CA "$tmp/ca.pem" -CAkey "$tmp/ca.key" -CAcreateserial -days 1 -extfile "$tmp/tls.ext" -out "$tmp/tls.crt" >/dev/null 2>&1
cat "$tmp/tls.crt" "$tmp/ca.pem" "$tmp/tls.key" >"$tmp/certs/hosts.pem"
chmod 644 "$tmp/ca.pem"
{ openssl rand -hex 24 | tr -d '\n'; printf '$Fixture-X\n'; } >"$tmp/password"
# Use the exact production Compose with only disposable input, image build and
# loopback publication overrides. Never use .env or a real deployment.
sed 's/auth\.example\.com/auth.r09.test/g;s/panel\.example\.com/panel.r09.test/g' "$repo/compose.integrated.yaml" >"$tmp/compose.yaml"
python3 - "$tmp" "$repo" "$project" <<'PY'
import json,sys
from pathlib import Path
path,repo,project=sys.argv[1:]
p=Path(path)
image=f"{project}:local"
password=(p/"password").read_text().strip()
# JSON is valid YAML except the Compose-specific !override port tag.
lines=[
"services:",
"  bootstrap:",
f"    image: {image}",
"    pull_policy: never",
"    environment:",
"      INITIAL_ADMIN_EMAIL: admin@example.invalid",
f"      INITIAL_ADMIN_PASSWORD: {json.dumps(password.replace(chr(36),chr(36)*2))}",
"  nas-panel:",
f"    image: {image}",
"    pull_policy: never",
"    build:",
f"      context: {json.dumps(repo)}",
"      dockerfile: deploy/isolated/Dockerfile",
"      target: integrated",
"    environment:",
"      SSL_CERT_FILE: /fixture/ca.pem",
"      WEATHER_ENABLE: '0'",
"      UPDATES_ENABLE: '0'",
"    volumes:",
f"      - {json.dumps(str(p/'ca.pem')+':/fixture/ca.pem:ro')}",
"  haproxy:",
"    ports: !override",
'      - "127.0.0.1::443"',
]
(p/"override.yaml").write_text("\n".join(lines)+"\n")
PY
"${compose[@]}" config --quiet
started=1
"${compose[@]}" build nas-panel
"${compose[@]}" up -d --no-build
proxy_addr="$("${compose[@]}" port haproxy 443)"
[[ "$proxy_addr" =~ ^127\.0\.0\.1:([1-9][0-9]{3,4})$ ]] && (( BASH_REMATCH[1] >= 1024 && BASH_REMATCH[1] <= 65535 ))
tls=(curl --silent --show-error --fail --noproxy '*' --cacert "$tmp/ca.pem" --max-time 5
     --connect-to "panel.r09.test:443:$proxy_addr" --connect-to "auth.r09.test:443:$proxy_addr")
ready=0
for ((i=0;i<60;i++)); do
  if "${tls[@]}" https://panel.r09.test/api/ready >"$tmp/ready.json" 2>/dev/null &&
     "${tls[@]}" https://auth.r09.test/.well-known/openid-configuration >"$tmp/discovery.json" 2>/dev/null; then ready=1; break; fi
  sleep 2
done
if (( !ready )); then
  "${compose[@]}" ps --all
  echo 'Integrated stack did not become ready.' >&2
  exit 1
fi
python3 - "$tmp" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
assert json.loads((p/"ready.json").read_text())=={"ok":True}
assert json.loads((p/"discovery.json").read_text())["issuer"]=="https://auth.r09.test"
PY
"${compose[@]}" exec -T authelia authelia config validate --config /config/configuration.yml
# Re-run the actual bootstrap while consumers exist. Do not print secret hashes.
state_before="$("${compose[@]}" exec -T nas-panel python -c 'import hashlib;print(hashlib.sha256(open("/panel-config/panel.json","rb").read()).hexdigest())')"
"${compose[@]}" run --rm --no-deps bootstrap
state_after="$("${compose[@]}" exec -T nas-panel python -c 'import hashlib;print(hashlib.sha256(open("/panel-config/panel.json","rb").read()).hexdigest())')"
[[ "$state_before" == "$state_after" ]]
echo 'Integrated first start, HTTPS routing, OIDC discovery and restart identity retention passed.'
# Actual native Authelia password + TOTP -> Panel administrator callback.
"${compose[@]}" exec -T authelia authelia storage user totp generate admin --config /config/configuration.yml >"$tmp/totp" 2>/dev/null
PYTHONPATH="$repo/deploy/isolated" timeout --kill-after=18 150 python3 - "$tmp" "$proxy_addr" <<'PY'
from pathlib import Path
import sys
from smoke_browser import browser, private_read, totp_config, verify_login, verify_logout
root=Path(sys.argv[1])
profile=root/"browser-home";profile.mkdir(mode=0o700)
try:
    password=private_read(root/"password").strip()
    key=totp_config(private_read(root/"totp"))
    with browser(profile,sys.argv[2],root/"ca.pem") as driver:
        verify_login(driver,password,key,"admin",fixture_identity=("admin","nas-admins"))
        verify_logout(driver,"admin")
except Exception:
    sys.exit("Integrated browser login/logout failed.")
print("Integrated actual MFA and OIDC administrator login/logout passed.")
PY
