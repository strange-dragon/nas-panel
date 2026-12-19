#!/usr/bin/env bash
# Run only on an authorized, disposable Docker test host. No production inputs.
set -Eeuo pipefail
umask 077
repo="$(git -C "$(dirname -- "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
for tool in git docker openssl curl python3 tar; do
  command -v "$tool" >/dev/null || { echo "Missing smoke prerequisite: $tool" >&2; exit 1; }
done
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
  rm -rf -- "$tmp"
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
compose=(docker compose -p "$project" -f compose.yml)
python3 - <<'PY'
import socket
with socket.socket() as probe:
    probe.bind(("127.0.0.1", 443))
PY
mkdir -p local/authelia local/tls
cp ../authelia/{init.sh,configuration.example.yml,users_database.example.yml} local/authelia/
bash local/authelia/init.sh auth.r09.test panel.r09.test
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
"${compose[@]}" config --quiet
started=1
"${compose[@]}" up -d --build
tls=(curl --silent --show-error --fail --noproxy '*' --cacert local/tls/ca.pem --max-time 5)
ready=0
for (( i=0; i<60; i++ )); do
  if "${tls[@]}" --resolve panel.r09.test:443:127.0.0.1 https://panel.r09.test/api/ready -o "$tmp/panel-ready.json" 2>/dev/null &&
     "${tls[@]}" --resolve auth.r09.test:443:127.0.0.1 https://auth.r09.test/.well-known/openid-configuration -o "$tmp/discovery.json" 2>/dev/null; then
    ready=1
    break
  fi
  sleep 2
done
(( ready )) || { echo 'Timed out reaching isolated Panel or Authelia over trusted TLS.' >&2; exit 1; }
"${compose[@]}" exec -T panel python -c 'import json,urllib.request; assert json.load(urllib.request.urlopen("http://127.0.0.1:8788/api/ready",timeout=5))["ok"] is True'
"${tls[@]}" --resolve panel.r09.test:443:127.0.0.1 -D "$tmp/login.headers" \
  https://panel.r09.test/api/auth/login -o /dev/null
python3 - "$tmp" <<'PY'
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
echo 'R09 smoke passed: Panel readiness, trusted TLS routing, OIDC discovery and login redirect.'
echo 'Browser login, MFA, token exchange and real NAS acceptance were not tested.'
