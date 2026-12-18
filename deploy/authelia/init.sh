#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
AUTHELIA_IMAGE_TAG="${AUTHELIA_IMAGE_TAG:-latest}"
AUTH_DOMAIN="${1:-auth.example.com}"
PANEL_DOMAIN="${2:-panel.example.com}"
COOKIE_DOMAIN="${3:-$AUTH_DOMAIN}"

is_domain() {
  [[ "$1" =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$ ]]
}
if ! is_domain "$AUTH_DOMAIN" || ! is_domain "$PANEL_DOMAIN" || [[ "$AUTH_DOMAIN" == "$PANEL_DOMAIN" ]]; then
  echo "用法：$0 <Authelia 域名> <NAS Panel 域名>（两个不同的 FQDN）" >&2
  exit 2
fi
if ! is_domain "$COOKIE_DOMAIN" || [[ "${AUTH_DOMAIN,,}" != "${COOKIE_DOMAIN,,}" && "${AUTH_DOMAIN,,}" != *".${COOKIE_DOMAIN,,}" ]]; then
  echo "Cookie 域必须是 Authelia 域名或它的受信父域（不能是公共后缀）。" >&2
  exit 2
fi
if [[ ! "$AUTHELIA_IMAGE_TAG" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
  echo "AUTHELIA_IMAGE_TAG 格式无效。" >&2
  exit 2
fi
command -v docker >/dev/null 2>&1 || { echo "需要 Docker CLI；这里只运行一次性 CLI 容器，不会启动服务。" >&2; exit 1; }
command -v openssl >/dev/null 2>&1 || { echo "需要 openssl。" >&2; exit 1; }
if [[ -e "$SCRIPT_DIR/config" || -e "$SCRIPT_DIR/panel-oidc.env" ]]; then
  echo "已有 config/ 或 panel-oidc.env；为防止覆盖身份数据，停止生成。" >&2
  exit 1
fi

TMP_DIR="$(mktemp -d "$SCRIPT_DIR/.bootstrap.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT
mkdir -p "$TMP_DIR/config/secrets"
cp "$SCRIPT_DIR/configuration.example.yml" "$TMP_DIR/config/configuration.yml"
cp "$SCRIPT_DIR/users_database.example.yml" "$TMP_DIR/config/users_database.yml"
sed -i "s/auth\.example\.com/$AUTH_DOMAIN/g" "$TMP_DIR/config/configuration.yml"
sed -i "s/panel\.example\.com/$PANEL_DOMAIN/g" "$TMP_DIR/config/configuration.yml"
sed -i "s/domain: '$AUTH_DOMAIN'/domain: '$COOKIE_DOMAIN'/" "$TMP_DIR/config/configuration.yml"

write_random_secret() {
  openssl rand -hex "$2" > "$TMP_DIR/config/secrets/$1"
  chmod 600 "$TMP_DIR/config/secrets/$1"
}
write_random_secret oidc_hmac_secret 48
write_random_secret storage_encryption_key 32
write_random_secret reset_password_jwt_secret 32
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$TMP_DIR/config/secrets/oidc_private_key.pem" >/dev/null 2>&1
chmod 600 "$TMP_DIR/config/secrets/oidc_private_key.pem"

echo "使用 Authelia CLI 生成 OIDC Client Secret（只运行工具容器，不启动服务）..."
if ! HASH_OUTPUT="$(docker run --rm --pull=always "authelia/authelia:$AUTHELIA_IMAGE_TAG" authelia crypto hash generate pbkdf2 --variant sha512 --random --random.length 72 --random.charset rfc3986)"; then
  echo "Authelia CLI 生成 Client Secret 失败。" >&2
  exit 1
fi
CLIENT_SECRET="$(printf '%s\n' "$HASH_OUTPUT" | sed -n 's/^Random Password:[[:space:]]*//p' | head -n 1)"
CLIENT_SECRET_HASH="$(printf '%s\n' "$HASH_OUTPUT" | sed -n 's/^Digest:[[:space:]]*//p' | head -n 1)"
if [[ -z "$CLIENT_SECRET" || -z "$CLIENT_SECRET_HASH" ]]; then
  echo "无法解析 Authelia CLI 返回的 Random Password / Digest；停止，不输出密钥。" >&2
  exit 1
fi
printf '%s' "$CLIENT_SECRET_HASH" > "$TMP_DIR/config/secrets/nas_panel_client_secret.hash"
chmod 600 "$TMP_DIR/config/secrets/nas_panel_client_secret.hash"
PANEL_SESSION_SECRET="$(openssl rand -hex 32)"
SERVICE_ENCRYPTION_KEY="$(openssl rand -hex 32)"

cat > "$TMP_DIR/panel-oidc.env" <<EOF
# Merge into server/.env. Keep this file private (mode 600).
OIDC_ISSUER_URL=https://$AUTH_DOMAIN
OIDC_DISCOVERY_URL=
OIDC_CLIENT_ID=nas-panel
OIDC_CLIENT_SECRET=$CLIENT_SECRET
OIDC_REDIRECT_URI=https://$PANEL_DOMAIN/api/auth/callback
OIDC_POST_LOGOUT_REDIRECT_URI=
PANEL_PUBLIC_ORIGIN=https://$PANEL_DOMAIN
OIDC_SCOPES=openid,profile,email,groups
OIDC_GROUPS_CLAIM=groups
OIDC_ADMIN_GROUPS=nas-admins
AUTHELIA_COOKIE_DOMAIN=$COOKIE_DOMAIN
OIDC_TOKEN_AUTH_METHOD=client_secret_basic
OIDC_ALLOWED_ALGORITHMS=RS256
SESSION_SECRET=$PANEL_SESSION_SECRET
SERVICE_ENCRYPTION_KEY=$SERVICE_ENCRYPTION_KEY
SESSION_TTL_SECONDS=43200
SESSION_COOKIE_SECURE=auto
OIDC_ALLOW_INSECURE_HTTP=0
EOF
chmod 600 "$TMP_DIR/panel-oidc.env"
chmod 700 "$TMP_DIR/config" "$TMP_DIR/config/secrets"
chmod 640 "$TMP_DIR/config/configuration.yml"
chmod 600 "$TMP_DIR/config/users_database.yml"

mv "$TMP_DIR/config" "$SCRIPT_DIR/config"
mv "$TMP_DIR/panel-oidc.env" "$SCRIPT_DIR/panel-oidc.env"
echo "配置生成完成：config/ 与 panel-oidc.env（密钥不会显示在终端）。"
echo "把 panel-oidc.env 合并进 server/.env；添加 nas-admins 用户后再启动 Compose。"
