#!/bin/sh
set -eu

# Offline mode (docs/plans/2026-08-14-001-feat-desktop-offline-mode-plan.md,
# KD4/U1) needs a secure context for the browser to register a service
# worker at all -- plain HTTP only qualifies for the literal "localhost"
# hostname, never a LAN IP, which is exactly how this app is normally
# reached from a phone. Rather than require every self-hosted deployment to
# bring its own certificate, generate a self-signed one on first start if
# none exists yet -- acceptable for this app's personal-use, single-admin
# deployment model (same reasoning as the desktop app's own personal-use
# scope). Persisted in the mounted certs volume so it survives container
# restarts and isn't re-generated (and doesn't need re-trusting) every time.
CERT_DIR="/etc/nginx/certs"
CERT_FILE="$CERT_DIR/cerebrum.crt"
KEY_FILE="$CERT_DIR/cerebrum.key"

if [ ! -f "$CERT_FILE" ] || [ ! -f "$KEY_FILE" ]; then
  mkdir -p "$CERT_DIR"
  # CEREBRUM_TLS_SAN: extra Subject Alternative Names for LAN/phone access
  # (e.g. "IP:192.0.2.10" or "DNS:cerebrum.local"), comma-separated.
  # Left for the operator to set -- like WATCHFILES_FORCE_POLLING elsewhere
  # in this repo, this isn't something to auto-detect and guess at.
  SAN="DNS:localhost,IP:127.0.0.1"
  if [ -n "${CEREBRUM_TLS_SAN:-}" ]; then
    SAN="$SAN,$CEREBRUM_TLS_SAN"
  fi
  openssl req -x509 -nodes -newkey rsa:2048 \
    -keyout "$KEY_FILE" -out "$CERT_FILE" \
    -days 3650 \
    -subj "/CN=cerebrum" \
    -addext "subjectAltName=$SAN" \
    -addext "basicConstraints=critical,CA:FALSE"
  chmod 600 "$KEY_FILE"
fi

# The largest request body nginx accepts: the backend's limit on a pasted
# image (MAX_ATTACHMENT_SIZE_BYTES, default 10 MB) plus 1 MiB, so an image
# just over the limit gets the backend's own error instead of nginx's.
MAX_BYTES="${MAX_ATTACHMENT_SIZE_BYTES:-10000000}"
case "$MAX_BYTES" in
  '' | *[!0-9]*)
    echo "MAX_ATTACHMENT_SIZE_BYTES must be a whole number of bytes, got '$MAX_BYTES'" >&2
    exit 1
    ;;
esac
echo "client_max_body_size $((MAX_BYTES + 1048576));" > /etc/nginx/cerebrum-upload.conf

# Where nginx forwards /api/ (see nginx.conf). It looks the name up again
# every 5 seconds, so it needs the container's DNS servers spelled out:
# those of /etc/resolv.conf, or Docker's own when there are none. An IPv6
# address goes in brackets; one with a zone (fe80::1%eth0) nginx can't use.
# A name in /etc/hosts (extra_hosts, localhost) isn't in DNS, where alone
# `resolve` looks, and its address doesn't change: nginx reads it at start.
# resolver_timeout is also how long it waits after a lookup that failed, other than
# with "no such name", as can happen while the backend is replaced: 30 seconds
# unless set, in which the old address can be another container's. More than 5: only
# then does it ask the next DNS server when one doesn't answer.
# Connections to the backend are used again. With a new one for each request, the
# 28,000 ports there are run out at 470 requests a second: each stays taken for a
# minute. nginx drops an idle one long before the backend does (serve.py: 30 s), since
# one the backend has just closed can fail a POST. After 100 requests it takes a new
# one, so that the backend's processes stay equally busy.
BACKEND_ADDRESS="${CEREBRUM_BACKEND_ADDRESS:-backend:8000}"
if ! printf '%s\n' "$BACKEND_ADDRESS" |
  grep -Eqx '([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\]):[0-9]{1,5}'; then
  echo "CEREBRUM_BACKEND_ADDRESS must be host:port, got '$BACKEND_ADDRESS'" >&2
  exit 1
fi
RESOLVERS=$(awk '$1 == "nameserver" && $2 !~ /%/ {
  printf "%s ", ($2 ~ /:/ ? "[" $2 "]" : $2)
}' /etc/resolv.conf)
RESOLVE=" resolve"
if awk -v host="${BACKEND_ADDRESS%:*}" '
  { sub(/#.*/, "") }
  { for (i = 2; i <= NF; i++) if ($i == host) found = 1 }
  END { exit !found }' /etc/hosts; then
  RESOLVE=""
fi
cat > /etc/nginx/cerebrum-backend.conf <<EOF
resolver ${RESOLVERS:-127.0.0.11 }valid=5s;
resolver_timeout 7s;
upstream cerebrum_backend {
    zone cerebrum_backend 64k;
    server $BACKEND_ADDRESS$RESOLVE;
    keepalive 64;
    keepalive_timeout 3s;
    keepalive_requests 100;
}
EOF

# Images from other sites (see nginx-headers.conf): blocked unless
# CEREBRUM_ALLOW_REMOTE_IMAGES is true.
case "${CEREBRUM_ALLOW_REMOTE_IMAGES:-false}" in
  true) REMOTE_IMAGES=" https:" ;;
  false | "") REMOTE_IMAGES="" ;;
  *)
    echo "CEREBRUM_ALLOW_REMOTE_IMAGES must be true or false, got '$CEREBRUM_ALLOW_REMOTE_IMAGES'" >&2
    exit 1
    ;;
esac
sed "s|__REMOTE_IMAGES__|$REMOTE_IMAGES|" /etc/nginx/cerebrum-headers.template \
  > /etc/nginx/cerebrum-headers.conf

# How many requests one client may make (limit_req in nginx-locations.conf):
# signing in, per address and minute; everything else, per token and second.
# 0 turns a limit off. An answer over the limit is a 429.
whole_number() {
  case "$2" in
    '' | *[!0-9]* | ???????*)
      echo "$1 must be a whole number, got '$2'" >&2
      exit 1
      ;;
  esac
}
SIGN_IN_LIMIT="${CEREBRUM_SIGN_IN_LIMIT:-300}"
API_LIMIT="${CEREBRUM_API_LIMIT:-500}"
whole_number CEREBRUM_SIGN_IN_LIMIT "$SIGN_IN_LIMIT"
whole_number CEREBRUM_API_LIMIT "$API_LIMIT"
# nginx counts no request with an empty key.
# shellcheck disable=SC2016 # nginx's variable, not the shell's
SIGN_IN_KEY='$binary_remote_addr'
# shellcheck disable=SC2016 # nginx's variable, not the shell's
API_KEY='$cerebrum_client'
if [ "$SIGN_IN_LIMIT" -eq 0 ]; then SIGN_IN_KEY='""' SIGN_IN_LIMIT=1; fi
if [ "$API_LIMIT" -eq 0 ]; then API_KEY='""' API_LIMIT=1; fi

# The outer proxies (Caddy, Traefik, Tailscale serve) that may say in
# X-Forwarded-For whose request it is: addresses or networks, separated by
# commas. Behind one not named here, every client counts as one address.
REAL_IP=""
if [ -n "${CEREBRUM_TRUSTED_PROXIES:-}" ]; then
  REAL_IP="real_ip_header X-Forwarded-For;
real_ip_recursive on;"
  for proxy in $(printf '%s' "$CEREBRUM_TRUSTED_PROXIES" | tr ',' ' '); do
    if ! printf '%s\n' "$proxy" | grep -Eqx '[0-9A-Fa-f:.]+(/[0-9]{1,3})?'; then
      echo "CEREBRUM_TRUSTED_PROXIES must be addresses or networks, got '$proxy'" >&2
      exit 1
    fi
    REAL_IP="$REAL_IP
set_real_ip_from $proxy;"
  done
fi
cat > /etc/nginx/cerebrum-limits.conf <<EOF
map \$http_authorization \$cerebrum_client {
    default \$http_authorization;
    ""      \$binary_remote_addr;
}
limit_req_zone $SIGN_IN_KEY zone=cerebrum_sign_in:1m rate=${SIGN_IN_LIMIT}r/m;
limit_req_zone $API_KEY zone=cerebrum_api:5m rate=${API_LIMIT}r/s;
limit_req_status 429;
$REAL_IP
EOF

# HTTPS only from now on, for a browser that has once come in over HTTPS. Off
# unless asked for: such a browser refuses the site for a year when its
# certificate stops being trusted, with no way to click through.
case "${CEREBRUM_HSTS:-false}" in
  true) HSTS="max-age=31536000" ;;
  false | "") HSTS="" ;;
  *)
    echo "CEREBRUM_HSTS must be true or false, got '$CEREBRUM_HSTS'" >&2
    exit 1
    ;;
esac
cat > /etc/nginx/cerebrum-hsts.conf <<EOF
map \$browser_scheme \$cerebrum_hsts {
    default "";
    https   "$HSTS";
}
EOF

exec /docker-entrypoint.sh "$@"
