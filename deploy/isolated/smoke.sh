#!/usr/bin/env bash
# Run only on an authorized, disposable Docker test host. No production inputs.
set -Eeuo pipefail
umask 077
browser_login=0
if [[ $# == 1 && $1 == --browser-login ]]; then
  browser_login=1
elif (( $# )); then
  echo 'Usage: bash deploy/isolated/smoke.sh [--browser-login]' >&2
  exit 2
fi
repo="$(git -C "$(dirname -- "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
for tool in git docker openssl curl python3 tar id timeout; do
  command -v "$tool" >/dev/null || { echo "Missing smoke prerequisite: $tool" >&2; exit 1; }
done
if (( browser_login )); then
  for tool in certutil chromedriver google-chrome; do
    command -v "$tool" >/dev/null || { echo "Missing optional browser smoke prerequisite: $tool" >&2; exit 1; }
  done
fi
export R09_TEST_UID="$(id -u)" R09_TEST_GID="$(id -g)"
if ! [[ "$R09_TEST_UID" =~ ^[1-9][0-9]*$ && "$R09_TEST_GID" =~ ^[1-9][0-9]*$ ]]; then
  echo 'Run the disposable smoke as an unprivileged user and group.' >&2
  exit 1
fi
# Never run against a remote daemon. Docker <28 does not give the required loopback isolation.
[[ -z ${DOCKER_HOST:-} ]] || { echo 'Unset DOCKER_HOST on the disposable test host.' >&2; exit 1; }
docker context inspect --format '{{.Endpoints.docker.Host}}' "$(docker context show)" |
  grep -Eq '^unix:///' || { echo 'A local Unix Docker context is required.' >&2; exit 1; }
version="$(docker version --format '{{.Server.Version}}')"
[[ "$version" =~ ^([0-9]+)\. ]] && (( BASH_REMATCH[1] >= 28 )) ||
  { echo 'Docker Engine 28 or newer is required for loopback isolation.' >&2; exit 1; }
docker compose version >/dev/null
tmp="$(mktemp -d)"
project="naspanelr09-$(basename "$tmp" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
stage="$tmp/source"
started=0
cleanup() {
  result=$?
  trap - EXIT
  if (( started )) && ! "${compose[@]}" down --volumes --remove-orphans --rmi local >/dev/null 2>&1; then
    echo "Cleanup failed for isolated project $project; fixtures retained at $tmp." >&2
    exit 1
  fi
  if ! rm -rf -- "$tmp" 2>/dev/null; then
    echo "Local fixture cleanup failed for isolated project $project." >&2
    exit 1
  fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir "$stage"
# The private parent hides the tree. Tracked source still needs normal read
# modes for non-root Panel COPY inputs and the bind-mounted proxy config.
git -C "$repo" archive HEAD deploy server web | (umask 022; tar -x -C "$stage")
cd "$stage/deploy/isolated"
# Keep the throwaway stack independent of a developer's shell settings.
unset COMPOSE_PROJECT_NAME COMPOSE_FILE COMPOSE_PROFILES COMPOSE_ENV_FILES
export COMPOSE_DISABLE_ENV_FILE=1 AUTHELIA_IMAGE_TAG=latest
compose=(docker compose -p "$project" -f compose.yml -f compose.smoke.yml)
mkdir -p local/authelia local/tls
cp ../authelia/{init.sh,configuration.example.yml,users_database.example.yml} local/authelia/
bash local/authelia/init.sh auth.r09.test panel.r09.test
# The default fixture stays disabled. Browser mode alone creates two disposable
# accounts, each with its own random CLI password. Do not echo CLI output.
user_db=local/authelia/config/users_database.yml
fixture_cli=(docker run --rm --network none --pull=never --user "$R09_TEST_UID:$R09_TEST_GID"
  "authelia/authelia:$AUTHELIA_IMAGE_TAG" authelia crypto hash generate argon2 --random)
if (( browser_login )); then
  for role in member admin; do
    if ! "${fixture_cli[@]}" 2>/dev/null |
        python3 smoke_user.py "$user_db" "$tmp/browser-password-$role" "$role"; then
      echo 'Could not seed the private R09 browser fixtures.' >&2
      exit 1
    fi
  done
elif ! "${fixture_cli[@]}" 2>/dev/null | python3 smoke_user.py "$user_db"; then
  echo 'Could not seed the disabled R09 smoke user.' >&2
  exit 1
fi
# Short-lived synthetic CA and leaf. The CA private key is never mounted.
openssl req -x509 -newkey rsa:2048 -noenc -days 1 -subj '/CN=R09 Smoke CA' \
  -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout "$tmp/ca.key" -out local/tls/ca.pem > /dev/null 2>&1
openssl req -new -newkey rsa:2048 -noenc -subj '/CN=panel.r09.test' \
  -keyout "$tmp/leaf.key" -out "$tmp/leaf.csr" >/dev/null 2>&1
printf '%s\n' 'subjectAltName=DNS:panel.r09.test,DNS:auth.r09.test' 'extendedKeyUsage=serverAuth' > "$tmp/leaf.ext"
openssl x509 -req -in "$tmp/leaf.csr" -CA local/tls/ca.pem -CAkey "$tmp/ca.key" \
  -CAcreateserial -days 1 -extfile "$tmp/leaf.ext" -out "$tmp/leaf.crt" >/dev/null 2>&1
cat "$tmp/leaf.crt" "$tmp/leaf.key" > local/tls/hosts.pem
# Temporary host parent is private; only proxy mounts synthetic leaf key.
chmod 644 local/tls/{ca,hosts}.pem
# Assert the effective mapping before creating containers. Never emit the rendered
# config: it also contains the temporary Panel environment.
"${compose[@]}" config --format json | python3 -c '
import json, os, sys
services = json.load(sys.stdin)["services"]
uid, gid = os.environ["R09_TEST_UID"], os.environ["R09_TEST_GID"]
if services["authelia"].get("user") != f"{uid}:{gid}":
    sys.exit("Expected the disposable Authelia container to keep the smoke runner identity")
ports = [(name, port) for name, service in services.items() for port in service.get("ports", [])]
if len(ports) != 1:
    sys.exit("Expected one isolated smoke port")
name, port = ports[0]
if (name, port.get("host_ip"), port.get("target"), port.get("protocol")) != ("proxy", "127.0.0.1", 443, "tcp") or port.get("published") not in (None, "", 0, "0"):
    sys.exit("Expected a dynamically assigned loopback HTTPS port")
'
report_services() {
  # Compose versions may emit a JSON array or JSONL. Allowlist the few fields to
  # display and never print the raw payload (it includes commands and labels).
  if ! "${compose[@]}" ps --all --format json 2>/dev/null | python3 -c '
import json, sys
payload = sys.stdin.read().strip()
rows = json.loads(payload) if payload.startswith("[") else map(json.loads, payload.splitlines())
by_service = {row.get("Service"): row for row in rows}
for service in ("panel", "authelia", "proxy"):
    row = by_service.get(service, {})
    state, health, code = row.get("State"), row.get("Health"), row.get("ExitCode")
    if state not in ("created", "running", "paused", "restarting", "removing", "exited", "dead"):
        state = "unknown" if row else "missing"
    if health not in ("healthy", "unhealthy", "starting"):
        health = "unknown" if health else "none"
    if type(code) is not int or not 0 <= code <= 255:
        code = "unknown"
    print(f"R09 container {service}: state={state} health={health} exit={code}")
' 2>/dev/null; then
    echo 'R09 container status unavailable.'
  fi
}
started=1
migration_sid=''
if [[ "${R09_VERIFY_CLEAR_MIGRATION:-0}" == 1 ]]; then
  # Seed only the disposable named volume using the prior published Panel image.
  # The new clear build then reuses this exact data volume and OIDC env.
  legacy=ghcr.io/strange-dragon/nas-panel:sha-c48407a
  docker pull "$legacy" >/dev/null
  [[ "$(docker image inspect "$legacy" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')" == c48407ab654894f8aaa543521c015a762fc5cf11 ]]
  migration_sid="$(PANEL_IMAGE="$legacy" PANEL_PULL_POLICY=never "${compose[@]}" run --rm --no-deps -T panel python -c '
from app import auth
from app.integrations import store
auth.initialize_store()
store.initialize_store()
s=store.create_service({"adapter_id":"jellyfin","name":"Clear migration fixture","base_url":"https://fixture.invalid","visibility":"admin","credential_mode":"per-user"},"migration-fixture")
assert store.save_credentials(s["id"],"migration-fixture",{"token":"synthetic-migration-token"},"migration-fixture")
print(s["id"])
')"
  [[ "$migration_sid" =~ ^[a-zA-Z0-9_-]{1,128}$ ]]
fi
if ! "${compose[@]}" up -d --build; then
  report_services
  exit 1
fi
proxy_addr="$("${compose[@]}" port proxy 443)"
if ! [[ "$proxy_addr" =~ ^127\.0\.0\.1:([1-9][0-9]{3,4})$ ]] ||
    ! (( BASH_REMATCH[1] >= 1024 && BASH_REMATCH[1] <= 65535 )); then
  echo 'Expected one assigned unprivileged loopback HTTPS endpoint.' >&2
  report_services
  exit 1
fi
echo "R09 smoke endpoint: $proxy_addr (test hosts still use HTTPS on 443)"
# Redirect only the TCP connection; the URL, SNI and Host keep their normal port.
tls=(curl --silent --show-error --fail --noproxy '*' --cacert local/tls/ca.pem --max-time 5
  --connect-to "panel.r09.test:443:$proxy_addr" --connect-to "auth.r09.test:443:$proxy_addr")
probe_https() {
  local response
  curl_exit=0
  response="$("${tls[@]}" --write-out '%{http_code}' "$@" 2>/dev/null)" || curl_exit=$?
  http_status=000
  if [[ "$response" =~ ^[0-9]{3}$ ]]; then
    http_status="$response"
  fi
}
ready=0
for (( i=0; i<60; i++ )); do
  # Probe each layer and host independently. Never publish response bodies,
  # curl errors, local diagnostics, cookies or authorization headers.
  panel_local=0 authelia_local=0
  timeout 6 "${compose[@]}" exec -T panel python -c 'import json,urllib.request; req=urllib.request.build_opener(urllib.request.ProxyHandler({})); assert json.load(req.open("http://127.0.0.1:8788/api/ready",timeout=4))["ok"] is True' >/dev/null 2>&1 || panel_local=$?
  timeout 6 "${compose[@]}" exec -T authelia /app/healthcheck.sh >/dev/null 2>&1 || authelia_local=$?
  probe_https https://panel.r09.test/api/ready -o "$tmp/panel-ready.json"
  panel_curl=$curl_exit panel_http=$http_status
  probe_https https://auth.r09.test/.well-known/openid-configuration -o "$tmp/discovery.json"
  authelia_curl=$curl_exit authelia_http=$http_status
  if (( panel_local == 0 && authelia_local == 0 && panel_curl == 0 && authelia_curl == 0 )) &&
     [[ "$panel_http" == 200 && "$authelia_http" == 200 ]]; then
    ready=1
    break
  fi
  sleep 2
done
if (( ! ready )); then
  echo 'Timed out reaching the isolated R09 services.' >&2
  echo "R09 Panel readiness: local_exit=$panel_local curl_exit=$panel_curl https_status=$panel_http"
  echo "R09 Authelia discovery: local_exit=$authelia_local curl_exit=$authelia_curl https_status=$authelia_http"
  report_services
  exit 1
fi
probe_https -D "$tmp/login.headers" https://panel.r09.test/api/auth/login -o /dev/null
if (( curl_exit != 0 )) || [[ "$http_status" != 302 ]]; then
  echo "R09 Panel login redirect: curl_exit=$curl_exit https_status=$http_status" >&2
  report_services
  exit 1
fi
if ! python3 - "$tmp" 2>/dev/null <<'PY'
import json, pathlib, sys, urllib.parse
root = pathlib.Path(sys.argv[1])
ready = json.loads((root / "panel-ready.json").read_text())
assert ready.get("ok") is True, "HTTPS Panel readiness did not report ok"
metadata = json.loads((root / "discovery.json").read_text())
assert metadata.get("issuer") == "https://auth.r09.test", "Unexpected OIDC issuer"
headers = (root / "login.headers").read_text().splitlines()
assert headers[0].split()[1] == "302", "Expected Panel OIDC redirect"
location = next(value.split(":", 1)[1].strip() for value in headers if value.lower().startswith("location:"))
url = urllib.parse.urlsplit(location)
assert (url.scheme, url.netloc) == ("https", "auth.r09.test")
assert urllib.parse.urlunsplit((url.scheme, url.netloc, url.path, "", "")) == metadata["authorization_endpoint"]
assert not url.fragment
query = urllib.parse.parse_qs(url.query)
assert query.get("client_id") == ["nas-panel"]
assert query.get("response_type") == ["code"]
assert query.get("redirect_uri") == ["https://panel.r09.test/api/auth/callback"]
PY
then
  echo 'R09 response validation failed (readiness JSON, OIDC discovery or redirect contract).' >&2
  report_services
  exit 1
fi
echo 'R09 smoke passed: Panel readiness, trusted TLS routing, OIDC discovery and login redirect.'
# The standalone build must not contain the dedicated Compose bootstrap.
"${compose[@]}" exec -T panel python -c 'from pathlib import Path; assert not Path("/app/server/app/integrated_bootstrap.py").exists(); assert not Path("/app/server/app/integrated_stack.py").exists(); assert not Path("/app/integrated/configuration.example.yml").exists()'
echo 'Clear image contains no integrated initializer or Authelia template.'
if [[ -n "$migration_sid" ]]; then
  "${compose[@]}" exec -T panel python -c '
import sys
from app.integrations import store
s=store.get_service(sys.argv[1])
assert s and s["name"]=="Clear migration fixture"
assert store.load_credentials(sys.argv[1],"migration-fixture")=={"token":"synthetic-migration-token"}
assert store.load_credentials(sys.argv[1],"another-fixture-user")=={}
' "$migration_sid"
  echo 'Clear image retained the prior service and per-user encrypted credential with unchanged data and keys.'
fi
if (( browser_login )); then
  # Enroll the two disposable accounts with the provider's native CLI. Each
  # browser still has to present its own TOTP. Keep provisioning output private.
  for role in member admin; do
    if ! timeout 20 "${compose[@]}" exec -T authelia authelia storage user totp generate "r09-$role" \
        --config /config/configuration.yml >"$tmp/browser-totp-$role" 2>/dev/null; then
      echo 'R09 browser test could not provision a disposable TOTP fixture.' >&2
      exit 1
    fi
  done
  timeout --kill-after=18 220 python3 smoke_browser.py "$tmp" "$proxy_addr" local/tls/ca.pem
  # The browser verified both successful sessions and their subsequent 401s.
  # Check that neither row remains in the fresh test database, not just that
  # the browser lost its cookie. Read only an existence flag, never any token.
  if ! timeout 10 "${compose[@]}" exec -T panel python -c '
import sqlite3
from contextlib import closing

with closing(sqlite3.connect("file:/app/server/data/auth.sqlite3?mode=ro", uri=True)) as db:
    if db.execute("SELECT EXISTS (SELECT 1 FROM auth_sessions)").fetchone() != (0,):
        raise SystemExit(1)
' >/dev/null 2>&1; then
    echo 'R09 browser test could not confirm local session revocation in the disposable store.' >&2
    exit 1
  fi
  echo 'R09 browser logout passed: both local Panel sessions were revoked.'
  echo 'Authelia-wide logout, enrollment UI and real NAS acceptance were not tested.'
else
  echo 'Browser login, MFA, token exchange and real NAS acceptance were not tested.'
fi
