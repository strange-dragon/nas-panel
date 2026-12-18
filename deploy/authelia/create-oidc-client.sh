#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
AUTHELIA_IMAGE_TAG="${AUTHELIA_IMAGE_TAG:-latest}"
SLUG="${1:-}"
CLIENT_NAME="${2:-}"
REDIRECT_URI="${3:-}"

usage() {
  echo "用法：bash $0 <service-slug> <client-name> <https-redirect-uri>" >&2
  exit 2
}
[[ "$SLUG" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]] || usage
[[ -n "$CLIENT_NAME" && "${#CLIENT_NAME}" -le 100 ]] || usage
[[ -n "$REDIRECT_URI" ]] || usage
[[ "$AUTHELIA_IMAGE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || usage

python3 - "$REDIRECT_URI" <<'PY'
import sys
from urllib.parse import urlsplit
try:
    u = urlsplit(sys.argv[1])
    valid = u.scheme == "https" and bool(u.hostname) and not u.username and not u.password and not u.fragment
    _ = u.port
except ValueError:
    valid = False
if not valid:
    raise SystemExit("回调地址必须是有效 HTTPS URL，不能包含 userinfo 或 fragment。")
PY

[[ -f "$SCRIPT_DIR/config/configuration.yml" ]] || { echo "请先运行 ./init.sh 生成 Authelia 基础配置。" >&2; exit 1; }
command -v docker >/dev/null 2>&1 || { echo "需要 Docker CLI；此脚本只运行一次性 Authelia CLI 容器，不启动服务。" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "需要 Python 3。" >&2; exit 1; }

OUT_DIR="$SCRIPT_DIR/config/clients"
YAML_FILE="$OUT_DIR/$SLUG.yml"
SECRET_FILE="$OUT_DIR/$SLUG.secret"
mkdir -p "$OUT_DIR"
chmod 700 "$SCRIPT_DIR/config" "$OUT_DIR"
if [[ -e "$YAML_FILE" || -e "$SECRET_FILE" ]]; then
  echo "该 Client 已存在；为防止覆盖现有凭据，停止生成。" >&2
  exit 1
fi

echo "使用 Authelia $AUTHELIA_IMAGE_TAG CLI 生成独立 Client Secret..."
if ! HASH_OUTPUT="$(docker run --rm --pull=always "authelia/authelia:$AUTHELIA_IMAGE_TAG" \
  authelia crypto hash generate pbkdf2 --variant sha512 --random --random.length 72 --random.charset rfc3986)"; then
  echo "Authelia CLI 生成 Secret 失败。" >&2
  exit 1
fi
CLIENT_SECRET="$(printf '%s\n' "$HASH_OUTPUT" | sed -n 's/^Random Password:[[:space:]]*//p' | head -n 1)"
CLIENT_SECRET_HASH="$(printf '%s\n' "$HASH_OUTPUT" | sed -n 's/^Digest:[[:space:]]*//p' | head -n 1)"
if [[ -z "$CLIENT_SECRET" || -z "$CLIENT_SECRET_HASH" ]]; then
  echo "无法解析 Authelia CLI 输出；停止生成。" >&2
  exit 1
fi

printf '%s\n' "$CLIENT_SECRET" > "$SECRET_FILE"
chmod 600 "$SECRET_FILE"
python3 - "$SLUG" "$CLIENT_NAME" "$REDIRECT_URI" "$CLIENT_SECRET_HASH" > "$YAML_FILE" <<'PY'
import json
import sys
slug, name, redirect, secret_hash = sys.argv[1:]
q = lambda value: json.dumps(value, ensure_ascii=False)
print(f"      - client_id: {q('nas-panel-' + slug)}")
print(f"        client_name: {q(name)}")
print(f"        client_secret: {q(secret_hash)}")
print("        public: false")
print("        authorization_policy: two_factor")
print("        require_pkce: true")
print("        redirect_uris:")
print(f"          - {q(redirect)}")
print("        scopes: [openid, profile, email, groups]")
print("        grant_types: [authorization_code]")
print("        response_types: [code]")
print("        token_endpoint_auth_method: client_secret_basic")
PY
chmod 600 "$YAML_FILE"

echo "Client 配置片段：$YAML_FILE"
echo "原始 Client Secret 已保存到权限 0600 文件：$SECRET_FILE"
echo "将 YAML 列表项合并到 configuration.yml 的 identity_providers.oidc.clients。"
echo "在目标应用中设置 Client ID：nas-panel-$SLUG，并从 Secret 文件读取 Client Secret。"
echo "此脚本不会修改或重启 Authelia，也不会修改目标应用配置。"
