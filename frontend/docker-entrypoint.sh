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
# keepalive 0: a new connection per request. nginx otherwise reuses them, and
# one the backend has just closed as idle (uvicorn: 5 s) can fail a POST.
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
upstream cerebrum_backend {
    zone cerebrum_backend 64k;
    server $BACKEND_ADDRESS$RESOLVE;
    keepalive 0;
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

exec /docker-entrypoint.sh "$@"
