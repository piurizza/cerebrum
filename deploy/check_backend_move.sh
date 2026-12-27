#!/bin/sh
# Checks that the frontend's nginx follows the backend to another address
# without a restart. Moves the backend of a running install by hand, so
# Compose doesn't step in, and expects the API back through the frontend
# within 15 seconds. CI runs it; it briefly interrupts the install it is
# pointed at.
#
#   sh deploy/check_backend_move.sh <install folder>

set -eu

TIMEOUT_SECS=15

cd "$1"
backend=$(docker compose ps -q backend)
frontend=$(docker compose ps -q frontend)
url="http://$(docker compose port frontend 80)/api/health"
network=$(docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' "$backend")

address() {
	docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"
}
started_at() { docker inspect -f '{{.State.StartedAt}}' "$frontend"; }

curl -fsS -o /dev/null "$url"
old_address=$(address "$backend")
old_start=$(started_at)

# Something else takes the old address, as another container would: Docker
# hands out the lowest free one, checked below.
docker network disconnect "$network" "$backend"
squatter=$(docker run -d --network "$network" \
	--entrypoint sleep "$(docker inspect -f '{{.Image}}' "$frontend")" 300)
trap 'docker rm -f "$squatter" >/dev/null' EXIT
# Long enough for nginx to look the name up (every 5 seconds) while nothing has
# it, as when Compose replaces the backend: it must soon look again.
# This tests `resolver_timeout` only where the lookup then fails, as on GitHub's
# runners, and not where the answer is that there is no such name.
sleep 7
docker network connect --alias backend "$network" "$backend"
new_address=$(address "$backend")
echo "backend moved from $old_address to $new_address"
if [ "$new_address" = "$old_address" ]; then
	echo "the backend kept its address, so this proves nothing" >&2
	exit 1
fi

waited=0
until curl -fsS -m 2 -o /dev/null "$url" 2>/dev/null; do
	if [ "$waited" -ge "$TIMEOUT_SECS" ]; then
		echo "no answer through the frontend after $TIMEOUT_SECS seconds" >&2
		exit 1
	fi
	sleep 1
	waited=$((waited + 1))
done
echo "the frontend found it after about $waited seconds"
if [ "$(started_at)" != "$old_start" ]; then
	echo "the frontend restarted, so nginx wasn't what followed" >&2
	exit 1
fi
